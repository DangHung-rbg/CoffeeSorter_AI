"""Test client HTTP bằng thư viện chuẩn với server giả chỉ chạy trên 127.0.0.1 (kế hoạch mục 6.1-6.2, 7.1-7.2).
Không có kết nối nào ra ngoài máy; không dùng key thật."""

import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import ROOT, SCHEMA, ShadowTestCase, config, frame_with, textured  # noqa: E402

import decisions_mock_server  # noqa: E402
from decisions_shadow import client_http, contract  # noqa: E402
from decisions_shadow.client import NetworkDisabled, PermanentError, RetryableError  # noqa: E402
from decisions_shadow.client_http import (MOCK_KEY, OPENAI_ENDPOINT, HttpDecisionsClient, _Secret,  # noqa: E402
                                          safe_request_id, tls_context)
from decisions_shadow.gate import GateFlags, SourceInfo, open_client  # noqa: E402
from decisions_shadow.parser import parse_response  # noqa: E402
from decisions_shadow.request import build_request, encode_png  # noqa: E402

REQUEST = build_request(encode_png(textured(3)), SCHEMA, config())
FAKE_KEY = "sk-proj-FAKEKEY-not-real-0123456789"  # giả: chỉ để kiểm rằng key không lọt ra đâu
SAFE_ID = r"\A[A-Za-z0-9._:-]{1,128}\Z"


def exposed(exc, frames=True):
    """Mọi chữ mà một exception có thể để lộ khi bị ghi hay in: str, repr, args, thuộc tính, traceback in ra (kèm
    exception nối) và, với frames=True, biến cục bộ của các frame client_http.py còn giữ trong traceback."""
    parts = [str(exc), repr(exc), repr(exc.args), repr(vars(exc)), repr(exc.__cause__), repr(exc.__context__),
             "".join(traceback.format_exception(exc))]
    if frames:
        parts += [repr(frame.f_locals) for frame, _ in traceback.walk_tb(exc.__traceback__)
                  if frame.f_code.co_filename.endswith("client_http.py")]
    return "\n".join(parts)


def one_fruit(client, run_id, folder):
    """Một quả đi qua cả runtime (observer -> worker -> client -> sink) như replay. Trả về (summary, các dòng
    results.jsonl, mọi byte của mọi file trong thư mục chạy)."""
    from decisions_shadow.contract import RunInfo
    from decisions_shadow.runtime import ShadowRuntime

    cfg = config(client="mock", retry={"backoff_base_s": 0.0})
    runtime = ShadowRuntime(cfg, SCHEMA, RunInfo("replay", run_id), Path(folder) / "run", flags=GateFlags(),
                            source=SourceInfo("clip", "x", ("a" * 64,)), client=client)
    box = (100.0, 200.0, 190.0, 300.0)
    frame = frame_with([box])
    for i in range(3):
        runtime.observer.on_crops(frame, i, i / 30, [(7, 7, False, 1, 0.9, box)], [box])
    runtime.observer.on_events([{"seq": 1, "track_id": 7, "lane": 1, "route": "U", "predicted": False}],
                               {7: (7, False)}, 3, 0.1)
    summary = runtime.drain()
    rows = [json.loads(line) for line in Path(summary["results"]).read_text(encoding="utf-8").splitlines()]
    blob = b"".join(path.read_bytes() for path in sorted(Path(folder).rglob("*")) if path.is_file())
    return summary, rows, blob


class MockServerCase(ShadowTestCase):
    def start(self, **scenario):
        server, thread, port = decisions_mock_server.serve(0, scenario)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.server = server
        return f"http://127.0.0.1:{port}/v1/decisions"

    def client(self, url, connect_s=1.0, read_s=1.0):
        return HttpDecisionsClient("mock", url, connect_s=connect_s, read_s=read_s)


class HttpClientTests(MockServerCase):
    def test_success_uses_the_fixed_fake_key_and_never_reads_the_environment(self):
        os.environ["OPENAI_API_KEY"] = "sk-proj-looks-real-0000"
        url = self.start()
        result = self.client(url).create(REQUEST, client_request_id="cs-test-0001-a1")
        parse_response(result.body, SCHEMA)
        (seen,) = self.server.state.received
        self.assertTrue(seen["auth_ok"])  # Bearer test-key-not-secret, không phải key trong môi trường
        self.assertTrue(seen["client_request_id"])
        self.assertEqual(seen["questions"], 6)
        self.assertEqual(result.headers["openai_version"], "2020-10-01")
        self.assertIsNotNone(result.headers["x_request_id"])

    def test_status_codes_map_to_retryable_or_permanent(self):
        url = self.start(sequence=["503", "429", "429_quota", "400", "401", "malformed"])
        client = self.client(url)
        with self.assertRaises(RetryableError) as caught:
            client.create(REQUEST, client_request_id="a")
        self.assertEqual((caught.exception.http_status, caught.exception.retry_after_s), (503, 0.0))
        with self.assertRaises(RetryableError):
            client.create(REQUEST, client_request_id="b")
        for reason in ("quota", "bad_request", "auth"):
            with self.assertRaises(PermanentError) as caught:
                client.create(REQUEST, client_request_id="c")
            self.assertEqual((caught.exception.reason, caught.exception.stop_run), (reason, True))
        result = client.create(REQUEST, client_request_id="d")  # 200 nhưng sai hình dạng: parser bắt
        from decisions_shadow.parser import MalformedResponse

        with self.assertRaises(MalformedResponse):
            parse_response(result.body, SCHEMA)

    def test_redirects_are_refused_and_not_followed(self):
        url = self.start(sequence=["302"])
        with self.assertRaises(PermanentError) as caught:
            self.client(url).create(REQUEST, client_request_id="r")
        self.assertEqual(caught.exception.reason, "redirect_refused")
        self.assertEqual(len(self.server.state.received), 1)  # không có request thứ hai, không gửi lại key

    def test_proxy_settings_in_the_environment_are_ignored(self):
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        port = dead.getsockname()[1]
        dead.close()
        os.environ["HTTP_PROXY"] = os.environ["HTTPS_PROXY"] = f"http://127.0.0.1:{port}"
        url = self.start()
        self.client(url).create(REQUEST, client_request_id="p")
        self.assertEqual(len(self.server.state.received), 1)

    def test_oversized_bodies_and_endless_drips_are_cut_off(self):
        url = self.start(sequence=["huge", "drip"])
        with self.assertRaises(PermanentError) as caught:
            self.client(url).create(REQUEST, client_request_id="h")
        self.assertEqual(caught.exception.reason, "response_too_large")
        started = time.monotonic()
        with self.assertRaises(RetryableError) as caught:
            self.client(url, connect_s=0.3, read_s=0.5).create(REQUEST, client_request_id="d")
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertLess(time.monotonic() - started, 6)

    def test_a_hung_server_gives_a_timeout_that_may_have_been_billed(self):
        url = self.start(sequence=["timeout"], timeout_sleep_s=3)
        with self.assertRaises(RetryableError) as caught:
            self.client(url, read_s=0.5).create(REQUEST, client_request_id="t")
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertTrue(caught.exception.possible_duplicate_billing)

    def test_modes_only_talk_to_their_own_host(self):
        with self.assertRaises(ValueError):
            HttpDecisionsClient("mock", "http://10.1.2.3:80/v1/decisions", connect_s=1, read_s=1)
        with self.assertRaises(ValueError):
            HttpDecisionsClient("http", "https://evil.example/v1/decisions", connect_s=1, read_s=1)
        with self.assertRaises(NetworkDisabled):
            HttpDecisionsClient("http", "https://api.openai.com/v1/decisions", connect_s=1, read_s=1, environ={})

    def test_mock_client_through_the_gate_and_the_whole_runtime(self):
        import json
        import tempfile

        from decisions_shadow.contract import RunInfo
        from decisions_shadow.runtime import ShadowRuntime
        from decisions_helpers import frame_with

        url = self.start(latency_s=0.01)
        cfg = config(client="mock", mock_endpoint=url, retry={"backoff_base_s": 0.0})
        client, report = open_client(cfg, GateFlags(), SourceInfo("clip", "x", ("a" * 64,)), SCHEMA.sha256, "m")
        self.assertEqual((report.client, report.network), ("mock", False))
        with tempfile.TemporaryDirectory() as folder:
            runtime = ShadowRuntime(cfg, SCHEMA, RunInfo("replay", "m"), Path(folder) / "run", flags=GateFlags(),
                                    source=SourceInfo("clip", "x", ("a" * 64,)))
            box = (100.0, 200.0, 190.0, 300.0)
            frame = frame_with([box])
            for i in range(3):
                runtime.observer.on_crops(frame, i, i / 30, [(7, 7, False, 1, 0.9, box)], [box])
            event = {"seq": 1, "track_id": 7, "lane": 1, "route": "U", "predicted": False}
            runtime.observer.on_events([event], {7: (7, False)}, 3, 0.1)
            summary = runtime.drain()
            rows = [json.loads(line) for line in Path(summary["results"]).read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[1]["request"]["state"], "succeeded")
            self.assertEqual(rows[1]["request"]["client"], "mock-client")
            self.assertEqual(len(self.server.state.received), 1)


class KeySafetyTests(MockServerCase):
    """Key không bao giờ nằm trong thông báo lỗi, repr, header ghi lại hay bản ghi (kế hoạch mục 7.1). Key giả."""

    def test_a_key_with_trailing_whitespace_is_stripped_before_use(self):
        for tail in ("\r\n", "\n", " \t"):
            with self.subTest(tail=tail), mock.patch.dict(os.environ, {"OPENAI_API_KEY": FAKE_KEY + tail}):
                client = HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=1, read_s=1)
                self.assertEqual(client._secret.reveal(), FAKE_KEY)
                self.assertEqual(client._headers("x")["Authorization"], f"Bearer {FAKE_KEY}")
                self.assertNotIn(FAKE_KEY, repr(client) + repr(vars(client)))

    def test_a_key_a_header_cannot_carry_is_refused_without_echoing_any_of_it(self):
        bad = {"sk-FAKEzq81 has-space": "has-space", "sk-FAKEzq81-kéy": "kéy", "sk-FAKEzq81-ключ": "ключ",
               "sk-FAKEzq81\r\nX-Injected: yes": "X-Injected", "sk-FAKEzq81\tTabbed": "Tabbed"}
        for value, piece in bad.items():
            with self.subTest(value=value), mock.patch.dict(os.environ, {"OPENAI_API_KEY": value}):
                with self.assertRaises(NetworkDisabled) as caught:
                    HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=1, read_s=1)
                self.assertIn("OPENAI_API_KEY", str(caught.exception))
                # Frame của hàm dựng giữ os.environ (nguồn của key), nên chỉ kiểm phần exception tự mang theo.
                text = exposed(caught.exception, frames=False)
                for part in ("zq81", "FAKE", piece):
                    self.assertNotIn(part, text)

    def test_http_mode_reads_the_key_only_from_OPENAI_API_KEY(self):
        class Spy(dict):
            """Môi trường giả ghi lại tên mọi biến bị đọc."""

            def __init__(self, values):
                super().__init__(values)
                self.read = []

            def get(self, name, default=None):
                self.read.append(name)
                return super().get(name, default)

        for name in ("SHADOW_KEY", "HF_TOKEN", "ROBOFLOW_API_KEY", "openai_api_key", "OPENAI_API_KEY_2"):
            environ = Spy({name: "hf_FAKEzq81other", "OPENAI_API_KEY": FAKE_KEY})
            with self.subTest(name=name), self.assertRaises(NetworkDisabled) as caught:
                HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=1, read_s=1, api_key_env=name, environ=environ)
            self.assertIn("OPENAI_API_KEY", str(caught.exception))
            self.assertNotIn(name, str(caught.exception))  # tên đã nhận không được nêu lại
            self.assertNotIn("zq81", exposed(caught.exception, frames=False))
            self.assertEqual(environ.read, [])  # biến khác không bao giờ bị đọc, kể cả OPENAI_API_KEY
        environ = Spy({"OPENAI_API_KEY": FAKE_KEY})
        client = HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=1, read_s=1, api_key_env="OPENAI_API_KEY",
                                     environ=environ)
        self.assertEqual((client._secret.reveal(), environ.read), (FAKE_KEY, ["OPENAI_API_KEY"]))
        environ = Spy({"SHADOW_KEY": FAKE_KEY})  # mode mock không đọc môi trường, dù tên biến là gì
        client = HttpDecisionsClient("mock", "http://127.0.0.1:8765/v1/decisions", connect_s=1, read_s=1,
                                     api_key_env="SHADOW_KEY", environ=environ)
        self.assertEqual((client._secret.reveal(), environ.read), (MOCK_KEY, []))

    def test_an_unexpected_error_in_create_carries_no_key_out(self):
        url = self.start()
        client = self.client(url)
        client._secret = _Secret(FAKE_KEY + "\r\n")  # key hỏng lọt qua: http.client ném ValueError kèm nguyên header
        with self.assertRaises(PermanentError) as caught:
            client.create(REQUEST, client_request_id="k")
        exc = caught.exception
        self.assertEqual((exc.reason, exc.stop_run), ("client_error:ValueError", True))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertTrue(exc.__suppress_context__)
        self.assertNotIn(FAKE_KEY, exposed(exc))
        record = {"error": {"kind": "permanent", "reason": exc.reason, "http_status": exc.http_status},
                  "message": f"{type(exc).__name__}: {exc}"[:300], "headers": exc.headers}
        self.assertNotIn(FAKE_KEY, json.dumps(record))
        self.assertEqual(self.server.state.received, [])  # header hỏng: không request nào tới server
        with self.assertRaises(PermanentError) as caught:  # lỗi lạ trước khi mở socket cũng chỉ ra PermanentError
            self.client(url).create({"model": object()}, client_request_id="j")
        self.assertEqual((caught.exception.reason, caught.exception.stop_run), ("client_error:TypeError", True))

    def test_a_bad_key_never_reaches_any_file_of_the_run(self):
        url = self.start()
        client = self.client(url)
        client._secret = _Secret(FAKE_KEY + "\r\n")
        with tempfile.TemporaryDirectory() as folder:
            summary, rows, blob = one_fruit(client, "leak", folder)
        self.assertEqual(rows[1]["request"]["state"], "review_required")
        self.assertIn(b"client_error:ValueError", blob)
        self.assertNotIn(FAKE_KEY.encode(), blob)

    def test_class_wide_http_client_debug_output_cannot_print_the_key(self):
        url = self.start()
        out = io.StringIO()
        with mock.patch.object(http.client.HTTPConnection, "debuglevel", 1), contextlib.redirect_stdout(out):
            self.client(url).create(REQUEST, client_request_id="dbg")
        self.assertNotIn(MOCK_KEY, out.getvalue())

    def test_a_server_that_echoes_the_key_back_gets_none_of_it_into_the_result(self):
        url = self.start(sequence=["echo_auth"])
        with self.assertRaises(PermanentError) as caught:
            self.client(url).create(REQUEST, client_request_id="e")
        exc = caught.exception
        self.assertEqual((exc.reason, exc.stop_run), ("response_echoed_key", True))
        self.assertIn("Bearer ***", exc.headers["x_request_id"])
        self.assertNotIn(MOCK_KEY, exposed(exc))
        self.assertNotIn(MOCK_KEY, repr(self.server.state.received))

    def test_a_key_echoed_json_escaped_anywhere_in_the_body_is_refused_too(self):
        # Ký tự cuối của key viết \u0074: phép so byte không thấy key, json.loads thì ra đúng key.
        url = self.start(sequence=["echo_escaped:model", "echo_escaped:deep", "echo_escaped:name"])
        client = self.client(url)
        for where in ("model", "deep", "name"):
            with self.subTest(where=where), mock.patch.object(client_http, "_has_text",
                                                              wraps=client_http._has_text) as walk:
                with self.assertRaises(PermanentError) as caught:
                    client.create(REQUEST, client_request_id=f"esc-{where}")
                exc = caught.exception
                self.assertEqual((exc.reason, exc.stop_run, exc.http_status), ("response_echoed_key", True, 200))
                self.assertEqual(walk.call_count, 1)  # phép so byte đã cho qua: chính phép so sau giải mã chặn
                self.assertNotIn(MOCK_KEY, exposed(exc))

    def test_a_key_echoed_json_escaped_never_reaches_any_file_of_the_run(self):
        url = self.start(sequence=["echo_escaped:deep"])
        with tempfile.TemporaryDirectory() as folder:
            summary, rows, blob = one_fruit(self.client(url), "escaped", folder)
        self.assertEqual((rows[1]["request"]["state"], rows[1]["derived"]["review_reasons"]),
                         ("review_required", ["response_echoed_key"]))
        self.assertIsNone(rows[1]["api"])
        self.assertEqual(summary["breaker"]["stopped"], "response_echoed_key")
        self.assertNotIn(MOCK_KEY.encode(), blob)
        self.assertNotIn(b"secre\\u0074", blob)


class DeadlineTests(MockServerCase):
    """Hạn tổng của một lần thử (connect_s + read_s + 2, hoặc timeout_s; kế hoạch mục 2.3, 5.3): create trả về hay
    ném trong hạn + 1 s, kể cả khi server nhỏ giọt từng byte."""

    def timed(self, client, **kwargs):
        started = time.monotonic()
        with self.assertRaises(RetryableError) as caught:
            client.create(REQUEST, client_request_id="t", **kwargs)
        return caught.exception, time.monotonic() - started

    def test_headers_dripped_byte_by_byte_are_cut_at_the_limit(self):
        url = self.start(sequence=["drip_headers"], drip_gap_s=0.2, drip_for_s=8.0)
        exc, elapsed = self.timed(self.client(url, connect_s=0.3, read_s=0.5))  # hạn 2,8 s; trước đây bị giữ 8 s
        self.assertEqual(exc.reason, "timeout")
        self.assertTrue(exc.possible_duplicate_billing)  # request đã gửi xong
        self.assertLess(elapsed, 2.8 + 1)

    def test_a_connection_close_body_that_drips_then_stalls_is_cut_at_the_limit(self):
        # "Connection: close" làm http.client bỏ conn.sock; trước đây lần đọc cuối vẫn chờ đủ read_s sau hạn.
        url = self.start(sequence=["close_drip"], drip_gap_s=0.5, drip_for_s=4.0, drip_stall_s=6.0)
        exc, elapsed = self.timed(self.client(url, connect_s=0.3, read_s=2.5))  # hạn 4,8 s
        self.assertEqual(exc.reason, "timeout")
        self.assertTrue(exc.possible_duplicate_billing)
        self.assertLess(elapsed, 4.8 + 1)

    def test_the_timeout_given_by_the_worker_is_the_limit_of_an_attempt(self):
        url = self.start(sequence=["timeout"], timeout_sleep_s=3)
        exc, elapsed = self.timed(self.client(url, connect_s=1.0, read_s=5.0), timeout_s=1.0)
        self.assertEqual(exc.reason, "timeout")
        self.assertTrue(exc.possible_duplicate_billing)
        self.assertLess(elapsed, 1.0 + 1)

    def test_a_port_without_a_server_fails_within_the_limit_and_is_not_billed(self):
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        port = dead.getsockname()[1]
        dead.close()
        exc, elapsed = self.timed(self.client(f"http://127.0.0.1:{port}/v1/decisions", connect_s=0.3, read_s=0.5))
        self.assertIn(exc.reason, ("timeout", "connection_error:ConnectionRefusedError"))
        self.assertFalse(exc.possible_duplicate_billing)
        self.assertLess(elapsed, 2.8 + 1)


class HttpModeTests(ShadowTestCase):
    """Phần riêng của mode http (tìm địa chỉ có hạn, TLS bắt buộc) với DNS giả chỉ trả 127.0.0.1, và connect bị chặn
    với mọi địa chỉ khác: không bao giờ ra khỏi máy, không bao giờ tới OpenAI. Key giả."""

    def setUp(self):
        super().setUp()
        self.connects = []
        real = socket.socket.connect

        def local_only(sock, address):
            self.connects.append(address)
            if address[0] != "127.0.0.1":
                raise ConnectionRefusedError("test chỉ cho kết nối tới 127.0.0.1")
            return real(sock, address)

        patcher = mock.patch.object(socket.socket, "connect", local_only)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dns(self, port, delay_s=0.0):
        """getaddrinfo giả: api.openai.com -> 127.0.0.1:port sau delay_s giây; tên khác bị từ chối."""
        release = threading.Event()
        self.addCleanup(release.set)
        asked = []

        def fake(host, *args, **kwargs):
            asked.append(host)
            if host != "api.openai.com":
                raise socket.gaierror("test chỉ phân giải api.openai.com")
            release.wait(delay_s)
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

        patcher = mock.patch.object(socket, "getaddrinfo", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return asked

    def client(self, connect_s=0.5, read_s=0.5):
        return HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=connect_s, read_s=read_s,
                                   environ={"OPENAI_API_KEY": FAKE_KEY})

    def tls_mock(self, connect_s=1.0, read_s=1.0, **scenario):
        """Server giả qua TLS ẩn danh (không có chứng chỉ: máy này không tạo được chứng chỉ thử) và một client mode
        http trỏ vào nó. Chỉ context TLS của client bị thay; mọi thứ khác là đường http thật. Key giả của mock."""
        import ssl

        def anonymous(context):
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            context.maximum_version = ssl.TLSVersion.TLSv1_2
            context.set_ciphers("aNULL:@SECLEVEL=0")
            return context

        tls = anonymous(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER))
        server, _, port = decisions_mock_server.serve(0, scenario, tls=tls)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.dns(port)
        client = HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=connect_s, read_s=read_s,
                                     environ={"OPENAI_API_KEY": MOCK_KEY})
        client._tls = anonymous(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        return server, client, port

    def test_a_whole_request_over_tls_goes_through_the_deadline_socket(self):
        server, client, port = self.tls_mock()
        result = client.create(REQUEST, client_request_id="cs-buổi-2-0001-a1")
        parse_response(result.body, SCHEMA)
        (seen,) = server.state.received
        self.assertTrue(seen["auth_ok"])
        self.assertEqual(seen["request_id"], safe_request_id("cs-buổi-2-0001-a1"))
        self.assertEqual(result.headers["openai_version"], "2020-10-01")
        self.assertEqual(self.connects, [("127.0.0.1", port)])

    def test_a_dripping_body_over_tls_is_cut_at_the_limit(self):
        server, client, _ = self.tls_mock(connect_s=0.5, read_s=2.0, sequence=["close_drip"], drip_gap_s=0.3,
                                          drip_for_s=6.0)
        started = time.monotonic()
        with self.assertRaises(RetryableError) as caught:
            client.create(REQUEST, client_request_id="tls-drip", timeout_s=1.5)
        self.assertLess(time.monotonic() - started, 1.5 + 1)
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertTrue(caught.exception.possible_duplicate_billing)

    def test_a_hanging_dns_lookup_is_bounded_by_connect_s_and_sends_nothing(self):
        asked = self.dns(9, delay_s=5.0)
        started = time.monotonic()
        with self.assertRaises(RetryableError) as caught:
            self.client(connect_s=0.5).create(REQUEST, client_request_id="dns")
        self.assertLess(time.monotonic() - started, 0.5 + 1)
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertFalse(caught.exception.possible_duplicate_billing)
        self.assertEqual(asked, ["api.openai.com"])
        self.assertEqual(self.connects, [])

    def test_tls_is_required_and_a_stalled_handshake_is_bounded(self):
        import ssl

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        got = bytearray()

        def sink():  # nhận mọi byte client gửi, không bao giờ trả lời: lần bắt tay TLS treo
            conn, _ = listener.accept()
            conn.settimeout(5)
            try:
                while True:
                    data = conn.recv(65536)
                    if not data:
                        break
                    got.extend(data)
            except OSError:
                pass
            finally:
                conn.close()

        thread = threading.Thread(target=sink, daemon=True)
        thread.start()
        self.dns(port)
        client = self.client(connect_s=0.5, read_s=0.5)
        started = time.monotonic()
        with self.assertRaises(RetryableError) as caught:
            client.create(REQUEST, client_request_id="tls")
        self.assertLess(time.monotonic() - started, 0.5 + 1)
        thread.join(5)
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertFalse(caught.exception.possible_duplicate_billing)
        self.assertEqual(self.connects, [("127.0.0.1", port)])
        self.assertEqual(bytes(got[:1]), b"\x16")  # bản ghi bắt tay TLS (ClientHello), không phải "POST ..."
        self.assertIn(b"api.openai.com", bytes(got))  # SNI: chứng chỉ được kiểm theo đúng tên host này
        self.assertNotIn(b"Authorization", bytes(got))
        self.assertNotIn(FAKE_KEY.encode(), bytes(got))
        self.assertTrue(client._context().check_hostname)
        self.assertEqual(client._context().verify_mode, ssl.CERT_REQUIRED)

    def test_a_failed_tls_handshake_stops_the_run_after_one_attempt(self):
        # Context thật của mode http với server TLS ẩn danh: không có bộ mã nào chung, bắt tay hỏng trước khi gửi gì.
        server, client, port = self.tls_mock()
        client._tls = None
        with tempfile.TemporaryDirectory() as folder:
            keylog = Path(folder) / "tls-keys.txt"
            with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": str(keylog)}):
                with self.assertRaises(PermanentError) as caught:
                    client.create(REQUEST, client_request_id="hs")
            self.assertFalse(keylog.exists())
        exc = caught.exception
        self.assertEqual((exc.reason, exc.stop_run, exc.http_status), ("tls_error:SSLError", True, None))
        self.assertNotIn(MOCK_KEY, exposed(exc))
        self.assertEqual(server.state.received, [])  # không request nào tới server
        # Qua worker: một lần thử, một lần bắt tay, một lần giữ chỗ ngân sách; cả lượt chạy dừng.
        with tempfile.TemporaryDirectory() as folder:
            summary, rows, blob = one_fruit(client, "tls", folder)
        request = rows[1]["request"]
        self.assertEqual((request["state"], request["attempts"]), ("review_required", 1))
        self.assertEqual([(step["attempt"], step["error"], step["client_request_id"]) for step in request["history"]],
                         [(1, "tls_error:SSLError", request["client_request_id"])])
        self.assertEqual(rows[1]["error"], {"kind": "permanent", "reason": "tls_error:SSLError", "http_status": None})
        self.assertFalse(request["possible_duplicate_billing"])
        self.assertEqual(summary["budget"]["run_requests"], 1)
        self.assertEqual(summary["breaker"], {"stopped": "tls_error:SSLError", "open": True})
        self.assertEqual(self.connects, [("127.0.0.1", port)] * 2)  # một lần của create ở trên, một lần của worker
        self.assertEqual(server.state.received, [])
        self.assertNotIn(MOCK_KEY.encode(), blob)

    def test_a_certificate_that_fails_verification_stops_the_run(self):
        import ssl

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        self.dns(port)

        class Untrusted:
            """Context giả: kiểm chứng chỉ hỏng ngay lúc bắt tay (máy này không tạo được chứng chỉ thử)."""

            verify_mode, check_hostname = ssl.CERT_REQUIRED, True

            def wrap_socket(self, sock, server_hostname=None):
                raise ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                                                      "self-signed certificate")

        client = self.client()
        client._tls = Untrusted()
        with self.assertRaises(PermanentError) as caught:
            client.create(REQUEST, client_request_id="cert")
        self.assertEqual((caught.exception.reason, caught.exception.stop_run),
                         ("tls_error:SSLCertVerificationError", True))
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual(self.connects, [("127.0.0.1", port)])

    def test_a_tls_error_after_the_request_was_sent_is_retryable_and_may_have_been_billed(self):
        # Server nhận đủ request rồi ghi byte thô không mã hóa xuống socket: SSLError thật, giữa lúc đọc response.
        server, client, _ = self.tls_mock(sequence=["tls_garbage", "ok"])
        with self.assertRaises(RetryableError) as caught:
            client.create(REQUEST, client_request_id="garbage")
        self.assertEqual(caught.exception.reason, "tls_error:SSLError")
        self.assertTrue(caught.exception.possible_duplicate_billing)
        self.assertEqual(len(server.state.received), 1)  # request đã tới server
        parse_response(client.create(REQUEST, client_request_id="after").body, SCHEMA)  # lần sau vẫn thành công


class TlsContextTests(ShadowTestCase):
    """Context TLS của mode http (kế hoạch mục 2.3, 7.1): như ssl.create_default_context(), nhưng không bao giờ ghi khóa
    phiên TLS ra file theo SSLKEYLOGFILE. Không mở kết nối nào."""

    def test_sslkeylogfile_is_ignored_and_no_key_log_file_is_created(self):
        import ssl

        with tempfile.TemporaryDirectory() as folder:
            keylog, control = Path(folder) / "tls-keys.txt", Path(folder) / "control.txt"
            with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": str(keylog)}):
                client = HttpDecisionsClient("http", OPENAI_ENDPOINT, connect_s=1, read_s=1,
                                             environ={"OPENAI_API_KEY": FAKE_KEY})
                context = client._context()
                self.assertIsNone(context.keylog_filename)
                self.assertIs(client._context(), context)
            self.assertFalse(keylog.exists())
            # Đối chứng: create_default_context() của thư viện chuẩn thì có ghi theo biến này trên máy này.
            with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": str(control)}):
                reference = ssl.create_default_context()
            self.assertEqual(reference.keylog_filename, str(control))
            reference.keylog_filename = None  # đóng file trước khi xóa thư mục tạm (Windows)
            self.assertTrue(control.exists())

    def test_the_context_matches_create_default_context_except_key_logging(self):
        import ssl

        os.environ.pop("SSLKEYLOGFILE", None)  # chỉ đổi bản chép của môi trường (ShadowTestCase)
        mine, reference = tls_context(), ssl.create_default_context()
        for name in ("protocol", "verify_mode", "check_hostname", "options", "verify_flags", "minimum_version",
                     "maximum_version", "post_handshake_auth", "hostname_checks_common_name", "security_level"):
            self.assertEqual(getattr(mine, name, None), getattr(reference, name, None), name)
        self.assertEqual((mine.verify_mode, mine.check_hostname), (ssl.CERT_REQUIRED, True))
        self.assertEqual(mine.cert_store_stats(), reference.cert_store_stats())
        self.assertEqual(mine.get_ca_certs(), reference.get_ca_certs())
        self.assertEqual([c["name"] for c in mine.get_ciphers()], [c["name"] for c in reference.get_ciphers()])
        self.assertIsNone(mine.keylog_filename)


class RequestIdTests(MockServerCase):
    """X-Client-Request-Id lấy từ run_id (tên clip, thư mục), có thể có chữ Việt mà header latin-1 không mang được."""

    def test_ids_are_kept_when_safe_and_made_safe_and_distinct_otherwise(self):
        plain = "cs-replay_do.mp4_all_20261021-150000-0001-a1"
        self.assertEqual(safe_request_id(plain), plain)
        a = safe_request_id("cs-replay_buổi-2_chưa-chín-0001-a1")
        b = safe_request_id("cs-replay_buởi-2_chưa-chín-0001-a1")  # khác đúng một chữ có dấu
        long_a = safe_request_id("cs-" + "x" * 300 + "-0001-a1")
        long_b = safe_request_id("cs-" + "x" * 300 + "-0002-a1")  # khác nhau sau ký tự thứ 128
        injected = safe_request_id("cs-a\r\nX-Injected: yes")
        for value in (a, b, long_a, long_b, injected):
            self.assertRegex(value, SAFE_ID)
            self.assertEqual(safe_request_id(value), value)  # đã an toàn thì giữ nguyên
        self.assertTrue(a.startswith("cs-replay_bu_i-2_ch_a-ch_n-0001-a1-"))
        self.assertNotEqual(a, b)
        self.assertNotEqual(long_a, long_b)

    def test_a_non_ascii_id_reaches_the_server_sanitized_and_the_request_succeeds(self):
        url = self.start()
        original = "cs-replay_buổi-2_all_20261021-150000-chưa-chín-0001-a1"
        result = self.client(url).create(REQUEST, client_request_id=original)
        parse_response(result.body, SCHEMA)
        (seen,) = self.server.state.received
        self.assertEqual(seen["request_id"], safe_request_id(original))
        self.assertRegex(seen["request_id"], SAFE_ID)

    def test_a_run_id_with_vietnamese_letters_still_gets_its_answer(self):
        url = self.start()
        with tempfile.TemporaryDirectory() as folder:
            summary, rows, _ = one_fruit(self.client(url), "replay_buổi-2_all_20261021-150000-chưa-chín", folder)
        self.assertEqual(rows[1]["request"]["state"], "succeeded")
        (seen,) = self.server.state.received
        self.assertEqual(seen["request_id"], rows[1]["request"]["client_request_id"])  # đúng header đã gửi

    def test_every_attempt_records_the_id_the_server_received(self):
        # run_id có chữ Việt và dài: id gốc khác id an toàn (thay ký tự, cắt, nối sha256).
        url = self.start(sequence=["503", "ok"])
        run_id = "replay_2026-10-09-buổi1-máy-chính-lần-thứ-hai-sau-khi-chỉnh-đèn_all_20261021-101010-xanh_vàng_" + "x" * 40
        with tempfile.TemporaryDirectory() as folder:
            summary, rows, _ = one_fruit(self.client(url), run_id, folder)
        request = rows[1]["request"]
        received = [seen["request_id"] for seen in self.server.state.received]
        self.assertEqual((request["state"], request["attempts"], len(received)), ("succeeded", 2, 2))
        self.assertEqual([(step["attempt"], step["client_request_id"]) for step in request["history"]],
                         [(1, received[0])])
        self.assertEqual(request["client_request_id"], received[1])  # id của lần thử cuối
        self.assertNotEqual(received[0], received[1])
        for value in received:
            self.assertRegex(value, SAFE_ID)
            self.assertTrue(value.startswith("cs-replay_2026-10-09-bu_i1-m_y-ch_nh-"), value)

    def test_the_request_id_lives_in_contract_which_loads_no_network_module(self):
        self.assertIs(client_http.safe_request_id, contract.safe_request_id)
        code = ("import sys; import decisions_shadow.contract, decisions_shadow.worker, decisions_shadow.observer; "
                "print(sorted(m for m in ('ssl', '_ssl', 'http.client', 'decisions_shadow.client_http') "
                "if m in sys.modules))")
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr[-2000:])


class EndpointTests(ShadowTestCase):
    def test_mock_takes_only_loopback_with_a_real_port_and_http_only_the_fixed_url(self):
        for bad in ("http://127.0.0.1:/v1/decisions", "http://127.0.0.1:99999/v1/decisions",
                    "http://127.0.0.1:0/v1/decisions", "http://127.0.0.1:65536/v1/decisions",
                    "http://127.0.0.1:08765/v1/decisions", "http://127.0.0.1:８７６５/v1/decisions",
                    "http://127.0.0.1:8765/v1/other", "http://127.0.0.1:8765/v1/decisions/",
                    "http://127.0.0.1:8765/v1/decisions?x=1", "https://127.0.0.1:8765/v1/decisions",
                    "http://localhost:8765/v1/decisions", "http://u@127.0.0.1:8765/v1/decisions", None):
            with self.subTest(endpoint=bad):
                with self.assertRaises(ValueError) as caught:
                    HttpDecisionsClient("mock", bad, connect_s=1, read_s=1)
                self.assertIn("http://127.0.0.1:<cổng>/v1/decisions", str(caught.exception))
        for port in (1, 8765, 65535):
            client = HttpDecisionsClient("mock", f"http://127.0.0.1:{port}/v1/decisions", connect_s=1, read_s=1)
            self.assertEqual((client.host, client.port, client.path), ("127.0.0.1", port, "/v1/decisions"))
        for bad in ("https://api.openai.com:443/v1/decisions", "https://api.openai.com/v1/decisions/",
                    "http://api.openai.com/v1/decisions", "https://API.openai.com/v1/decisions",
                    "https://api.openai.com.evil.example/v1/decisions", None):
            with self.subTest(endpoint=bad):
                with self.assertRaises(ValueError) as caught:
                    HttpDecisionsClient("http", bad, connect_s=1, read_s=1, environ={"OPENAI_API_KEY": FAKE_KEY})
                self.assertIn(OPENAI_ENDPOINT, str(caught.exception))


class NoNetworkTests(ShadowTestCase):
    def test_http_client_choice_without_the_four_locks_opens_no_socket(self):
        import tempfile
        import json

        from decisions_shadow.contract import RunInfo
        from decisions_shadow.runtime import ShadowRuntime
        from decisions_helpers import frame_with

        connects = []
        real = socket.socket.connect

        def spy(sock, address):
            connects.append(address)
            return real(sock, address)

        socket.socket.connect = spy
        self.addCleanup(setattr, socket.socket, "connect", real)
        with tempfile.TemporaryDirectory() as folder:
            cfg = config(client="http")
            runtime = ShadowRuntime(cfg, SCHEMA, RunInfo("replay", "n"), Path(folder) / "run",
                                    flags=GateFlags(client="http"), source=SourceInfo("clip", "x", ("a" * 64,)))
            box = (100.0, 200.0, 190.0, 300.0)
            frame = frame_with([box])
            for i in range(3):
                runtime.observer.on_crops(frame, i, i / 30, [(7, 7, False, 1, 0.9, box)], [box])
            runtime.observer.on_events([{"seq": 1, "track_id": 7, "lane": 1, "route": "U"}], {7: (7, False)}, 3, 0.1)
            summary = runtime.drain()
            row = json.loads(Path(summary["results"]).read_text(encoding="utf-8").splitlines()[1])
        self.assertEqual(row["derived"]["review_reasons"], ["network_disabled"])
        self.assertEqual(summary["client"], "null")
        self.assertEqual(connects, [])


if __name__ == "__main__":
    unittest.main()
