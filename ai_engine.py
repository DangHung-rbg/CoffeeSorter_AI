"""Hai model ONNX coffee-v2: YOLO11n phát hiện + EfficientNet phân loại."""

import json
from pathlib import Path
import cv2
import numpy as np
import onnxruntime as ort
import config


# Trên GPU, mỗi kích thước lô mới tốn ~40 ms khởi tạo, nên classifier luôn chạy lô cố định.
GPU_BATCH = 8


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
        classes = json.loads(
            self.classifier.get_modelmeta().custom_metadata_map.get("class_names", "[]")
        )
        if tuple(classes) != config.COLORS:
            raise ValueError(f"Sai thứ tự màu classifier: {classes}")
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
            if logits.shape != (actual, 5) or not np.isfinite(logits).all():
                raise ValueError("Đầu ra classifier không hợp lệ")
            exp = np.exp(logits - logits.max(axis=1, keepdims=True))
            rows.extend(exp / exp.sum(axis=1, keepdims=True))
        return rows
