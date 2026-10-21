"""Đọc response của /v1/decisions và phân loại lỗi HTTP (kế hoạch mục 3.3).

Response đã ghi: {"answers": [...], "model": str, "usage": {...}}. Câu trả lời theo thứ tự câu hỏi; câu nào cũng có
thể là refusal. Predicate chỉ có `probability`, KHÔNG có `confidence`. Mọi thứ khác lạ là malformed.
"""

import math
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

QUOTA_CODES = frozenset({"credit_balance_exhausted", "organization_spend_limit_exceeded",
                         "project_spend_limit_exceeded", "organization_usage_limit_exceeded"})
# Trang error-codes (đọc lại 2026-10-21): lỗi về tiền và hạn mức có thể chỉ báo bằng error.type, và thử lại không giúp gì.
QUOTA_TYPES = frozenset({"insufficient_quota"})


class MalformedResponse(ValueError):
    """Response không đúng hình dạng đã ghi trong tài liệu."""


@dataclass
class ParsedDecision:
    answers: dict  # tên câu -> {"type": ..., ...}
    refusals: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    model: str | None = None
    usage: dict | None = None

    def get(self, name):
        return self.answers.get(name)


def _probability(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MalformedResponse(f"{where}: xác suất không phải số hữu hạn")
    if not 0.0 <= float(value) <= 1.0:
        raise MalformedResponse(f"{where}: xác suất ngoài [0, 1]")
    return float(value)


def _same_value(a, b):
    """Giá trị choice có kiểu: chuỗi "true" và boolean true là hai giá trị khác nhau."""
    return type(a) is type(b) and a == b


def parse_response(body, schema):
    if not isinstance(body, dict) or not isinstance(body.get("answers"), list):
        raise MalformedResponse("response không có danh sách answers")
    questions = list(schema.questions)
    answers = body["answers"]
    names = [a.get("name") if isinstance(a, dict) else None for a in answers]
    if any(not isinstance(a, dict) for a in answers):
        raise MalformedResponse("một câu trả lời không phải object")
    if all(isinstance(n, str) for n in names):
        if len(set(names)) != len(names):
            raise MalformedResponse("trùng tên câu trả lời")
        pairs = []
        by_name = {q["name"]: q for q in questions}
        for answer in answers:
            if answer["name"] not in by_name:
                raise MalformedResponse(f"câu trả lời cho câu hỏi lạ {answer['name']!r}")
            pairs.append((by_name[answer["name"]], answer))
        if len(pairs) != len(questions):
            raise MalformedResponse("thiếu câu trả lời")
    else:
        # REF ghi `name` là Optional: chỉ ghép theo vị trí khi số câu trả lời đúng bằng số câu hỏi.
        if len(answers) != len(questions):
            raise MalformedResponse("câu trả lời thiếu tên và số lượng khác số câu hỏi")
        for question, name in zip(questions, names):
            if name is not None and name != question["name"]:
                raise MalformedResponse("thứ tự câu trả lời không khớp câu hỏi")
        pairs = list(zip(questions, answers))
    parsed = ParsedDecision(answers={}, model=body.get("model") if isinstance(body.get("model"), str) else None,
                            usage=body.get("usage") if isinstance(body.get("usage"), dict) else None)
    for question, answer in pairs:
        name, kind = question["name"], answer.get("type")
        if kind == "refusal":
            parsed.answers[name] = {"type": "refusal"}
            parsed.refusals.append(name)
            continue
        if kind != question["type"]:
            raise MalformedResponse(f"{name}: loại câu trả lời {kind!r} khác câu hỏi {question['type']!r}")
        if kind == "predicate":
            parsed.answers[name] = {"type": "predicate", "probability": _probability(answer.get("probability"), name)}
            continue
        values = [c["value"] for c in question["choices"]]
        choice = answer.get("choice")
        if not any(_same_value(choice, v) for v in values):
            raise MalformedResponse(f"{name}: lựa chọn {choice!r} không có trong lược đồ")
        listed = answer.get("probabilities")
        if not isinstance(listed, list):
            raise MalformedResponse(f"{name}: thiếu probabilities")
        probabilities = {}
        for row in listed:
            if not isinstance(row, dict) or not any(_same_value(row.get("value"), v) for v in values):
                raise MalformedResponse(f"{name}: xác suất cho lựa chọn lạ")
            if row["value"] in probabilities:
                raise MalformedResponse(f"{name}: trùng lựa chọn trong probabilities")
            probabilities[row["value"]] = _probability(row.get("probability"), f"{name}.{row['value']}")
        missing = [v for v in values if v not in probabilities]
        if missing:
            parsed.warnings.append(f"probabilities_missing:{name}:{len(missing)}")
            for value in missing:
                probabilities[value] = 0.0
        total = sum(probabilities.values())
        if abs(total - 1.0) > 0.02:
            parsed.warnings.append(f"probabilities_not_normalized:{name}:{total:.3f}")
        parsed.answers[name] = {"type": "choice", "choice": choice, "probabilities": probabilities,
                                "confidence": _probability(answer.get("confidence"), f"{name}.confidence")}
    return parsed


@dataclass(frozen=True)
class HttpErrorClass:
    kind: str  # "transient" | "permanent"
    reason: str
    stop_run: bool  # ngắt cả lượt chạy (key sai, lỗi lược đồ, hết hạn mức)


def classify_http_error(status, body=None):
    error = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    code, kind = error.get("code"), error.get("type")
    if 300 <= status < 400:
        return HttpErrorClass("permanent", "redirect_refused", True)
    if status == 400:
        return HttpErrorClass("permanent", "bad_request", True)
    if status in (401, 403):
        return HttpErrorClass("permanent", "auth", True)
    if status == 429:
        if code in QUOTA_CODES or kind in QUOTA_TYPES:
            return HttpErrorClass("permanent", "quota", True)
        return HttpErrorClass("transient", "rate_limited", False)
    if status >= 500:
        return HttpErrorClass("transient", f"server_error_{status}", False)
    if 400 <= status < 500:
        return HttpErrorClass("permanent", f"http_{status}", False)
    return HttpErrorClass("permanent", f"unexpected_status_{status}", False)


def retry_after_seconds(value, now=None):
    """Header Retry-After (số giây hoặc ngày giờ HTTP) -> số giây, hoặc None nếu không đọc được."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        seconds = float(text)
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - (now or datetime.now(timezone.utc))).total_seconds())
