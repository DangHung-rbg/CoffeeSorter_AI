"""Giám sát, cấu hình hai khối và lịch sử phiên phân loại cà phê."""

import copy, json, time
from pathlib import Path
import cv2
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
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


# Bốn cột đếm trên màn hình, theo thứ tự thùng dọc băng: chưa chín (khối 1 đánh); không đạt và vật khác (khối 2 đánh
# chung một thùng); chín (chạy tới cuối băng). Cột "Không đạt" cộng nhóm D (không đạt) và X (AI chưa chắc): chủ máy tính
# quả AI không nhận diện được là không đạt. Cột "Vật khác" (V) giữ riêng theo yêu cầu của chủ máy (30/10/2026).
SHOWN_COLUMNS = (
    (config.GROUP_LABELS["U"], ("U",)),
    (config.GROUP_LABELS["D"], ("D", "X")),
    (config.GROUP_LABELS["V"], ("V",)),
    (config.GROUP_LABELS["R"], ("R",)),
)
SHOWN_LABELS = tuple(label for label, _ in SHOWN_COLUMNS)


def shown_counts(row):
    """Năm nhóm đã lưu (U, R, D, V, X) → năm số trên màn hình của máy ba ngả (kế hoạch 'D' của firmware 3 làn), theo
    thứ tự thùng dọc băng (SHOWN_COLUMNS): chưa chín (khối 1 đánh), không đạt = D + X và vật khác (khối 2 đánh), chín
    (chạy tới cuối băng), rồi tổng.

    Dữ liệu đã lưu vẫn giữ riêng D và X (file CSV, cột route). Nhóm không có trong `row` (phiên cũ, trước khi có nhóm V)
    được đếm là 0.
    """
    counts = [sum(row.get(route, 0) for route in routes) for _, routes in SHOWN_COLUMNS]
    return counts + [sum(counts)]


# Chữ trên màn hình viết theo kế hoạch 'D' của firmware 3 làn (chủ máy chốt ngày 30/10/2026: "chạy tới cuối băng là hạt
# chín, khối 1 là chưa chín, khối 2 là không đạt"; chiều cùng ngày: ba nhóm chín, chưa chín, không đạt như cũ, thêm cột
# vật khác): khối 1 đánh chưa chín, khối 2 đánh không đạt (kể cả chưa chắc) và vật khác, quả chín chạy tới cuối băng. Bản đổi sang kế hoạch 'R' ngày 29/10/2026 chưa từng
# được nạp vào bo. ESP32 có thể vẫn chạy kế hoạch khác (SORT_PLAN = 'T' hoặc 'R'): khi app nhận ra điều đó, tiêu đề và
# chú thích đổi sang bản cảnh báo bên dưới, nói bằng chữ bo đó đang làm gì. Chỉ báo, không bao giờ dừng phiên.
SCREEN_PLAN = "D"
PLAN_TITLE = "KHỐI 1: CHƯA CHÍN → KHỐI 2: KHÔNG ĐẠT + VẬT KHÁC → CUỐI BĂNG: CHÍN"
PLAN_TITLE_STYLE = "font-size:17px;font-weight:bold;padding:12px;color:#164c80;"
PLAN_NOTE = (
    "Chín = quả đỏ tươi đến đỏ sẫm; chưa chín = quả xanh đến vàng; không đạt = mọi quả còn lại (nâu, đen/khô, hư) "
    "và quả AI chưa chắc; vật khác = vật không phải quả cà phê. Quả chín không bị đánh, chạy tới cuối băng. Khối 2 "
    "đánh không đạt và vật khác vào chung một thùng; bảng đếm tách riêng cột vật khác. Cột “Vật khác” chỉ có số khi "
    "classifier có nhóm vật khác (classifier 4 nhóm).\n"
    "KHÔNG đưa tay vào băng khi phiên đang chạy: vật đi qua cảm biến khối 2 mà không có lệnh của AI cũng bị đánh; ở "
    "khối 1 nó có thể lấy lệnh của một hạt chưa chín đang chờ."
)
# Kế hoạch khác 'D' mà bo có thể đang chạy: "T" = khối 2 đánh tất cả (firmware 3 làn từ 09/10 tới 23/10/2026);
# "R" = khối 2 chỉ đánh hạt chín (bản 29/10/2026, chưa nạp).
OTHER_PLAN_TITLE = {
    "T": "ESP32 CHẠY KẾ HOẠCH T:  KHỐI 2 ĐÁNH HẾT  →  QUẢ CHÍN RƠI CHUNG THÙNG VỚI KHÔNG ĐẠT, VẬT KHÁC",
    "R": "ESP32 CHẠY KẾ HOẠCH R:  KHỐI 2 CHỈ ĐÁNH QUẢ CHÍN  →  KHÔNG ĐẠT VÀ VẬT KHÁC CHẠY TỚI CUỐI BĂNG",
}
OTHER_PLAN_TITLE_STYLE = "font-size:17px;font-weight:bold;padding:12px;color:white;background:#bb3333;"
OTHER_PLAN_NOTE = {
    "T": (
        "ESP32 ĐANG CHẠY KẾ HOẠCH T: khối 2 đánh mọi hạt tới cảm biến của nó, kể cả hạt chín; cuối băng không có "
        "hạt nào. Cột “Chín” là số AI đếm, không phải số hạt ở cuối băng."
    ),
    "R": (
        "ESP32 ĐANG CHẠY KẾ HOẠCH R: khối 2 chỉ đánh hạt chín; không đạt và vật khác chạy tới cuối băng. "
        "Thùng khối 2 và thùng cuối băng bị đổi chỗ so với chữ trên màn hình."
    ),
}
OTHER_PLAN_LOG = {
    "T": (
        "CẢNH BÁO: ESP32 đang chạy KẾ HOẠCH T ({why}): khối 2 đánh MỌI hạt, quả chín rơi chung thùng với không đạt "
        "và vật khác. Muốn quả chín chạy tới cuối băng: dừng phiên rồi nạp firmware 3 làn mới (SORT_PLAN = 'D')."
    ),
    "R": (
        "CẢNH BÁO: ESP32 đang chạy KẾ HOẠCH R ({why}): khối 2 CHỈ đánh quả chín; không đạt và vật khác chạy tới "
        "cuối băng. Muốn khối 2 đánh không đạt và vật khác: dừng phiên rồi nạp firmware 3 làn mới (SORT_PLAN = 'D')."
    ),
}
# Firmware 3 làn từ 09/10/2026 in dòng <INFO:3LAN:...> NGAY SAU dòng <ARMED:...> của mỗi phiên mới. Bo không in dòng đó
# mang firmware cũ hơn: khối 2 của nó đánh lệnh D và X (không đạt, vật khác) như kế hoạch 'D', nhưng app không kiểm
# được. (Từ 23/10/2026 app chỉ nói chuyện với firmware COFFEE3, bản nào cũng in dòng đó; phần này chỉ để phòng hờ.)
PLAN_UNNAMED_LOG = (
    "CHÚ Ý: ESP32 không tự báo kế hoạch (không có dòng <INFO:3LAN:...> ngay sau <ARMED:...>): bo này mang firmware "
    "cũ hơn bản 09/10/2026. Firmware cũ cũng cho khối 2 đánh không đạt và vật khác, nhưng app chưa kiểm được. "
    "Nên dừng phiên rồi nạp firmware 3 làn mới (SORT_PLAN = 'D')."
)
NOTE_HEAD = "Đếm theo AI tại vạch camera.\n"
NOTE_TAIL = (
    "\n\nMỗi lần BẮT ĐẦU tạo một phiên mới. Các phiên cũ vẫn được lưu.\n\nCamera phải nhìn 3 làn trước khối 1. "
    "Làm trống băng trước khi chạy lại sau lỗi/mất kết nối."
)


def board_plan_from_info(message):
    """Kế hoạch ghi trong dòng <INFO:3LAN:...> của firmware 3 làn (in lúc khởi động và sau mỗi lần ARM).

    "D" = khối 2 đánh lệnh D và X: không đạt, vật khác (đúng với chữ trên màn hình), kể cả bản firmware trước 09/10/2026
    mà dòng của nó không ghi kế hoạch; "T" = khối 2 đánh tất cả; "R" = khối 2 chỉ đánh hạt chín; None = không phải
    dòng đó."""
    if not message.startswith("<INFO:3LAN:"):
        return None
    fields = message.strip("<>").split(":")
    if "KHOI2_DANH_TAT_CA" in fields:
        return "T"
    return "R" if "KHOI2_DANH_CHIN" in fields else "D"


def board_plan_from_event(route, status):
    """Kế hoạch ESP32 đang chạy, suy từ MỘT phản hồi PASS của khối 2 cho lệnh thuộc nhóm `route`.

    Kế hoạch 'T' hẹn phát (WAIT / ACT / SKIP) cho MỌI lệnh ở khối 2, không bao giờ cho đi qua (PASS). Vậy một dòng
    PASS của khối 2 nói được bo chạy kế hoạch nào: lệnh R đi qua = "D" (khối 2 đánh không đạt và vật khác, đúng với màn
    hình); lệnh D hoặc X đi qua = "R" (khối 2 chỉ đánh hạt chín). Bo chỉ biết nhóm đã gửi xuống nó, nên xét theo
    config.BOARD_ROUTE: một hạt nhóm V (vật khác) đã được gửi xuống thành D, và V đi qua cũng là "R". Phản hồi mang số
    seq của chính lệnh đó (hạt lệch thứ tự trong làn không làm sai). Dùng cho firmware không in dòng INFO (bản cũ hơn
    09/10/2026); các bản đó không có kế hoạch 'T'. None = dòng này không nói được gì: khối 2 hẹn phát, khối 1,
    EXPIRED, accepted..."""
    if status != "block2_PASS":
        return None
    board = config.BOARD_ROUTE.get(route)
    if board == "R":
        return "D"
    return "R" if board in ("D", "X") else None


def session_plan_text(rows):
    """Một câu cho phần chi tiết của Lịch sử: khối 2 đã làm gì trong phiên đó, suy từ dữ liệu đã lưu.

    `rows` = các bộ (route, delivery, số hạt) của phiên. Số trên màn hình theo nhóm AI; câu này nói khối 2 thật sự
    đã đánh gì, vì phiên chạy bằng firmware khác kế hoạch 'D' thì hạt rơi vào thùng khác: 'T' đánh cả hạt chín
    (R bị khối 2 đánh), 'R' cho không đạt và vật khác đi qua (vật khác V được gửi xuống bo thành D). Phiên xem AI hoặc
    phiên chưa có phản hồi nào của khối 2 thì trả về chuỗi rỗng; dữ liệu mâu thuẫn (cả hạt chín lẫn không đạt, vật khác
    đều được cho đi qua) cũng vậy.
    Phiên không cho hạt nào đi qua khối 2: "không hạt nào được cho đi qua" KHÔNG có nghĩa là không hạt nào tới
    cuối băng. Lệnh kết
    thúc ở trạng thái "unconfirmed" (khối bỏ phát vì solenoid bận, lệnh hết hạn, phiên dừng giữa chừng) không có
    xác nhận đã đánh: câu nói thêm có bao nhiêu lệnh như vậy."""
    hit = dict.fromkeys(config.ROUTES, 0)
    passed = dict.fromkeys(config.ROUTES, 0)
    unconfirmed = 0
    for route, delivery, n in rows:
        if route in hit and delivery == "block2_ACT":
            hit[route] += n
        elif route in passed and delivery == "block2_PASS":
            passed[route] += n
        elif delivery == "unconfirmed":
            unconfirmed += n
    red_passed, other_passed = passed["R"], passed["D"] + passed["V"] + passed["X"]
    if red_passed and other_passed:
        return ""
    if red_passed:
        return (
            f"Phiên này chạy kế hoạch D: khối 2 đã đánh {hit['D'] + hit['V'] + hit['X'] + hit['U']} hạt (không đạt, "
            f"vật khác, chưa chín sót ở khối 1); {red_passed} hạt chín chạy tới cuối băng."
        )
    if other_passed:
        return (
            f"Phiên này chạy kế hoạch R: khối 2 CHỈ đánh hạt chín ({hit['R']} hạt); "
            f"{other_passed} hạt không đạt hoặc vật khác chạy tới cuối băng."
        )
    total = sum(hit.values())
    if not total:
        return ""
    text = f"Khối 2 đã đánh {total} hạt; không hạt nào được cho đi qua khối 2."
    if hit["R"]:  # kế hoạch 'D' và 'R' không bao giờ để khối 2 đánh hạt chín
        text = (
            f"Phiên này chạy kế hoạch T: khối 2 đã đánh {total} hạt, kể cả {hit['R']} hạt chín; "
            "không hạt nào được cho đi qua khối 2."
        )
    if unconfirmed:
        text += (
            f" {unconfirmed} lệnh không có xác nhận đã đánh (khối bỏ phát, lệnh hết hạn hoặc phiên dừng giữa "
            "chừng): hạt của các lệnh đó có thể đã chạy tới cuối băng."
        )
    return text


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


class ShadowLog(QObject):
    """Đưa dòng log của nhánh shadow Decisions (phát từ luồng ghi và luồng nền của nó) sang luồng GUI. Sống cùng cửa
    sổ, nên luồng nền của một phiên đã dừng vẫn báo được tổng kết mà không chạm vào VideoAIThread đã bị xóa."""

    message = pyqtSignal(str)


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
        self.board_plan = None  # kế hoạch ESP32 báo trong phiên đang chạy: "T", "R", "D" hoặc None = chưa biết
        self.plan_line = None  # None = chưa thấy <ARMED:...>; "wait" = dòng kế tiếp phải là <INFO:3LAN:...>; "done"
        self._preview_sequence = 0
        self._view_count = 0
        self._view_started = time.monotonic()
        self.shadow_log = ShadowLog(self)
        self._build_ui()
        self.shadow_log.message.connect(self.append_log)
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
        # "&&" = một dấu & trên màn hình (một dấu & bị Qt đọc thành phím tắt và biến mất).
        self.tabs.addTab(self._history(), "Lịch sử && xuất dữ liệu")

    def _operation(self):
        widget = QWidget()
        root = QVBoxLayout(widget)
        self.plan_title = QLabel(PLAN_TITLE)
        self.plan_title.setStyleSheet(PLAN_TITLE_STYLE)
        root.addWidget(self.plan_title)
        row = QHBoxLayout()
        self.batch = QLineEdit()
        self.batch.setPlaceholderText("Tên phiên / lô cà phê")
        row.addWidget(self.batch)
        self.preview = QCheckBox("Chỉ xem AI (không điều khiển ESP32)")
        row.addWidget(self.preview)
        # Khóa lúc chạy của nhánh shadow Decisions (kế hoạch mục 7.2): bỏ chọn mỗi lần mở app, không lưu vào settings.
        self.send_crops = QCheckBox("Gửi crop tới OpenAI (shadow)")
        self.send_crops.setToolTip(
            "Chỉ trong phiên “Chỉ xem AI” với camera thật: gửi ảnh cắt của từng hạt có lệnh tới OpenAI và ghi câu trả "
            "lời để so. Không đổi lệnh của máy. Cần data/decisions_shadow.json, file duyệt và OPENAI_API_KEY."
        )
        row.addWidget(self.send_crops)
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
        self.stop_btn = QPushButton("DỪNG && LƯU PHIÊN")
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
        # Máy ba ngả: cột theo thứ tự thùng dọc băng (khối 1: chưa chín; khối 2: không đạt, vật khác; cuối băng:
        # chín) và tổng (xem shown_counts). Hàng cuối (chỗ của làn 4 cũ) cộng cả phiên.
        self.stats_table = self._table(list(SHOWN_LABELS) + ["Tổng"], config.NUM_LANES + 1)
        self.stats_table.setVerticalHeaderLabels([f"Làn {i}" for i in range(1, config.NUM_LANES + 1)] + ["Tổng"])
        self.stats_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.stats_table.horizontalHeader().setStretchLastSection(True)
        right.addWidget(self.stats_table, 1)
        self.plan_note = QLabel(NOTE_HEAD + PLAN_NOTE + NOTE_TAIL)
        self.plan_note.setWordWrap(True)
        right.addWidget(self.plan_note)
        body.addLayout(left, 3)
        body.addLayout(right, 2)
        root.addLayout(body, 1)
        return widget

    def _configuration(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.config_box = QGroupBox("Camera && AI coffee-v2")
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
        # Hộp này chỉ có chân và thời gian; kế hoạch phân loại nằm ở tiêu đề tab Giám sát.
        self.hardware_box = QGroupBox(f"ESP32: {config.NUM_LANES} làn × 2 khối")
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
            2 * config.NUM_LANES,
        )
        self.timing_inputs = []
        lanes = config.NUM_LANES
        for i in range(2 * lanes):
            self.timings.setItem(i, 0, QTableWidgetItem(f"Khối {1+i//lanes} · làn {1+i%lanes}"))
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
            "CHỜ tính từ lúc cảm biến đúng khối phát hiện hạt. Đánh sớm → tăng CHỜ; đánh trễ → giảm CHỜ.\nKhối 1 đánh quả chưa chín (xanh đến vàng). Khối 2 đánh quả không đạt (nâu, đen/khô, hư, quả AI chưa chắc), vật khác (không phải quả cà phê) và mọi vật đi qua cảm biến của nó mà không có lệnh, kể cả bàn tay: không đưa tay vào băng khi phiên đang chạy. Quả chín (đỏ tươi đến đỏ sẫm) chạy tới cuối băng."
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
                *SHOWN_LABELS,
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
        self.history_note = QLabel(
            "Chưa chín = quả xanh đến vàng (khối 1); không đạt = quả nâu, đen/khô, hư và quả AI chưa chắc, vật khác = "
            "vật không phải quả cà phê (cả hai ở khối 2); chín = quả đỏ tươi đến đỏ sẫm (cuối băng). File CSV ghi riêng "
            "từng hạt ở cột route: U = chưa chín, R = chín, D = không đạt, X = chưa chắc, V = vật khác (cột route_label "
            "ghi tên nhóm).\n"
            "Số đếm là theo nhóm AI tại vạch camera, không theo thùng: phiên chạy bằng firmware kế hoạch khác (T, R) "
            "thì hạt rơi vào thùng khác; chọn phiên để xem khối 2 đã đánh gì."
        )
        self.history_note.setWordWrap(True)
        layout.addWidget(self.history_note)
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
        if isinstance(timings, list) and len(timings) == 8:
            # Cấu hình lưu từ bản app 4 làn (trước 23/10/2026): hàng 4 và 8 là của làn 4, đã bỏ.
            timings = timings[0:3] + timings[4:7]
        if not isinstance(timings, list) or len(timings) != 2 * config.NUM_LANES:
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
        self._show_board_plan(None)  # phiên mới: chưa biết ESP32 chạy kế hoạch nào
        self.plan_line = None
        self._buttons(True)
        self._update_stats()
        shadow = self._start_shadow() if self.send_crops.isChecked() else None
        if shadow is None:
            self.video_thread = VideoAIThread(self.settings)
        else:
            self.video_thread = VideoAIThread(self.settings, shadow=shadow)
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

    def _start_shadow(self):
        """Nhánh shadow Decisions của phiên vừa mở (pha 3a), hoặc None. Không bao giờ ném lỗi: mọi lý do không bật
        được thành một dòng log. Các dòng của luồng nền đi qua self.shadow_log sang luồng GUI."""
        try:
            from decisions_shadow.live import describe_record, describe_summary, live_runtime

            emit = self.shadow_log.message.emit
            # Dòng của luồng nền mang số phiên: sau Dừng → Bắt đầu, dòng của phiên cũ vẫn tới và không lẫn với phiên mới.
            tag = f"#{self.session_id} "
            runtime, message = live_runtime(
                self.session_id, self.settings, True,
                config.DATA_DIR / "decisions_shadow.json", config.DATA_DIR / "decisions" / "live",
                log=lambda text: emit(tag + str(text)),
                on_record=lambda record: emit(tag + describe_record(record)),
                on_finished=lambda summary: emit(tag + describe_summary(summary)),
            )
        except Exception as e:  # noqa: BLE001 - shadow hỏng không được chặn phiên
            runtime, message = None, f"Shadow Decisions: TẮT (lỗi: {type(e).__name__})."
        self.append_log(message)
        return runtime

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
        self.send_crops.setEnabled(not running)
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
        # Dòng NGAY SAU <ARMED:...> đầu tiên của phiên: firmware 3 làn mới in <INFO:3LAN:...> ở đó. Dòng khác (thường là
        # <PONG>) mà app vẫn chưa biết kế hoạch = bo không tự báo: ghi MỘT dòng vào nhật ký, không dừng phiên.
        if self.plan_line == "wait":
            self.plan_line = "done"
            if self.board_plan is None and not message.startswith("<INFO:3LAN:"):
                self.append_log(PLAN_UNNAMED_LOG)
        elif self.plan_line is None and message.startswith("<ARMED:"):
            self.plan_line = "wait"
        if message == "<PONG>" or message.startswith("<ACK_CFG:"):
            return
        try:
            self.store.hardware_event(self.session_id, message)
        except Exception as e:
            self.on_fault("Không lưu được phản hồi ESP32: " + str(e))
        self.append_log(message)
        self._board_plan_seen(board_plan_from_info(message), "ESP32 tự báo")

    def on_delivery(self, seq, status):
        if self.session_id is None:
            return
        try:
            self.store.delivered(self.session_id, seq, status)
        except Exception as e:
            self.on_fault("Không lưu được trạng thái lệnh: " + str(e))
            return
        if self.board_plan is None and status.startswith("block2_"):
            # ESP32 chưa tự báo kế hoạch (firmware cũ, bo không reset khi mở cổng): suy từ phản hồi
            # đầu tiên của khối 2. Việc đối chiếu này chỉ để BÁO: lỗi ở đây không bao giờ được dừng phiên.
            try:
                row = self.store.db.execute(
                    "SELECT route FROM items WHERE session_id=? AND seq=?", (self.session_id, seq)
                ).fetchone()
                if row is not None:
                    # Nhóm mà bo đã nhận có thể khác nhóm đã lưu: vật khác (V) đi xuống bo thành D.
                    route = row["route"]
                    board = config.BOARD_ROUTE.get(route, route)
                    named = route if board == route else f"{route} (gửi xuống ESP32 là {board})"
                    self._board_plan_seen(
                        board_plan_from_event(route, status),
                        f"khối 2 trả lời {status[7:]} cho lệnh nhóm {named}",
                    )
            except Exception as e:
                self.append_log("Không đối chiếu được kế hoạch của ESP32: " + str(e))

    def _show_board_plan(self, plan):
        """Tiêu đề và chú thích của tab Giám sát theo kế hoạch ESP32 đang chạy (None = chưa biết: chữ bình thường)."""
        self.board_plan = plan
        other = plan in OTHER_PLAN_TITLE
        self.plan_title.setText(OTHER_PLAN_TITLE[plan] if other else PLAN_TITLE)
        self.plan_title.setStyleSheet(OTHER_PLAN_TITLE_STYLE if other else PLAN_TITLE_STYLE)
        self.plan_note.setText(NOTE_HEAD + (OTHER_PLAN_NOTE[plan] if other else PLAN_NOTE) + NOTE_TAIL)

    def _board_plan_seen(self, plan, why):
        """Ghi vào nhật ký (một lần mỗi phiên) ESP32 đang chạy kế hoạch nào; kế hoạch khác 'D' thì tiêu đề thành cảnh
        báo đỏ, nói bo đó đang làm gì, và ở nguyên như vậy tới lần BẮT ĐẦU sau. Chỉ báo, không dừng phiên: lệnh gửi
        xuống ESP32 giống nhau ở cả ba kế hoạch, và kế hoạch khác vẫn là một cách chạy máy hợp lệ."""
        if plan is None or plan == self.board_plan:
            return
        try:
            self._show_board_plan(plan)
            if plan == SCREEN_PLAN:
                self.append_log(
                    f"ESP32 chạy kế hoạch D: KHỐI 2 ĐÁNH KHÔNG ĐẠT + VẬT KHÁC, khớp với màn hình ({why})."
                )
                return
            self.append_log(OTHER_PLAN_LOG[plan].format(why=why))
        except Exception as e:
            self.append_log("Không đối chiếu được kế hoạch của ESP32: " + str(e))

    def _update_stats(self):
        stats = self.store.stats(self.session_id)
        totals = {r: sum(l.get(r, 0) for l in stats.values()) for r in config.ROUTES}
        for lane, row in stats.items():
            if lane > config.NUM_LANES:
                continue
            for c, value in enumerate(shown_counts(row)):
                self.stats_table.setItem(lane - 1, c, QTableWidgetItem(str(value)))
        counts = shown_counts(totals)
        for c, value in enumerate(counts):
            item = QTableWidgetItem(str(value))
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            self.stats_table.setItem(config.NUM_LANES, c, item)
        total = counts[-1]
        pct = lambda n: f"{n/total:.1%}" if total else "0%"
        self.summary.setText(
            f"Tổng: {total}\n"
            + "\n".join(
                f"{label}: {n} ({pct(n)})" for label, n in zip(SHOWN_LABELS, counts)
            )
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
            counts = shown_counts(
                {"U": row["unripe"], "R": row["ripe"], "D": row["rejected"], "V": row["other"], "X": row["uncertain"]}
            )[:-1]
            values = [
                row["id"],
                row["name"],
                row["started"],
                {"PREVIEW": "Xem AI", "HARDWARE": "Chạy máy"}.get(
                    row["mode"], row["mode"]
                ),
                *counts,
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
        text = " | ".join(
            f"Làn {lane}: "
            + ", ".join(f"{label.lower()} {n}" for label, n in zip(SHOWN_LABELS, shown_counts(row)))
            for lane, row in stats.items()
        )
        # Số đếm ở trên là theo nhóm AI. Thêm một câu nói khối 2 ĐÃ LÀM GÌ trong phiên đó (đọc từ trạng thái lệnh đã
        # lưu), để phiên chạy bằng firmware kế hoạch khác (T, R) không bị đọc nhầm theo chữ của máy ba ngả.
        try:
            plan = session_plan_text(
                (r["route"], r["delivery"], r["n"])
                for r in self.store.db.execute(
                    "SELECT route,delivery,COUNT(*) n FROM items WHERE session_id=? GROUP BY route,delivery",
                    (session,),
                )
            )
        except Exception:
            plan = ""
        self.detail.setText(text + ("\n" + plan if plan else ""))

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
                self, "Đã xuất", f"Đã xuất {count} hạt. CSV có trạng thái lệnh ESP32 và tên nhóm (cột route_label)."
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
