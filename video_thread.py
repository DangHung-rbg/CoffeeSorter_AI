"""Camera + AI hai model; mỗi hạt qua vạch chỉ phát một quyết định."""

import sys, threading, time
from pathlib import Path
import cv2
import numpy as np
from PyQt6.QtCore import QThread, pyqtSignal
from ai_engine import CoffeeAI
from pipeline import FramePipeline, draw_guides, fit_width, orient


def file_time(stamp, previous):
    """Giờ của một khung đọc từ file video: dấu thời gian của file nếu nó tăng, không thì khung trước + 1/30 giây."""
    if previous is None:
        return max(stamp, 0.0)
    return stamp if stamp > previous else previous + 1 / 30


def camera_preview(frame, settings):
    """Draw only lane guides on a fresh camera image, never stale AI boxes."""
    out = fit_width(frame).copy()
    draw_guides(out, settings)
    return out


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
        self.stamp = 0.0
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
            # Giờ khung tới nơi cho tracker: perf_counter mịn tới dưới micro giây. time.monotonic trên Windows với
            # Python 3.11 chỉ nhảy từng nấc 15,6 ms, hai khung liền nhau có thể mang cùng một giờ.
            self.stamp = time.perf_counter()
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
                    return self.sequence, self.frame, self.stamp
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

    def __init__(self, settings, parent=None, shadow=None):
        """shadow: decisions_shadow.ShadowRuntime của phiên, hoặc None (mặc định: y như trước). Nó chỉ được chép crop
        và nhận bản sao của các lệnh ITEM đã phát; không gì của nó chảy ngược về lệnh hay ESP32."""
        super().__init__(parent)
        self.settings = dict(settings)
        self.cancel = threading.Event()
        self.pipeline = None
        self.cap = None
        self.live = None
        self.shadow = shadow

    def stop(self):
        self.cancel.set()

    def preview_frame(self, after):
        if self.live is None or self.cancel.is_set():
            return None
        result = self.live.snapshot(after)
        if result is None:
            return None
        seq, frame, received = result
        frame = orient(frame, self.settings.get("rotation", 0))
        return seq, camera_preview(frame, self.settings), received

    def run(self):
        try:
            self.log_signal.emit("Đang nạp detector và classifier…")
            self.ai = CoffeeAI(
                self.settings["detector"],
                self.settings["classifier"],
                self.settings["detector_conf"],
            )
            self.log_signal.emit(f"AI chạy trên: {self.ai.device}")
            # Classifier 5 màu, 3 nhóm hay 4 nhóm: với 3 hoặc 4 nhóm, app chỉ biết nhóm của hạt, không biết màu.
            note = getattr(self.ai, "classifier_note", None)
            if isinstance(note, str) and note:
                self.log_signal.emit(note)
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
                "AI sẵn sàng: chưa chín → khối 1; không đạt + vật khác → khối 2; chín → cuối băng."
            )
            sequence = 0
            when = None
            index = -1
            while not self.cancel.is_set():
                start = time.perf_counter()
                if self.live is not None:
                    result = pending or self.live.take(sequence, timeout=3)
                    pending = None
                    if result is None:
                        break
                    # when: giờ khung này tới nơi; sequence: số thứ tự của nó trong dòng khung của camera (khung bị
                    # bỏ vì máy bận vẫn được đếm). Tracker tính thời gian trôi qua từ hai số đó, nên khung bị bỏ
                    # hay khung tới muộn không làm lạc vết.
                    sequence, frame, when = result
                    index = sequence
                    self.live.check()
                    frame = orient(frame, self.settings.get("rotation", 0))
                else:
                    ok, frame = self.cap.read()
                    if not ok:
                        self.log_signal.emit("Đã xem hết video.")
                        return
                    when = file_time(self.cap.get(cv2.CAP_PROP_POS_MSEC) / 1000, when)
                    index += 1
                annotated = self.process_frame(frame, when, index)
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
            if self.shadow is not None:
                # Không chờ: một luồng nền đợi các câu trả lời còn lại rồi ghi tổng kết (kế hoạch mục 5.3).
                try:
                    self.shadow.finish_in_background()
                except Exception:  # noqa: BLE001 - shadow không bao giờ được làm hỏng việc dừng phiên
                    pass
            self.camera_status_signal.emit(False)

    def process_frame(self, frame, when=None, index=None):
        """Xử lý một khung hình bằng đường xử lý dùng chung và phát các quyết định của nó.

        when: giờ khung hình tới nơi (giây, chỉ tăng); index: số thứ tự của khung trong dòng khung của camera hay
        của file. Không đưa thì đường xử lý coi mỗi khung cách nhau 1/30 giây.
        """
        if self.pipeline is None:
            observer = self.shadow.observer if self.shadow is not None else None
            self.pipeline = FramePipeline(self.settings, self.ai, observer=observer)
            if self.pipeline.rejected_settings:
                self.log_signal.emit(
                    "Cấu hình tracker có giá trị không dùng được, đã thay bằng mặc định: "
                    + ", ".join(self.pipeline.rejected_settings)
                )
        annotated, events = self.pipeline.process(
            frame, health=self.live.check if self.live is not None else None, when=when, index=index
        )
        emitted = []
        for event in events:
            if not self.cancel.is_set():
                self.item_signal.emit(event)
                emitted.append(event)
        if self.shadow is not None:
            # Mọi khung, kể cả khi không có lệnh (để dọn bộ đệm của vết hết hạn), và chỉ các lệnh ĐÃ phát: lệnh của
            # khung mà phiên đang dừng không có ITEM, nên cũng không có job. observe_events tự chép sâu và nuốt lỗi.
            from decisions_shadow.observer import observe_events

            observe_events(self.shadow.observer, emitted, self.pipeline.tracker, index, when)
        return annotated
