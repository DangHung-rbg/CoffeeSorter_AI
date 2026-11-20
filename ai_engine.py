"""Hai model ONNX: YOLO11n phát hiện + EfficientNet phân loại (5 màu coffee-v2, 3 nhóm U, R, D hoặc 4 nhóm U, R, D, V)."""

import json
import unicodedata
from pathlib import Path
import cv2
import numpy as np
import onnxruntime as ort
import config


# Trên GPU, mỗi kích thước lô mới tốn ~40 ms khởi tạo, nên classifier luôn chạy lô cố định.
GPU_BATCH = 8
# Tên lớp được nhận trong metadata class_names của classifier 3 nhóm và 4 nhóm, sau khi bỏ dấu, chữ hoa và gạch nối.
GROUP_ALIASES = {
    "u": "U", "unripe": "U", "chuachin": "U",
    "r": "R", "ripe": "R", "chin": "R",
    "d": "D", "dry": "D", "kho": "D", "khongdat": "D", "reject": "D",
    "v": "V", "other": "V", "foreign": "V", "notcoffee": "V", "vatkhac": "V", "vatla": "V",
}
THREE_GROUPS_TEXT = "U, R, D (chưa chín, chín, khô)"
FOUR_GROUPS_TEXT = "U, R, D, V (chưa chín, chín, khô, vật khác)"
# Ô của ba nhóm trong vectơ 5 màu (xem config.GROUP_SLOT): U vào ô green, R vào ô red, D vào ô brown.
GROUP_COLUMNS = [config.COLORS.index(config.GROUP_SLOT[group]) for group in config.GROUPS]


def _plain(name):
    """Tên lớp viết thường, không dấu, chỉ còn chữ và số: "Chưa chín" và "chua-chin" đều thành "chuachin"; chữ đ
    thành d ("Không đạt" thành "khongdat")."""
    text = unicodedata.normalize("NFD", str(name)).lower().replace("đ", "d")
    return "".join(letter for letter in text if letter.isascii() and letter.isalnum())


def classifier_layout(output_shape, metadata):
    """Classifier có mấy đầu ra và chúng là gì: (số đầu ra, tên lớp theo thứ tự đầu ra, file có ghi tên lớp không).

    Số đầu ra lấy từ cỡ đầu ra [N, số lớp] của file; file không ghi con số đó thì lấy số tên trong metadata
    class_names. App dùng được ba loại:
      - 5 đầu ra: năm màu, metadata class_names phải ghi đúng config.COLORS (như trước nay);
      - 3 đầu ra: ba nhóm theo thứ tự config.GROUPS (U, R, D). Có metadata class_names thì nó phải ghi đúng ba nhóm
        đó theo đúng thứ tự (xem GROUP_ALIASES); không có thì thứ tự U, R, D được tin theo lời người đưa file;
      - 4 đầu ra: bốn nhóm theo thứ tự config.FOUR_GROUPS (U, R, D, V). Metadata class_names BẮT BUỘC và phải ghi đúng
        bốn nhóm đó theo đúng thứ tự (một file 4 đầu ra không ghi tên lớp có thể là bốn màu, nên không đoán).
    Loại nào khác bị từ chối bằng ValueError.
    """
    raw = metadata.get("class_names")
    names = None
    if raw is not None:
        try:
            names = json.loads(raw)
        except ValueError:
            pass
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ValueError(f"Metadata class_names của classifier phải là một danh sách tên lớp; file ghi {raw!r}")
    shape = list(output_shape or [])
    if len(shape) == 2 and isinstance(shape[1], int) and not isinstance(shape[1], bool):
        count = shape[1]
    elif names is not None:
        count = len(names)
    else:
        raise ValueError(
            "Không biết classifier có mấy đầu ra: file không ghi cỡ đầu ra và không có metadata class_names"
        )
    if count == len(config.COLORS):
        if tuple(names or ()) != config.COLORS:
            raise ValueError(f"Sai thứ tự màu classifier: {names or []}")
        return count, config.COLORS, True
    if count == len(config.GROUPS):
        if names is None:
            return count, config.GROUPS, False
        if tuple(GROUP_ALIASES.get(_plain(name)) for name in names) != config.GROUPS:
            raise ValueError(
                f"Classifier 3 đầu ra phải là ba nhóm theo đúng thứ tự {THREE_GROUPS_TEXT}; "
                f"metadata class_names của file ghi {names}"
            )
        return count, config.GROUPS, True
    if count == len(config.FOUR_GROUPS):
        if names is None or tuple(GROUP_ALIASES.get(_plain(name)) for name in names) != config.FOUR_GROUPS:
            raise ValueError(
                f"Classifier 4 đầu ra phải ghi metadata class_names là bốn nhóm theo đúng thứ tự {FOUR_GROUPS_TEXT}; "
                f"file ghi {names if names is not None else 'không có class_names'}"
            )
        return count, config.FOUR_GROUPS, True
    raise ValueError(
        f"Classifier có {count} đầu ra; app chỉ dùng được classifier 5 đầu ra (5 màu: "
        f"{', '.join(config.COLORS)}), 3 đầu ra (3 nhóm theo thứ tự U, R, D: chưa chín, chín, khô) hoặc 4 đầu ra "
        "(4 nhóm theo thứ tự U, R, D, V: chưa chín, chín, khô, vật khác)"
    )


def make_session(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Không có model: {path}")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    providers = [
        p
        for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
        if p in ort.get_available_providers()
    ]
    if "CUDAExecutionProvider" in providers:
        # Thiếu bước này ONNX Runtime không tìm thấy CUDA/cuDNN (cài qua pip) và
        # âm thầm rơi về CPU mà không báo lỗi.
        preload = getattr(ort, "preload_dlls", None)
        if preload is not None:
            try:
                preload()
            except Exception:
                pass
    return ort.InferenceSession(str(path), sess_options=options, providers=providers)


class CoffeeAI:
    def __init__(self, detector, classifier, detector_conf=0.25):
        self.detector = make_session(detector)
        self.classifier = make_session(classifier)
        self.detector_conf = detector_conf
        di = self.detector.get_inputs()[0]
        ci = self.classifier.get_inputs()[0]
        self.detector_name = di.name
        self.classifier_name = ci.name
        self.detector_size = int(di.shape[2])
        self.classifier_size = int(ci.shape[2])
        if (
            di.type != "tensor(float)"
            or ci.type != "tensor(float)"
            or di.shape[1] != 3
            or ci.shape[1] != 3
        ):
            raise ValueError("Model phải có đầu vào NCHW RGB float32")
        # 5 đầu ra (5 màu) chạy như trước nay; 3 đầu ra (3 nhóm U, R, D) được đổi sang vectơ 5 màu trong classify;
        # 4 đầu ra (4 nhóm U, R, D, V) giữ nguyên vectơ 4 nhóm, và `groups` báo cho đường xử lý biết điều đó.
        self.classifier_outputs, self.class_names, self.class_names_declared = classifier_layout(
            self.classifier.get_outputs()[0].shape,
            self.classifier.get_modelmeta().custom_metadata_map,
        )
        self.groups_only = self.class_names in (config.GROUPS, config.FOUR_GROUPS)
        self.groups = config.FOUR_GROUPS if self.class_names == config.FOUR_GROUPS else None
        shape = self.detector.get_outputs()[0].shape
        if len(shape) != 3 or shape[1] != 5:
            raise ValueError(f"Cần YOLO coffee 1 lớp [1,5,N]; nhận {shape}")
        self.fixed_batch = ci.shape[0] if isinstance(ci.shape[0], int) else None
        # Provider thực sự đang chạy (có thể là CPU dù máy có GPU).
        self.providers = list(self.classifier.get_providers())
        self.on_gpu = (
            self.providers[:1] == ["CUDAExecutionProvider"]
            and self.detector.get_providers()[:1] == ["CUDAExecutionProvider"]
        )
        if self.fixed_batch is None and self.on_gpu:
            self.fixed_batch = GPU_BATCH
        if self.on_gpu:
            self._warm_up()

    @property
    def device(self):
        return "GPU (CUDA)" if self.on_gpu else "CPU"

    @property
    def classifier_note(self):
        """Một dòng cho nhật ký của app: classifier đang dùng biết gì."""
        if not self.groups_only:
            return "Classifier 5 màu: xanh, vàng, đỏ, nâu, đen."
        if self.groups is not None:
            return (
                "Classifier 4 nhóm: chưa chín, chín, khô, vật khác. Model không cho màu: nhãn trên ảnh AI ghi tên "
                "nhóm; cột color trong lịch sử và file CSV ghi green, red, brown, other thay cho bốn nhóm, cột "
                "probabilities ghi bốn số theo thứ tự U, R, D, V. Vật khác được gửi xuống ESP32 như quả không đạt (khối 2)."
            )
        note = (
            "Classifier 3 nhóm: chưa chín, chín, khô. Model không phân biệt xanh với vàng, nâu với đen: nhãn "
            "trên ảnh AI ghi tên nhóm; cột color trong lịch sử và file CSV ghi green, red, brown thay cho ba nhóm."
        )
        if not self.class_names_declared:
            note += " File model không ghi tên lớp; app coi thứ tự đầu ra là chưa chín, chín, khô."
        return note

    def _warm_up(self):
        """Chạy thử một lần để lần suy luận đầu của phiên không bị chậm."""
        size = self.detector_size
        self.detector.run(
            None, {self.detector_name: np.zeros((1, 3, size, size), np.float32)}
        )
        size = self.classifier_size
        self.classifier.run(
            None,
            {self.classifier_name: np.zeros((self.fixed_batch, 3, size, size), np.float32)},
        )

    def detect(self, frame_bgr):
        h, w = frame_bgr.shape[:2]
        size = self.detector_size
        scale = min(size / w, size / h)
        nw, nh = round(w * scale), round(h * scale)
        left, top = (size - nw) // 2, (size - nh) // 2
        canvas = np.full((size, size, 3), 114, np.uint8)
        canvas[top : top + nh, left : left + nw] = cv2.resize(
            frame_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR
        )
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        batch = (
            np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
        )
        prediction = np.asarray(
            self.detector.run(None, {self.detector_name: batch})[0]
        )[0].T
        prediction = prediction[prediction[:, 4] >= self.detector_conf]
        if not len(prediction):
            return []
        xywh = prediction[:, :4].copy()
        xywh[:, :2] -= xywh[:, 2:4] / 2
        keep = cv2.dnn.NMSBoxes(
            xywh.tolist(), prediction[:, 4].tolist(), self.detector_conf, 0.45
        )
        out = []
        for i in np.asarray(keep).reshape(-1):
            x, y, bw, bh = xywh[i]
            b = (
                max(0.0, (x - left) / scale),
                max(0.0, (y - top) / scale),
                min(float(w), (x + bw - left) / scale),
                min(float(h), (y + bh - top) / scale),
            )
            if b[2] > b[0] and b[3] > b[1]:
                out.append((b, float(prediction[i, 4])))
        return out

    def preprocess(self, crop_bgr):
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        # Đúng preprocess_crop_v2: INTER_AREA + ImageNet + CHW.
        value = (
            cv2.resize(
                rgb,
                (self.classifier_size, self.classifier_size),
                interpolation=cv2.INTER_AREA,
            ).astype(np.float32)
            / 255.0
        )
        value = (value - np.array([0.485, 0.456, 0.406], np.float32)) / np.array(
            [0.229, 0.224, 0.225], np.float32
        )
        return np.ascontiguousarray(value.transpose(2, 0, 1), dtype=np.float32)

    def classify(self, crops):
        if not crops:
            return []
        batch = np.stack([self.preprocess(c) for c in crops])
        chunk = self.fixed_batch or min(16, len(batch))
        rows = []
        for start in range(0, len(batch), chunk):
            part = batch[start : start + chunk]
            actual = len(part)
            if self.fixed_batch and actual < chunk:
                part = np.concatenate(
                    [part, np.repeat(part[-1:], chunk - actual, axis=0)]
                )
            logits = np.asarray(
                self.classifier.run(None, {self.classifier_name: part})[0]
            )[:actual]
            if logits.shape != (actual, self.classifier_outputs) or not np.isfinite(logits).all():
                raise ValueError("Đầu ra classifier không hợp lệ")
            exp = np.exp(logits - logits.max(axis=1, keepdims=True))
            probabilities = exp / exp.sum(axis=1, keepdims=True)
            # Bốn nhóm U, R, D, V (self.groups): giữ nguyên bốn xác suất, đường xử lý biểu quyết theo nhóm.
            if self.groups_only and self.groups is None:
                # Ba nhóm U, R, D: xác suất của từng nhóm vào ô của màu thay cho nhóm đó (green, red, brown), ô
                # yellow và black bằng 0. Tổng theo nhóm mà domain.route_from_probabilities tính ra vẫn đúng là ba
                # số này, nên ngưỡng và khoảng cách giữa các nhóm không đổi.
                colors = np.zeros((actual, len(config.COLORS)), probabilities.dtype)
                colors[:, GROUP_COLUMNS] = probabilities
                probabilities = colors
            rows.extend(probabilities)
        return rows
