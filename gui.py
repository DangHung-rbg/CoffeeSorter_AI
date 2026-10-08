"""Giám sát, cấu hình hai khối và lịch sử phiên phân loại cà phê."""

import copy, json, time
from pathlib import Path
import cv2
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QMainWindow,
    QWidget,
    QTabWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QGroupBox,
    QFormLayout,
    QLineEdit,
    QHeaderView,
    QFileDialog,
    QMessageBox,
    QSpinBox,
    QDoubleSpinBox,
    QComboBox,
    QCheckBox,
    QScrollArea,
    QDialog,
)
import config
from storage import Store
from pipeline import orient
from video_thread import VideoAIThread
from serial_manager import SerialManager


class LaneDialog(QDialog):
    """Bấm 4 góc cho mỗi làn trên một ảnh camera; trả về toạ độ 0–1."""

    def __init__(self, frame, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Vẽ vùng từng làn (ROI)")
        h, w = frame.shape[:2]
        scale = min(1100 / w, 760 / h, 1)
        self.image = cv2.resize(frame, (round(w * scale), round(h * scale)))
        self.lanes = []
        self.current = []
        layout = QVBoxLayout(self)
        self.hint = QLabel()
        layout.addWidget(self.hint)
        self.view = QLabel()
        self.view.setFixedSize(self.image.shape[1], self.image.shape[0])
        self.view.mousePressEvent = self._click
        layout.addWidget(self.view)
        row = QHBoxLayout()
        undo = QPushButton("Bỏ điểm vừa bấm")
        undo.clicked.connect(self._undo)
        self.done_btn = QPushButton("XONG")
        self.done_btn.clicked.connect(self.accept)
        cancel = QPushButton("Hủy")
        cancel.clicked.connect(self.reject)
        for button in (undo, self.done_btn, cancel):
            row.addWidget(button)
        layout.addLayout(row)
        self._render()

    def _click(self, event):
        if len(self.lanes) >= config.NUM_LANES:
            return
        h, w = self.image.shape[:2]
        self.current.append((event.position().x() / w, event.position().y() / h))
        if len(self.current) == 4:
            self.lanes.append(self.current)
            self.current = []
        self._render()

    def _undo(self):
        if not self.current and self.lanes:
            self.current = self.lanes.pop()
        if self.current:
            self.current.pop()
        self._render()

    def _render(self):
        out = self.image.copy()
        h, w = out.shape[:2]
        pixel = lambda p: (round(p[0] * w), round(p[1] * h))
        for number, lane in enumerate(self.lanes, 1):
            points = [pixel(p) for p in lane]
            for a, b in zip(points, points[1:] + points[:1]):
                cv2.line(out, a, b, (255, 200, 0), 2)
            cv2.putText(
                out,
                f"L{number}",
                points[0],
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (255, 200, 0),
                2,
            )
        for a, b in zip(self.current, self.current[1:]):
            cv2.line(out, pixel(a), pixel(b), (0, 160, 255), 2)
        for p in self.current:
            cv2.circle(out, pixel(p), 5, (0, 160, 255), -1)
        rgb = cv2.cvtColor(out, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        self.view.setPixmap(QPixmap.fromImage(image.copy()))
        self.done_btn.setEnabled(bool(self.lanes) and not self.current)
        self.hint.setText(
            f"Làn {len(self.lanes) + 1}: bấm lần lượt 4 góc của làn, đi vòng theo mép vách "
            f"(đã bấm {len(self.current)}/4). Vẽ làn 1 trước, từ trái sang phải. "
            f"Đã xong {len(self.lanes)} làn."
        )


class MainWindow(QMainWindow):
    def __init__(self, db_path=None):
        super().__init__()
        self.setWindowTitle("Coffee Sorter · AI & quản lý hạt")
        self.resize(1280, 850)
        self.store = Store(db_path or config.DB_PATH)
        self.settings = copy.deepcopy(config.DEFAULTS)
        if config.SETTINGS_PATH.exists():
            try:
                self.settings.update(
                    json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))
                )
            except (ValueError, OSError):
                pass
        # Thư mục app có thể được chép sang máy khác: đường dẫn model đã lưu không còn
        # tồn tại thì dùng lại model đi kèm trong thư mục models.
        for key in ("detector", "classifier"):
            if not Path(str(self.settings.get(key) or "")).is_file():
                self.settings[key] = config.DEFAULTS[key]
        self.video_thread = None
        self.serial_thread = None
        self.session_id = None
        self.stopping = False
        self.end_status = "STOPPED"
        self.closing = False
        self._preview_sequence = 0
        self._view_count = 0
        self._view_started = time.monotonic()
        self._build_ui()
        self._load_fields()
        self._buttons(False)
        self.refresh_history()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._finish_stop)
        self.timer.start(100)
        self.view_timer = QTimer(self)
        self.view_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.view_timer.timeout.connect(self._poll_camera_preview)
        self.view_timer.setInterval(33)

    def _build_ui(self):
        self.setStyleSheet(
            """QMainWindow,QWidget {background:#f5f7fb;color:#17243b;font-size:13px;}
        QGroupBox {background:white;border:1px solid #dce3ee;border-radius:8px;margin-top:14px;padding:12px;}
        QGroupBox::title {subcontrol-origin:margin;left:14px;font-weight:bold;}
        QPushButton {background:#e4ebf6;border:1px solid #cbd7e8;border-radius:5px;padding:9px;}
        QPushButton:disabled {color:#95a1b4;}
        QLineEdit,QSpinBox,QDoubleSpinBox,QComboBox {background:white;border:1px solid #cbd7e8;padding:6px;}
        QTableWidget,QTextEdit {background:white;border:1px solid #dce3ee;}
        QHeaderView::section {background:#eaf0f8;padding:8px;border:0;font-weight:bold;}
        QTabBar::tab {padding:12px 18px;}"""
        )
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._operation(), "Giám sát")
        self.tabs.addTab(self._configuration(), "Cấu hình")
        self.tabs.addTab(self._history(), "Lịch sử & xuất dữ liệu")

    def _operation(self):
        widget = QWidget()
        root = QVBoxLayout(widget)
        title = QLabel("KHỐI 1: XANH/VÀNG   →   KHỐI 2: HẠT LOẠI   →   CUỐI: HẠT CHÍN")
        title.setStyleSheet(
            "font-size:17px;font-weight:bold;padding:12px;color:#164c80;"
        )
        root.addWidget(title)
        row = QHBoxLayout()
        self.batch = QLineEdit()
        self.batch.setPlaceholderText("Tên phiên / lô cà phê")
        row.addWidget(self.batch)
        self.preview = QCheckBox("Chỉ xem AI (không điều khiển ESP32)")
        row.addWidget(self.preview)
        root.addLayout(row)
        body = QHBoxLayout()
        left = QVBoxLayout()
        right = QVBoxLayout()
        view_controls = QHBoxLayout()
        view_controls.addWidget(QLabel("Hiển thị:"))
        self.display_mode = QComboBox()
        self.display_mode.addItems([
            "Camera trực tiếp (không khung AI)",
            "Ảnh AI (có khung nhận diện)",
        ])
        self.display_mode.setToolTip(
            "AI vẫn phân loại và đếm trong cả hai chế độ. Camera trực tiếp hiển thị "
            "ảnh mới độc lập với AI; chọn Ảnh AI để xem khung và nhãn nhận diện."
        )
        self.display_mode.currentIndexChanged.connect(self._display_changed)
        view_controls.addWidget(self.display_mode, 1)
        self.view_fps_label = QLabel("FPS hiển thị: —")
        view_controls.addWidget(self.view_fps_label)
        left.addLayout(view_controls)
        self.video_label = QLabel("Chọn camera và bấm BẮT ĐẦU")
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setMinimumSize(620, 350)
        self.video_label.setStyleSheet(
            "background:#10213b;color:white;border-radius:8px;"
        )
        left.addWidget(self.video_label, 1)
        controls = QHBoxLayout()
        self.start_btn = QPushButton("BẮT ĐẦU")
        self.start_btn.setStyleSheet("background:#167649;color:white;font-weight:bold;")
        self.stop_btn = QPushButton("DỪNG & LƯU PHIÊN")
        self.estop_btn = QPushButton("NGẮT SOLENOID")
        self.estop_btn.setStyleSheet("background:#bb3333;color:white;font-weight:bold;")
        self.start_btn.clicked.connect(self.start_system)
        self.stop_btn.clicked.connect(self.stop_system)
        self.estop_btn.clicked.connect(self.trigger_estop)
        self.stop_btn.setEnabled(False)
        self.estop_btn.setEnabled(False)
        for b in (self.start_btn, self.stop_btn, self.estop_btn):
            controls.addWidget(b)
        left.addLayout(controls)
        self.camera_label = QLabel("Camera: chưa chạy")
        self.serial_label = QLabel("ESP32: chưa chạy")
        self.fps_label = QLabel("FPS: —")
        statuses = QHBoxLayout()
        for label in (self.camera_label, self.serial_label, self.fps_label):
            statuses.addWidget(label)
        left.addLayout(statuses)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(130)
        left.addWidget(self.log_view)
        self.summary = QLabel("Chưa có phiên chạy")
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size:17px;font-weight:bold;padding:10px;")
        right.addWidget(self.summary)
        self.stats_table = self._table(
            ["Xanh/vàng", "Hạt loại¹", "Chín", "Chưa chắc¹", "Tổng"], 4
        )
        self.stats_table.setVerticalHeaderLabels([f"Làn {i}" for i in range(1, 5)])
        self.stats_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.stats_table.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.stats_table, 1)
        note = QLabel(
            "Đếm theo AI tại vạch camera.\n¹ Hạt loại gồm nâu/đen và hạt chưa chắc; hạt chưa chắc cũng được tách ở khối 2.\n\nMỗi lần BẮT ĐẦU tạo một phiên mới. Các phiên cũ vẫn được lưu.\n\nCamera phải nhìn 4 làn trước khối 1. Làm trống băng trước khi chạy lại sau lỗi/mất kết nối."
        )
        note.setWordWrap(True)
        right.addWidget(note)
        body.addLayout(left, 3)
        body.addLayout(right, 2)
        root.addLayout(body, 1)
        return widget

    def _configuration(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.config_box = QGroupBox("Camera & AI coffee-v2")
        form = QFormLayout(self.config_box)
        self.camera = QLineEdit()
        form.addRow("Camera ID hoặc đường dẫn video/URL:", self.camera)
        self.detector = QLineEdit()
        self.classifier = QLineEdit()
        for label, field in [
            ("Detector YOLO11n (.onnx):", self.detector),
            ("Classifier EfficientNet (.onnx):", self.classifier),
        ]:
            row = QHBoxLayout()
            row.addWidget(field)
            button = QPushButton("Chọn file")
            button.clicked.connect(lambda checked=False, f=field: self.browse_model(f))
            row.addWidget(button)
            form.addRow(label, row)
        self.gate = QDoubleSpinBox()
        self.gate.setRange(5, 95)
        self.gate.setSuffix(" %")
        form.addRow("Vạch camera (% chiều cao ảnh):", self.gate)
        self.rotation = QComboBox()
        for label, degrees in (
            ("Không xoay", 0),
            ("Xoay 90° theo chiều kim đồng hồ", 90),
            ("Xoay 180°", 180),
            ("Xoay 90° ngược chiều kim đồng hồ", 270),
        ):
            self.rotation.addItem(label, degrees)
        form.addRow("Xoay hình camera (để băng tải chạy dọc ảnh):", self.rotation)
        self.direction = QComboBox()
        self.direction.addItems(["Từ trên xuống", "Từ dưới lên"])
        form.addRow("Chiều hạt trong ảnh:", self.direction)
        self.conf = QDoubleSpinBox()
        self.conf.setRange(0.5, 0.99)
        self.conf.setSingleStep(0.05)
        form.addRow("Ngưỡng chắc chắn nhóm:", self.conf)
        # Tracker v2 là mặc định; v1 là cách cũ, giữ lại để quay về ngay khi cần.
        self.tracker = QComboBox()
        for label, value in (
            ("v2 – ghép theo thời gian và tốc độ của hạt (mặc định)", "v2"),
            ("v1 – cách cũ (ghép theo khoảng cách pixel, khóa theo làn)", "v1"),
        ):
            self.tracker.addItem(label, value)
        form.addRow("Cách theo vết hạt (tracker):", self.tracker)
        row = QHBoxLayout()
        self.lane_status = QLabel()
        draw = QPushButton("Vẽ vùng làn")
        draw.clicked.connect(self.draw_lanes)
        clear = QPushButton("Xóa vùng làn")
        clear.clicked.connect(lambda: self._set_lanes([]))
        for item in (self.lane_status, draw, clear):
            row.addWidget(item)
        form.addRow("Vùng xét hạt (ROI theo làn):", row)
        layout.addWidget(self.config_box)
        self.hardware_box = QGroupBox("ESP32: 4 làn × 2 khối")
        hw = QFormLayout(self.hardware_box)
        self.port = QLineEdit()
        self.baud = QSpinBox()
        self.baud.setRange(9600, 921600)
        self.baud.setValue(115200)
        hw.addRow("Cổng COM (Windows) / ttyUSB (Linux):", self.port)
        hw.addRow("Baudrate (firmware đi kèm 115200):", self.baud)
        self.timings = self._table(
            [
                "Vị trí",
                "OUT cảm biến",
                "GPIO MOSFET",
                "Chờ (ms)",
                "Đánh (ms)",
                "Nghỉ (ms)",
            ],
            8,
        )
        self.timing_inputs = []
        for i in range(8):
            self.timings.setItem(i, 0, QTableWidgetItem(f"Khối {1+i//4} · làn {1+i%4}"))
            self.timings.setItem(i, 1, QTableWidgetItem(str(config.SENSOR_PINS[i])))
            self.timings.setItem(i, 2, QTableWidgetItem(str(config.MOSFET_PINS[i])))
            cells = []
            for j in range(3):
                spin = QSpinBox()
                spin.setRange(1 if j == 1 else 0, 3000 if j == 1 else 30000)
                self.timings.setCellWidget(i, j + 3, spin)
                cells.append(spin)
            self.timing_inputs.append(cells)
        self.timings.setMinimumHeight(350)
        hw.addRow(self.timings)
        layout.addWidget(self.hardware_box)
        self.apply_btn = QPushButton("LƯU CẤU HÌNH")
        self.apply_btn.clicked.connect(self.apply_config)
        layout.addWidget(self.apply_btn)
        tip = QLabel(
            "CHỜ tính từ lúc cảm biến đúng khối phát hiện hạt. Đánh sớm → tăng CHỜ; đánh trễ → giảm CHỜ.\nHạt nâu/đen được gom vào hạt loại; model hiện chưa nhận diện riêng mọi dạng hư hỏng."
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch()
        scroll.setWidget(widget)
        return scroll

    def _history(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Tìm tên phiên hoặc ngày (YYYY-MM-DD)")
        self.search.textChanged.connect(self.refresh_history)
        refresh = QPushButton("Làm mới")
        refresh.clicked.connect(self.refresh_history)
        export = QPushButton("Xuất CSV phiên đã chọn")
        export.clicked.connect(self.export_selected)
        row.addWidget(self.search)
        row.addWidget(refresh)
        row.addWidget(export)
        layout.addLayout(row)
        self.history = self._table(
            [
                "ID",
                "Tên phiên",
                "Bắt đầu",
                "Chế độ",
                "Xanh/vàng",
                "Hạt loại",
                "Chín",
                "Chưa chắc",
                "Tổng",
                "Trạng thái",
            ],
            0,
        )
        self.history.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.history.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.history.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.history.itemSelectionChanged.connect(self.show_history_detail)
        layout.addWidget(self.history, 1)
        self.detail = QLabel("Chọn một phiên để xem số lượng từng làn.")
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        path = QLabel(f"Dữ liệu được lưu tự động: {self.store.path}")
        path.setWordWrap(True)
        layout.addWidget(path)
        return widget

    def _table(self, headers, rows):
        table = QTableWidget(rows, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        return table

    def _load_fields(self):
        s = self.settings
        self.camera.setText(str(s["camera"]))
        self.detector.setText(s["detector"])
        self.classifier.setText(s["classifier"])
        self.port.setText(s["port"])
        self.baud.setValue(s["baud"])
        self.preview.setChecked(s["preview"])
        self.gate.setValue(s["trigger_fraction"] * 100)
        self.conf.setValue(s["group_conf"])
        self.direction.setCurrentIndex(0 if s["direction"] == "down" else 1)
        self.rotation.setCurrentIndex(max(0, self.rotation.findData(s.get("rotation", 0))))
        # Giá trị lạ trong file cấu hình (không phải "v1") được coi là v2, đúng như đường xử lý.
        self.tracker.setCurrentIndex(max(0, self.tracker.findData(s.get("tracker", config.DEFAULTS["tracker"]))))
        self._set_lanes(s.get("lanes") or [])
        timings = s.get("timings", config.DEFAULTS["timings"])
        if not isinstance(timings, list) or len(timings) != 8:
            timings = config.DEFAULTS["timings"]
        for cells, values in zip(self.timing_inputs, timings):
            for c, v in zip(cells, values):
                c.setValue(int(v))

    def apply_config(self):
        if self.session_id is not None:
            return False
        s = copy.deepcopy(self.settings)
        if self.lanes and self.rotation.currentData() != s.get("rotation", 0) and self.lanes == (s.get("lanes") or []):
            # Vùng làn được vẽ trên hình ở hướng xoay cũ; đổi hướng xoay thì chúng không còn đúng chỗ.
            self._set_lanes([])
            self.append_log("Đã đổi hướng xoay hình nên vùng làn cũ bị xóa; hãy vẽ lại vùng làn.")
        s.update(
            camera=self.camera.text().strip(),
            detector=self.detector.text().strip(),
            classifier=self.classifier.text().strip(),
            port=self.port.text().strip(),
            baud=self.baud.value(),
            preview=self.preview.isChecked(),
            trigger_fraction=self.gate.value() / 100,
            direction="down" if self.direction.currentIndex() == 0 else "up",
            rotation=self.rotation.currentData(),
            tracker=self.tracker.currentData(),
            group_conf=self.conf.value(),
            lanes=self.lanes,
            timings=[[c.value() for c in cells] for cells in self.timing_inputs],
        )
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            temp = config.SETTINGS_PATH.with_suffix(".tmp")
            temp.write_text(
                json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            temp.replace(config.SETTINGS_PATH)
            self.settings = s
            self.append_log("Đã lưu cấu hình.")
            return True
        except OSError as e:
            QMessageBox.critical(self, "Không lưu được cấu hình", str(e))
            return False

    def _set_lanes(self, lanes):
        self.lanes = lanes
        self.lane_status.setText(
            f"Đã vẽ {len(lanes)} làn; hạt ngoài vùng bị bỏ qua. Bấm LƯU CẤU HÌNH để áp dụng."
            if lanes
            else "Chưa vẽ: chia đều ảnh thành 4 cột và xét cả khung hình."
        )

    def draw_lanes(self):
        if self.session_id is not None:
            QMessageBox.information(
                self, "Đang chạy", "Hãy DỪNG phiên trước khi vẽ vùng làn."
            )
            return
        source = self.camera.text().strip()
        source = int(source) if source.isdigit() else source
        cap = (
            cv2.VideoCapture(source, cv2.CAP_MSMF)
            if isinstance(source, int)
            else cv2.VideoCapture(source)
        )
        ok, frame = cap.read()
        cap.release()
        if ok and frame is not None and isinstance(source, int):
            frame = orient(frame, self.rotation.currentData())
        if not ok or frame is None:
            QMessageBox.critical(
                self, "Không lấy được ảnh", f"Không đọc được ảnh từ camera/video: {source}"
            )
            return
        dialog = LaneDialog(frame, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._set_lanes(dialog.lanes)

    def browse_model(self, field):
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn model ONNX", "", "ONNX (*.onnx)"
        )
        if path:
            field.setText(path)

    def start_system(self):
        if self.session_id is not None:
            return
        if not self.apply_config():
            return
        if not self.settings["preview"] and Path(self.settings["camera"]).is_file():
            QMessageBox.warning(
                self, "Chọn nguồn camera", "Video lưu sẵn chỉ dùng trong chế độ xem AI."
            )
            return
        for key in ("detector", "classifier"):
            if not Path(self.settings[key]).is_file():
                QMessageBox.warning(
                    self, "Thiếu model", f"Không tìm thấy {self.settings[key]}"
                )
                return
        try:
            self.session_id = self.store.start_session(
                self.batch.text().strip(),
                "PREVIEW" if self.settings["preview"] else "HARDWARE",
                self.settings,
            )
        except Exception as e:
            QMessageBox.critical(self, "Không lưu được phiên", str(e))
            return
        self.stopping = False
        self.end_status = "STOPPED"
        self._buttons(True)
        self._update_stats()
        self.video_thread = VideoAIThread(self.settings)
        self._preview_sequence = 0
        self._reset_view_fps()
        is_file = Path(self.settings["camera"]).is_file()
        self.display_mode.setEnabled(not is_file)
        if is_file:
            self.display_mode.setCurrentIndex(1)
        self._connect_worker(
            self.video_thread, self.video_thread.frame_ready_signal, self.on_frame_ready
        )
        self._connect_worker(
            self.video_thread, self.video_thread.item_signal, self.on_item
        )
        self._connect_worker(
            self.video_thread, self.video_thread.log_signal, self.append_log
        )
        self._connect_worker(
            self.video_thread, self.video_thread.fatal_signal, self.on_fault
        )
        self._connect_worker(
            self.video_thread,
            self.video_thread.camera_status_signal,
            lambda ok: self.camera_label.setText(
                "Camera: có hình" if ok else "Camera: không có hình"
            ),
        )
        self._connect_worker(
            self.video_thread, self.video_thread.finished, self._video_finished
        )
        self._connect_worker(
            self.video_thread,
            self.video_thread.fps_signal,
            lambda fps: self.fps_label.setText(f"FPS AI: {fps:.1f}"),
        )
        if not self.settings["preview"]:
            self.serial_thread = SerialManager(self.settings)
            self._connect_worker(
                self.serial_thread, self.serial_thread.fatal_signal, self.on_fault
            )
            self._connect_worker(
                self.serial_thread, self.serial_thread.log_signal, self.append_log
            )
            self._connect_worker(
                self.serial_thread,
                self.serial_thread.status_signal,
                self.on_serial_status,
            )
            self._connect_worker(
                self.serial_thread, self.serial_thread.response_signal, self.on_response
            )
            self._connect_worker(
                self.serial_thread, self.serial_thread.delivery_signal, self.on_delivery
            )
            self._connect_worker(
                self.video_thread, self.video_thread.ready_signal, self._start_serial
            )
            self.serial_label.setText("ESP32: chờ camera & AI")
        else:
            self.serial_label.setText("Chế độ xem AI · không gửi lệnh")
        self.video_thread.start()
        self.view_timer.start()
        self.append_log(f"Bắt đầu phiên #{self.session_id}.")

    def _connect_worker(self, worker, signal, callback):
        # Phản hồi đến muộn từ phiên trước không được ghi vào phiên mới.
        def forward(*args):
            if worker is self.video_thread or worker is self.serial_thread:
                callback(*args)

        signal.connect(forward)

    def _video_finished(self):
        if self.session_id is not None and not self.stopping:
            self._stop("STOPPED")

    def _start_serial(self):
        if not self.stopping and self.serial_thread is not None:
            self.serial_thread.start()

    def _buttons(self, running):
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.estop_btn.setEnabled(running and not self.settings["preview"])
        self.config_box.setEnabled(not running)
        self.hardware_box.setEnabled(not running)
        self.apply_btn.setEnabled(not running)
        self.preview.setEnabled(not running)
        self.batch.setEnabled(not running)

    def stop_system(self):
        self._stop("STOPPED")

    def trigger_estop(self):
        self._stop("ESTOP")

    def _stop(self, status):
        if self.session_id is None:
            return
        self.stopping = True
        self.view_timer.stop()
        if status in ("ERROR", "ESTOP") or self.end_status == "STOPPED":
            self.end_status = status
        self.stop_btn.setEnabled(False)
        self.estop_btn.setEnabled(False)
        if self.serial_thread is not None:
            self.serial_thread.stop()
        if self.video_thread is not None:
            self.video_thread.stop()

    def _finish_stop(self):
        if not self.stopping:
            return
        if any(
            t is not None and t.isRunning()
            for t in (self.video_thread, self.serial_thread)
        ):
            return
        if self.session_id is not None:
            try:
                self.store.end_session(self.session_id, self.end_status)
            except Exception as e:
                self.append_log("Lỗi kết thúc phiên: " + str(e))
        self.append_log(
            "Đã dừng và lưu phiên. Động cơ cấp trực tiếp phải dừng bằng công tắc riêng."
        )
        self.session_id = None
        for worker in (self.video_thread, self.serial_thread):
            if worker is not None:
                worker.deleteLater()
        self.video_thread = None
        self.serial_thread = None
        self.stopping = False
        self.display_mode.setEnabled(True)
        self._buttons(False)
        self.refresh_history()
        if self.closing:
            self.close()

    def on_fault(self, message):
        self.append_log("LỖI: " + message)
        self._stop("ERROR")

    def on_serial_status(self, status):
        self.serial_label.setText(
            "ESP32: SẴN SÀNG · có thể cấp hạt"
            if status == "READY"
            else "ESP32: " + status
        )

    def on_item(self, event):
        if self.session_id is None or self.stopping:
            return
        try:
            hardware = not self.settings["preview"]
            if not self.store.add_item(self.session_id, event, hardware):
                return
            self._update_stats()
            if hardware:
                if self.serial_thread is None or not self.serial_thread.armed:
                    raise RuntimeError(
                        "Hạt qua vạch trước khi ESP32 sẵn sàng. Làm trống băng và chạy lại."
                    )
                self.serial_thread.queue_item(event)
        except Exception as e:
            self.on_fault(str(e))

    def on_response(self, message):
        if self.session_id is None:
            return
        if message == "<PONG>" or message.startswith("<ACK_CFG:"):
            return
        try:
            self.store.hardware_event(self.session_id, message)
        except Exception as e:
            self.on_fault("Không lưu được phản hồi ESP32: " + str(e))
        self.append_log(message)

    def on_delivery(self, seq, status):
        if self.session_id is None:
            return
        try:
            self.store.delivered(self.session_id, seq, status)
        except Exception as e:
            self.on_fault("Không lưu được trạng thái lệnh: " + str(e))

    def _update_stats(self):
        stats = self.store.stats(self.session_id)
        totals = {r: sum(l[r] for l in stats.values()) for r in "UDRX"}
        for lane, row in stats.items():
            values = [
                row["U"],
                row["D"] + row["X"],
                row["R"],
                row["X"],
                sum(row.values()),
            ]
            for c, value in enumerate(values):
                self.stats_table.setItem(lane - 1, c, QTableWidgetItem(str(value)))
        total = sum(totals.values())
        pct = lambda n: f"{n/total:.1%}" if total else "0%"
        self.summary.setText(
            f"Tổng: {total}\nXanh/vàng: {totals['U']} ({pct(totals['U'])})\nHạt loại: {totals['D']+totals['X']} ({pct(totals['D']+totals['X'])})\nChín: {totals['R']} ({pct(totals['R'])})\nChưa chắc: {totals['X']}"
        )

    def on_frame_ready(self, frame):
        if self.stopping:
            return
        if (self.display_mode.currentIndex() == 0 and self.video_thread is not None
                and self.video_thread.live is not None):
            return
        self._show_frame(frame)

    def _display_changed(self, *args):
        self._preview_sequence = 0
        self._reset_view_fps()

    def _reset_view_fps(self):
        self._view_count = 0
        self._view_started = time.monotonic()
        self.view_fps_label.setText("FPS hiển thị: —")

    def _poll_camera_preview(self):
        if (self.stopping or self.session_id is None or self.video_thread is None
                or self.display_mode.currentIndex() != 0):
            return
        result = self.video_thread.preview_frame(self._preview_sequence)
        if result is None:
            return
        seq, frame, received = result
        self._preview_sequence = seq
        self._show_frame(frame)

    def _show_frame(self, frame):
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, _ = rgb.shape
        image = QImage(
            rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888
        ).copy()
        self.video_label.setPixmap(
            QPixmap.fromImage(image).scaled(
                self.video_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
        )
        self._view_count += 1
        elapsed = time.monotonic() - self._view_started
        if elapsed >= 1:
            self.view_fps_label.setText(f"FPS hiển thị: {self._view_count / elapsed:.1f}")
            self._view_started = time.monotonic()
            self._view_count = 0

    def append_log(self, message):
        self.log_view.append(message)
        self.log_view.document().setMaximumBlockCount(config.LOG_MAX_LINES)

    def refresh_history(self, *args):
        rows = self.store.sessions(
            self.search.text() if hasattr(self, "search") else ""
        )
        self.history.setRowCount(len(rows))
        for r, row in enumerate(rows):
            values = [
                row["id"],
                row["name"],
                row["started"],
                {"PREVIEW": "Xem AI", "HARDWARE": "Chạy máy"}.get(
                    row["mode"], row["mode"]
                ),
                row["unripe"],
                row["rejected"] + row["uncertain"],
                row["ripe"],
                row["uncertain"],
                row["total"],
                {
                    "RUNNING": "Đang chạy",
                    "STOPPED": "Đã dừng",
                    "ERROR": "Có lỗi",
                    "ESTOP": "Ngắt solenoid",
                    "INTERRUPTED": "Gián đoạn",
                }.get(row["status"], row["status"]),
            ]
            for c, value in enumerate(values):
                self.history.setItem(r, c, QTableWidgetItem(str(value)))

    def selected_session(self):
        r = self.history.currentRow()
        return (
            int(self.history.item(r, 0).text())
            if r >= 0 and self.history.item(r, 0)
            else None
        )

    def show_history_detail(self):
        session = self.selected_session()
        if session is None:
            return
        stats = self.store.stats(session)
        self.detail.setText(
            " | ".join(
                f"Làn {lane}: xanh/vàng {row['U']}, loại {row['D']+row['X']}, chín {row['R']}"
                for lane, row in stats.items()
            )
        )

    def export_selected(self):
        session = self.selected_session()
        if session is None:
            QMessageBox.information(
                self, "Chọn phiên", "Chọn một phiên trong bảng trước."
            )
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất dữ liệu", f"coffee_session_{session}.csv", "CSV (*.csv)"
        )
        if not path:
            return
        try:
            count = self.store.export_csv(session, path)
            QMessageBox.information(
                self, "Đã xuất", f"Đã xuất {count} hạt. CSV có trạng thái lệnh ESP32."
            )
            return
        except Exception as e:
            QMessageBox.critical(self, "Không xuất được", str(e))

    def closeEvent(self, event):
        if self.session_id is not None:
            self.closing = True
            self._stop("STOPPED")
            event.ignore()
        else:
            self.timer.stop()
            self.view_timer.stop()
            self.store.close()
            event.accept()
