"""Ba làn song song; khối 1 tách quả chưa chín (xanh đến vàng), khối 2 tách quả không đạt (kể cả quả AI chưa chắc)
và vật khác (không phải quả cà phê); quả chín (đỏ tươi đến đỏ sẫm) chạy tới cuối băng (kế hoạch 'D' của firmware 3
làn, chốt 30/10/2026)."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SETTINGS_PATH = DATA_DIR / "settings.json"
DB_PATH = DATA_DIR / "coffee_sorter.sqlite3"
NUM_LANES = 3
COLORS = ("green", "yellow", "red", "brown", "black")
COLOR_LABELS = dict(zip(COLORS, ("Xanh", "Vàng", "Đỏ", "Nâu", "Đen")))
# Năm nhóm (cột route) mà app lưu. Chủ máy (30/10/2026, chiều) quay lại ba nhóm như cũ, "chín, chưa chín với không đạt",
# và giữ thêm cột vật khác: D = không đạt (classifier đang dùng học nhóm này từ quả khô), X = AI chưa đủ chắc sau biểu
# quyết, được tính là không đạt; V = vật khác, chỉ có khi classifier có nhóm V (classifier 4 nhóm). U rời băng ở khối 1;
# D, V và X rời băng ở khối 2; R chạy tới cuối băng (kế hoạch 'D'). Màn hình gộp D và X vào cột "Không đạt" (gui.py).
ROUTES = ("U", "R", "D", "V", "X")
GROUP_LABELS = {"U": "Chưa chín", "R": "Chín", "D": "Không đạt", "V": "Vật khác", "X": "Chưa chắc"}
# Nhóm ghi trong lệnh ITEM gửi ESP32. Giao thức COFFEE3 chỉ có U, D, R, X và KHÔNG đổi: vật khác (V) được gửi thành D,
# nên khối 2 đánh nó như quả không đạt. App vẫn lưu, đếm và hiển thị V riêng.
BOARD_ROUTE = {"U": "U", "R": "R", "D": "D", "V": "D", "X": "X"}
COLOR_BGR = {
    "green": (0, 200, 0),
    "yellow": (0, 220, 220),
    "red": (0, 0, 240),
    "brown": (70, 110, 170),
    "black": (160, 160, 160),
}
# Classifier 3 nhóm (coffee-v3) chỉ cho ba nhóm theo thứ tự này: U = chưa chín, R = chín, D = khô. Nó không cho
# màu, nên mỗi nhóm được ghi vào ô của MỘT màu thuộc nhóm đó trong vectơ 5 màu mà phần còn lại của app dùng (ô
# vàng và ô đen luôn bằng 0): điểm của từng nhóm giữ nguyên, và cột color đã lưu chỉ còn là tên thay cho nhóm.
GROUPS = ("U", "R", "D")
# Classifier 4 nhóm cho bốn nhóm theo thứ tự này: U = chưa chín, R = chín, D = khô, V = vật khác. Vectơ xác suất của
# nó giữ nguyên bốn đầu ra (không đổi sang vectơ 5 màu), và domain.route_from_probabilities được gọi với groups =
# FOUR_GROUPS: V là một nhóm riêng khi biểu quyết. Cột color đã lưu là tên thay cho nhóm: green, red, brown, other.
FOUR_GROUPS = ("U", "R", "D", "V")
GROUP_SLOT = {"U": "green", "R": "red", "D": "brown", "V": "other"}
COLOR_GROUP = {"green": "U", "yellow": "U", "red": "R", "brown": "D", "black": "D", "other": "V"}
# Tên nhóm và màu khung vẽ lên ảnh AI khi classifier chỉ biết nhóm (chữ của OpenCV không có dấu tiếng Việt).
GROUP_NAMES = {"U": "chua-chin", "R": "chin", "D": "khong-dat", "V": "vat-khac"}
GROUP_BGR = {"U": (0, 210, 140), "R": (0, 0, 240), "D": (70, 110, 170), "V": (200, 0, 200)}
# Tên nhóm của app (route) viết trên ảnh AI, không dấu: X = "chua-chac" (AI chưa đủ chắc, tính là không đạt).
ROUTE_TAGS = {**GROUP_NAMES, "X": "chua-chac"}
# Chân của 6 kênh theo thứ tự K1L1, K1L2, K1L3, K2L1, K2L2, K2L3 (firmware 3 làn); chỉ để hiển thị.
SENSOR_PINS = (27, 32, 33, 34, 35, 36)
MOSFET_PINS = (26, 18, 19, 21, 22, 16)
DEFAULTS = {
    "camera": "0",
    "detector": str(BASE_DIR / "models" / "best.onnx"),
    "classifier": str(
        BASE_DIR / "models" / "coffee-v2-classifier-efficientnet_b0.onnx"
    ),
    "port": "COM3",
    "baud": 115200,
    "preview": True,
    # Xoay hình camera trực tiếp theo chiều kim đồng hồ (0, 90, 180, 270) để băng tải chạy dọc ảnh.
    "rotation": 0,
    "trigger_fraction": 0.8,
    "direction": "down",
    "detector_conf": 0.25,
    "group_conf": 0.70,
    "group_margin": 0.15,
    "min_observations": 3,
    # Tracker: "v2" ghép theo thời gian và tốc độ của hạt; "v1" là cách cũ (IoU/khoảng cách theo pixel, khóa theo làn).
    "tracker": "v2",
    # Tham số tracker v2. Quãng đường tính bằng tỉ lệ chiều cao ảnh, tốc độ bằng số chiều cao ảnh mỗi giây.
    "track_max_speed": 10.0,  # hạt nhanh nhất có thể gặp (đã đo tới 9,4 trên băng tải demo)
    "track_floor_speed": 0.5,  # hạt chậm hay vừa dừng vẫn được phép đi nhanh tới mức này ở lần thấy kế
    "track_speed_gain": 2.5,  # giữa hai lần thấy, hạt có thể nhanh lên tối đa bấy nhiêu lần
    "track_slack": 0.02,  # sai số vị trí khung hạt
    "track_back": 0.02,  # cho phép lùi nhẹ (khung rung)
    "track_lateral": 0.08,  # lệch ngang tối đa giữa hai lần thấy
    "track_gap_seconds": 0.25,  # vết không thấy lại sau ngần này giây thì bỏ (không phát lệnh)
    "track_min_travel": 0.03,  # lệnh chỉ phát khi cả khung hạt đã đi xuôi làn ít nhất ngần này, qua hai bước rõ ràng
    "track_park_radius": 0.012,  # vết đứng yên: chỉ nhận khung trong bán kính này
    "track_park_seconds": 0.5,  # đứng yên ngần này giây thì coi là vết đứng yên
    "track_park_keep_seconds": 2.0,  # vết đứng yên được giữ ngần này giây sau lần thấy cuối
    # Hạt khuất khi còn cách vạch không quá ngần này giây đường thì phát lệnh theo dự đoán; 0 = tắt.
    "track_coast_seconds": 0.1,
    # Khung có độ tin của detector dưới mức này là khung yếu (khung sai cố định, vệt mờ): được ghép sau khung mạnh,
    # và chỉ nối vào vết đang chạy khi nằm gần chỗ vết dự đoán; 0 = tắt.
    "track_weak_conf": 0.6,
    # Vùng từng làn (tứ giác, toạ độ 0–1 theo ảnh); rỗng = chia đều ảnh như cũ.
    "lanes": [],
    "timings": [[100, 80, 300] for _ in range(2 * NUM_LANES)],
}
LOG_MAX_LINES = 1000
PROTOCOL_VERSION = "COFFEE3"
