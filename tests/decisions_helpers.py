"""Đồ dùng chung cho các test của nhánh shadow Decisions. Không có mạng, không có key thật."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from decisions_shadow.config import build_config  # noqa: E402
from decisions_shadow.schema import load_decision_schema  # noqa: E402

SCHEMA = load_decision_schema()


class ShadowTestCase(unittest.TestCase):
    """Mọi test shadow chạy với OPENAI_API_KEY bị xóa khỏi môi trường, để không test nào vô tình dùng key thật."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("OPENAI_API_KEY", None)


def config(**override):
    data = {"enabled": True}
    for key, value in override.items():
        data[key] = value
    return build_config(data)


def body(choice="level1_fresh_red", confidence=0.9, probabilities=None, coffee=0.97, husk=0.95, dry=0.05,
         damaged=0.05, mold=0.05, refusals=(), names=True):
    """Response đúng hình dạng tài liệu cho lược đồ mặc định."""
    values = SCHEMA.choices()
    if probabilities is None:
        rest = (1 - 0.9) / (len(values) - 1)
        probabilities = {v: (0.9 if v == choice else rest) for v in values}
    predicates = {"is_coffee": coffee, "is_husk_intact": husk, "is_dry": dry, "is_damaged": damaged, "has_mold": mold}
    answers = []
    for q in SCHEMA.questions:
        name = q["name"]
        if name in refusals:
            answer = {"type": "refusal", "name": name}
        elif q["type"] == "predicate":
            answer = {"type": "predicate", "name": name, "probability": predicates[name]}
        else:
            answer = {"type": "choice", "name": name, "choice": choice, "confidence": confidence,
                      "probabilities": [{"value": v, "probability": p} for v, p in probabilities.items()]}
        if not names:
            answer.pop("name")
        answers.append(answer)
    return {"answers": answers, "model": "gpt-6-luna", "usage": {"input_tokens": 1200, "total_tokens": 1200}}


def textured(seed=1, size=(90, 100), blur=0):
    """Ảnh BGR có hoa văn: crop "rõ"; blur > 0 làm mờ."""
    import cv2

    # Không dùng numpy.random: trên laptop này Windows chặn DLL của nó; bộ sinh số của OpenCV cho cùng kết quả mỗi lần.
    image = np.zeros((size[1], size[0], 3), np.uint8)
    cv2.setRNGSeed(seed)
    cv2.randu(image, (40, 40, 40), (220, 220, 220))
    image = cv2.resize(cv2.resize(image, (size[0] // 6, size[1] // 6)), size, interpolation=cv2.INTER_NEAREST)
    if blur:
        image = cv2.GaussianBlur(image, (0, 0), blur)
    return image


def frame_with(boxes, size=(720, 1280), seed=3):
    """Khung BGR tối, mỗi hộp là một ô có hoa văn (để crop có nội dung)."""
    frame = np.full((size[1], size[0], 3), (40, 90, 30), np.uint8)
    for i, (x1, y1, x2, y2) in enumerate(boxes):
        patch = textured(seed + i, (int(x2 - x1), int(y2 - y1)))
        frame[int(y1):int(y1) + patch.shape[0], int(x1):int(x1) + patch.shape[1]] = patch
    return frame
