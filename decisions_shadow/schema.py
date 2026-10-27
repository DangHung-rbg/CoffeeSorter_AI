"""Lược đồ câu hỏi gửi cho Decisions API và bảng mức cố định của từng lớp (kế hoạch mục 3.2 và 4.1).

Lược đồ là một file JSON đã băm. Đổi một chữ trong instructions là đổi lược đồ: sha256 đổi, và mọi file duyệt hay
ngưỡng gắn với sha cũ không còn dùng được. Bảng `level_of_class` phải phủ ĐÚNG mọi lựa chọn của câu appearance.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .config import canonical_json

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
DEFAULT_SCHEMA = SCHEMA_DIR / "coffee_decisions_v1.json"
NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
LEVEL_VALUES = ("level1", "level2", "level3", None)


class SchemaError(ValueError):
    """Lược đồ câu hỏi dùng không được."""


@dataclass(frozen=True)
class DecisionSchema:
    name: str
    intro_text: str
    questions: tuple  # các object câu hỏi đúng như gửi lên API
    coffee: str  # tên câu predicate "có phải quả cà phê"
    appearance: str  # tên câu choice nhóm ngoại hình
    husk: str | None  # tên câu predicate vỏ nguyên (None nếu biến thể bỏ câu này)
    defects: tuple  # tên các predicate lỗi (is_dry, is_damaged, has_mold), có thể ít hơn ở biến thể
    level_of_class: dict  # giá trị choice -> "level1" | "level2" | "level3" | None (= review)
    peeled_classes: tuple
    sha256: str

    def question(self, name):
        for q in self.questions:
            if q["name"] == name:
                return q
        raise KeyError(name)

    def choices(self):
        return [c["value"] for c in self.question(self.appearance)["choices"]]


def schema_from_dict(raw):
    if not isinstance(raw, dict):
        raise SchemaError("Lược đồ phải là một object JSON.")
    required = ("schema_name", "intro_text", "questions", "coffee_question", "appearance_question",
                "husk_question", "defect_questions", "level_of_class", "peeled_classes")
    missing = [key for key in required if key not in raw]
    if missing:
        raise SchemaError(f"Lược đồ thiếu khóa: {missing}")
    extra = sorted(set(raw) - set(required) - {"notes"})
    if extra:
        raise SchemaError(f"Lược đồ có khóa lạ: {extra}")
    questions = raw["questions"]
    if not isinstance(questions, list) or not 1 <= len(questions) <= 400:
        raise SchemaError("Lược đồ phải có từ 1 tới 400 câu hỏi (giới hạn của API, tài liệu đọc 2026-10-21).")
    seen = set()
    for q in questions:
        if not isinstance(q, dict) or q.get("type") not in ("predicate", "choice"):
            raise SchemaError("Mỗi câu hỏi phải là predicate hoặc choice (lược đồ này không dùng score).")
        name = q.get("name")
        if not isinstance(name, str) or not NAME.match(name) or name in seen:
            raise SchemaError(f"Tên câu hỏi không hợp lệ hoặc bị trùng: {name!r}")
        seen.add(name)
        if not isinstance(q.get("instructions"), str) or not q["instructions"].strip():
            raise SchemaError(f"Câu {name} thiếu instructions.")
        allowed = {"type", "name", "instructions"} | ({"choices"} if q["type"] == "choice" else set())
        if set(q) - allowed:
            raise SchemaError(f"Câu {name} có trường lạ: {sorted(set(q) - allowed)}")
        if q["type"] == "choice":
            choices = q.get("choices")
            if not isinstance(choices, list) or not 2 <= len(choices) <= 255:
                raise SchemaError(f"Câu {name} phải có từ 2 tới 255 lựa chọn.")
            values = [c.get("value") if isinstance(c, dict) else None for c in choices]
            if any(not isinstance(v, str) or not NAME.match(v) for v in values) or len(set(values)) != len(values):
                raise SchemaError(f"Câu {name}: giá trị lựa chọn phải là chuỗi khác nhau dạng chữ thường.")
            for c in choices:
                if set(c) - {"value", "description"} or not isinstance(c.get("description", ""), str):
                    raise SchemaError(f"Câu {name}: mỗi lựa chọn chỉ có value và description (chuỗi).")
    by_name = {q["name"]: q for q in questions}

    def predicate(key, optional=False):
        name = raw[key]
        if name is None and optional:
            return None
        if by_name.get(name, {}).get("type") != "predicate":
            raise SchemaError(f"{key} phải là tên một câu predicate có trong lược đồ.")
        return name

    coffee = predicate("coffee_question")
    husk = predicate("husk_question", optional=True)
    defects = raw["defect_questions"]
    if not isinstance(defects, list):
        raise SchemaError("defect_questions phải là danh sách.")
    for name in defects:
        if by_name.get(name, {}).get("type") != "predicate":
            raise SchemaError(f"defect_questions: {name!r} không phải câu predicate trong lược đồ.")
    appearance = raw["appearance_question"]
    if by_name.get(appearance, {}).get("type") != "choice":
        raise SchemaError("appearance_question phải là tên câu choice có trong lược đồ.")
    values = [c["value"] for c in by_name[appearance]["choices"]]
    level_of = raw["level_of_class"]
    if not isinstance(level_of, dict) or set(level_of) != set(values):
        raise SchemaError("level_of_class phải phủ ĐÚNG mọi lựa chọn của câu appearance, không thừa không thiếu.")
    if any(level not in LEVEL_VALUES for level in level_of.values()):
        raise SchemaError("level_of_class chỉ nhận level1, level2, level3 hoặc null.")
    peeled = raw["peeled_classes"]
    if not isinstance(peeled, list) or any(level_of.get(v) != "level3" for v in peeled):
        raise SchemaError("peeled_classes phải là các lớp Mức 3 có trong lược đồ.")
    if not isinstance(raw["intro_text"], str) or not raw["intro_text"].strip():
        raise SchemaError("intro_text không được rỗng.")
    digest = hashlib.sha256(canonical_json(raw).encode("utf-8")).hexdigest()
    return DecisionSchema(name=str(raw["schema_name"]), intro_text=raw["intro_text"], questions=tuple(questions),
                          coffee=coffee, appearance=appearance, husk=husk, defects=tuple(defects),
                          level_of_class=dict(level_of), peeled_classes=tuple(peeled), sha256=digest)


def load_decision_schema(path=DEFAULT_SCHEMA):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SchemaError(f"Không đọc được lược đồ {path}: {exc}")
    return schema_from_dict(raw)
