"""Server giả của /v1/decisions, chỉ bind 127.0.0.1 (kế hoạch mục 6.2). Dùng cho test client HTTP và benchmark.

Không có mạng ra ngoài, không ghi body ra log. Kiểm hình dạng request (model, input, questions, tiền tố data URL) và
header Authorization phải đúng key giả của client mock. Kịch bản (JSON hoặc dict) điều khiển độ trễ và lỗi.

Chạy tay:  python tools/decisions_mock_server.py --port 8765 --scenario kich_ban.json
"""

import argparse
import json
import random
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from decisions_shadow.client import toy_answers  # noqa: E402
from decisions_shadow.client_http import MOCK_KEY  # noqa: E402

DEFAULT_SCENARIO = {
    "latency_s": 0.0,  # số, hoặc [thấp, cao] để lấy ngẫu nhiên đều
    "error_rate": 0.0,  # phần request trả 503 server_is_overloaded
    "timeout_rate": 0.0,  # phần request ngủ quá lâu (timeout_sleep_s) trước khi trả lời
    "timeout_sleep_s": 30.0,
    "sequence": [],  # danh sách cố định theo thứ tự request: "ok", "503", "429", "429_quota", "400", "401", "302",
                     # "malformed", "drip", "drip_headers", "close_drip", "echo_auth", "echo_escaped[:model|deep|name]",
                     # "tls_garbage", "huge", "timeout"; hết danh sách thì dùng các tỉ lệ ở trên
    "drip_gap_s": 0.2,  # drip_headers, close_drip: khoảng cách giữa hai byte (đặt nhỏ hơn read_s của client)
    "drip_for_s": 8.0,  # drip_headers, close_drip: nhỏ giọt trong bao lâu (đặt dài hơn hạn tổng của client)
    "drip_stall_s": 0.0,  # close_drip: nhỏ giọt xong thì im lặng thêm bao lâu rồi mới đóng kết nối
    "seed": 7,
}


class MockState:
    def __init__(self, scenario):
        self.scenario = {**DEFAULT_SCENARIO, **(scenario or {})}
        self.random = random.Random(self.scenario["seed"])
        self.count = 0
        self.lock = threading.Lock()
        self.received = []  # (đường dẫn, header Authorization đúng không, X-Client-Request-Id, số câu hỏi); không key

    def next_action(self):
        with self.lock:
            index = self.count
            self.count += 1
            sequence = self.scenario["sequence"]
            if index < len(sequence):
                return sequence[index]
            roll = self.random.random()
            if roll < self.scenario["timeout_rate"]:
                return "timeout"
            if roll < self.scenario["timeout_rate"] + self.scenario["error_rate"]:
                return "503"
            return "ok"

    def latency(self):
        value = self.scenario["latency_s"]
        if isinstance(value, list):
            with self.lock:
                return self.random.uniform(value[0], value[1])
        return float(value)


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # không ghi gì ra màn hình
            pass

        def _send(self, status, payload, headers=()):
            body = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("x-request-id", f"req_mock_{state.count}")
            self.send_header("openai-processing-ms", "5")
            self.send_header("openai-version", "2020-10-01")
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _drip(self, data):
            """Gửi từng byte, cách nhau drip_gap_s, trong tối đa drip_for_s giây (client cắt trước thì dừng)."""
            started = time.monotonic()
            for index in range(len(data)):
                if time.monotonic() - started > state.scenario["drip_for_s"]:
                    break
                self.wfile.write(data[index:index + 1])
                self.wfile.flush()
                time.sleep(state.scenario["drip_gap_s"])

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            auth_ok = self.headers.get("Authorization") == f"Bearer {MOCK_KEY}"
            try:
                request = json.loads(raw.decode("utf-8"))
                shape_ok = (self.path == "/v1/decisions" and isinstance(request.get("questions"), list)
                            and request.get("model") and request["input"][0]["content"][1]["image_url"]
                            .startswith("data:image/png;base64,"))
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                request, shape_ok = None, False
            with state.lock:
                state.received.append({"path": self.path, "auth_ok": auth_ok,
                                       "client_request_id": bool(self.headers.get("X-Client-Request-Id")),
                                       "request_id": self.headers.get("X-Client-Request-Id"),
                                       "questions": len(request["questions"]) if shape_ok else None})
            if not auth_ok:
                return self._send(401, {"error": {"type": "invalid_request_error", "code": "invalid_api_key"}})
            if not shape_ok:
                return self._send(400, {"error": {"type": "invalid_request_error", "code": "bad_shape"}})
            action = state.next_action()
            time.sleep(state.latency())
            if action == "timeout":
                time.sleep(state.scenario["timeout_sleep_s"])
                action = "ok"
            if action == "ok":
                return self._send(200, toy_answers(request))
            if action == "503":
                return self._send(503, {"error": {"type": "server_error", "code": "server_is_overloaded"}},
                                  [("Retry-After", "0")])
            if action == "429":
                return self._send(429, {"error": {"type": "rate_limit_error", "code": "slow_down"}},
                                  [("Retry-After", "0")])
            if action == "429_quota":
                return self._send(429, {"error": {"type": "insufficient_quota", "code": "project_spend_limit_exceeded"}})
            if action == "400":
                return self._send(400, {"error": {"type": "invalid_request_error", "code": "bad"}})
            if action == "401":
                return self._send(401, {"error": {"type": "invalid_request_error", "code": "invalid_api_key"}})
            if action == "302":
                return self._send(302, {}, [("Location", f"http://127.0.0.1:{state.redirect_port}/v1/decisions")])
            if action == "malformed":
                return self._send(200, {"answers": [{"type": "predicate", "name": "is_coffee", "probability": 2.0}]})
            if action == "huge":
                return self._send(200, b"{" + b" " * (2 * 1024 * 1024) + b"}")
            if action == "drip":
                body = json.dumps(toy_answers(request)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                for index in range(0, len(body), 8):
                    self.wfile.write(body[index:index + 8])
                    self.wfile.flush()
                    time.sleep(0.2)
                return None
            if action == "drip_headers":
                # Status line gửi ngay, rồi header nhỏ giọt từng byte: mỗi lần recv của client đều có dữ liệu trước
                # read_s, nên chỉ hạn tổng của lần thử mới cắt được.
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
                self._drip(b"X-Pad: " + b"a" * 60000)
                return None
            if action == "close_drip":
                # Header đủ ngay, có "Connection: close" (http.client bỏ conn.sock trước khi đọc body), rồi body nhỏ
                # giọt, rồi im lặng drip_stall_s giây.
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100000\r\n"
                                 b"Connection: close\r\n\r\n")
                self._drip(b" " * 100000)
                time.sleep(state.scenario["drip_stall_s"])
                return None
            if action == "echo_auth":
                # Server hay proxy hỏng chép header Authorization vào header và body trả về: client phải che hoặc từ
                # chối, key không bao giờ được vào bản ghi.
                echo = self.headers.get("Authorization", "")
                return self._send(200, {**toy_answers(request), "model": echo}, [("x-request-id", echo)])
            if action.startswith("echo_escaped"):
                # Như echo_auth, nhưng key trong body viết dạng thoát của JSON (ký tự cuối là \uXXXX): không đoạn byte
                # nào của body trùng key, json.loads thì ra đúng key. Chỗ đặt: "model" (mặc định), "deep" (một chuỗi
                # lồng trong usage) hay "name" (tên một khóa của usage).
                key = self.headers.get("Authorization", "").partition(" ")[2]
                escaped = key[:-1] + "\\u%04x" % ord(key[-1])
                where = action.partition(":")[2] or "model"
                answer = {**toy_answers(request), "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}
                if where == "model":
                    answer["model"] = "@ECHO@"
                elif where == "deep":
                    answer["usage"]["debug"] = [{"note": "Authorization: Bearer @ECHO@"}]
                else:
                    answer["usage"]["@ECHO@"] = 1
                payload = json.dumps(answer).replace("@ECHO@", escaped).encode("utf-8")
                return self._send(200, payload)
            if action == "tls_garbage":
                # Chỉ có nghĩa qua TLS (serve(tls=...)): request đã tới server, rồi server ghi byte thô KHÔNG mã hóa
                # thẳng vào socket bên dưới. Lớp TLS của client báo ssl.SSLError giữa lúc đọc response.
                raw = socket.socket(fileno=self.connection.fileno())
                try:
                    raw.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
                finally:
                    raw.detach()  # socket là của SSLSocket: không đóng ở đây
                return None
            return self._send(500, {"error": {"type": "server_error", "code": "unknown_action"}})

    return Handler


class QuietServer(ThreadingHTTPServer):
    quiet = (ConnectionError, TimeoutError)

    def handle_error(self, request, client_address):
        # Client tự cắt kết nối (hết hạn, body quá lớn) là chuyện test cố ý gây ra: không in traceback.
        if isinstance(sys.exc_info()[1], self.quiet):
            return
        super().handle_error(request, client_address)


def serve(port=0, scenario=None, tls=None):
    """(server, thread, cổng). Gọi server.shutdown() rồi server.server_close() để dừng.

    `tls`: ssl.SSLContext phía server, chỉ để test đường TLS của client mode http trên 127.0.0.1; mặc định HTTP thường.
    Bắt tay TLS diễn ra trong luồng của từng request (không trong vòng accept), nên client treo không chặn server."""
    state = MockState(scenario)
    server = QuietServer(("127.0.0.1", port), make_handler(state))
    if tls is not None:
        import ssl

        server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.quiet = QuietServer.quiet + (ssl.SSLError,)  # client cắt ngang giữa TLS
    server.daemon_threads = True
    server.state = state
    state.redirect_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="decisions-mock")
    thread.start()
    return server, thread, server.server_address[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Server giả /v1/decisions trên 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--scenario", help="file JSON kịch bản")
    args = parser.parse_args(argv)
    scenario = json.loads(Path(args.scenario).read_text(encoding="utf-8")) if args.scenario else None
    server, thread, port = serve(args.port, scenario)
    print(f"Server giả chạy ở http://127.0.0.1:{port}/v1/decisions (Ctrl+C để dừng).")
    try:
        thread.join()
    except KeyboardInterrupt:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
