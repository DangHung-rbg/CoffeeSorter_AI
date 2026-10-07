"""Camera-only diagnostic. No AI, serial port, or actuator commands."""
import multiprocessing as mp
import queue
import sys
import time
from pathlib import Path

import cv2
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox,
    QComboBox, QPushButton, QPlainTextEdit,
)


def publish(output, message):
    """Bound memory and discard stale preview frames."""
    try:
        output.put_nowait(message)
        return
    except queue.Full:
        pass
    try:
        output.get_nowait()
    except queue.Empty:
        pass
    try:
        output.put_nowait(message)
    except queue.Full:
        pass


def capture_worker(camera_id, backend, output, stop):
    cap = None
    try:
        cap = cv2.VideoCapture(camera_id, backend)
        if not cap.isOpened():
            raise RuntimeError("Không mở được camera bằng chế độ này.")
        started = time.monotonic()
        total = 0
        while not stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                raise RuntimeError("Camera không trả ảnh / đã mất kết nối.")
            total += 1
            stamp = time.monotonic()
            h, w = frame.shape[:2]
            sample = frame[::8, ::8]
            brightness = float(sample.mean())
            maximum = int(sample.max())
            if w > 960:
                frame = cv2.resize(frame, (960, round(h * 960 / w)))
            publish(output, ("frame", stamp, frame, total / max(stamp-started, .001),
                             w, h, brightness, maximum))
    except Exception as exc:
        publish(output, ("error", str(exc)))
    finally:
        if cap is not None:
            cap.release()


class CameraDiagnostic(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Kiểm tra Camo — chỉ camera, không AI")
        self.resize(1000, 780)
        self.context = mp.get_context("spawn")
        self.process = None
        self.output = None
        self.stop_event = None
        self.log_path = Path(__file__).with_name("ket_qua_camera.txt")
        self.camera = QSpinBox()
        self.camera.setRange(0, 20)
        self.camera.setValue(1)
        self.backend = QComboBox()
        self.backend.addItem("DirectShow", cv2.CAP_DSHOW)
        self.backend.addItem("Media Foundation", cv2.CAP_MSMF)
        self.start_button = QPushButton("Bắt đầu kiểm tra")
        self.stop_button = QPushButton("Dừng")
        self.stop_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_capture)
        self.stop_button.clicked.connect(self.stop_capture)
        controls = QHBoxLayout()
        for widget in (QLabel("Camera ID:"), self.camera, self.backend,
                       self.start_button, self.stop_button):
            controls.addWidget(widget)
        self.preview = QLabel("Giữ Camo Studio có hình. Đóng Coffee Sorter trước khi kiểm tra.")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(640, 360)
        self.preview.setStyleSheet("background: #222; color: white;")
        self.status = QLabel("Chưa chạy. Camera ID mặc định = 1.")
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        self.logs.setMaximumHeight(150)
        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.logs)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.poll)
        self.write_log("Mở công cụ; không nạp AI và không kết nối ESP32.")

    def write_log(self, text):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + text
        self.logs.appendPlainText(line)
        try:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            self.status.setText("Không lưu được nhật ký; có thể chụp màn hình kết quả.")

    def start_capture(self):
        if self.process is not None:
            return
        self.output = self.context.Queue(maxsize=2)
        self.stop_event = self.context.Event()
        self.process = self.context.Process(
            target=capture_worker,
            args=(self.camera.value(), self.backend.currentData(), self.output, self.stop_event),
            daemon=True,
        )
        self.process.start()
        self.started = self.last_frame = time.monotonic()
        self.has_frame = False
        self.last_log = 0
        self.camera.setEnabled(False)
        self.backend.setEnabled(False)
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status.setText("Đang mở camera…")
        self.preview.clear()
        self.write_log(f"BẮT ĐẦU: ID={self.camera.value()}, chế độ={self.backend.currentText()}")
        self.timer.start()

    def poll(self):
        if self.process is None:
            return
        latest = None
        for _ in range(4):
            try:
                message = self.output.get_nowait()
            except queue.Empty:
                break
            if message[0] == "error":
                self.fail(message[1])
                return
            latest = message
        if latest is not None:
            _, stamp, frame, fps, w, h, brightness, maximum = latest
            self.last_frame = stamp
            self.has_frame = True
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                           QImage.Format.Format_RGB888).copy()
            self.preview.setPixmap(QPixmap.fromImage(image).scaled(
                self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation))
            note = " — ẢNH ĐEN: hãy hướng điện thoại vào chỗ sáng" if maximum <= 2 else ""
            text = f"ID {self.camera.value()} | {self.backend.currentText()} | {w}×{h} | FPS đọc: {fps:.1f} | Độ sáng: {brightness:.1f}/255{note}"
            self.status.setText(text)
            if time.monotonic() - self.last_log >= 1:
                self.last_log = time.monotonic()
                self.write_log(text)
        timeout = 5 if self.has_frame else 15
        if time.monotonic() - self.last_frame > timeout:
            self.fail("Không có ảnh mới; hãy Dừng rồi thử chế độ còn lại.")
        elif not self.process.is_alive() and latest is None and time.monotonic()-self.started > 2:
            self.fail("Tiến trình camera đã kết thúc; hãy thử chế độ còn lại.")

    def fail(self, message):
        self.write_log("LỖI: " + message)
        self.stop_capture()
        self.status.setText(message)

    def stop_capture(self):
        self.timer.stop()
        if self.process is not None:
            self.stop_event.set()
            self.process.join(.3)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(1)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(1)
            self.process.close()
            self.output.close()
            self.output.cancel_join_thread()
            self.process = None
            self.write_log("DỪNG kiểm tra.")
        self.camera.setEnabled(True)
        self.backend.setEnabled(True)
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)

    def closeEvent(self, event):
        self.stop_capture()
        event.accept()


if __name__ == "__main__":
    mp.freeze_support()
    app = QApplication(sys.argv)
    window = CameraDiagnostic()
    window.show()
    sys.exit(app.exec())
