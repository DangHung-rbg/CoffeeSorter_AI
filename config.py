"""Bốn làn song song; khối 1 tách xanh/vàng, khối 2 tách hạt loại."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SETTINGS_PATH = DATA_DIR / "settings.json"
DB_PATH = DATA_DIR / "coffee_sorter.sqlite3"
NUM_LANES = 4
COLORS = ("green", "yellow", "red", "brown", "black")
COLOR_LABELS = dict(zip(COLORS, ("Xanh", "Vàng", "Đỏ", "Nâu", "Đen")))
GROUP_LABELS = {"U": "Xanh/vàng", "D": "Hạt loại", "R": "Chín", "X": "Chưa chắc"}
COLOR_BGR = {
    "green": (0, 200, 0),
    "yellow": (0, 220, 220),
    "red": (0, 0, 240),
    "brown": (70, 110, 170),
    "black": (160, 160, 160),
}
SENSOR_PINS = (27, 32, 33, 25, 34, 35, 36, 39)
MOSFET_PINS = (26, 18, 19, 23, 21, 22, 16, 17)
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
    # Vùng từng làn (tứ giác, toạ độ 0–1 theo ảnh); rỗng = chia đều ảnh như cũ.
    "lanes": [],
    "timings": [[100, 80, 300] for _ in range(8)],
}
LOG_MAX_LINES = 1000
PROTOCOL_VERSION = "COFFEE2"
