"""Hợp đồng dữ liệu của nhánh shadow: trạng thái của một hạt, một lần thấy (candidate), một việc gửi (job) và id của
mỗi lần gửi (X-Client-Request-Id). Luồng AI nạp file này, nên nó không nạp module mạng nào."""

import hashlib
import re
import sys
from dataclasses import dataclass
from enum import Enum

LEVELS = ("level1", "level2", "level3")
REVIEW = "review_required"
_BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+")
_KEY_LIKE = re.compile(r"\bsk-[A-Za-z0-9_\-]{4,}")
REQUEST_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")
REQUEST_ID_MAX = 128


def safe_request_id(value):
    """Giá trị của header X-Client-Request-Id: chỉ [A-Za-z0-9._:-], tối đa 128 ký tự.

    run_id lấy từ tên clip hay thư mục nên có thể có chữ Việt ("ổ"), mà http.client mã hóa header bằng latin-1 và ném
    UnicodeEncodeError. Ký tự khác bị thay bằng "_"; đã phải thay hay cắt thì nối 12 ký tự đầu sha256 của giá trị gốc,
    để hai id khác nhau không thành một. Id đã an toàn thì giữ nguyên, nên worker ghi vào bản ghi đúng id mà client
    gửi đi (client gọi lại hàm này, không đổi gì)."""
    text = str(value)
    safe = REQUEST_ID_UNSAFE.sub("_", text)
    if safe == text and len(safe) <= REQUEST_ID_MAX:
        return safe
    tag = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    return f"{safe[:REQUEST_ID_MAX - len(tag) - 1]}-{tag}"


def redact_message(text, limit=300):
    """Thông báo lỗi để ghi vào bản ghi hay summary: che mọi thứ giống key, cắt ngắn.

    Dùng thêm client_http.redact nếu module đó ĐÃ được nạp (cổng mở mạng nạp nó); không bao giờ tự nạp, vì luồng AI
    gọi hàm này và không được kéo module mạng vào.
    """
    text = str(text)
    module = sys.modules.get(f"{__package__}.client_http")
    redact = getattr(module, "redact", None)
    if redact is not None:
        try:
            text = str(redact(text))
        except Exception:  # noqa: BLE001 - che bằng hai mẫu dưới đây vẫn đủ
            pass
    text = _KEY_LIKE.sub("sk-***", _BEARER.sub("Bearer ***", text))
    return text[:limit]


class RequestState(str, Enum):
    """Máy trạng thái chống gửi trùng (kế hoạch mục 5.4)."""

    UNSEEN = "unseen"
    WAITING = "waiting_for_stable_crop"
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    RETRYABLE = "retryable_failure"
    REVIEW = "review_required"


TERMINAL = frozenset({RequestState.SUCCEEDED, RequestState.REVIEW})
# Cạnh được phép. Lần gửi thứ hai của một hạt chỉ đi qua cạnh RETRYABLE -> PENDING.
ALLOWED = {
    RequestState.UNSEEN: frozenset({RequestState.WAITING}),
    RequestState.WAITING: frozenset({RequestState.PENDING, RequestState.REVIEW}),
    RequestState.PENDING: frozenset({RequestState.SUCCEEDED, RequestState.RETRYABLE, RequestState.REVIEW}),
    RequestState.RETRYABLE: frozenset({RequestState.PENDING, RequestState.REVIEW}),
    RequestState.SUCCEEDED: frozenset(),
    RequestState.REVIEW: frozenset(),
}


@dataclass(frozen=True)
class RunInfo:
    kind: str  # "replay" hoặc "app_live"
    run_id: str
    session_id: int | None = None
    clip_name: str | None = None
    clip_sha256: str | None = None

    def to_json(self):
        return {"kind": self.kind, "run_id": self.run_id, "session_id": self.session_id,
                "clip_name": self.clip_name, "clip_sha256": self.clip_sha256}


@dataclass(frozen=True)
class Candidate:
    """Một lần thấy của một vết: BẢN SAO crop có lề (không phải view vào khung) và những gì cần để chọn crop."""

    frame_id: int | None
    frame_time_s: float | None  # `when` của khung: giờ luồng camera (app) hoặc giờ clip (replay)
    wall_time: str
    track_id: int
    group_id: int  # nhóm của vết LÚC THẤY
    behind: bool  # cờ behind của vết LÚC THẤY
    lane: int
    bbox: tuple  # khung detector (pixel của ảnh đã qua fit_width)
    crop_box: tuple  # vùng đã cắt, có lề, gọn trong khung
    detector_conf: float
    image: object  # numpy BGR, bản sao
    touches_border: bool
    max_overlap_other: float  # phần lớn nhất của một khung khác nằm trong crop_box

    @property
    def min_side(self):
        return min(self.bbox[2] - self.bbox[0], self.bbox[3] - self.bbox[1])

    @property
    def area(self):
        return (self.bbox[2] - self.bbox[0]) * (self.bbox[3] - self.bbox[1])


@dataclass(frozen=True)
class ShadowJob:
    fruit_key: str
    run: RunInfo
    seq: int
    track_id: int
    group_id: int
    member_track_ids: tuple
    excluded_behind_track_ids: tuple
    lane: int
    predicted: bool
    local_event: dict  # bản sao sâu của event ITEM
    candidates: tuple
    item_frame_id: int | None
    item_when_s: float | None
    created_s: float  # time.monotonic() lúc dựng job ở ITEM (mốc của item_to_record_ms)
    # Hạn job theo time.monotonic(): job_deadline_s tính từ lúc hàng đợi NHẬN job. Lúc dựng job thì là created_s +
    # job_deadline_s; hàng đợi của worker dời nó đúng bằng thời gian luồng AI phải chờ chỗ trong hàng (replay chặn).
    deadline_s: float
    enqueued_s: float | None = None  # time.monotonic() lúc hàng đợi nhận job (worker đặt, dưới khóa của hàng)
