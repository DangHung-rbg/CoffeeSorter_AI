"""Bảng mức cố định từ câu trả lời của API (kế hoạch mục 4.2). Đây là toàn bộ logic: API không tự suy ra mức.

Thứ tự ưu tiên R0 > R1 > R2 > R3: luật đầu tiên khớp thì thắng. Mâu thuẫn có BẰNG CHỨNG lỗi thì hạ về level3 kèm
review; THIẾU bằng chứng thì quality_level = review_required. Với lớp Mức 1/2, một thuộc tính lỗi bị refusal hay nằm
giữa hai ngưỡng là thiếu bằng chứng: quả chưa loại được lỗi không được nhận vào Mức 1/2.

Hòa (thêm so với pseudo-code 4.2, nơi argmax và top_two không nói gì về hòa): hai lựa chọn cùng xác suất cao nhất, hoặc
hai mức cùng tổng cao nhất, là review_required(tie). Không chọn hộ API theo thứ tự trong dict.
"""

import hashlib
from dataclasses import dataclass, field

from .config import canonical_json
from .contract import REVIEW

TIE_EPS = 1e-9  # hai xác suất (hay hai tổng) cách nhau không quá ngần này là bằng nhau
CANONICAL_DEFECTS = ("is_dry", "is_damaged", "has_mold")  # ba predicate lỗi có ngưỡng riêng trong cấu hình


@dataclass
class QualityResult:
    quality_level: str  # level1 | level2 | level3 | review_required
    review_required: bool
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    base_level: str | None = None
    level_probabilities: dict | None = None
    bands: dict = field(default_factory=dict)

    def to_json(self):
        return {**self.bands, "level_probabilities": self.level_probabilities, "base_level": self.base_level,
                "quality_level": self.quality_level, "review_required": self.review_required,
                "review_reasons": list(self.reasons), "warnings": list(self.warnings)}


def mapping_sha256(schema, config):
    """sha256 của bảng mức + mọi ngưỡng: đổi một trong hai thì sha đổi."""
    blob = {"level_of_class": schema.level_of_class, "peeled_classes": list(schema.peeled_classes),
            "thresholds": config["thresholds"]}
    return hashlib.sha256(canonical_json(blob).encode("utf-8")).hexdigest()


def band(answer, threshold):
    """predicate -> "true" | "false" | "unknown" | "not_asked"."""
    if answer is None:
        return "not_asked"
    if answer["type"] == "refusal":
        return "unknown"
    p = answer["probability"]
    if p >= threshold["true_min"]:
        return "true"
    if p <= threshold["false_max"]:
        return "false"
    return "unknown"


def level_sums(probabilities, level_of):
    sums = {"level1": 0.0, "level2": 0.0, "level3": 0.0, "uncertain": 0.0}
    for value, p in probabilities.items():
        sums[level_of.get(value) or "uncertain"] += p
    return sums


def defect_threshold(thresholds, name):
    """(ngưỡng của predicate lỗi `name`, có phải ngưỡng thay thế không).

    Lược đồ nhận bất kỳ predicate nào trong defect_questions, còn cấu hình chỉ có ngưỡng cho các tên đã biết. Tên không
    có ngưỡng riêng dùng ngưỡng CHẶT nhất của ba predicate lỗi chuẩn (true_min nhỏ nhất: dễ ra true; false_max nhỏ
    nhất: khó ra false), để một câu hỏi lỗi không bao giờ bị bỏ qua chỉ vì thiếu ngưỡng.
    """
    own = thresholds.get(name)
    if isinstance(own, dict) and "true_min" in own and "false_max" in own:
        return own, False
    known = [thresholds[n] for n in CANONICAL_DEFECTS if isinstance(thresholds.get(n), dict)]
    if not known:
        return {"true_min": 0.70, "false_max": 0.30}, True
    return {"true_min": min(t["true_min"] for t in known), "false_max": min(t["false_max"] for t in known)}, True


def derive_quality(parsed, schema, config):
    th = config["thresholds"]

    def review(reason, **extra):
        return QualityResult(REVIEW, True, [reason], **extra)

    # R0. Không có câu trả lời dùng được.
    if parsed is None:
        return review("no_answer")
    bands = {}
    # R1. is_coffee: false hoặc không chắc -> review.
    coffee = band(parsed.get(schema.coffee), th.get(schema.coffee, th["is_coffee"]))
    bands["is_coffee"] = coffee
    if coffee == "false":
        return review("not_coffee", bands=bands)
    if coffee != "true":
        return review("is_coffee_uncertain", bands=bands)
    # R2. appearance_class.
    answer = parsed.get(schema.appearance)
    if answer is None or answer["type"] == "refusal":
        return review("appearance_refusal", bands=bands)
    level_of = schema.level_of_class
    if answer["choice"] not in level_of:
        return review("unknown_choice", bands=bands)
    base = level_of[answer["choice"]]
    probabilities = answer["probabilities"]
    sums = level_sums(probabilities, level_of)
    extra = {"bands": bands, "base_level": base, "level_probabilities": {k: round(v, 6) for k, v in sums.items()}}
    if base is None:
        return review("api_uncertain", **extra)
    choice = answer["choice"]
    top = max(probabilities.values())
    if probabilities.get(choice, 0.0) < top - TIE_EPS:
        return review("choice_not_top", **extra)
    tied = sorted(v for v, p in probabilities.items() if v != choice and p >= top - TIE_EPS)
    if tied:
        return review("tie", warnings=[f"tie:choice:{','.join(tied)}"], **extra)
    top_sum = max(sums.values())
    leaders = [level for level, total in sums.items() if total >= top_sum - TIE_EPS]
    if base not in leaders:
        return review("level_sum_disagrees", **extra)
    if len(leaders) > 1:
        return review("tie", warnings=[f"tie:level_sum:{','.join(l for l in leaders if l != base)}"], **extra)
    second = max(total for level, total in sums.items() if level != base)
    ac = th["appearance_class"]
    if (answer["confidence"] < ac["confidence_min"] or sums[base] < ac["level_prob_min"]
            or sums[base] - second < ac["level_margin_min"]):
        return review("low_confidence", **extra)
    # R3. Thuộc tính độc lập (có thể cùng là true). Câu lỗi là ĐÚNG danh sách defect_questions của lược đồ; ba tên
    # chuẩn không có trong lược đồ vẫn được ghi là not_asked để bản ghi luôn cùng hình dạng.
    husk = band(parsed.get(schema.husk), th["is_husk_intact"]) if schema.husk else "not_asked"
    bands["is_husk_intact"] = husk
    defects, warnings = {}, []
    for name in schema.defects:
        threshold, fallback = defect_threshold(th, name)
        if fallback:
            warnings.append(f"threshold_default:{name}")
        defects[name] = band(parsed.get(name), threshold)
    for name in (*CANONICAL_DEFECTS, *schema.defects):
        bands[name] = defects.get(name, "not_asked")
    warnings += [f"attribute_unknown:{n}" for n, v in defects.items() if v == "unknown"]
    if base in ("level1", "level2"):
        if husk == "false":
            return QualityResult("level3", True, ["husk_not_intact"], warnings, **extra)
        if "true" in defects.values():
            return QualityResult("level3", True, ["defect_attribute_conflict"], warnings, **extra)
        if "unknown" in defects.values():
            return QualityResult(REVIEW, True, ["defect_attribute_uncertain"], warnings, **extra)
        if husk in ("unknown", "not_asked"):
            return QualityResult(REVIEW, True, ["husk_uncertain"], warnings, **extra)
        return QualityResult(base, False, [], warnings, **extra)
    # base == level3: lỗi luôn là Mức 3; mâu thuẫn chỉ thêm cờ review.
    if answer["choice"] in schema.peeled_classes and husk == "true":
        return QualityResult("level3", True, ["peeled_but_husk_intact"], warnings, **extra)
    return QualityResult("level3", False, [], warnings, **extra)
