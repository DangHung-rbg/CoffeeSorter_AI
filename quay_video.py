"""Ghi lại đúng khung hình app nhận từ camera (Camo) để làm dữ liệu train. Không AI, không ESP32."""

import collections
import csv
import hashlib
import json
import queue
import shutil
import statistics
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import config

EMPTY_GROUP = "bang-tai-trong"
GROUPS = (
    (EMPTY_GROUP, "Băng tải trống"),
    ("chua-chin", "Chưa chín"),
    ("chin", "Chín"),
    ("kho", "Khô"),
    ("khong-chac", "Không chắc (để riêng)"),
    ("kiem-tra-chua-chin", "KIỂM TRA: chưa chín (túi kiểm tra)"),
    ("kiem-tra-chin", "KIỂM TRA: chín (túi kiểm tra)"),
    ("kiem-tra-kho", "KIỂM TRA: khô (túi kiểm tra)"),
)
DEFAULT_ROOT = config.BASE_DIR.parent / "belt-videos"
JPEG_QUALITY = 95
NOMINAL_FPS = 30.0
# File AVI của OpenCV hỏng và làm sập chương trình khi vượt 4 GiB, nên cắt sang phần mới sớm hơn nhiều.
PART_BYTES = 1_500_000_000
MIN_FREE_START = 10 * 2**30
MIN_FREE_RUNNING = 2**30
SUFFIXES = (".avi", ".csv", ".json")


def safe_name(text):
    """Tên thư mục/file chỉ gồm chữ không dấu, số, gạch; OpenCV trên Windows không ghi được đường dẫn có dấu."""
    cleaned = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in text.strip())
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    if not cleaned:
        raise ValueError("Tên buổi quay phải có ít nhất một chữ không dấu hoặc số")
    return cleaned


def clip_stem(root, session, group, started):
    if group not in dict(GROUPS):
        raise ValueError(f"Nhóm không hợp lệ: {group}")
    return Path(root) / safe_name(session) / f"{group}_{started:%Y%m%d-%H%M%S}"


def unique_stem(stem):
    """Hai clip bắt đầu trong cùng một giây vẫn có tên khác nhau; không bao giờ đụng file đã có."""
    candidate, number = Path(stem), 1
    while any(Path(f"{candidate}{suffix}").exists() for suffix in SUFFIXES):
        number += 1
        candidate = Path(f"{stem}-{number}")
    return candidate


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def save_summary(path, summary):
    temp = Path(f"{path}.tmp")
    temp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def update_summary(path, **fields):
    summary = json.loads(Path(path).read_text(encoding="utf-8"))
    summary.update(fields)
    save_summary(path, summary)
    return summary


def add_hash(json_path):
    """Chạy ở luồng riêng: tính mã kiểm tra của file video rồi ghi thêm vào .json."""
    try:
        update_summary(json_path, sha256=sha256_file(Path(json_path).with_suffix(".avi")))
    except (OSError, ValueError) as exc:
        try:
            update_summary(json_path, sha256_error=str(exc))
        except (OSError, ValueError):
            pass


def unfinished_clips(folder):
    """Clip mà chương trình bị tắt giữa lúc ghi: .json còn trạng thái 'recording'."""
    found = []
    for path in sorted(Path(folder).glob("*.json")):
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("status") == "recording":
                found.append(path.with_suffix(".avi").name)
        except (OSError, ValueError):
            found.append(path.name)
    return found


def warnings_for(summary):
    """Những điều cần sửa trước khi quay tiếp; rỗng nghĩa là clip dùng được."""
    notes = []
    frames = summary["frames"]
    ended = summary.get("ended_by")
    if ended not in ("stop", "rollover"):
        reason = {
            "camera_error": "camera mất hình",
            "window_closed": "cửa sổ bị đóng",
            "disk_full": "ổ đĩa gần đầy",
        }.get(ended, str(ended))
        notes.append(f"Clip bị cắt giữa chừng ({reason}); số hạt đã nhập không còn đúng, hãy quay lại nhóm này.")
    if summary.get("stored_frames") != frames:
        notes.append(
            f"FILE VIDEO HỎNG: chỉ lưu được {summary.get('stored_frames')}/{frames} khung; kiểm tra ổ đĩa và quay lại clip này."
        )
    if frames < 30 and ended != "rollover":
        notes.append("Clip quá ngắn (dưới 30 khung hình).")
    missing = summary.get("estimated_missing_frames", 0)
    if missing > max(1, frames // 100) or summary.get("longest_gap_ms", 0) > 200:
        notes.append(
            f"Mất khoảng {missing} khung hình (khoảng trống dài nhất {summary.get('longest_gap_ms', 0):.0f} ms); "
            "đóng bớt chương trình khác, kiểm tra Camo và cáp USB."
        )
    if summary.get("longest_identical_run", 0) >= 3:
        notes.append(
            f"Hình đứng yên {summary['longest_identical_run']} khung liên tiếp (Camo treo hoặc điện thoại khóa màn hình)."
        )
    if summary["fps_measured"] and summary["fps_measured"] < 25:
        notes.append(f"Camera chỉ đưa {summary['fps_measured']} khung/giây; kiểm tra Camo và cáp USB.")
    if summary["brightness_mean"] < 60:
        notes.append("Ảnh tối; thêm đèn hoặc tăng phơi sáng rồi khóa lại.")
    if summary["clipped_share_max"] > 0.05:
        notes.append("Có vùng cháy sáng lớn; giảm phơi sáng hoặc che nguồn sáng chiếu thẳng.")
    if summary["brightness_max"] - summary["brightness_min"] > 12:
        notes.append("Độ sáng thay đổi nhiều trong clip; phơi sáng chưa được khóa hoặc đèn thay đổi.")
    if summary.get("backend") == "DirectShow":
        notes.append("Camera đang chạy bằng DirectShow, khác đường app dùng; đóng app Coffee Sorter và Camo rồi mở lại.")
    return notes


class ClipWriter:
    """Một phần clip = .avi (MJPEG) + .csv (thời điểm từng khung) + .json (thông tin). Không bao giờ ghi đè."""

    def __init__(self, stem, size, info):
        self.paths = {suffix: Path(f"{stem}{suffix}") for suffix in SUFFIXES}
        existing = [str(p) for p in self.paths.values() if p.exists()]
        if existing:
            raise FileExistsError(f"Đã có file, không ghi đè: {existing[0]}")
        self.paths[".avi"].parent.mkdir(parents=True, exist_ok=True)
        self.size = tuple(size)
        self.info = dict(info)
        self.video = cv2.VideoWriter(
            str(self.paths[".avi"]),
            cv2.CAP_OPENCV_MJPEG,
            cv2.VideoWriter_fourcc(*"MJPG"),
            NOMINAL_FPS,
            self.size,
        )
        if not self.video.isOpened():
            raise RuntimeError(f"Không tạo được file video: {self.paths['.avi']}")
        self.video.set(cv2.VIDEOWRITER_PROP_QUALITY, JPEG_QUALITY)
        try:
            self.csv_file = open(self.paths[".csv"], "w", newline="", encoding="utf-8")
            self.rows = csv.writer(self.csv_file)
            self.rows.writerow(["frame", "seconds", "brightness", "clipped_share"])
            # Ghi thông tin ngay từ đầu: chương trình có bị tắt đột ngột thì nhóm và số hạt vẫn còn.
            save_summary(self.paths[".json"], self._header(status="recording"))
        except Exception:
            self.video.release()
            raise
        self.frames = 0
        self.bytes = 0
        self.first = None
        self.last = None
        self.gaps = []
        self.brightness = []
        self.clipped = []
        self.previous = None
        self.identical = 0
        self.run = 0
        self.longest_run = 0

    def _header(self, **extra):
        summary = dict(self.info)
        summary.update(file=self.paths[".avi"].name, width=self.size[0], height=self.size[1], **extra)
        return summary

    def write(self, frame, stamp):
        h, w = frame.shape[:2]
        if (w, h) != self.size:
            raise RuntimeError("Camera đổi độ phân giải giữa clip; clip bị dừng.")
        if self.first is None:
            self.first = stamp
        else:
            self.gaps.append(stamp - self.last)
        self.last = stamp
        sample = frame[::8, ::8]
        if self.previous is not None and np.array_equal(sample, self.previous):
            self.identical += 1
            self.run += 1
            self.longest_run = max(self.longest_run, self.run + 1)
        else:
            self.run = 0
        self.previous = sample.copy()
        brightness = float(sample.mean())
        clipped = float((sample.max(axis=2) >= 250).mean())
        self.video.write(frame)
        self.rows.writerow([self.frames, f"{stamp - self.first:.6f}", f"{brightness:.2f}", f"{clipped:.4f}"])
        self.frames += 1
        self.brightness.append(brightness)
        self.clipped.append(clipped)
        if self.frames % 30 == 0:
            self.csv_file.flush()
            self.bytes = self.paths[".avi"].stat().st_size

    def close(self, ended_by, error=None):
        try:
            self.video.release()
        finally:
            self.csv_file.close()
        check = cv2.VideoCapture(str(self.paths[".avi"]))
        stored = int(check.get(cv2.CAP_PROP_FRAME_COUNT)) if check.isOpened() else 0
        check.release()
        duration = (self.last - self.first) if self.frames > 1 else 0.0
        period = statistics.median(self.gaps) if self.gaps else 0.0
        # Khung bị mất nằm ở phía camera/Camo; chỉ thấy được qua khoảng trống giữa hai khung liên tiếp.
        missing = sum(round(gap / period) - 1 for gap in self.gaps if period > 0 and gap > 1.6 * period)
        summary = self._header(
            status="complete",
            ended_by=ended_by,
            error=error,
            frames=self.frames,
            stored_frames=stored,
            bytes=self.paths[".avi"].stat().st_size,
            seconds=round(duration, 3),
            fps_measured=round((self.frames - 1) / duration, 2) if duration > 0 else 0.0,
            frame_period_ms=round(period * 1000, 2),
            longest_gap_ms=round(max(self.gaps, default=0.0) * 1000, 1),
            estimated_missing_frames=int(missing),
            identical_frames=self.identical,
            longest_identical_run=self.longest_run,
            brightness_mean=round(sum(self.brightness) / max(len(self.brightness), 1), 2),
            brightness_min=round(min(self.brightness, default=0.0), 2),
            brightness_max=round(max(self.brightness, default=0.0), 2),
            clipped_share_max=round(max(self.clipped, default=0.0), 4),
            codec="MJPEG",
            jpeg_quality=JPEG_QUALITY,
            avi_header_fps=NOMINAL_FPS,
            sha256=None,
        )
        summary["warnings"] = warnings_for(summary)
        save_summary(self.paths[".json"], summary)
        return summary


class Recorder(threading.Thread):
    """Một luồng đọc camera; đang ghi thì khung nào đọc được cũng được lưu. Mỗi yêu cầu đều có trả lời."""

    def __init__(self, source, factory=None, part_bytes=None):
        super().__init__(name="coffee-recorder", daemon=True)
        self.source = source
        self.factory = factory or cv2.VideoCapture
        self.part_bytes = part_bytes or PART_BYTES
        self.preview = queue.Queue(maxsize=2)  # khung xem trước: đầy thì bỏ
        self.events = queue.SimpleQueue()  # started / part / saved / rejected / idle / error / closed: không được mất
        self.requests = queue.SimpleQueue()
        self.stop_event = threading.Event()
        self.writer = None
        self.base_stem = None
        self.hashers = []

    def start_clip(self, stem, info):
        self.requests.put(("start", stem, info))

    def stop_clip(self):
        self.requests.put(("stop",))

    def close(self):
        self.stop_event.set()

    def _open(self):
        if isinstance(self.source, int) and sys.platform == "win32":
            # Cùng thứ tự với app: Media Foundation trước, DirectShow sau.
            options = (((self.source, cv2.CAP_MSMF), "Media Foundation"), ((self.source, cv2.CAP_DSHOW), "DirectShow"))
        else:
            options = (((self.source,), "mặc định"),)
        for args, backend in options:
            cap = self.factory(*args)
            if cap.isOpened():
                ok, frame = cap.read()
                if ok and frame is not None:
                    return cap, frame, backend
            cap.release()
        raise RuntimeError(f"Không mở được camera {self.source}. Kiểm tra Camera ID, Camo và cáp USB.")

    def _finish(self, ended_by, error=None, event="saved"):
        if self.writer is None:
            return
        writer, self.writer = self.writer, None
        summary = writer.close(ended_by, error)
        hasher = threading.Thread(target=add_hash, args=(writer.paths[".json"],), daemon=True)
        hasher.start()
        self.hashers.append(hasher)
        self.events.put((event, summary, str(writer.paths[".json"])))

    def _handle_requests(self, frame, backend):
        while True:
            try:
                request = self.requests.get_nowait()
            except queue.Empty:
                return
            if request[0] == "start":
                if self.writer is not None:
                    self.events.put(("rejected", "Đang ghi một clip khác; bấm DỪNG GHI trước."))
                    continue
                h, w = frame.shape[:2]
                try:
                    self.base_stem = unique_stem(request[1])
                    info = dict(request[2], clip=self.base_stem.name, part=1, backend=backend)
                    self.writer = ClipWriter(self.base_stem, (w, h), info)
                    self.events.put(("started", str(self.writer.paths[".avi"])))
                except Exception as exc:
                    self.events.put(("rejected", str(exc)))
            elif self.writer is not None:
                self._finish("stop")
            else:
                self.events.put(("idle",))

    def _rollover(self):
        info = dict(self.writer.info, part=self.writer.info["part"] + 1)
        # Mở phần mới trước rồi mới đóng phần cũ: nếu không mở được thì phần cũ vẫn được đóng kèm lý do lỗi.
        following = ClipWriter(unique_stem(f"{self.base_stem}_p{info['part']:02d}"), self.writer.size, info)
        self._finish("rollover", event="part")
        self.writer = following

    def run(self):
        cap = None
        failure = None
        ended_by = "window_closed"
        try:
            cap, frame, backend = self._open()
            stamp = time.perf_counter()
            h, w = frame.shape[:2]
            self.events.put(("opened", backend, w, h))
            recent = collections.deque(maxlen=30)
            while not self.stop_event.is_set():
                self._handle_requests(frame, backend)
                if self.writer is not None:
                    self.writer.write(frame, stamp)
                    if self.writer.bytes > self.part_bytes:
                        self._rollover()
                    elif self.writer.frames % 150 == 0:
                        free = shutil.disk_usage(self.writer.paths[".avi"].parent).free
                        if free < MIN_FREE_RUNNING:
                            self._finish("disk_full", "Ổ đĩa còn dưới 1 GB nên clip đã tự dừng.")
                recent.append(stamp)
                fps = (len(recent) - 1) / (recent[-1] - recent[0]) if len(recent) > 1 and recent[-1] > recent[0] else 0.0
                h, w = frame.shape[:2]
                try:
                    self.preview.put_nowait(
                        (
                            frame if w <= 960 else cv2.resize(frame, (960, round(h * 960 / w))),
                            w,
                            h,
                            fps,
                            float(frame[::8, ::8].mean()),
                            (self.writer.frames, self.writer.bytes) if self.writer is not None else None,
                        )
                    )
                except queue.Full:
                    pass
                ok, frame = cap.read()
                stamp = time.perf_counter()
                if not ok or frame is None:
                    raise RuntimeError("Camera không trả ảnh / đã mất kết nối.")
        except Exception as exc:
            failure = str(exc)
            ended_by = "camera_error"
        finally:
            try:
                self._finish(ended_by, failure)
            except Exception as exc:
                failure = f"{failure or ''} Không đóng được clip: {exc}".strip()
            if cap is not None:
                cap.release()
            for hasher in self.hashers:
                hasher.join()
            # Báo lỗi sau khi clip đã đóng xong, để cửa sổ không bỏ quên luồng đang lưu file.
            if failure:
                self.events.put(("error", failure))
            self.events.put(("closed",))


class RecorderWindow(QWidget):
    def __init__(self, factory=None):
        super().__init__()
        self.setWindowTitle("Coffee Sorter · Quay video dữ liệu")
        self.resize(1100, 860)
        self.factory = factory
        self.recorder = None
        self.retired = []  # luồng cũ còn đang đóng file
        self.opened = False
        self.recording = False
        self.waiting = False  # đã gửi yêu cầu, chờ luồng camera trả lời
        self.clip_jsons = []
        self.clip_info = None
        self.count_pending = False
        self.clip_started = 0.0
        self.last_frame = 0.0
        self.stalled = False
        self.camera_text = ""
        self.announced = set()
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.camera = QLineEdit(self._saved_camera())
        form.addRow("Camera ID (cùng số với ô Camera trong app):", self.camera)
        row = QHBoxLayout()
        self.root = QLineEdit(str(DEFAULT_ROOT))
        self.browse = QPushButton("Chọn thư mục")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.root)
        row.addWidget(self.browse)
        form.addRow("Thư mục lưu (không dấu):", row)
        self.session = QLineEdit(f"{datetime.now():%Y-%m-%d}-buoi1")
        self.session.textChanged.connect(self._show_folder)
        form.addRow("Tên buổi quay (chữ không dấu, số, gạch):", self.session)
        self.folder = QLabel()
        form.addRow("Thư mục của buổi:", self.folder)
        self.group = QComboBox()
        self.group.addItem("— chọn nhóm cho clip sắp ghi —", "")
        for slug, label in GROUPS:
            self.group.addItem(label, slug)
        form.addRow("Nhóm hạt trong clip:", self.group)
        self.count_in = QSpinBox()
        self.count_in.setRange(0, 999)
        form.addRow("Số hạt thả vào:", self.count_in)
        self.belt_speed = QLineEdit()
        form.addRow("Tốc độ băng tải (nấc chỉnh, nếu có):", self.belt_speed)
        self.note = QLineEdit()
        form.addRow("Ghi chú cho clip này:", self.note)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.open_btn = QPushButton("MỞ CAMERA")
        self.open_btn.clicked.connect(self.open_camera)
        self.start_btn = QPushButton("BẮT ĐẦU GHI")
        self.start_btn.clicked.connect(self.start_clip)
        self.stop_btn = QPushButton("DỪNG GHI")
        self.stop_btn.clicked.connect(self.stop_clip)
        for button in (self.open_btn, self.start_btn, self.stop_btn):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        after = QHBoxLayout()
        self.count_out = QSpinBox()
        self.count_out.setRange(-1, 999)
        self.count_out.setSpecialValueText("chưa nhập")
        self.count_out.setValue(-1)
        self.save_count = QPushButton("LƯU SỐ HẠT NHẶT LẠI")
        self.save_count.clicked.connect(self.save_count_out)
        self.skip_count = QPushButton("KHÔNG ĐẾM ĐƯỢC")
        self.skip_count.clicked.connect(self.skip_count_out)
        after.addWidget(QLabel("Số hạt nhặt lại ở cuối băng tải:"))
        after.addWidget(self.count_out)
        after.addWidget(self.save_count)
        after.addWidget(self.skip_count)
        layout.addLayout(after)
        self.status = QLabel("Chưa mở camera.")
        layout.addWidget(self.status)
        self.view = QLabel()
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumHeight(400)
        layout.addWidget(self.view, 1)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setMaximumHeight(170)
        layout.addWidget(self.log)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(30)
        self._show_folder()
        self._buttons()

    def _saved_camera(self):
        try:
            return str(json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))["camera"])
        except (OSError, ValueError, KeyError):
            return str(config.DEFAULTS["camera"])

    def _app_settings(self):
        try:
            saved = json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return {key: saved.get(key) for key in ("lanes", "trigger_fraction", "direction")}

    def _show_folder(self):
        try:
            self.folder.setText(str(Path(self.root.text().strip()) / safe_name(self.session.text())))
        except ValueError:
            self.folder.setText("(chưa có tên buổi hợp lệ)")

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu video", self.root.text())
        if path:
            self.root.setText(path)
            self._show_folder()

    def _buttons(self):
        busy = self.recording or self.waiting
        self.open_btn.setEnabled(self.recorder is None)
        self.start_btn.setEnabled(self.opened and not busy)
        self.stop_btn.setEnabled(self.recording and not self.waiting)
        self.save_count.setEnabled(self.count_pending and not busy)
        self.skip_count.setEnabled(self.count_pending and not busy)
        self.count_out.setEnabled(self.count_pending and not busy)
        for field in (self.root, self.browse, self.session, self.group, self.count_in, self.note, self.belt_speed):
            field.setEnabled(not busy)
        self.camera.setEnabled(self.recorder is None)

    def say(self, text):
        self.log.appendPlainText(f"{datetime.now():%H:%M:%S} {text}")

    def open_camera(self):
        self.camera_text = self.camera.text().strip()
        source = int(self.camera_text) if self.camera_text.isdigit() else self.camera_text
        self.recorder = Recorder(source, self.factory)
        self.recorder.start()
        self.last_frame = time.monotonic()
        self.stalled = False
        self.status.setText("Đang mở camera…")
        self.say(f"Đang mở camera {source}…")
        self._buttons()

    def start_clip(self):
        root = self.root.text().strip()
        group = self.group.currentData()
        if not group:
            self.say("Chọn nhóm hạt cho clip sắp ghi.")
            return
        if not root or not root.isascii():
            self.say("Thư mục lưu chỉ được dùng chữ không dấu, ví dụ D:\\Project\\belt-videos.")
            return
        try:
            stem = clip_stem(root, self.session.text(), group, datetime.now())
        except ValueError as exc:
            self.say(str(exc))
            return
        if len(str(stem)) > 200:
            self.say("Đường dẫn quá dài; chọn thư mục lưu ngắn hơn.")
            return
        if group != EMPTY_GROUP and self.count_in.value() == 0:
            self.say("Nhập số hạt thả vào trước khi ghi (băng tải trống thì chọn nhóm 'Băng tải trống').")
            return
        if group == EMPTY_GROUP and self.count_in.value() != 0:
            self.say("Nhóm 'Băng tải trống' thì số hạt thả vào phải là 0; kiểm tra lại nhóm.")
            return
        if self.count_pending:
            self.say("Clip trước chưa có số hạt nhặt lại: nhập rồi bấm LƯU, hoặc bấm KHÔNG ĐẾM ĐƯỢC.")
            return
        try:
            Path(root).mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(root).free
        except OSError as exc:
            self.say(f"Không dùng được thư mục lưu: {exc}")
            return
        if free < MIN_FREE_START:
            self.say(f"Ổ đĩa chỉ còn {free / 2**30:.1f} GB; cần ít nhất 10 GB trống để quay.")
            return
        for name in unfinished_clips(stem.parent) if stem.parent.exists() else []:
            if name in self.announced:
                continue
            self.announced.add(name)
            self.say(f"LƯU Ý: {name} chưa được đóng đúng cách (chương trình bị tắt giữa chừng); hãy quay lại nhóm đó.")
        empty = sorted(stem.parent.glob(f"{EMPTY_GROUP}_*.avi")) if stem.parent.exists() else []
        if group != EMPTY_GROUP and not empty:
            self.say("LƯU Ý: buổi này chưa có clip 'Băng tải trống'. Nên quay nó trước các clip có hạt.")
        self.clip_info = {
            "session": safe_name(self.session.text()),
            "group": group,
            "group_label": self.group.currentText(),
            "count_in": self.count_in.value(),
            "count_out": None,
            "note": self.note.text().strip(),
            "belt_speed": self.belt_speed.text().strip(),
            "camera": self.camera_text,
            "empty_belt_clip": empty[-1].name if empty else None,
            "app_settings": self._app_settings(),
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "opencv": cv2.__version__,
            "tool": "quay_video.py",
        }
        self.clip_jsons = []
        self.waiting = True
        self._buttons()
        self.recorder.start_clip(stem, self.clip_info)

    def stop_clip(self):
        self.waiting = True
        self._buttons()
        self.recorder.stop_clip()
        self.say("Đang đóng clip…")

    def _write_count(self, value, text):
        try:
            for path in self.clip_jsons:
                update_summary(path, count_out=value, count_out_note=text)
        except (OSError, ValueError) as exc:
            self.say(f"LỖI: không lưu được số hạt vào {Path(self.clip_jsons[-1]).name}: {exc}")
            return False
        self.count_pending = False
        self.count_out.setValue(-1)
        self.save_count.setText("LƯU SỐ HẠT NHẶT LẠI")
        self._buttons()
        return True

    def save_count_out(self):
        value = self.count_out.value()
        if value < 0:
            self.say("Nhập số hạt nhặt lại trước khi bấm LƯU.")
            return
        name = Path(self.clip_jsons[-1]).name
        if self._write_count(value, ""):
            self.say(f"Đã lưu số hạt nhặt lại = {value} vào {name}.")
            if value != self.clip_info["count_in"]:
                self.say(f"LƯU Ý: thả {self.clip_info['count_in']} hạt nhưng nhặt lại {value}; ghi chú lý do nếu biết.")

    def skip_count_out(self):
        if self._write_count(None, "không đếm được"):
            self.say("Đã ghi nhận: không đếm được số hạt nhặt lại của clip vừa rồi.")

    def _show_frame(self, message):
        frame, w, h, fps, brightness, writing = message
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], 3 * rgb.shape[1], QImage.Format.Format_RGB888)
        self.view.setPixmap(
            QPixmap.fromImage(image.copy()).scaled(
                self.view.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        base = f"{w}×{h} | {fps:.1f} khung/giây | độ sáng {brightness:.0f}/255"
        if writing is not None and self.clip_info is not None:
            elapsed = int(time.monotonic() - self.clip_started)
            self.status.setStyleSheet("color:#b00020;font-weight:bold;")
            self.status.setText(
                f"{base} | ĐANG GHI [{self.clip_info['group_label']} – {self.clip_info['count_in']} hạt] "
                f"{elapsed // 60:02d}:{elapsed % 60:02d}, {writing[0]} khung, {writing[1] / 1e6:.0f} MB"
            )
        else:
            self.status.setStyleSheet("")
            self.status.setText(f"{base} | chỉ xem, chưa ghi")

    def _on_saved(self, summary, json_path, final):
        self.clip_jsons.append(json_path)
        self.say(
            f"Đã lưu {summary['file']}: {summary['frames']} khung, {summary['seconds']} giây, "
            f"{summary['fps_measured']} khung/giây, {summary['width']}×{summary['height']}."
        )
        for note in summary["warnings"]:
            self.say(f"CẦN SỬA: {note}")
        if not final:
            return
        self.recording = False
        self.waiting = False
        if summary["group"] != EMPTY_GROUP:
            self.count_pending = True
            self.save_count.setText(f"LƯU SỐ HẠT NHẶT LẠI cho {summary['clip']}")
            if not summary["warnings"]:
                self.say("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU.")
        elif not summary["warnings"]:
            self.say("Clip băng tải trống đạt các kiểm tra cơ bản.")
        # Xóa các ô đã nhập để nhóm và số hạt của clip này không dính sang clip sau.
        self.group.setCurrentIndex(0)
        self.count_in.setValue(0)
        self.note.clear()
        self._buttons()

    def _handle(self, recorder, event):
        current = recorder is self.recorder
        kind = event[0]
        if kind == "closed":
            if recorder in self.retired:
                self.retired.remove(recorder)
            return
        if not current:
            # Luồng cũ chỉ được báo tin; không được đổi trạng thái của clip đang ghi.
            if kind in ("saved", "part"):
                self.say(f"(camera trước) đã lưu {event[1]['file']}.")
            elif kind == "error":
                self.say(f"(camera trước) {event[1]}")
            return
        if kind == "opened":
            self.opened = True
            self.say(f"Camera: {event[1]}, {event[2]}×{event[3]}.")
            if event[1] == "DirectShow":
                self.say("CẦN SỬA: camera đang chạy bằng DirectShow, khác đường app dùng; đóng app Coffee Sorter rồi mở lại.")
        elif kind == "started":
            self.recording = True
            self.waiting = False
            self.clip_started = time.monotonic()
            self.say(f"Bắt đầu ghi: {event[1]}")
        elif kind == "part":
            self._on_saved(event[1], event[2], final=False)
        elif kind == "saved":
            self._on_saved(event[1], event[2], final=True)
        elif kind == "rejected":
            self.waiting = False
            self.say(f"Không bắt đầu ghi được: {event[1]}")
        elif kind == "idle":
            self.waiting = False
            self.say("Không có clip nào đang ghi.")
        elif kind == "error":
            self.say(f"LỖI: {event[1]}")
            self.status.setStyleSheet("")
            self.status.setText("Camera đã dừng. Bấm MỞ CAMERA để mở lại.")
            self.retired.append(recorder)
            self.recorder = None
            self.opened = False
            self.recording = False
            self.waiting = False
        self._buttons()

    def poll(self):
        for recorder in [self.recorder, *self.retired]:
            if recorder is None:
                continue
            while True:
                try:
                    event = recorder.events.get_nowait()
                except queue.Empty:
                    break
                self._handle(recorder, event)
        if self.recorder is None:
            return
        latest = None
        while True:
            try:
                latest = self.recorder.preview.get_nowait()
            except queue.Empty:
                break
        now = time.monotonic()
        if latest is not None:
            self.last_frame = now
            self.stalled = False
            self._show_frame(latest)
        elif self.opened and now - self.last_frame > 2 and not self.stalled:
            self.stalled = True
            self.status.setStyleSheet("color:#b00020;font-weight:bold;")
            self.status.setText("KHÔNG CÓ HÌNH MỚI từ camera trong 2 giây. Kiểm tra Camo và cáp USB.")
            self.say("LỖI: camera không đưa hình mới. Nếu đang ghi, clip này sẽ thiếu hình; hãy quay lại.")

    def confirm_close(self):
        answer = QMessageBox.question(self, "Đang ghi", "Đang ghi một clip. Dừng ghi và đóng chương trình?")
        return answer == QMessageBox.StandardButton.Yes

    def closeEvent(self, event):
        if self.recording and not self.confirm_close():
            event.ignore()
            return
        threads = [t for t in [self.recorder, *self.retired] if t is not None]
        for thread in threads:
            thread.close()
        for thread in threads:
            thread.join(timeout=120)
        event.accept()


def main():
    app = QApplication(sys.argv)
    window = RecorderWindow()

    def report(kind, value, trace):
        # Không để một lỗi trong giao diện làm chương trình tắt ngang khi đang ghi.
        text = "".join(traceback.format_exception(kind, value, trace))
        try:
            (config.DATA_DIR / "quay_video_loi.txt").write_text(text, encoding="utf-8")
        except OSError:
            pass
        window.say(f"LỖI CHƯƠNG TRÌNH: {value}. Chi tiết đã lưu vào data\\quay_video_loi.txt.")

    sys.excepthook = report
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
