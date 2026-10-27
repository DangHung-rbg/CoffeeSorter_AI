"""Client HTTP bằng thư viện chuẩn (kế hoạch mục 2.3). Chỉ được tạo SAU khi qua đủ cổng mở mạng (gate.py).

- "mock": chỉ http://127.0.0.1:<cổng>/v1/decisions, key giả cố định, KHÔNG đọc biến môi trường. Dùng cho test và
  benchmark.
- "http": chỉ https://api.openai.com/v1/decisions, key đọc từ biến môi trường OPENAI_API_KEY lúc tạo client, không
  bao giờ in ra. TLS kiểm chứng chỉ và tên host, không bao giờ ghi khóa phiên ra file (SSLKEYLOGFILE bị bỏ qua).
Dùng http.client: không đi theo redirect (3xx là lỗi vĩnh viễn), không dùng proxy, hạn tổng cho mỗi lần thử (gồm cả
tìm địa chỉ, kết nối, bắt tay TLS, gửi, đọc status, header và body). `create` chỉ ném RetryableError, PermanentError
hoặc NetworkDisabled; thông báo, thuộc tính và exception nối của chúng không bao giờ chứa key hay body, vì worker ghi
chúng vào bản ghi. Response chứa key (nguyên byte, hay sau khi giải mã JSON, kể cả viết dạng \\u0074) bị từ chối.
"""

import http.client
import io
import json
import math
import os
import re
import socket
import sys
import threading
import time

from .client import ClientResult, NetworkDisabled, PermanentError, RetryableError
from .contract import safe_request_id
from .parser import classify_http_error, retry_after_seconds

MOCK_KEY = "test-key-not-secret"
KEY_ENV = "OPENAI_API_KEY"  # mode http chỉ đọc key từ đúng biến này
OPENAI_ENDPOINT = "https://api.openai.com/v1/decisions"
OPENAI_HOST = "api.openai.com"
MOCK_ENDPOINT = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/decisions")  # như config.py; cổng 1-65535
MAX_BODY = 1024 * 1024
BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+")
KEY_CHARS = re.compile(r"[A-Za-z0-9._-]+")  # mọi ký tự khác (CR/LF, dấu cách, chữ có dấu) làm hỏng header
SEND_BLOCK = 64 * 1024
# Trong thông báo lỗi của OpenAI: key đã bị che một phần ("sk-proj-****abcd" vẫn lộ 4 ký tự cuối), mã tổ chức và project.
PARTIAL_KEY = re.compile(r"sk-\S+")
ACCOUNT_ID = re.compile(r"\b(org|proj|user)[-_][A-Za-z0-9]+")
# Header được giữ lại khi response là lỗi: cho biết 429 chạm giới hạn nào và phải chờ bao lâu.
ERROR_HEADERS = ("retry-after", "x-ratelimit-limit-requests", "x-ratelimit-remaining-requests",
                 "x-ratelimit-reset-requests", "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens",
                 "x-ratelimit-reset-tokens")


class _Secret:
    """Giữ key; repr và str không bao giờ cho thấy giá trị."""

    def __init__(self, value):
        self._value = value

    def reveal(self):
        return self._value

    def __repr__(self):
        return "***"

    __str__ = __repr__


def redact(text, secret=None):
    text = BEARER.sub("Bearer ***", str(text))
    if secret is not None and secret.reveal():
        text = text.replace(secret.reveal(), "***")
    return text[:1000]


def mask_error_text(text):
    """Thông báo lỗi của OpenAI đã qua redact: che thêm key bị che một phần và mã tổ chức, project, người dùng."""
    return ACCOUNT_ID.sub(lambda m: f"{m.group(1)}-***", PARTIAL_KEY.sub("sk-***", str(text)))


def _has_text(value, text):
    """True nếu `text` nằm trong một chuỗi bất kỳ của JSON đã giải mã: khóa hay giá trị, ở mọi độ sâu. Không đệ quy, nên
    JSON lồng sâu không làm tràn stack."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if text in item:
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _tls_errors():
    """(ssl.SSLError,) để bắt lỗi TLS, gồm cả ssl.SSLCertVerificationError; () nếu ssl chưa được nạp (mode mock không có
    TLS). Không tự nạp ssl: trên máy chặn DLL, _ssl có thể không nạp được mà mode mock vẫn phải chạy."""
    ssl = sys.modules.get("ssl")
    return (ssl.SSLError,) if ssl is not None else ()


def tls_context():
    """Context TLS của mode http: như ssl.create_default_context() của chính bản Python đang chạy (kiểm chứng chỉ theo kho
    chứng chỉ gốc của hệ thống, kiểm tên host), trừ một điều: KHÔNG BAO GIỜ ghi khóa phiên TLS ra file.

    create_default_context() đọc biến môi trường SSLKEYLOGFILE: có biến đó thì nó tạo file và ghi vào đó khóa của mọi
    phiên TLS, mà ai có file cùng một bản chụp lưu lượng thì giải mã được header Authorization. Đặt keylog_filename =
    None sau khi gọi nó thì đã muộn (file đã được tạo), nên context được dựng theo đúng các bước của hàm đó trong
    Lib/ssl.py, bỏ bước đọc SSLKEYLOGFILE. test_decisions_http so từng thuộc tính với create_default_context()."""
    import ssl  # nạp muộn: chỉ khi thật sự gửi ra ngoài

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    if sys.version_info >= (3, 13):  # create_default_context của 3.13 trở đi bật thêm hai cờ kiểm chứng chỉ này
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    context.keylog_filename = None  # phòng khi một bản Python sau này tự bật nó lúc dựng SSLContext
    return context


def _read_key(environ, name):
    """Key trong biến môi trường `name`, đã bỏ khoảng trắng hai đầu (CR/LF thừa khi đặt key từ file hay lệnh).

    Key có ký tự ngoài [A-Za-z0-9._-] bị từ chối: nó làm hỏng header Authorization, và http.client chép nguyên header
    hỏng vào thông báo lỗi. Thông báo chỉ nêu TÊN biến, không bao giờ nêu giá trị hay một phần của giá trị."""
    value = environ.get(name)
    value = value.strip() if isinstance(value, str) else ""
    if not value:
        raise NetworkDisabled(f"thiếu biến môi trường {name}")
    if KEY_CHARS.fullmatch(value) is None:
        raise NetworkDisabled(f"biến môi trường {name} có ký tự không hợp lệ cho một key (chỉ nhận chữ, số và . _ -); "
                              "đặt lại key rồi chạy lại")
    return value


def _wait_s(limit_s, deadline):
    """Thời gian một thao tác socket được chờ: không quá limit_s, không quá phần còn lại của hạn tổng."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise socket.timeout("hết hạn tổng của lần thử")
    return min(limit_s, remaining)


class _DeadlineSocket:
    """Socket đưa cho http.client: mỗi lần gửi hay nhận chỉ chờ tối đa min(read_s, phần còn lại của hạn tổng).

    http.client chỉ có timeout cho TỪNG lần recv, nên server nhỏ giọt status line, header hay body giữ được nó mãi;
    response "Connection: close" còn làm http.client bỏ conn.sock trước khi đọc body. Không dùng luồng hẹn giờ gọi
    shutdown(): trên Windows shutdown từ luồng khác không đánh thức recv đang chờ (đo trên laptop này 2026-10-21: recv
    vẫn chờ đủ timeout 5 s), còn close() từ luồng khác có thể đóng nhầm socket khác vừa dùng lại cùng handle."""

    def __init__(self, sock, deadline, read_s):
        self.sock, self.deadline, self.read_s = sock, deadline, read_s

    def _arm(self):
        self.sock.settimeout(_wait_s(self.read_s, self.deadline))

    def sendall(self, data):
        # Mỗi khối một hạn riêng: sendall của SSLSocket gọi send nhiều lần, mỗi lần được chờ đủ timeout.
        view = memoryview(data).cast("B")
        for start in range(0, len(view), SEND_BLOCK):
            self._arm()
            self.sock.sendall(view[start:start + SEND_BLOCK])

    def recv_into(self, buffer):
        self._arm()
        return self.sock.recv_into(buffer)

    def makefile(self, mode="rb", *args, **kwargs):
        return io.BufferedReader(_DeadlineReader(self))

    def close(self):
        """Không làm gì: http.client gọi close() ngay sau header khi response có "Connection: close", trước khi đọc
        body. Socket thật do create() đóng."""


class _DeadlineReader(io.RawIOBase):
    """Luồng đọc của HTTPResponse (status, header, body): mọi lần recv đi qua _DeadlineSocket."""

    def __init__(self, sock):
        super().__init__()
        self._sock = sock

    def readable(self):
        return True

    def readinto(self, buffer):
        return self._sock.recv_into(buffer)


class HttpDecisionsClient:
    is_null = False

    def __init__(self, mode, endpoint, *, connect_s, read_s, api_key_env=KEY_ENV, environ=None):
        if mode == "mock":
            match = MOCK_ENDPOINT.fullmatch(endpoint) if isinstance(endpoint, str) else None
            if match is None or not 1 <= int(match.group(1)) <= 65535:
                raise ValueError("client mock chỉ nói chuyện với http://127.0.0.1:<cổng>/v1/decisions, cổng từ 1 tới "
                                 "65535.")
            self.host, self.port = "127.0.0.1", int(match.group(1))
            self._secret = _Secret(MOCK_KEY)
        elif mode == "http":
            if endpoint != OPENAI_ENDPOINT:
                raise ValueError(f"client http chỉ gửi tới đúng {OPENAI_ENDPOINT}.")
            if api_key_env != KEY_ENV:
                # Phòng xa (config.py cũng chỉ nhận đúng tên này): biến khác có thể giữ key của dịch vụ khác, mà client
                # sẽ gửi nó làm Bearer tới api.openai.com. Không đọc biến đó, không nêu tên đã nhận.
                raise NetworkDisabled(f"client http chỉ đọc key từ biến môi trường {KEY_ENV}")
            self.host, self.port = OPENAI_HOST, 443
            self._secret = _Secret(_read_key(os.environ if environ is None else environ, api_key_env))
        else:
            raise ValueError(f"mode client lạ: {mode!r}")
        self.name = "mock-client" if mode == "mock" else "http-client"
        self.mode = mode
        self.path = "/v1/decisions"
        self.connect_s, self.read_s = float(connect_s), float(read_s)
        self._tls = None  # ssl.SSLContext của mode http, tạo ở lần gửi đầu

    def __repr__(self):
        return f"HttpDecisionsClient({self.mode}, {self.host}:{self.port})"

    def _context(self):
        if self._tls is None:
            self._tls = tls_context()  # kiểm chứng chỉ và tên host; không đọc SSLKEYLOGFILE
        return self._tls

    def _connection(self):
        """Chỉ để dựng request và đọc response; socket do _connect mở. auto_open = 0: http.client không bao giờ tự kết
        nối (tự kết nối thì không có hạn tổng, và DNS không có hạn chờ)."""
        if self.mode == "mock":
            conn = http.client.HTTPConnection(self.host, self.port)
        else:
            conn = http.client.HTTPSConnection(self.host, self.port, context=self._context())
        conn.auto_open = 0
        conn.set_debuglevel(0)  # kể cả khi ai đó bật debug cho cả lớp: debug in nguyên header Authorization
        return conn

    def _addresses(self, deadline):
        """Địa chỉ để kết nối. Mode mock là số IP, không cần DNS. getaddrinfo không có hạn chờ, nên mode http chạy nó
        trong một luồng phụ và chỉ chờ min(connect_s, hạn tổng); DNS treo thì luồng phụ (daemon) bị bỏ lại."""
        if self.mode == "mock":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (self.host, self.port))]
        found = {}

        def resolve():
            try:
                found["addresses"] = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
            except Exception as exc:  # noqa: BLE001 - chuyển lỗi về luồng gọi
                found["error"] = exc

        thread = threading.Thread(target=resolve, daemon=True, name="decisions-dns")
        thread.start()
        thread.join(_wait_s(self.connect_s, deadline))
        if "addresses" in found:
            return found["addresses"]
        if "error" in found:
            raise found["error"]
        raise socket.timeout("hết hạn khi tìm địa chỉ")

    def _connect_tcp(self, deadline):
        error = None
        for family, kind, proto, _, address in self._addresses(deadline):
            wait = _wait_s(self.connect_s, deadline)
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(wait)
                sock.connect(address)
            except OSError as exc:
                sock.close()
                error = exc
                continue
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # như http.client: body không chờ Nagle
            except OSError:
                pass
            return sock
        raise error if error is not None else OSError("không có địa chỉ nào để kết nối")

    def _connect(self, deadline):
        """Socket đã kết nối, xong trong hạn tổng; mode http đã bắt tay TLS và kiểm chứng chỉ của api.openai.com."""
        sock = self._connect_tcp(deadline)
        if self.mode == "http":
            try:
                # _ssl lấy timeout của socket làm hạn cho CẢ lần bắt tay: server nhỏ giọt cũng không kéo dài được.
                sock.settimeout(_wait_s(self.connect_s, deadline))
                sock = self._context().wrap_socket(sock, server_hostname=self.host)
            except BaseException:
                sock.close()
                raise
        return sock

    def _headers(self, client_request_id):
        # Dựng ngay trong lời gọi request(): không biến cục bộ nào của _attempt giữ chuỗi "Bearer <key>".
        return {"Authorization": f"Bearer {self._secret.reveal()}", "Content-Type": "application/json",
                "X-Client-Request-Id": safe_request_id(client_request_id), "Accept": "application/json"}

    def _header(self, response, name):
        value = response.getheader(name)
        return None if value is None else redact(value, self._secret)

    def _error_detail(self, response, parsed):
        """Header giới hạn tốc độ và mã lỗi của một response lỗi: chỉ các giá trị có mặt, đã che key, cắt ngắn."""
        detail = {}
        for name in ERROR_HEADERS:
            value = self._header(response, name)
            if value is not None:
                detail[name.replace("-", "_")] = value[:100]
        error = parsed.get("error") if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict) else {}
        for key, limit in (("code", 100), ("type", 100), ("message", 300)):
            if isinstance(error.get(key), str):
                detail[f"error_{key}"] = mask_error_text(redact(error[key], self._secret))[:limit]
        return detail

    def _limit_s(self, timeout_s):
        """Hạn tổng của một lần thử: timeout_s của worker nếu là số dương, không thì connect_s + read_s + 2."""
        number = isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool)
        if number and math.isfinite(timeout_s) and timeout_s > 0:
            return float(timeout_s)
        return self.connect_s + self.read_s + 2.0

    def create(self, request, *, client_request_id, timeout_s=None):
        """Một lần thử (không tự thử lại). Thành công thì trả ClientResult; lỗi chỉ là RetryableError, PermanentError
        hoặc NetworkDisabled, và lỗi lạ nào cũng thành PermanentError("client_error:<kiểu>", stop_run=True)."""
        try:
            return self._attempt(request, client_request_id, self._limit_s(timeout_s))
        except (RetryableError, PermanentError, NetworkDisabled) as exc:
            failure = exc
        except Exception as exc:  # noqa: BLE001 - lỗi lạ (vd. ValueError của http.client) không được lọt ra ngoài
            failure = PermanentError(redact(f"client_error:{type(exc).__name__}", self._secret), stop_run=True)
        # Ném lại NGOÀI khối except, bỏ exception nối và traceback cũ: exception gốc (và biến cục bộ của các frame
        # trong traceback) có thể chứa key hay body, còn worker ghi str(exc) và reason vào bản ghi.
        failure.__cause__ = failure.__context__ = None
        raise failure.with_traceback(None) from None

    def _attempt(self, request, client_request_id, limit_s):
        body = json.dumps(request, ensure_ascii=False).encode("utf-8")
        started = time.monotonic()
        deadline = started + limit_s
        connected = False  # đã kết nối; mode http: đã bắt tay TLS xong, chứng chỉ đã được kiểm
        sent = False
        sock = None
        conn = self._connection()
        try:
            sock = self._connect(deadline)
            connected = True
            conn.sock = _DeadlineSocket(sock, deadline, self.read_s)
            conn.request("POST", self.path, body=body, headers=self._headers(client_request_id))
            sent = True
            response = conn.getresponse()
            chunks, size = [], 0
            while True:
                # read1 trả về ngay khi có dữ liệu (không chờ đủ 64 KB); mỗi recv bên dưới (cả lúc đọc status và
                # header) chờ không quá hạn tổng, nên server nhỏ giọt không giữ được worker quá hạn của lần thử.
                chunk = response.read1(64 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BODY:
                    raise PermanentError("response_too_large", http_status=response.status, stop_run=False)
                chunks.append(chunk)
            latency = (time.monotonic() - started) * 1000
            info = {"x_request_id": self._header(response, "x-request-id"),
                    "openai_processing_ms": self._header(response, "openai-processing-ms"),
                    "openai_version": self._header(response, "openai-version")}
            raw = b"".join(chunks)
            status = response.status
            if raw and self._secret.reveal().encode("utf-8") in raw:
                # Server hay proxy trả lại key (vd. chép header Authorization vào body): không đọc gì của nó.
                raise PermanentError("response_echoed_key", http_status=status, stop_run=True, latency_ms=latency,
                                     headers=info)
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except (UnicodeDecodeError, ValueError, RecursionError):
                parsed = None
            if parsed is not None and _has_text(parsed, self._secret.reveal()):
                # Key viết dạng thoát của JSON (vd. ký tự cuối là \u0074) qua được phép so byte ở trên, nhưng sau khi
                # giải mã là key nguyên vẹn: so lại trên mọi chuỗi (khóa và giá trị, mọi độ sâu) đã giải mã.
                raise PermanentError("response_echoed_key", http_status=status, stop_run=True, latency_ms=latency,
                                     headers=info)
            if status == 200:
                if not isinstance(parsed, dict):
                    raise PermanentError("malformed_response", http_status=200, latency_ms=latency, headers=info)
                return ClientResult(body=parsed, http_status=200, latency_ms=latency, headers=info)
            # Lỗi: giữ thêm những gì cho biết vì sao (429 chạm giới hạn nào, phải chờ bao lâu), đã che key.
            info.update(self._error_detail(response, parsed))
            kind = classify_http_error(status, parsed)
            if kind.kind == "transient":
                raise RetryableError(kind.reason, http_status=status, latency_ms=latency, headers=info,
                                     retry_after_s=retry_after_seconds(response.getheader("retry-after")))
            raise PermanentError(kind.reason, http_status=status, stop_run=kind.stop_run, latency_ms=latency,
                                 headers=info)
        except (RetryableError, PermanentError):
            raise
        except _tls_errors() as exc:
            # ssl.SSLError là một OSError: phải bắt trước nhánh dưới, nếu không nó thành connection_error và được thử lại.
            latency = (time.monotonic() - started) * 1000
            reason = f"tls_error:{type(exc).__name__}"
            if not connected:
                # Bắt tay TLS hay kiểm chứng chỉ hỏng, chưa gửi byte nào của request. Lỗi kiểu này (chứng chỉ lạ, proxy
                # chặn TLS, đồng hồ máy sai) không tự hết; thử lại chỉ thêm một lần bắt tay và một lần giữ chỗ ngân
                # sách. Dừng cả lượt chạy để người chạy xem.
                raise PermanentError(reason, stop_run=True, latency_ms=latency) from None
            # Lỗi TLS sau khi đã bắt tay: như timeout. Request đã gửi xong thì có thể đã bị tính tiền.
            raise RetryableError(reason, possible_duplicate_billing=sent, latency_ms=latency) from None
        except (http.client.HTTPException, OSError) as exc:
            latency = (time.monotonic() - started) * 1000
            if isinstance(exc, (socket.timeout, TimeoutError)) or time.monotonic() >= deadline:
                raise RetryableError("timeout", possible_duplicate_billing=sent, latency_ms=latency) from None
            raise RetryableError(redact(f"connection_error:{type(exc).__name__}", self._secret),
                                 possible_duplicate_billing=sent, latency_ms=latency) from None
        finally:
            conn.close()
            if sock is not None:
                sock.close()
