"""Camera + AI hai model; mỗi hạt qua vạch chỉ phát một quyết định."""

import sys, threading, time
from pathlib import Path
import cv2
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal
from ai_engine import CoffeeAI
from domain import LaneTracker, lane_at, route_from_probabilities
from storage import now
import config


def camera_preview(frame, settings):
    """Draw only lane guides on a fresh camera image, never stale AI boxes."""
    h, w = frame.shape[:2]
    if w > 960:
        out = cv2.resize(frame, (960, round(h * 960 / w)), interpolation=cv2.INTER_AREA)
    else:
        out = frame.copy()
    draw_guides(out, settings)
    return out


def lane_regions(settings, w, h):
    """Vùng từng làn theo pixel; rỗng nghĩa là chia đều ảnh thành 4 cột."""
    return [
        [(x * w, y * h) for x, y in polygon] for polygon in settings.get("lanes") or []
    ]


def draw_guides(out, settings):
    h, w = out.shape[:2]
    regions = lane_regions(settings, w, h)
    for number, polygon in enumerate(regions, 1):
        points = np.array(polygon, np.int32)
        cv2.polylines(out, [points], True, (255, 200, 0), 2)
        x, y = points.mean(axis=0)
        cv2.putText(
            out,
            f"L{number}",
            (int(x) - 12, int(y)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 200, 0),
            2,
        )
    if not regions:
        for i in range(1, 4):
            cv2.line(out, (round(w*i/4), 0), (round(w*i/4), h), (220, 220, 220), 1)
    gate = round(h * settings["trigger_fraction"])
    cv2.line(out, (0, gate), (w, gate), (0, 160, 255), 2)


class LatestCamera:
    """One reader owns capture; live AI consumes one latest frame, never a FIFO."""

    def __init__(self, source, cancel, factory=None, platform=None):
        self.source = source
        self.cancel = cancel
        self.factory = factory or cv2.VideoCapture
        self.platform = platform or sys.platform
        self.condition = threading.Condition()
        self.sequence = 0
        self.frame = None
        self.received = 0.0
        self.error = None
        self.backend = ""
        self.thread = threading.Thread(
            target=self._run, name="coffee-camera", daemon=True
        )

    def start(self):
        self.thread.start()

    def _candidates(self):
        if isinstance(self.source, int) and self.platform == "win32":
            # Camo ID 1 was verified at ~30 FPS with MSMF; DSHOW returned
            # black frames at 1 FPS. Prefer the working backend on Windows.
            yield (self.source, cv2.CAP_MSMF), "Media Foundation"
            yield (self.source, cv2.CAP_DSHOW), "DirectShow"
        elif isinstance(self.source, str) and "://" in self.source:
            yield (
                self.source,
                cv2.CAP_FFMPEG,
                [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
                    5000,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                    2000,
                ],
            ), "FFmpeg"
        else:
            yield (self.source,), "mặc định"

    def _publish(self, frame):
        with self.condition:
            self.frame = frame.copy()
            self.sequence += 1
            self.received = time.monotonic()
            self.condition.notify_all()

    def _run(self):
        try:
            for args, backend in self._candidates():
                if self.cancel.is_set():
                    return
                cap = self.factory(*args)
                try:
                    if not cap.isOpened():
                        continue
                    # Do not call set(width/height/FPS/FOURCC): retain Camo's format.
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    self.backend = backend
                    self._publish(frame)
                    while not self.cancel.is_set():
                        ok, frame = cap.read()
                        if self.cancel.is_set():
                            return
                        if not ok or frame is None:
                            raise RuntimeError(
                                "Camera mất hình. Phiên được dừng để tránh lệch hạt."
                            )
                        self._publish(frame)
                    return
                finally:
                    cap.release()
            if not self.cancel.is_set():
                raise RuntimeError(
                    f"Không mở được camera {self.source}. Kiểm tra Camera ID, Camo và cáp USB."
                )
        except Exception as exc:
            with self.condition:
                self.error = str(exc)
                self.condition.notify_all()

    def check(self):
        with self.condition:
            if self.error:
                raise RuntimeError(self.error)
            if self.sequence and time.monotonic() - self.received > 3:
                raise RuntimeError(
                    "Camera không có hình mới trong 3 giây. Hãy kiểm tra Camo."
                )

    def take(self, after, timeout):
        deadline = time.monotonic() + timeout
        with self.condition:
            while not self.cancel.is_set():
                self.check()
                if self.sequence > after:
                    return self.sequence, self.frame, self.received
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(
                        "Camera không trả hình. Kiểm tra Camo, Camera ID và cáp USB."
                    )
                self.condition.wait(min(remaining, 0.05))
        return None

    def snapshot(self, after):
        """Nonblocking GUI read of the immutable latest frame; no replay on loss."""
        with self.condition:
            if (self.cancel.is_set() or self.error or self.sequence <= after
                    or self.frame is None or time.monotonic() - self.received > 3):
                return None
            return self.sequence, self.frame, self.received

    def close(self):
        self.cancel.set()
        with self.condition:
            self.condition.notify_all()
        # Release only in the capture thread. Keep the session stopping until it
        # exits, so a new session cannot race a still-running camera driver.
        if self.thread.ident is not None:
            self.thread.join()


class VideoAIThread(QThread):
    frame_ready_signal = pyqtSignal(np.ndarray)
    item_signal = pyqtSignal(dict)
    log_signal = pyqtSignal(str)
    fatal_signal = pyqtSignal(str)
    camera_status_signal = pyqtSignal(bool)
    ready_signal = pyqtSignal()
    fps_signal = pyqtSignal(float)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = dict(settings)
        self.cancel = threading.Event()
        self.tracker = LaneTracker()
        self.sequence = 0
        self.cap = None
        self.live = None

    def stop(self):
        self.cancel.set()

    def preview_frame(self, after):
        if self.live is None or self.cancel.is_set():
            return None
        result = self.live.snapshot(after)
        if result is None:
            return None
        seq, frame, received = result
        return seq, camera_preview(frame, self.settings), received

    def run(self):
        try:
            self.log_signal.emit("Đang nạp detector và classifier coffee-v2…")
            self.ai = CoffeeAI(
                self.settings["detector"],
                self.settings["classifier"],
                self.settings["detector_conf"],
            )
            self.log_signal.emit(f"AI chạy trên: {self.ai.device}")
            source = self.settings["camera"]
            source = int(source) if str(source).isdigit() else source
            is_file = isinstance(source, str) and Path(source).is_file()
            pending = None
            if is_file:
                self.cap = cv2.VideoCapture(source)
                if not self.cap.isOpened():
                    raise RuntimeError(f"Không mở được video: {source}")
            else:
                self.live = LatestCamera(source, self.cancel)
                self.live.start()
                pending = self.live.take(0, timeout=12)
                if pending is None:
                    return
                self.log_signal.emit(
                    f"Camera: {self.live.backend}; giữ định dạng Camo, đọc ảnh mới nhất."
                )
            if self.cancel.is_set():
                return
            self.camera_status_signal.emit(True)
            self.ready_signal.emit()
            self.log_signal.emit(
                "AI sẵn sàng: xanh/vàng → khối 1; nâu/đen → khối 2; đỏ → cuối."
            )
            sequence = 0
            while not self.cancel.is_set():
                start = time.perf_counter()
                if self.live is not None:
                    result = pending or self.live.take(sequence, timeout=3)
                    pending = None
                    if result is None:
                        break
                    sequence, frame, received = result
                    self.live.check()
                else:
                    ok, frame = self.cap.read()
                    if not ok:
                        self.log_signal.emit("Đã xem hết video.")
                        return
                h, w = frame.shape[:2]
                if w > 960:
                    frame = cv2.resize(
                        frame, (960, round(h * 960 / w)), interpolation=cv2.INTER_AREA
                    )
                annotated = self.process_frame(frame)
                if self.cancel.is_set():
                    break
                self.frame_ready_signal.emit(annotated)
                self.fps_signal.emit(1 / max(time.perf_counter() - start, 0.001))
        except Exception as e:
            if not self.cancel.is_set():
                self.fatal_signal.emit(str(e))
        finally:
            if self.live is not None:
                self.live.close()
            if self.cap is not None:
                self.cap.release()
            self.camera_status_signal.emit(False)

    def process_frame(self, frame):
        h, w = frame.shape[:2]
        gate = h * self.settings["trigger_fraction"]
        detections = self.ai.detect(frame)
        regions = lane_regions(self.settings, w, h)
        lane_of = None
        if regions:
            # Chỉ xét hạt có tâm nằm trong vùng làn đã vẽ; mọi thứ bên ngoài bị bỏ.
            lane_of = lambda b: lane_at(
                ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), regions
            )
            detections = [d for d in detections if lane_of(d[0])]
        tracked = self.tracker.update(
            detections, w, gate, self.settings["direction"], lane_of
        )
        pending = []
        crops = []
        for t, conf in tracked:
            if t.processed:
                continue
            x1, y1, x2, y2 = t.bbox
            crop = frame[
                max(0, int(y1)) : min(h, int(np.ceil(y2))),
                max(0, int(x1)) : min(w, int(np.ceil(x2))),
            ]
            if crop.size:
                pending.append(t)
                crops.append(crop)
        probabilities = self.ai.classify(crops)
        if len(probabilities) != len(pending):
            raise RuntimeError("Classifier thiếu kết quả")
        for t, p in zip(pending, probabilities):
            t.vote(p)
        if self.live is not None:
            self.live.check()
        # Các hạt cùng làn qua vạch trong một frame: hạt đi trước được xếp trước.
        order = lambda item: (
            item[0].lane,
            (-1 if self.settings["direction"] == "down" else 1)
            * (item[0].bbox[1] + item[0].bbox[3]),
        )
        for t, detector_conf in sorted(tracked, key=order):
            if not t.crossed or t.processed:
                continue
            p = t.probabilities if t.probabilities is not None else np.ones(5) / 5
            route, color, confidence = route_from_probabilities(
                p,
                t.observations,
                self.settings["min_observations"],
                self.settings["group_conf"],
                self.settings["group_margin"],
            )
            t.processed = True
            self.sequence += 1
            if not self.cancel.is_set():
                self.item_signal.emit(
                    {
                        "seq": self.sequence,
                        "track_id": t.id,
                        "lane": t.lane,
                        "route": route,
                        "color": color,
                        "confidence": confidence,
                        "probabilities": [float(v) for v in p],
                        "captured": now(),
                    }
                )
        out = frame.copy()
        for t, _ in tracked:
            if t.probabilities is None:
                continue
            route, color, confidence = route_from_probabilities(
                t.probabilities,
                t.observations,
                self.settings["min_observations"],
                self.settings["group_conf"],
                self.settings["group_margin"],
            )
            x1, y1, x2, y2 = [int(v) for v in t.bbox]
            bgr = config.COLOR_BGR[color]
            cv2.rectangle(out, (x1, y1), (x2, y2), bgr, 2)
            cv2.putText(
                out,
                f"L{t.lane} #{t.id} {color} {route} {confidence:.0%}",
                (x1, max(18, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                bgr,
                1,
            )
        draw_guides(out, self.settings)
        return out
