"""Client của nhánh shadow. "fake" trả lời ngay trong máy, không mạng, không đọc key; "null" luôn từ chối.

Câu trả lời của client fake chỉ suy ra từ màu trung bình của crop, để đường xử lý có dữ liệu đúng hình dạng. Nó
KHÔNG phải phân loại thật và không bao giờ được dùng làm nhãn (mọi bản ghi của nó có client = "fake").
"""

import base64
import json
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np


class RetryableError(Exception):
    def __init__(self, reason, *, http_status=None, retry_after_s=None, possible_duplicate_billing=False,
                 latency_ms=None, headers=None):
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.retry_after_s = retry_after_s
        self.possible_duplicate_billing = possible_duplicate_billing
        self.latency_ms = latency_ms
        self.headers = headers or {}


class PermanentError(Exception):
    def __init__(self, reason, *, http_status=None, stop_run=False, latency_ms=None, headers=None):
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.stop_run = stop_run
        self.latency_ms = latency_ms
        self.headers = headers or {}


class NetworkDisabled(Exception):
    """Nhánh shadow không được phép gửi gì: thiếu một trong các khóa mở mạng (kế hoạch mục 7.2)."""


@dataclass
class ClientResult:
    body: dict
    http_status: int = 200
    latency_ms: float = 0.0
    headers: dict = field(default_factory=dict)  # x_request_id, openai_processing_ms, openai_version


def decode_png_from_request(request):
    for part in request["input"][0]["content"]:
        if part.get("type") == "input_image":
            data = base64.b64decode(part["image_url"].split(",", 1)[1])
            return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    raise ValueError("request không có ảnh")


def toy_answers(request):
    """Câu trả lời đúng hình dạng tài liệu, suy ra từ màu trung bình của crop (chỉ để thử đường xử lý)."""
    image = decode_png_from_request(request)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(float)
    hue, sat, val = np.median(hsv[:, 0]), np.median(hsv[:, 1]), np.median(hsv[:, 2])
    if val < 60:
        choice = "level3_black_complete"
    elif sat < 60:
        choice = "uncertain"
    elif hue < 10 or hue > 160:
        choice = "level1_fresh_red"
    elif hue < 22:
        choice = "level3_dry_brown"
    elif hue < 45:
        choice = "level2_red_yellow"
    else:
        choice = "level2_green"
    answers = []
    for question in request["questions"]:
        if question["type"] == "predicate":
            p = {"is_coffee": 0.97, "is_husk_intact": 0.93,
                 "is_dry": 0.9 if choice.startswith("level3_dry") else 0.05}.get(question["name"], 0.04)
            answers.append({"type": "predicate", "name": question["name"], "probability": p})
        else:
            values = [c["value"] for c in question["choices"]]
            rest = (1.0 - 0.86) / (len(values) - 1)
            probabilities = [{"value": v, "probability": 0.86 if v == choice else rest} for v in values]
            answers.append({"type": "choice", "name": question["name"], "choice": choice,
                            "probabilities": probabilities, "confidence": 0.86})
    return {"answers": answers, "model": "fake-toy", "usage": {"input_tokens": 0, "output_tokens": 0,
                                                                "total_tokens": 0}}


class FakeDecisionsClient:
    """Trả lời trong bộ nhớ. `responder(request, call)` trả body dict hoặc ném RetryableError/PermanentError.
    `latency_s`: chờ giả trước khi trả lời. Không bao giờ đọc OPENAI_API_KEY."""

    name = "fake"
    is_null = False

    def __init__(self, responder=None, latency_s=0.0):
        self.responder = responder or (lambda request, call: toy_answers(request))
        self.latency_s = latency_s
        self.calls = []  # (client_request_id, timeout_s, tên các câu hỏi); không có ảnh, không có key
        self._lock = threading.Lock()

    def create(self, request, *, client_request_id, timeout_s):
        with self._lock:
            call = len(self.calls)
            self.calls.append({"client_request_id": client_request_id, "timeout_s": timeout_s,
                               "questions": [q["name"] for q in request["questions"]]})
        started = time.perf_counter()
        if self.latency_s:
            time.sleep(self.latency_s)
        body = self.responder(request, call)
        body = json.loads(json.dumps(body))  # như đi qua mạng: không dùng chung object với responder
        return ClientResult(body=body, http_status=200, latency_ms=(time.perf_counter() - started) * 1000,
                            headers={"x_request_id": f"fake-{call}", "openai_processing_ms": None,
                                     "openai_version": None})


class NullDecisionsClient:
    """Thiếu khóa mở mạng: mọi lần gọi đều bị từ chối, không có kết nối nào."""

    name = "null"
    is_null = True

    def __init__(self, reasons):
        self.reasons = list(reasons)

    def create(self, request, *, client_request_id, timeout_s):
        raise NetworkDisabled("; ".join(self.reasons) or "network_disabled")
