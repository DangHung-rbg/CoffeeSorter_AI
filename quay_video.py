"""Ghi lại đúng khung hình app nhận từ camera (Camo) để làm dữ liệu train. Không AI, không ESP32."""

import collections
import csv
import hashlib
import json
import os
import queue
import shutil
import statistics
import sys
import threading
import time
import traceback
import unicodedata
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import QEvent, QRegularExpression, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap, QRegularExpressionValidator
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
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
    # Nhóm mới (30/10/2026) cho vật không phải quả cà phê; tools/replay.py chấm clip của nó theo nhóm V.
    ("vat-khac", "Vật khác (không phải cà phê)"),
    ("khong-chac", "Không chắc (để riêng)"),
    ("kiem-tra-chua-chin", "KIỂM TRA: chưa chín (túi kiểm tra)"),
    ("kiem-tra-chin", "KIỂM TRA: chín (túi kiểm tra)"),
    ("kiem-tra-kho", "KIỂM TRA: khô (túi kiểm tra)"),
)
DEFAULT_ROOT = config.BASE_DIR.parent / "belt-videos"
JPEG_QUALITY = 95
FIRST_FRAME_QUALITY = 92
NOMINAL_FPS = 30.0
# File AVI của OpenCV hỏng và làm sập chương trình khi vượt 4 GiB, nên cắt sang phần mới sớm hơn nhiều.
PART_BYTES = 1_500_000_000
MIN_FREE_START = 10 * 2**30
MIN_FREE_RUNNING = 2**30
SUFFIXES = (".avi", ".csv", ".json")
PICTURE = ".jpg"  # khung hình đầu tiên của clip, để so khung hình với app bằng mắt
BLACK_LEVEL = 24  # điểm ảnh có cả ba kênh màu không vượt mức này được coi là đen (viền Camo thêm vào)
BLACK_LINE_SHARE = 0.99  # hàng/cột có ít nhất 99 % điểm ảnh đen là viền: vài điểm nhiễu sáng không cắt ngắn viền
BORDER_SHARE = 0.02  # viền đen chiếm hơn 2 % khung hình thì báo
BORDER_FRAMES = 30  # tìm viền đen trong ngần này khung đầu của clip (khung đầu tiên có thể đen hoàn toàn)
BLACK_PICTURE = 5.0  # độ sáng trung bình dưới mức này: ảnh đen (điện thoại khóa màn hình, ống kính bị che)
LEADING_GAP_MS = 400  # từ lúc bấm BẮT ĐẦU GHI tới khung đầu tiên được lưu lâu hơn mức này: phần đầu clip coi như mất
TRAILING_GAP_MS = 200  # camera đứng lâu hơn mức này ngay trước khi dừng thì phần cuối clip coi như mất
FROZEN_FRAMES = 15  # số khung giống hệt nhau liên tiếp để báo "hình đứng yên" ngay trên màn hình
# MỘT tiêu chí "camera chậm" cho cả báo động trên màn hình lẫn cảnh báo trong .json: tốc độ của một giây gần nhất
# thấp hơn 95 % tốc độ BÌNH THƯỜNG của chính camera này, liên tục lâu hơn SLOW_SECONDS giây. Mức bình thường là tốc
# độ đo được trong vài giây đầu xem trước (Camo qua Media Foundation đưa đều 29,4–29,5 khung/giây dù khai báo 30:
# đó không phải là mất khung), chứ không phải con số camera tự khai. Vài khung tới trễ hay rớt lẻ tẻ không đủ để báo.
SLOW_SHARE = 0.95
# Mất hình rải rác: cả phần thấp hơn tốc độ bình thường của camera quá 4 % (và có ít nhất SHORT_FRAMES khung để đo).
SHORT_SHARE = 0.96
SHORT_FRAMES = 15
SLOW_SECONDS = 2.0  # chậm liên tục lâu hơn ngần này giây (tính bằng thời điểm của chính các khung) mới là "camera chậm"
LONG_GAP_MS = 200  # một khoảng trống dài hơn mức này giữa hai khung là mất khung thật
RATE_SKIP = 15  # bỏ ngần này khung ngay sau khi mở camera (driver còn đang khởi động) rồi mới đo tốc độ bình thường
RATE_BLOCK = 30  # đo theo từng đoạn ngần này khung ...
RATE_BLOCKS = 5  # ... và đo xong sau ngần này đoạn (khoảng 5 giây xem trước)
DRIFT_LIMIT = 12.0  # độ sáng trung bình từng giây trôi quá mức này trong một clip: phơi sáng chưa khóa hoặc đèn thay đổi
STALL_SECONDS = 2.0  # không có khung mới trong ngần này giây: camera treo
OPEN_TIMEOUT = 15.0
CLOSE_WAIT = 5.0  # khi đóng cửa sổ: chờ luồng camera tối đa ngần này giây rồi tự đóng clip
RELEASE_WAIT = 1.0  # ... và sau khi file đã đóng xong, chờ driver trả camera tối đa ngần này giây
SAVE_TRIES = 3
SAVE_RETRY_DELAY = 0.2
HASH_TRIES = 12  # ghi mã kiểm tra vào .json: thử lại trong khoảng 10 giây nếu file đang bị chương trình khác giữ
HASH_RETRY_DELAY = 0.5
BUSY_NOTICE = 0.5  # mở/đóng file của clip lâu hơn ngần này giây thì dòng trạng thái nói rõ đang làm gì
# Mọi lần đọc-sửa-ghi file .json đều giữ khóa này: số hạt nhặt lại (luồng giao diện) và mã kiểm tra
# (luồng phụ) ghi vào cùng một file, không được đè mất nhau.
SUMMARY_LOCK = threading.RLock()
# Nội dung các file .json đã đọc, theo đường dẫn: ((giờ sửa, cỡ file), nội dung hoặc None nếu không đọc được).
# Nhờ nó, lúc bấm BẮT ĐẦU GHI không phải đọc lại hàng trăm file của buổi (mỗi file gần 1 ms, ba lượt): clip
# từng bắt đầu trễ gần một giây vì chính việc đó. Chỉ file đã đổi mới được đọc lại.
SUMMARY_CACHE = {}
STATUS_ALARM = "background:#b00020;color:white;font-weight:bold;padding:4px;"
STATUS_PLAIN = "padding:4px;"
PREVIEW_BORDER = 2
PREVIEW_BORDER_COLOR = "#00e5ff"
DIRECTSHOW_TEXT = (
    "Camera đang mở theo kiểu DirectShow (hình có thể đen hoặc chậm), khác với app. "
    "Đóng app Coffee Sorter, bấm ĐÓNG CAMERA rồi MỞ CAMERA lại."
)
CUT_REASONS = {
    "camera_error": "camera mất hình",
    "camera_stalled": "camera treo",
    "window_closed": "cửa sổ bị đóng",
    "disk_full": "ổ đĩa gần đầy",
    "write_error": "không ghi được vào ổ đĩa",
    "size_changed": "camera đổi cỡ hình giữa clip",
}
BELT_DIRECTION = "top_to_bottom"  # hướng hạt chạy trong mọi clip ghi bằng công cụ này, bất kể app đang đặt gì
DIRECTION_TEXT = "Hạt phải chạy từ TRÊN xuống DƯỚI trong hình."


class WriteFailed(RuntimeError):
    """File video không lớn thêm dù vẫn đang ghi: ổ đĩa đầy hoặc mất kết nối."""


class SizeChanged(RuntimeError):
    """Camera đổi độ phân giải giữa clip: clip dừng với lý do riêng, camera vẫn chạy."""


def safe_name(text):
    """Tên thư mục/file chỉ gồm chữ không dấu, số, gạch; OpenCV trên Windows không ghi được đường dẫn có dấu."""
    plain = unicodedata.normalize("NFD", text.strip().replace("đ", "d").replace("Đ", "D"))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    cleaned = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in plain)
    cleaned = "-".join(part for part in cleaned.split("-") if part)
    if not cleaned:
        raise ValueError("Tên buổi quay phải có ít nhất một chữ hoặc số")
    return cleaned


def clip_stem(root, session, group, started):
    if group not in dict(GROUPS):
        raise ValueError(f"Nhóm không hợp lệ: {group}")
    return Path(root) / safe_name(session) / f"{group}_{started:%Y%m%d-%H%M%S}"


def unique_stem(stem):
    """Hai clip bắt đầu trong cùng một giây vẫn có tên khác nhau; không bao giờ đụng file đã có."""
    candidate, number = Path(stem), 1
    while any(Path(f"{candidate}{suffix}").exists() for suffix in (*SUFFIXES, PICTURE)):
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
    """Một lần ghi: file tạm riêng cho từng luồng rồi đổi tên, để không bao giờ còn lại file .json dở dang."""
    temp = Path(f"{path}.{threading.get_ident()}.tmp")
    try:
        temp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def store_summary(path, summary):
    """Ghi có khóa và thử lại: Windows từ chối đổi tên khi chương trình khác (diệt virus, đồng bộ) đang mở file."""
    with SUMMARY_LOCK:
        SUMMARY_CACHE.pop(cache_key(path), None)  # bản đã nhớ của file này hết đúng, kể cả khi lần ghi thất bại giữa chừng
        for attempt in range(SAVE_TRIES):
            try:
                return save_summary(path, summary)
            except OSError:
                if attempt == SAVE_TRIES - 1:
                    raise
                time.sleep(SAVE_RETRY_DELAY)


def read_summary(path):
    with SUMMARY_LOCK:
        return json.loads(Path(path).read_text(encoding="utf-8"))


def update_summary(path, **fields):
    with SUMMARY_LOCK:
        summary = read_summary(path)
        summary.update(fields)
        store_summary(path, summary)
    return summary


def error_text(exc):
    """Lỗi của hệ thống nói ngắn gọn cho người dùng, bằng tiếng Việt: không kèm đường dẫn dài hay câu tiếng Anh của Windows."""
    system = getattr(exc, "winerror", None) if isinstance(exc, OSError) else None
    if system == 21:  # Windows báo "thiết bị chưa sẵn sàng" dưới dạng một lỗi quyền truy cập
        return "ổ đĩa chưa sẵn sàng"
    if isinstance(exc, PermissionError):
        return "file đang bị chương trình khác giữ hoặc không được phép ghi"
    if isinstance(exc, FileNotFoundError):
        return "không tìm thấy file hoặc thư mục"
    if isinstance(exc, json.JSONDecodeError):
        return "file .json bị hỏng, không đọc được"
    if isinstance(exc, OSError) and (exc.errno is not None or system is not None):
        if isinstance(exc, FileExistsError) or system == 183:
            return "đã có một file trùng tên ở đường dẫn này (không phải thư mục)"
        if isinstance(exc, NotADirectoryError) or system == 267:
            return "đường dẫn này không phải là thư mục"
        if system in (39, 112) or exc.errno == 28:
            return "ổ đĩa đã đầy"
        return f"lỗi hệ thống (mã {system or exc.errno})"
    return str(exc)


def add_hash(json_path, events=None):
    """Chạy ở luồng riêng: tính mã kiểm tra của file video (ngoài khóa) rồi ghi thêm vào .json.

    File .json đang bị chương trình khác giữ (diệt virus, đồng bộ, xem trước của Explorer) thì thử lại trong khoảng
    10 giây. Vẫn không ghi được thì mã được lưu ra file .sha256 cạnh clip và cửa sổ được báo qua `events`:
    không bao giờ để clip thiếu mã mà không ai biết.
    """
    json_path = Path(json_path)
    avi = json_path.with_suffix(".avi")
    try:
        fields = {"sha256": sha256_file(avi)}
    except Exception as exc:  # lỗi nào cũng phải để lại dấu vết trong .json
        fields = {"sha256_error": f"{type(exc).__name__}: {exc}"}
    for attempt in range(HASH_TRIES):
        if not json_path.exists():
            return  # clip đã bị xóa hoặc chuyển đi: không còn gì để ghi
        try:
            update_summary(json_path, **fields)
            return
        except OSError:
            if attempt < HASH_TRIES - 1:
                time.sleep(HASH_RETRY_DELAY)
        except Exception:
            break  # .json hỏng: thử lại cũng vậy
    sidecar = json_path.with_suffix(".sha256")
    try:
        # Cùng dạng với file của `sha256sum` (một dòng, xuống dòng kiểu Unix) để kiểm tra lại được bằng công cụ đó.
        text = f"{fields['sha256']} *{avi.name}\n" if "sha256" in fields else f"# {avi.name}: {fields['sha256_error']}\n"
        sidecar.write_text(text, encoding="utf-8", newline="\n")
    except OSError:
        sidecar = None
    if events is not None:
        events.put(("hash_failed", avi.name, sidecar.name if sidecar else None))


def cache_key(path):
    return os.path.normcase(os.path.abspath(path))


def folder_summaries(folder, prefix=""):
    """[(đường dẫn, nội dung .json hoặc None nếu không đọc được)] của thư mục, xếp theo tên; `prefix`: chỉ các file
    có tên bắt đầu như vậy. Mỗi file chỉ được đọc lại khi giờ sửa hoặc cỡ của nó đổi (xem SUMMARY_CACHE); nội dung
    trả về là bản dùng chung, người gọi không được sửa."""
    try:
        with os.scandir(folder) as listing:
            entries = [entry for entry in listing if entry.name.lower().endswith(".json") and entry.name.startswith(prefix)]
    except OSError:
        return []
    found = []
    for entry in entries:
        key = cache_key(entry.path)
        try:
            info = entry.stat()
            mark = (info.st_mtime_ns, info.st_size)
        except OSError:
            mark = None
        cached = SUMMARY_CACHE.get(key)
        if cached is None or mark is None or cached[0] != mark:
            try:
                summary = read_summary(entry.path)
                if not isinstance(summary, dict):
                    summary = None
            except (OSError, ValueError):
                summary = None
            cached = (mark, summary)
            if mark is not None:
                SUMMARY_CACHE[key] = cached
        found.append((Path(entry.path), cached[1]))
    return sorted(found, key=lambda item: item[0])


def unfinished_clips(folder):
    """Clip mà chương trình bị tắt giữa lúc ghi: .json còn trạng thái 'recording'."""
    found = []
    for path, summary in folder_summaries(folder):
        if summary is None:
            found.append(path.name)
        elif summary.get("status") == "recording":
            found.append(path.with_suffix(".avi").name)
    return found


def uncounted_clips(folder):
    """Clip có hạt đã ghi xong nhưng chưa có số hạt nhặt lại và cũng không có ghi chú vì sao."""
    found = []
    for path, summary in folder_summaries(folder):
        if summary is None:
            continue
        if (
            summary.get("status") == "complete"
            and summary.get("group") != EMPTY_GROUP
            and summary.get("part", 1) == 1
            and summary.get("count_out") is None
            and not summary.get("count_out_note")
            and summary.get("usable") is not False
        ):
            found.append(path.with_suffix(".avi").name)
    return found


def session_size(folder):
    """Cỡ hình của clip hoàn chỉnh đầu tiên trong buổi: (rộng, cao, tên file) hoặc None nếu buổi chưa có clip nào."""
    best = None
    for path, summary in folder_summaries(folder):
        try:
            size = (int(summary["width"]), int(summary["height"]))
        except (ValueError, KeyError, TypeError):
            continue
        if summary.get("status") != "complete":
            continue
        key = (str(summary.get("started_at") or ""), path.name)
        if best is None or key < best[0]:
            best = (key, (*size, summary.get("file", path.name)))
    return best[1] if best else None


def usable_empty_clip(folder, size):
    """Clip băng tải trống mới nhất dùng làm mốc được: đã đóng đúng, không cảnh báo, cùng cỡ hình với camera."""
    for path, summary in reversed(folder_summaries(folder, f"{EMPTY_GROUP}_")):
        if summary is None:
            continue
        if (
            summary.get("status") == "complete"
            and summary.get("part", 1) == 1
            and summary.get("ended_by") in ("stop", "rollover")
            and not summary.get("warnings")
            and not summary.get("flagged")
            and summary.get("usable") is not False
            and (size is None or (summary.get("width"), summary.get("height")) == tuple(size))
        ):
            return summary.get("file", path.with_suffix(".avi").name)
    return None


def black_border(frame):
    """Số cột/hàng đen ở bốn mép: hình dọc bị đặt vào khung ngang (hoặc ngược lại). Hình đen cả thì không tính.

    Một hàng/cột là đen khi ít nhất 99 % điểm ảnh của nó đen: một điểm nhiễu sáng trong dải đen không làm dải
    đó bị đo ngắn đi.
    """
    h, w, channels = frame.shape
    # Số điểm ảnh không đen được phép có trong một hàng / một cột đen.
    spare_row, spare_column = int((1 - BLACK_LINE_SHARE) * w + 1e-6), int((1 - BLACK_LINE_SHARE) * h + 1e-6)

    def black(line, spare):
        return int((line.max(axis=1) > BLACK_LEVEL).sum()) <= spare

    # Việc này chạy trên luồng camera. Hầu hết khung hình không có viền: bốn hàng/cột ngoài cùng không đen thì
    # khỏi xét cả khung (vài chục micro-giây thay vì khoảng 3 ms với hình 720×1280).
    if not (
        black(frame[0], spare_row)
        or black(frame[-1], spare_row)
        or black(frame[:, 0], spare_column)
        or black(frame[:, -1], spare_column)
    ):
        return {"left": 0, "right": 0, "top": 0, "bottom": 0}
    dark = cv2.inRange(np.ascontiguousarray(frame), (0,) * channels, (BLACK_LEVEL,) * channels)  # 255 ở điểm ảnh đen
    rows = w - cv2.reduce(dark, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel() // 255 <= spare_row
    columns = h - cv2.reduce(dark, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel() // 255 <= spare_column

    def edge(flags):
        lit = np.flatnonzero(~flags)  # cột/hàng không đen
        return int(lit[0]) if lit.size else 0

    return {"left": edge(columns), "right": edge(columns[::-1]), "top": edge(rows), "bottom": edge(rows[::-1])}


def inner_region(shape, border):
    """Vùng có hình thật (bỏ viền đen) và phần khung hình mà viền đen chiếm."""
    h, w = shape[:2]
    rows = slice(border["top"], h - border["bottom"])
    columns = slice(border["left"], w - border["right"])
    inner = max(rows.stop - rows.start, 0) * max(columns.stop - columns.start, 0)
    return (rows, columns), 1.0 - inner / float(h * w)


def missing_frames(gaps, period):
    """Ước lượng số khung camera không đưa tới: so thời gian trôi qua với số khung nhận được, từng đoạn 30 khung.

    `period` là chu kỳ BÌNH THƯỜNG của camera (1 / tốc độ bình thường). Đếm theo đoạn chứ không theo từng khoảng
    trống: camera chạy chậm đều (22 khung/giây) không có khoảng trống nào dài bất thường nhưng vẫn mất khung; còn
    một khung chỉ tới trễ thì được bù lại ngay trong đoạn đó. Đoạn thiếu chưa tới nửa khung thì không tính (tốc độ
    camera xê dịch dưới 1,7 % quanh mức bình thường không phải là mất khung).
    """
    if period <= 0:
        return 0
    starts = list(range(0, len(gaps), 30))
    if len(starts) > 1 and len(gaps) - starts[-1] < 15:
        starts.pop()  # đoạn cuối quá ngắn thì gộp vào đoạn trước
    missing = 0.0
    for index, start in enumerate(starts):
        window = gaps[start : starts[index + 1] if index + 1 < len(starts) else len(gaps)]
        short = sum(window) / period - len(window)
        if short >= 0.5:
            missing += short
    return int(round(missing))


def measured_rate(gaps):
    """Tốc độ thật của camera (khung/giây) từ các khoảng giữa những khung liên tiếp; None nếu chưa đủ một đoạn.

    Tính trung bình (số khung / thời gian) chứ không lấy chu kỳ hay gặp nhất: camera ảo đều đặn bỏ một khung mỗi
    vài giây thì tốc độ bình thường của nó phải gồm cả những lần bỏ đó. Chia thành từng đoạn RATE_BLOCK khung và
    bỏ các đoạn lệch quá 5 % so với đoạn điển hình (camera khựng một nhịp, rồi dồn khung): một lần khựng trong
    lúc đo không làm sai mức bình thường.
    """
    blocks = [gaps[start : start + RATE_BLOCK] for start in range(0, len(gaps) - RATE_BLOCK + 1, RATE_BLOCK)]
    blocks = [block for block in blocks if sum(block) > 0]
    if not blocks:
        return None
    rates = [len(block) / sum(block) for block in blocks]
    typical = statistics.median(rates)
    kept = [block for block, rate in zip(blocks, rates) if SLOW_SHARE * typical <= rate <= typical / SLOW_SHARE]
    if not kept:
        return typical
    return sum(len(block) for block in kept) / sum(sum(block) for block in kept)


def normal_rate(reported, measured=None):
    """(tốc độ bình thường của camera, nguồn): mức để so khi tìm khung bị mất.

    Là tốc độ ĐO ĐƯỢC lúc xem trước nếu nó nằm trong 5 % quanh số camera khai báo, hoặc quanh 30 khung/giây mà
    app vẫn nhận (camera khai 60 nhưng thật ra đưa 30): nguồn 'measured', và không bao giờ cao hơn mức đối chiếu.
    Đo được một tốc độ lệch xa hơn (camera 30 chỉ đưa 27) thì đó là camera đang chậm chứ không phải mức bình
    thường: giữ số camera khai báo ('reported'); số khai vô lý hoặc không có thì 30 như app đã đo ('nominal').
    """
    claimed = float(reported) if reported and 20 <= reported <= 120 else None
    if measured:
        for reference in (claimed, NOMINAL_FPS):
            if reference and SLOW_SHARE * reference <= measured <= reference / SLOW_SHARE:
                return min(float(measured), reference), "measured"
    return (claimed, "reported") if claimed else (NOMINAL_FPS, "nominal")


def expected_rate(reported):
    """Tốc độ khung bình thường khi chưa đo được gì: số chính camera khai báo nếu hợp lý, không thì 30 như app đã đo."""
    return normal_rate(reported)[0]


def camera_slow(seconds):
    """TIÊU CHÍ DUY NHẤT cho "camera chậm, đang mất khung": camera đã chậm liên tục `seconds` giây (số đo của
    RateWatch). Dòng trạng thái lúc đang ghi và cảnh báo trong .json cùng gọi hàm này với cùng một số đo, nên không
    bao giờ nói khác nhau."""
    return bool(seconds) and seconds > SLOW_SECONDS


def rate_text(rate):
    """Tốc độ khung viết gọn: 30, 29.4."""
    return f"{rate:.1f}".rstrip("0").rstrip(".")


class RateWatch:
    """Theo dõi tốc độ camera bằng thời điểm của chính các khung, so với tốc độ bình thường `expected`.

    `rate`: tốc độ của khoảng một giây gần nhất. Camera "đang chậm" khi `rate` dưới 95 % mức bình thường;
    `slow_for` là số giây nó đã chậm liên tục tới lúc này, `longest` là quãng chậm dài nhất từ đầu và `longest_fps`
    là tốc độ thấp nhất trong quãng đó. Khi chưa có đủ một giây khung (đầu clip), phần còn thiếu được coi như
    camera đã chạy đúng tốc độ bình thường.
    """

    def __init__(self, expected):
        self.expected = float(expected)
        self.size = max(2, round(self.expected))  # số khoảng giữa hai khung trong khoảng một giây
        self.gaps = collections.deque()
        self.total = 0.0
        self.clock = 0.0
        self.rate = None
        self.since = None  # lúc quãng chậm hiện tại bắt đầu (theo `clock`)
        self.low = None  # tốc độ thấp nhất trong quãng chậm hiện tại
        self.slow_for = 0.0
        self.longest = 0.0
        self.longest_fps = None

    def add(self, gap):
        self.gaps.append(gap)
        self.total += gap
        self.clock += gap
        if len(self.gaps) > self.size:
            self.total -= self.gaps.popleft()
        span = self.total + (self.size - len(self.gaps)) / self.expected
        self.rate = self.size / span if span > 0 else self.expected
        if self.rate < SLOW_SHARE * self.expected:
            if self.since is None:
                self.since, self.low = self.clock, self.rate
            self.low = min(self.low, self.rate)
            self.slow_for = self.clock - self.since
            if self.slow_for > self.longest:
                self.longest, self.longest_fps = self.slow_for, self.low
        else:
            self.since, self.slow_for = None, 0.0


def brightness_drift(values, window):
    """(trôi chậm, nhấp nháy nhanh) của độ sáng trung bình từng khung, với `window` = số khung trong một giây.

    Trôi chậm: chênh lệch lớn nhất giữa các trung bình trượt một giây; đó mới là dấu hiệu phơi sáng chưa khóa
    hoặc đèn thay đổi. Nhấp nháy nhanh: khoảng dao động của từng khung quanh trung bình một giây của nó (đèn nhấp
    nháy theo điện lưới giao thoa với tốc độ khung cho ra một gợn khoảng 1 Hz, cỡ 10 % độ sáng): hình vẫn dùng
    được, và khóa phơi sáng không sửa được nó.
    """
    count = len(values)
    window = max(1, min(int(window), count))
    if count < 2:
        return 0.0, 0.0
    series = np.asarray(values, dtype=np.float64)
    total = np.concatenate(([0.0], np.cumsum(series)))
    smooth = (total[window:] - total[:-window]) / window  # smooth[i] = trung bình của các khung i .. i+window-1
    centre = (window - 1) // 2
    ripple = series[centre : centre + len(smooth)] - smooth
    return float(smooth.max() - smooth.min()), float(ripple.max() - ripple.min())


def landscape_text(width, height):
    return (
        f"Hình đang NGANG ({width}×{height}). Xoay hình trong Camo cho tới khi hình DỌC (cao hơn rộng) "
        "và băng tải chạy từ trên xuống dưới; sau đó bấm ĐÓNG CAMERA rồi MỞ CAMERA lại."
    )


def border_text(border):
    return (
        f"Hình có viền đen (trái {border.get('left', 0)}, phải {border.get('right', 0)}, trên {border.get('top', 0)}, "
        f"dưới {border.get('bottom', 0)} điểm ảnh): Camo đang đặt hình vào khung sai chiều. "
        "Sửa trong Camo cho hình kín khung; KHÔNG phải thêm đèn."
    )


def camera_facts(cap):
    """Những gì chính camera khai báo (tốc độ khung, định dạng điểm ảnh); camera giả trong test không có thì bỏ trống."""
    facts = {"camera_fps_reported": None, "camera_fourcc": None}
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        facts["camera_fps_reported"] = round(fps, 2) if fps > 0 else None
        code = int(cap.get(cv2.CAP_PROP_FOURCC))
        text = "".join(chr((code >> 8 * i) & 0xFF) for i in range(4)) if code > 0 else ""
        facts["camera_fourcc"] = text if text.strip() and text.isprintable() else (str(code) if code else None)
    except Exception:
        pass
    return facts


def warning_notes(summary):
    """[(loại, câu)] những điều cần sửa trước khi ghi tiếp; rỗng nghĩa là clip dùng được.

    `loại` là tên ngắn cố định của nguyên nhân (ghi vào `warning_kinds` của .json): cửa sổ dùng nó để không kể hai
    lần cùng một sự cố mà nó đã thấy lúc đang ghi.
    """
    notes = []
    frames = summary["frames"]
    ended = summary.get("ended_by")
    part = summary.get("part") or 1
    if ended not in ("stop", "rollover"):
        reason = CUT_REASONS.get(ended, str(ended))
        if summary.get("group") == EMPTY_GROUP:  # clip băng tải trống không có số hạt nào để nói tới
            notes.append(("cut", f"Clip bị cắt giữa chừng ({reason}); hãy ghi lại clip băng tải trống này từ đầu."))
        else:
            notes.append(
                ("cut", f"Clip bị cắt giữa chừng ({reason}); video không còn đủ số hạt đã thả, hãy ghi lại nhóm này từ đầu.")
            )
    if summary.get("stored_frames") != frames:
        notes.append(
            (
                "broken_file",
                f"FILE VIDEO HỎNG: chỉ lưu được {summary.get('stored_frames')}/{frames} khung; kiểm tra ổ đĩa và ghi lại clip này.",
            )
        )
    # Phần sau của một clip dài có thể rất ngắn mà clip vẫn đủ dài.
    if frames < 30 and ended != "rollover" and part == 1:
        notes.append(("short", "Clip quá ngắn (dưới 30 khung hình)."))
    lead = summary.get("leading_gap_ms") or 0
    if lead > LEADING_GAP_MS:
        notes.append(
            (
                "lost_head",
                f"Camera đứng hình {lead / 1000:.1f} giây ngay sau khi bấm BẮT ĐẦU GHI (hoặc ổ đĩa mở file chậm); "
                "phần đầu clip không được ghi. Hãy ghi lại nhóm này.",
            )
        )
    tail = summary.get("trailing_gap_ms") or 0
    if tail > TRAILING_GAP_MS:
        notes.append(
            (
                "lost_tail",
                f"Camera đứng hình {tail / 1000:.1f} giây ngay trước khi dừng; phần cuối clip không được ghi. "
                "Hãy ghi lại nhóm này.",
            )
        )
    # Mất khung: cùng một tiêu chí với báo động trên màn hình lúc đang ghi (camera_slow trên số đo của RateWatch,
    # và một khoảng trống dài hơn LONG_GAP_MS). Số khung ước lượng bị mất chỉ là con số đi kèm, tự nó không đánh dấu
    # clip: camera chạy đều ở tốc độ bình thường của nó thì không mất gì.
    expected = summary.get("expected_fps") or NOMINAL_FPS
    if "slow_seconds" in summary:
        slow, slow_fps = camera_slow(summary["slow_seconds"]), summary.get("slow_fps")
        spell = f" suốt {summary['slow_seconds']:.0f} giây liền"
    else:  # .json của bản cũ chỉ có tốc độ trung bình của cả phần
        slow_fps, spell = summary.get("fps_measured"), ""
        slow = bool(frames and slow_fps and slow_fps < SLOW_SHARE * expected)
    missing = summary.get("estimated_missing_frames", 0)
    gap = summary.get("longest_gap_ms", 0)
    if missing and (slow or gap > LONG_GAP_MS):
        notes.append(
            (
                "frames",
                f"Mất khoảng {missing} khung hình (khoảng trống dài nhất {gap:.0f} ms); "
                "đóng bớt chương trình khác, kiểm tra Camo và cáp USB.",
            )
        )
    elif gap > LONG_GAP_MS:
        notes.append(("frames", f"Camera ngừng đưa hình {gap:.0f} ms giữa hai khung; kiểm tra Camo và cáp USB."))
    if summary.get("longest_identical_run", 0) >= 3:
        notes.append(
            (
                "frozen",
                f"Hình đứng yên {summary['longest_identical_run']} khung liên tiếp (Camo treo hoặc điện thoại khóa màn hình).",
            )
        )
    if slow:
        notes.append(
            (
                "slow",
                f"Camera chỉ đưa {slow_fps} khung/giây (bình thường khoảng {rate_text(expected)}){spell}; "
                "đóng bớt chương trình khác, kiểm tra Camo và cáp USB.",
            )
        )
    # Mất hình rải rác: từng đợt chậm ngắn (dưới 2 giây) hay từng khoảng trống dưới LONG_GAP_MS không chạm hai tiêu chí
    # trên, nhưng cộng lại thì cả phần thấp hẳn so với tốc độ bình thường của camera, tức là có hạt không được ghi đủ hình.
    measured = summary.get("fps_measured")
    scattered = bool(
        "slow_seconds" in summary and frames >= SHORT_FRAMES and measured and measured < SHORT_SHARE * expected
    )
    if scattered and not any(kind in ("frames", "slow") for kind, _ in notes):
        notes.append(
            (
                "frames",
                f"Cả phần này chỉ đạt {measured:.1f} khung/giây (bình thường khoảng {rate_text(expected)}): hình bị mất "
                "rải rác trong lúc ghi. Đóng bớt chương trình khác, kiểm tra Camo và cáp USB, rồi ghi lại nhóm này.",
            )
        )
    if frames:  # phần không có khung nào thì không đo được độ sáng
        blackout = summary["brightness_min"] < BLACK_PICTURE  # có lúc hình tắt hẳn
        if summary["brightness_mean"] < BLACK_PICTURE:
            notes.append(("black", "ẢNH ĐEN: điện thoại khóa màn hình, ống kính bị che hoặc Camo chưa kết nối."))
        elif blackout:
            # Hình tắt giữa clip: lời khuyên "thêm đèn" hay "khóa phơi sáng" ở đây là sai.
            notes.append(
                ("black", "ẢNH ĐEN trong một phần clip: điện thoại khóa màn hình, ống kính bị che hoặc Camo mất kết nối.")
            )
        elif summary["brightness_mean"] < 60:
            notes.append(("dark", "Ảnh tối; thêm đèn hoặc tăng phơi sáng rồi khóa lại."))
        if summary["clipped_share_max"] > 0.05:
            notes.append(("clipped", "Có vùng cháy sáng lớn; giảm phơi sáng hoặc che nguồn sáng chiếu thẳng."))
        # Chỉ độ sáng TRÔI CHẬM mới là phơi sáng chưa khóa; gợn nhanh của đèn thì xem remarks_for.
        if not blackout and light_drift(summary) > DRIFT_LIMIT:
            notes.append(("light", "Độ sáng thay đổi nhiều trong clip; phơi sáng chưa được khóa hoặc đèn thay đổi."))
    if (summary.get("black_border_share") or 0) > BORDER_SHARE:
        notes.append(("border", border_text(summary.get("black_border") or {})))
    width, height = summary.get("width"), summary.get("height")
    if width and height and width >= height:
        notes.append(("landscape", landscape_text(width, height)))
    if summary.get("backend") == "DirectShow":
        notes.append(("directshow", DIRECTSHOW_TEXT))
    return notes


def warnings_for(summary):
    """Những điều cần sửa trước khi ghi tiếp; rỗng nghĩa là clip dùng được."""
    return [text for _, text in warning_notes(summary)]


def light_drift(summary):
    """Độ sáng trôi chậm của clip; .json của bản cũ không có số này thì lấy khoảng sáng nhất – tối nhất như trước."""
    drift = summary.get("brightness_drift")
    return summary["brightness_max"] - summary["brightness_min"] if drift is None else drift


def remarks_for(summary):
    """Những điều nên biết nhưng KHÔNG làm clip thành CẦN SỬA (không đặt `flagged`); cửa sổ ghi chúng thành dòng LƯU Ý."""
    remarks = []
    if summary["frames"] and summary["brightness_min"] >= BLACK_PICTURE:
        span = summary["brightness_max"] - summary["brightness_min"]
        if span > DRIFT_LIMIT and light_drift(summary) <= DRIFT_LIMIT:
            share = 100.0 * span / max(summary["brightness_mean"], 1.0)
            remarks.append(
                f"Ánh sáng nhấp nháy nhanh (độ sáng dao động khoảng {share:.0f} %): thường do đèn; thử đổi tốc độ "
                "màn trập trong Camo hoặc dùng đèn khác. Clip vẫn dùng được."
            )
    return remarks


class ClipWriter:
    """Một phần clip = .avi (MJPEG) + .csv (thời điểm từng khung) + .json (thông tin); phần 1 có thêm .jpg.

    Không bao giờ ghi đè. `previous` là thời điểm khung cuối của phần trước (để khoảng trống ở chỗ nối được đo),
    `clip_first` là thời điểm khung đầu tiên của phần 1 (để tính seconds_offset), `asked` là lúc người dùng bấm
    BẮT ĐẦU GHI (để đo khoảng từ lúc đó tới khung đầu tiên được lưu). Cả ba cùng đồng hồ với `stamp` của write().
    """

    def __init__(self, stem, size, info, previous=None, clip_first=None, asked=None):
        self.paths = {suffix: Path(f"{stem}{suffix}") for suffix in SUFFIXES}
        self.picture = Path(f"{stem}{PICTURE}")
        existing = [str(p) for p in (*self.paths.values(), self.picture) if p.exists()]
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
            store_summary(self.paths[".json"], self._header(status="recording"))
        except Exception:
            self.video.release()
            raise
        self.frames = 0
        self.bytes = 0
        self.flat_checks = 0
        self.first = None
        self.last = previous
        self.clip_first = clip_first
        self.asked = asked
        self.lead = 0.0  # số giây từ lúc bấm BẮT ĐẦU GHI tới khung đầu tiên được lưu
        self.gaps = []
        # Tốc độ bình thường của camera (đo lúc xem trước nếu luồng camera cho biết) và số đo "chậm" của phần này:
        # dòng trạng thái lúc đang ghi đọc đúng hai giá trị `watch.longest` và `longest_gap` mà close() ghi vào .json.
        self.expected, self.rate_source = normal_rate(self.info.get("camera_fps_reported"), self.info.get("camera_fps_measured"))
        self.watch = RateWatch(self.expected)
        self.longest_gap = 0.0
        self.brightness = []
        self.clipped = []
        self.previous = None
        self.identical = 0
        self.run = 0
        self.longest_run = 0
        self.border = {"left": 0, "right": 0, "top": 0, "bottom": 0}
        self.border_share = 0.0
        self.region = None
        self.first_frame = None
        self.first_frame_error = None
        self.picture_job = None

    def set_measured_rate(self, measured):
        """Luồng camera vừa đo được tốc độ bình thường trong lúc phần này đang ghi (clip bắt đầu ngay sau khi mở
        camera, lúc mới chỉ có số camera khai báo): tính lại số đo "chậm" từ đầu phần theo mức mới."""
        self.info["camera_fps_measured"] = measured
        expected, source = normal_rate(self.info.get("camera_fps_reported"), measured)
        if (expected, source) != (self.expected, self.rate_source):
            self.expected, self.rate_source = expected, source
            self.watch = RateWatch(expected)
            for gap in self.gaps:
                self.watch.add(gap)

    def _header(self, **extra):
        summary = dict(self.info)
        summary.update(
            file=self.paths[".avi"].name,
            width=self.size[0],
            height=self.size[1],
            orientation="portrait" if self.size[1] > self.size[0] else "landscape",
            **extra,
        )
        return summary

    def _find_border(self, frame, small):
        """Tìm viền đen trong các khung đầu CÓ HÌNH: khung đầu tiên có thể đen hoàn toàn, và đo trên nó thì bỏ sót viền."""
        if float(small.mean()) <= BLACK_PICTURE:
            return
        border = black_border(frame)
        region, share = inner_region(frame.shape, border)
        if 0 < share < 1:
            self.border, self.border_share, self.region = border, round(share, 4), region

    def _first_frame(self, frame):
        """Khung đầu tiên của phần 1 được lưu ra .jpg cạnh clip."""
        if (self.info.get("part") or 1) != 1:
            return
        # Nén và lưu ảnh mất hàng chục mili-giây: làm ở luồng phụ để luồng camera không lỡ khung kế tiếp.
        self.picture_job = threading.Thread(target=self._save_picture, args=(frame.copy(),), name="first-frame", daemon=True)
        self.picture_job.start()

    def _save_picture(self, frame):
        try:
            ok, data = cv2.imencode(PICTURE, frame, [cv2.IMWRITE_JPEG_QUALITY, FIRST_FRAME_QUALITY])
            if not ok:
                raise OSError("không nén được ảnh")
            self.picture.write_bytes(data.tobytes())
            self.first_frame = self.picture.name
        except Exception as exc:  # thiếu ảnh xem thử thì không được làm hỏng clip
            self.first_frame_error = str(exc)

    def write(self, frame, stamp):
        h, w = frame.shape[:2]
        if (w, h) != self.size:
            raise SizeChanged("Camera đổi độ phân giải giữa clip; clip bị dừng.")
        if self.first is None:
            self.first = stamp
            if self.asked is not None:
                self.lead = stamp - self.asked
            self._first_frame(frame)
        if self.last is not None:
            gap = stamp - self.last
            self.gaps.append(gap)
            self.watch.add(gap)
            self.longest_gap = max(self.longest_gap, gap)
        self.last = stamp
        whole = frame[::8, ::8]
        if self.region is None and self.frames < BORDER_FRAMES:
            self._find_border(frame, whole)
        if self.previous is not None and np.array_equal(whole, self.previous):
            self.identical += 1
            self.run += 1
            self.longest_run = max(self.longest_run, self.run + 1)
        else:
            self.run = 0
        self.previous = whole.copy()
        # Độ sáng và vùng cháy sáng chỉ đo trong phần có hình thật: viền đen không được kéo số đo xuống.
        sample = whole if self.region is None else frame[self.region][::8, ::8]
        brightness = float(sample.mean())
        clipped = float((sample.max(axis=2) >= 250).mean())
        self.video.write(frame)
        self.rows.writerow([self.frames, f"{stamp - self.first:.6f}", f"{brightness:.2f}", f"{clipped:.4f}"])
        self.frames += 1
        self.brightness.append(brightness)
        self.clipped.append(clipped)
        if self.frames % 30 == 0:
            self.csv_file.flush()
            size = self.paths[".avi"].stat().st_size
            # cv2.VideoWriter không báo lỗi khi ổ đĩa đầy; dấu hiệu duy nhất là file không lớn thêm.
            self.flat_checks = self.flat_checks + 1 if size <= self.bytes else 0
            self.bytes = size
            if self.flat_checks >= 2:
                raise WriteFailed("Không ghi được vào ổ đĩa (đầy hoặc mất kết nối); clip bị dừng.")

    def close(self, ended_by, error=None, tail=0.0, **extra):
        """`tail`: số giây từ khung cuối đã lưu tới lúc dừng (camera đứng hình ngay trước khi dừng)."""
        try:
            self.video.release()
        finally:
            self.csv_file.close()
        if self.picture_job is not None:
            self.picture_job.join(30)
        check = cv2.VideoCapture(str(self.paths[".avi"]))
        stored = int(check.get(cv2.CAP_PROP_FRAME_COUNT)) if check.isOpened() else 0
        check.release()
        duration = (self.last - self.first) if self.frames > 1 else 0.0
        elapsed = sum(self.gaps)  # với phần 2 trở đi gồm cả khoảng trống ở chỗ nối
        period = statistics.median(self.gaps) if self.gaps else 0.0
        # Độ sáng: tách phần trôi chậm (trung bình từng giây) khỏi gợn nhanh của đèn.
        drift, ripple = brightness_drift(self.brightness, round(self.expected))
        offset = None
        if self.first is not None:
            offset = round(self.first - self.clip_first, 6) if self.clip_first is not None else 0.0
        summary = self._header(
            status="complete",
            ended_by=ended_by,
            error=error,
            frames=self.frames,
            stored_frames=stored,
            bytes=self.paths[".avi"].stat().st_size,
            seconds=round(duration, 3),
            seconds_offset=offset,
            clock_first=round(self.first, 6) if self.first is not None else None,
            clock_last=round(self.last, 6) if self.last is not None else None,
            fps_measured=round(len(self.gaps) / elapsed, 2) if elapsed > 0 else 0.0,
            # Tốc độ bình thường của camera và nó từ đâu ra: 'measured' (đo lúc xem trước), 'reported' (camera tự
            # khai) hoặc 'nominal' (30, khi không có gì khác).
            camera_fps_measured=self.info.get("camera_fps_measured"),
            expected_fps=self.expected,
            expected_fps_source=self.rate_source,
            frame_period_ms=round(period * 1000, 2),
            longest_gap_ms=round(self.longest_gap * 1000, 1),
            # Quãng dài nhất mà camera chậm liên tục (tốc độ một giây dưới 95 % mức bình thường) và tốc độ trung bình
            # trong quãng đó; dài hơn SLOW_SECONDS giây thì clip bị đánh dấu, y như báo động lúc đang ghi.
            slow_seconds=round(self.watch.longest, 2),
            slow_fps=round(self.watch.longest_fps, 1) if self.watch.longest_fps else None,
            # Khung bị mất nằm ở phía camera/Camo; chỉ thấy được qua thời gian giữa các khung. So với tốc độ bình
            # thường của camera, từng đoạn 30 khung: thấy được cả một quãng chậm ngắn lẫn clip chậm đều từ đầu tới cuối.
            estimated_missing_frames=missing_frames(self.gaps, 1.0 / self.expected),
            leading_gap_ms=round(max(self.lead, 0.0) * 1000, 1),
            trailing_gap_ms=round(max(tail, 0.0) * 1000, 1),
            identical_frames=self.identical,
            longest_identical_run=self.longest_run,
            brightness_mean=round(sum(self.brightness) / max(len(self.brightness), 1), 2),
            brightness_min=round(min(self.brightness, default=0.0), 2),
            brightness_max=round(max(self.brightness, default=0.0), 2),
            brightness_drift=round(drift, 2),
            brightness_ripple=round(ripple, 2),
            clipped_share_max=round(max(self.clipped, default=0.0), 4),
            black_border=dict(self.border),
            black_border_share=self.border_share,
            first_frame=self.first_frame,
            first_frame_error=self.first_frame_error,
            codec="MJPEG",
            jpeg_quality=JPEG_QUALITY,
            avi_header_fps=NOMINAL_FPS,
            sha256=None,
            **extra,
        )
        notes = warning_notes(summary)
        summary["warnings"] = [text for _, text in notes]
        summary["warning_kinds"] = [kind for kind, _ in notes]  # tên ngắn của từng cảnh báo, cùng thứ tự
        summary["remarks"] = remarks_for(summary)  # điều nên biết, không làm clip thành CẦN SỬA
        # Một dấu duy nhất cho người làm dữ liệu. Cửa sổ còn đặt nó thành true cho mọi phần của clip khi có báo
        # động lúc đang ghi (ghi vào `live_alarms`) hoặc khi một phần khác của clip có cảnh báo.
        summary["flagged"] = bool(summary["warnings"])
        store_summary(self.paths[".json"], summary)
        return summary


class Recorder(threading.Thread):
    """Một luồng đọc camera; đang ghi thì khung nào đọc được cũng được lưu. Mỗi yêu cầu đều có trả lời."""

    clock = staticmethod(time.perf_counter)  # đồng hồ đóng dấu từng khung, lấy ngay sau khi đọc; test thay bằng đồng hồ ảo

    def __init__(self, source, factory=None, part_bytes=None):
        super().__init__(name="coffee-recorder", daemon=True)
        self.source = source
        self.factory = factory or cv2.VideoCapture
        self.part_bytes = part_bytes or PART_BYTES
        self.preview = queue.Queue(maxsize=2)  # khung xem trước: đầy thì bỏ
        # started / part / saved / close_failed / hash_failed / rejected / idle / error / closed: không được mất
        self.events = queue.SimpleQueue()
        self.requests = queue.SimpleQueue()
        self.stop_event = threading.Event()
        # Luồng camera giữ khóa khi xử lý một khung, KHÔNG giữ khi đang chờ cap.read(): nhờ vậy cửa sổ
        # đóng được clip (force_finish) lúc camera treo.
        self.lock = threading.RLock()
        self.writer = None
        self.base_stem = None
        self.clip_first = None
        self.part_jsons = []
        self.closing = []  # các phần của clip đang ghi còn đang được đóng ở luồng phụ
        self.done = (0, 0)  # khung và byte của các phần đã đóng trong clip đang ghi
        self.lead = 0.0  # số giây từ lúc bấm BẮT ĐẦU GHI tới khung đầu tiên được lưu của clip đang ghi
        self.facts = {}
        # Tốc độ bình thường của camera: lúc đầu là số camera khai báo, sau khoảng 5 giây xem trước là tốc độ đo được
        # (xem normal_rate). `watch` đo tốc độ lúc chỉ xem; lúc đang ghi thì số đo là của chính clip (writer.watch).
        self.expected_fps = NOMINAL_FPS
        self.rate_source = "nominal"
        self.rate_gaps = []  # các khoảng giữa hai khung liên tiếp dùng để đo tốc độ bình thường
        self.rate_skipped = 0
        self.rate_final = False
        self.watch = RateWatch(self.expected_fps)
        self.interrupted = False  # vòng này luồng camera đã dừng đọc để mở/đóng file: khoảng trống đó không phải của camera
        self.hashers = []
        # Đang mở hoặc đóng file của clip: lúc đó luồng camera không đọc camera và không gửi hình xem trước.
        # Cửa sổ không được coi khoảng lặng đó là camera treo.
        self.busy = False

    def start_clip(self, stem, info, size=None, asked=None):
        """`size`: cỡ hình (rộng, cao) mà clip phải có; camera đang đưa cỡ khác thì từ chối.

        `asked`: lúc người dùng bấm BẮT ĐẦU GHI theo `clock` (mặc định: ngay bây giờ). Từ lúc đó tới khung đầu
        tiên được lưu mà lâu thì phần đầu clip đã mất, y như phần cuối khi camera đứng hình trước lúc dừng.
        """
        self.requests.put(("start", stem, info, size, self.clock() if asked is None else asked))

    def stop_clip(self):
        self.requests.put(("stop", self.clock()))

    def close(self):
        self.stop_event.set()

    def force_finish(
        self,
        ended_by="camera_stalled",
        error="Camera treo; clip được đóng từ cửa sổ.",
        wait=0.2,
        refusal="Camera đang treo nên chưa ghi được.",
    ):
        """Gọi từ luồng giao diện khi luồng camera kẹt trong cap.read(): đóng clip để file không bị bỏ dở.

        `wait`: chờ tối đa ngần này giây nếu luồng camera đang bận xử lý một khung (nó không giữ khóa khi kẹt).
        `refusal`: câu trả lời cho yêu cầu bắt đầu ghi còn đang chờ (đóng cửa sổ thì lý do không phải là camera treo).
        """
        if not self.lock.acquire(timeout=wait):
            return False
        try:
            stopped = self._pending_stop(refusal)  # clip được đóng ở đây nên các yêu cầu còn chờ không còn ý nghĩa
            if self.writer is None:
                return False
            now = self.clock()
            return self._finish(ended_by, error, tail=self._tail(min(now, stopped if stopped is not None else now)))
        finally:
            self.lock.release()

    def _pending_stop(self, refusal):
        """Lấy hết các yêu cầu còn chờ: trả về thời điểm bấm DỪNG GHI nếu có; yêu cầu bắt đầu ghi thì trả lời `refusal`."""
        stopped = None
        while True:
            try:
                request = self.requests.get_nowait()
            except queue.Empty:
                return stopped
            if request[0] == "start":
                self.events.put(("rejected", refusal))
            else:
                stopped = request[1]

    def _tail(self, until):
        """Số giây từ khung cuối đã lưu tới lúc dừng `until`: phần cuối clip không được ghi.

        Clip chưa lưu được khung nào thì khoảng từ lúc bấm BẮT ĐẦU GHI tới lúc dừng là phần ĐẦU bị mất.
        """
        writer = self.writer
        if writer.last is not None:
            return max(0.0, until - writer.last)
        if writer.asked is not None:
            writer.lead = max(0.0, until - writer.asked)
        return 0.0

    def wait_hashes(self, timeout):
        deadline = time.monotonic() + timeout
        for hasher in list(self.hashers):
            hasher.join(max(0.0, deadline - time.monotonic()))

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

    def _finish(self, ended_by, error=None, tail=0.0):
        """Đóng phần cuối của clip đang ghi (cả clip nếu chỉ có một phần) và báo 'saved'."""
        with self.lock:
            if self.writer is None:
                return False
            self.busy = self.interrupted = True
            try:
                return self._close_last(ended_by, error, tail)
            finally:
                self.busy = False

    def _close_last(self, ended_by, error, tail):
        writer, self.writer = self.writer, None
        for closed in self.closing:  # các phần trước còn đang được đóng ở luồng phụ: 'part' phải tới trước 'saved'
            closed.wait(60)
        self.closing = []
        # Số hạt là của cả clip, không phải của từng file: phần cuối ghi tổng số phần vào mọi phần.
        extra = {"parts_total": writer.info.get("part") or 1, "count_scope": "clip"}
        try:
            summary = writer.close(ended_by, error, tail=tail, **extra)
        except Exception as exc:
            # File .json còn trạng thái 'recording' nên clip vẫn bị coi là chưa hoàn tất; camera chạy tiếp.
            self.events.put(("close_failed", str(writer.paths[".avi"]), error_text(exc), True))
            return False
        json_path = str(writer.paths[".json"])
        for earlier in list(self.part_jsons):
            try:
                update_summary(earlier, **extra)
            except (OSError, ValueError) as exc:
                summary.setdefault("parts_total_errors", []).append(f"{Path(earlier).name}: {error_text(exc)}")
        self.part_jsons.append(json_path)
        hasher = threading.Thread(
            target=add_hash, name=f"add_hash-{writer.paths['.avi'].name}", args=(json_path, self.events), daemon=True
        )
        hasher.start()
        self.hashers.append(hasher)
        self.events.put(("saved", summary, json_path))
        return True

    def _close_part(self, writer, closed, before):
        """Luồng phụ: đóng một phần đã đầy của clip dài (ghi chỉ mục, kiểm tra lại file, ghi .json) rồi tính mã."""
        json_path = str(writer.paths[".json"])
        try:
            summary, failure = None, None
            try:
                summary = writer.close("rollover")
            except Exception as exc:
                failure = error_text(exc)
            if before is not None:
                before.wait(60)  # sự kiện của các phần tới cửa sổ theo đúng thứ tự phần
            if summary is None:
                self.events.put(("close_failed", str(writer.paths[".avi"]), failure, False))
                return
            self.part_jsons.append(json_path)
            self.events.put(("part", summary, json_path))
        finally:
            closed.set()
        add_hash(json_path, self.events)

    def _handle_requests(self, frame, backend, stamp):
        """Trả lời mọi yêu cầu đang chờ. Trả về True nếu vừa mở một clip mới."""
        opened = False
        while True:
            try:
                request = self.requests.get_nowait()
            except queue.Empty:
                return opened
            if request[0] == "start":
                if self.writer is not None:
                    self.events.put(("rejected", "Đang ghi một clip khác; bấm DỪNG GHI trước."))
                    continue
                h, w = frame.shape[:2]
                wanted = request[3]
                if wanted is not None and tuple(wanted) != (w, h):
                    self.events.put(
                        (
                            "rejected",
                            f"Hình camera đang là {w}×{h}, khác cỡ {wanted[0]}×{wanted[1]} của các clip đã ghi "
                            "trong buổi này. Sửa lại trong Camo, hoặc đổi sang tên buổi mới.",
                        )
                    )
                    continue
                self.busy = self.interrupted = True
                try:
                    self.base_stem = unique_stem(request[1])
                    facts = dict(self.facts)
                    if not self.rate_final:
                        # Clip bắt đầu trước khi đo xong tốc độ bình thường: dùng những gì đã đo được tới lúc này.
                        early = measured_rate(self.rate_gaps)
                        facts["camera_fps_measured"] = round(early, 2) if early else None
                    info = dict(request[2], clip=self.base_stem.name, part=1, backend=backend, **facts)
                    self.writer = ClipWriter(self.base_stem, (w, h), info, asked=request[4])
                    self.clip_first = None
                    self.part_jsons = []
                    self.closing = []
                    self.done = (0, 0)
                    self.lead = 0.0
                    opened = True
                    self.events.put(("started", str(self.writer.paths[".avi"])))
                except Exception as exc:
                    self.events.put(("rejected", error_text(exc)))
                finally:
                    self.busy = False
            elif self.writer is not None:
                # Khung vừa tới chưa được lưu. Camera đứng hình trước lúc bấm dừng thì khoảng đó là phần cuối bị mất.
                self._finish("stop", tail=self._tail(min(stamp, request[1])))
            else:
                self.events.put(("idle",))

    def _rollover(self):
        old = self.writer
        info = dict(old.info, part=(old.info.get("part") or 1) + 1)
        if self.clip_first is None:
            self.clip_first = old.first
        # Mở phần mới trước rồi mới đóng phần cũ: nếu không mở được thì phần cũ vẫn được đóng kèm lý do lỗi.
        self.interrupted = True
        try:
            following = ClipWriter(
                unique_stem(f"{self.base_stem}_p{info['part']:02d}"),
                old.size,
                info,
                previous=old.last,
                clip_first=self.clip_first,
            )
        except Exception as exc:
            self._finish("write_error", f"Không mở được phần tiếp theo của clip: {exc}")
            return
        self.done = (self.done[0] + old.frames, self.done[1] + old.bytes)
        self.writer = following
        # Phần cũ được đóng ở luồng phụ: việc đó mất tới vài chục mili-giây, đủ để luồng camera lỡ một khung
        # đúng ở chỗ nối hai phần.
        closed = threading.Event()
        worker = threading.Thread(
            target=self._close_part,
            args=(old, closed, self.closing[-1] if self.closing else None),
            name=f"close-{old.paths['.avi'].name}",
            daemon=True,
        )
        self.closing.append(closed)
        self.hashers.append(worker)
        worker.start()

    def _record(self, frame, stamp):
        # Chỉ chuyển phần ngay trước khi có khung để ghi vào phần mới: bấm DỪNG GHI đúng lúc đó thì
        # không sinh ra một phần rỗng.
        if self.writer.bytes > self.part_bytes:
            self._rollover()
            if self.writer is None:
                return
        try:
            self.writer.write(frame, stamp)
        except WriteFailed as exc:
            self._finish("write_error", str(exc))
            return
        except SizeChanged as exc:
            # Chỉ clip dừng (với lý do riêng); camera vẫn chạy và hình xem trước hiện cỡ mới.
            self._finish("size_changed", str(exc))
            return
        if self.writer.asked is not None:  # phần 1: khung đầu tiên của clip tới sau lúc bấm nút bao lâu
            self.lead = self.writer.lead
        if self.writer.frames % 150 == 0:
            free = shutil.disk_usage(self.writer.paths[".avi"].parent).free
            if free < MIN_FREE_RUNNING:
                self._finish("disk_full", "Ổ đĩa còn dưới 1 GB nên clip đã tự dừng.")

    def _progress(self):
        """(khung, byte, phần, giây từ lúc bấm BẮT ĐẦU GHI tới khung đầu tiên) của clip đang ghi; None nếu không ghi."""
        writer = self.writer
        if writer is None:
            return None
        return (self.done[0] + writer.frames, self.done[1] + writer.bytes, writer.info.get("part") or 1, self.lead)

    def _rates(self):
        """Số đo tốc độ cho dòng trạng thái. Đang ghi: của chính phần đang ghi, đúng những giá trị sẽ vào .json."""
        writer = self.writer
        rates = {
            "reported_fps": self.facts.get("camera_fps_reported"),
            "measured_fps": self.facts.get("camera_fps_measured"),
            "rate_source": self.rate_source,
        }
        if writer is not None:
            rates.update(
                expected_fps=writer.expected,
                rate_fps=writer.watch.rate,
                slow_for=writer.watch.slow_for,
                slow_seconds=writer.watch.longest,
                slow_fps=writer.watch.longest_fps,
                longest_gap_ms=round(writer.longest_gap * 1000, 1),  # làm tròn như trong .json: hai nơi in cùng một số
            )
        else:
            rates.update(
                expected_fps=self.expected_fps,
                rate_fps=self.watch.rate,
                slow_for=self.watch.slow_for,
                slow_seconds=0.0,
                slow_fps=None,
                longest_gap_ms=0.0,
            )
        return rates

    def _pace(self, gap):
        """Một khoảng giữa hai khung liên tiếp của camera: đo tốc độ bình thường (một lần, lúc mới mở) và tốc độ hiện tại."""
        if self.interrupted:
            # Luồng này vừa dừng đọc camera để mở/đóng file của clip: khoảng trống đó không nói gì về camera.
            self.watch = RateWatch(self.expected_fps)
            return
        self.watch.add(gap)
        if self.rate_final:
            return
        if self.rate_skipped < RATE_SKIP:
            self.rate_skipped += 1
            return
        self.rate_gaps.append(gap)
        if len(self.rate_gaps) % RATE_BLOCK:
            return
        # Sau mỗi đoạn đã có một ước lượng tạm (camera khai 60 mà đưa 30 không bị báo "chậm" trong mấy giây đầu);
        # sau RATE_BLOCKS đoạn thì chốt, ghi vào thông tin của các clip và không đo lại nữa.
        measured = measured_rate(self.rate_gaps)
        measured = round(measured, 2) if measured else None
        expected, self.rate_source = normal_rate(self.facts.get("camera_fps_reported"), measured)
        if len(self.rate_gaps) >= RATE_BLOCK * RATE_BLOCKS:
            self.rate_final = True
            self.facts["camera_fps_measured"] = measured
        if expected != self.expected_fps:
            self.expected_fps = expected
            self.watch = RateWatch(expected)
        with self.lock:
            # Clip đang ghi đã bắt đầu trước khi có số đo này (ngay sau khi mở camera): cho nó mức bình thường vừa đo.
            if measured and self.writer is not None and self.writer.rate_source != "measured":
                self.writer.set_measured_rate(measured)

    def run(self):
        cap = None
        failure = None
        ended_by = "window_closed"
        try:
            cap, frame, backend = self._open()
            stamp = self.clock()
            self.facts = dict(camera_facts(cap), camera_fps_measured=None)
            self.expected_fps, self.rate_source = normal_rate(self.facts.get("camera_fps_reported"))
            self.watch = RateWatch(self.expected_fps)
            h, w = frame.shape[:2]
            self.events.put(("opened", backend, w, h))
            recent = collections.deque(maxlen=30)
            previous = None
            run = 0
            while not self.stop_event.is_set():
                self.interrupted = False
                with self.lock:
                    opened = self._handle_requests(frame, backend, stamp)
                    # Khung đang cầm được đọc trước khi clip mở, và mở file mất hàng chục mili-giây: nếu ghi nó thì
                    # ngay sau khung đầu tiên của clip sẽ có một lỗ. Clip bắt đầu từ khung camera đưa kế tiếp.
                    if self.writer is not None and not opened:
                        self._record(frame, stamp)
                    writing = self._progress()
                    rates = self._rates()
                recent.append(stamp)
                fps = (len(recent) - 1) / (recent[-1] - recent[0]) if len(recent) > 1 and recent[-1] > recent[0] else 0.0
                h, w = frame.shape[:2]
                small = frame[::8, ::8]
                # Phát hiện ngay cả khi chưa ghi: hình đứng yên, viền đen, ảnh đen.
                run = run + 1 if previous is not None and np.array_equal(small, previous) else 0
                previous = small.copy()
                if not self.preview.full():  # cửa sổ chưa kịp lấy khung trước thì khỏi chuẩn bị khung này
                    region, share = inner_region(small.shape, black_border(small))
                    inner = small[region] if 0 < share < 1 else small
                    if share > 0:
                        # Mẫu 1/8 làm tròn viền lên bội số của 8 điểm ảnh (viền 10 điểm ảnh thành 16). Báo động phải
                        # dùng đúng phép đo mà .json dùng: đo lại trên cả khung (khoảng 3 ms, chỉ khi mẫu thấy viền).
                        share = inner_region(frame.shape, black_border(frame))[1]
                    scale = 960 / max(w, h)
                    try:
                        self.preview.put_nowait(
                            (
                                frame if scale >= 1 else cv2.resize(frame, (round(w * scale), round(h * scale))),
                                w,
                                h,
                                fps,
                                float(inner.mean()),
                                writing[:2] if writing else None,  # (khung, byte) của cả clip đang ghi
                                {
                                    "identical": run + 1 if run else 0,
                                    "border_share": share,
                                    "part": writing[2] if writing else 0,
                                    "lead_ms": round(writing[3] * 1000, 1) if writing else 0.0,
                                    **rates,
                                },
                            )
                        )
                    except queue.Full:
                        pass
                ok, frame = cap.read()
                now = self.clock()
                if not ok or frame is None:
                    raise RuntimeError("Camera không trả ảnh / đã mất kết nối.")
                self._pace(now - stamp)
                stamp = now
        except Exception as exc:
            failure = str(exc)
            ended_by = "camera_error"
        finally:
            with self.lock:
                # Cửa sổ đóng đúng lúc một yêu cầu DỪNG GHI còn chưa được đọc: clip đó đã được người dùng dừng
                # đàng hoàng, không phải bị cắt vì đóng cửa sổ.
                stopped = None if failure else self._pending_stop("Chương trình đang đóng nên clip chưa được ghi.")
                if self.writer is not None:
                    now = self.clock()
                    if stopped is not None:
                        self._finish("stop", tail=self._tail(min(now, stopped)))
                    else:
                        self._finish(ended_by, failure, tail=self._tail(now))
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            # Báo lỗi ngay sau khi clip đã đóng, không chờ tính mã kiểm tra: cửa sổ biết camera đã dừng
            # và vẫn giữ luồng này cho tới sự kiện 'closed'.
            if failure:
                self.events.put(("error", failure))
            for hasher in list(self.hashers):
                hasher.join()
            self.events.put(("closed",))


class RecorderWindow(QWidget):
    def __init__(self, factory=None):
        super().__init__()
        self.setWindowTitle("Coffee Sorter · Quay video dữ liệu")
        self.resize(1280, 860)
        self.factory = factory
        self.recorder = None
        self.retired = []  # luồng cũ còn đang đóng file
        self.opened = False
        self.recording = False
        self.waiting = False  # đã gửi yêu cầu, chờ luồng camera trả lời
        self.clip_jsons = []  # mọi phần của clip vừa ghi
        self.clip_info = None
        self.next_info = None
        self.count_pending = False
        self.clip_discarded = False
        self.clip_flagged = False  # clip đang ghi/vừa ghi có điều cần sửa: không được báo "đạt"
        self.clip_reasons = []  # từng lý do CẦN SỬA của clip đó (mỗi lý do có một dòng trong nhật ký)
        self.clip_live = []  # ... trong đó những lý do chỉ cửa sổ thấy lúc đang ghi; được ghi thêm vào .json
        self.reason_kinds = {}  # lý do -> (loại, thấy lúc đang ghi?): để không kể hai lần cùng một sự cố
        self.remarks_said = set()  # các dòng LƯU Ý của clip đang ghi/vừa ghi đã nói rồi (clip nhiều phần)
        self.count_saved = None  # số hạt nhặt lại đã lưu cho clip vừa ghi (để sửa lại được nếu gõ nhầm)
        self.count_fixing = False  # đang sửa một số đã lưu
        self.rate_said = False  # đã ghi dòng về tốc độ bình thường của camera đang mở
        self.keep_confirmed = False  # người dùng đã trả lời "vẫn dùng" cho clip có dòng CẦN SỬA
        self.cut_by = None  # clip vừa rồi bị cắt vì lý do gì (ended_by), None nếu dừng bình thường
        # Lời nhắc đứng đầu dòng trạng thái, nền đỏ, cho tới khi clip sau bắt đầu: hình xem trước vẽ lại dòng
        # trạng thái 30 lần mỗi giây nên một câu đặt một lần sẽ biến mất ngay.
        self.banner = ""
        self.clip_frames = 0
        self.alarms_logged = set()
        self.busy_since = None
        self.clip_started = 0.0
        self.last_frame = 0.0
        self.open_started = 0.0
        self.last_force = 0.0
        self.stalled = False
        self.polling = False
        self.notices = []  # cảnh báo phải bấm mới tắt, hiện sau khi poll xử lý xong
        self.camera_text = ""
        self.camera_size = None
        self.landscape_warned = False
        self.announced = set()
        # Đọc trước các file .json của thư mục buổi (một lần, ngay sau khi tên buổi được gõ xong) để lúc bấm
        # BẮT ĐẦU GHI không phải đọc gì nữa.
        self.warm = QTimer(self)
        self.warm.setSingleShot(True)
        self.warm.setInterval(600)
        self.warm.timeout.connect(self._warm_folder)
        layout = QVBoxLayout(self)
        self.status = QLabel("Chưa mở camera.")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(STATUS_PLAIN)
        layout.addWidget(self.status)
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        left = QVBoxLayout()
        body.addLayout(left, 3)
        form = QFormLayout()
        self.camera = QLineEdit(self._saved_camera())
        form.addRow("Camera ID (cùng số với ô Camera trong app):", self.camera)
        row = QHBoxLayout()
        self.root = QLineEdit(str(DEFAULT_ROOT))
        self.root.textChanged.connect(self._show_folder)
        self.browse = QPushButton("Chọn thư mục")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.root)
        row.addWidget(self.browse)
        form.addRow("Thư mục lưu (không dấu):", row)
        self.session = QLineEdit(f"{datetime.now():%Y-%m-%d}-buoi1")
        self.session.textChanged.connect(self._show_folder)
        form.addRow("Tên buổi quay:", self.session)
        self.folder = QLabel()
        self.folder.setWordWrap(True)
        form.addRow("Thư mục của buổi:", self.folder)
        self.group = QComboBox()
        self.group.addItem("— chọn nhóm cho clip sắp ghi —", "")
        for slug, label in GROUPS:
            self.group.addItem(label, slug)
        form.addRow("Nhóm hạt trong clip:", self.group)
        self.count_in = QSpinBox()
        self.count_in.setRange(0, 999)
        form.addRow("Số hạt thả vào:", self.count_in)
        # Lăn chuột khi con trỏ nằm trên hai ô này không được làm đổi nhóm hay số hạt.
        self.no_wheel = (self.group, self.count_in)
        for widget in self.no_wheel:
            widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            widget.installEventFilter(self)
        self.belt_speed = QLineEdit()
        form.addRow("Tốc độ băng tải (nấc chỉnh, nếu có):", self.belt_speed)
        self.note = QLineEdit()
        form.addRow("Ghi chú trước khi ghi (cho clip sắp ghi):", self.note)
        left.addLayout(form)
        buttons = QHBoxLayout()
        self.open_btn = QPushButton("MỞ CAMERA")
        self.open_btn.clicked.connect(self.open_camera)
        self.close_btn = QPushButton("ĐÓNG CAMERA")
        self.close_btn.clicked.connect(self.close_camera)
        self.start_btn = QPushButton("BẮT ĐẦU GHI")
        self.start_btn.clicked.connect(self.start_clip)
        self.stop_btn = QPushButton("DỪNG GHI")
        self.stop_btn.clicked.connect(self.stop_clip)
        for button in (self.open_btn, self.close_btn, self.start_btn, self.stop_btn):
            buttons.addWidget(button)
        left.addLayout(buttons)
        after = QHBoxLayout()
        self.count_out = QLineEdit()
        # Chỉ chữ số, tối đa ba chữ. Ô trống vẫn "hợp lệ" để Enter trên ô trống tới được save_count_out và
        # người dùng được nhắc nhập số (với QIntValidator thì Enter trên ô trống không làm gì, còn dấu '+' gõ được).
        self.count_out.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]{0,3}"), self))
        self.count_out.setMaxLength(3)
        self.count_out.setPlaceholderText("chưa nhập")
        self.count_out.setMaximumWidth(110)
        self.count_out.returnPressed.connect(self.save_count_out)
        self.save_count = QPushButton("LƯU SỐ HẠT NHẶT LẠI")
        self.save_count.clicked.connect(self.save_count_out)
        self.skip_count = QPushButton("KHÔNG ĐẾM ĐƯỢC")
        self.skip_count.clicked.connect(self.skip_count_out)
        self.discard_btn = QPushButton("CLIP HỎNG – BỎ")
        self.discard_btn.clicked.connect(self.discard_clip)
        self.fix_count = QPushButton("SỬA SỐ ĐÃ LƯU")
        self.fix_count.clicked.connect(self.fix_saved_count)
        after.addWidget(QLabel("Số hạt nhặt lại ở cuối băng tải:"))
        after.addWidget(self.count_out)
        after.addWidget(self.save_count, 1)
        left.addLayout(after)
        after_note = QHBoxLayout()
        self.count_note = QLineEdit()
        self.count_note.setPlaceholderText("ví dụ: 1 hạt rơi ra ngoài băng tải")
        self.count_note.returnPressed.connect(self.save_count_out)
        after_note.addWidget(QLabel("Ghi chú sau khi ghi (lý do lệch số, sự cố):"))
        after_note.addWidget(self.count_note, 1)
        left.addLayout(after_note)
        other = QHBoxLayout()
        other.addWidget(self.skip_count)
        other.addWidget(self.discard_btn)
        other.addWidget(self.fix_count)
        left.addLayout(other)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        left.addWidget(self.log, 1)
        self.view = QLabel()
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setMinimumSize(360, 480)
        self.view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        right = QVBoxLayout()
        body.addLayout(right, 2)
        right.addWidget(self.view, 1)
        # Hướng băng tải không kiểm tra tự động được (điện thoại gắn ngược vẫn cho hình DỌC): luôn nhắc ngay dưới hình.
        self.direction = QLabel(DIRECTION_TEXT)
        self.direction.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.direction.setStyleSheet("font-weight:bold;padding:2px;")
        right.addWidget(self.direction)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(30)
        self._show_folder()
        self._buttons()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and obj in self.no_wheel:
            event.ignore()
            return True
        return super().eventFilter(obj, event)

    def _saved_camera(self):
        try:
            return str(json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))["camera"])
        except (OSError, ValueError, KeyError):
            return str(config.DEFAULTS["camera"])

    def _app_settings(self):
        """Ảnh chụp cấu hình app lúc ghi; khóa nào chưa lưu thì lấy mặc định của app, như app làm."""
        try:
            saved = json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        return {key: saved.get(key, config.DEFAULTS.get(key)) for key in ("lanes", "trigger_fraction", "direction")}

    def _show_folder(self):
        try:
            self.folder.setText(str(Path(self.root.text().strip()) / safe_name(self.session.text())))
        except ValueError:
            self.folder.setText("(chưa có tên buổi hợp lệ)")
        self.warm.start()

    def _warm_folder(self):
        if self.recording or self.waiting or not self.root.text().strip():
            return
        try:
            folder_summaries(Path(self.root.text().strip()) / safe_name(self.session.text()))
        except ValueError:
            pass

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu video", self.root.text())
        if path:
            self.root.setText(path)

    def _buttons(self):
        busy = self.recording or self.waiting
        pending = self.count_pending and not busy
        self.open_btn.setEnabled(self.recorder is None)
        self.close_btn.setEnabled(self.recorder is not None and not busy)
        self.start_btn.setEnabled(self.opened and not busy)
        self.stop_btn.setEnabled(self.recording and not self.waiting)
        for widget in (self.save_count, self.skip_count, self.count_out, self.count_note):
            widget.setEnabled(pending)
        self.discard_btn.setEnabled(bool(self.clip_jsons) and not busy and not self.clip_discarded)
        self.fix_count.setEnabled(
            bool(self.clip_jsons) and self.count_saved is not None and not self.count_pending and not busy and not self.clip_discarded
        )
        for field in (self.root, self.browse, self.session, self.group, self.count_in, self.note, self.belt_speed):
            field.setEnabled(not busy)
        self.camera.setEnabled(self.recorder is None)

    def say(self, text):
        self.log.appendPlainText(f"{datetime.now():%H:%M:%S} {text}")

    def beep(self):
        """Tiếng báo của Windows: người dùng đang đứng ở băng tải, không nhìn màn hình."""
        QApplication.beep()

    def _idle_status(self, text, alarm=False):
        """Dòng trạng thái khi không ghi. Clip vừa rồi bị cắt hoặc cần sửa thì lời nhắc đó luôn đứng đầu, nền đỏ."""
        if self.banner:
            text = f"{self.banner} | {text}"
        self.status.setStyleSheet(STATUS_ALARM if alarm or self.banner else STATUS_PLAIN)
        self.status.setText(text)

    def _flag(self, reason, live=False, line=None, kind=None):
        """Clip đang ghi/vừa ghi có điều cần sửa: không bao giờ được báo "đạt".

        Mỗi lý do có đúng một dòng trong nhật ký (`line`, mặc định "CẦN SỬA: lý do") và được nhớ lại để hiện
        trong hộp cảnh báo sau clip. `live`: lý do chỉ cửa sổ thấy lúc đang ghi (không nằm trong `warnings` của
        .json); những lý do đó được ghi thêm vào .json khi clip đóng. `kind`: loại sự cố (xem warning_notes).
        """
        self.clip_flagged = True
        if reason in self.clip_reasons:
            return
        self.clip_reasons.append(reason)
        self.reason_kinds[reason] = (kind, live)
        if live:
            self.clip_live.append(reason)
        self.say(line or f"CẦN SỬA: {reason}")

    def _reasons(self):
        """Các lý do CẦN SỬA để hiện cho người dùng: sự cố cửa sổ thấy lúc đang ghi mà file .json cũng có cảnh báo
        cùng loại thì chỉ kể một lần, bằng câu của file (có số đo)."""
        filed = {kind for kind, live in self.reason_kinds.values() if kind and not live}
        kept = []
        for reason in self.clip_reasons:
            kind, live = self.reason_kinds.get(reason, (None, False))
            if not (live and kind in filed):
                kept.append(reason)
        return kept

    # Ba hàm dưới đây là những chỗ duy nhất hiện hộp thoại chặn chương trình; test thay chúng để không bị đứng.
    def warn(self, title, text):
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        button = box.addButton("Đã hiểu", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(button)
        box.setEscapeButton(button)
        box.exec()

    def ask_text(self, title, label, accept="Lưu", cancel="Trở lại", safe=False):
        """Hỏi một dòng chữ; trả về None nếu người dùng bấm nút trở lại. `safe`: Enter rơi vào nút trở lại."""
        dialog = QInputDialog(self)
        dialog.setInputMode(QInputDialog.InputMode.TextInput)
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        dialog.setOkButtonText(accept)
        dialog.setCancelButtonText(cancel)
        box = dialog.findChild(QDialogButtonBox)
        if safe and box is not None:
            back = box.button(QDialogButtonBox.StandardButton.Cancel)
            forward = box.button(QDialogButtonBox.StandardButton.Ok)
            if back is not None and forward is not None:
                forward.setDefault(False)
                back.setAutoDefault(True)
                back.setDefault(True)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.textValue().strip()

    def choice_box(self, title, text, proceed, back):
        """Hộp hỏi hai nút tiếng Việt; Enter và Esc luôn rơi vào nút an toàn `back`."""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self)
        go = box.addButton(proceed, QMessageBox.ButtonRole.DestructiveRole)
        stay = box.addButton(back, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stay)
        box.setEscapeButton(stay)
        return box, go

    def choose(self, title, text, proceed, back):
        box, go = self.choice_box(title, text, proceed, back)
        box.exec()
        return box.clickedButton() is go

    def confirm_close(self):
        return self.choose("Đang ghi", "Đang ghi một clip. Dừng ghi và đóng chương trình?", "Dừng ghi và đóng", "Ghi tiếp")

    def confirm_close_unsaved(self):
        clip = Path(self.clip_jsons[0]).stem if self.clip_jsons else "vừa ghi"
        return self.choose(
            "Chưa lưu số hạt",
            f"Clip {clip} chưa có số hạt nhặt lại. Đóng chương trình thì số này không ghi lại được nữa.",
            "Đóng, không lưu",
            "Trở lại để lưu",
        )

    def refuse(self, text):
        """Từ chối bắt đầu ghi: phải bấm mới tắt, để không ai thả hạt trong khi chưa ghi gì."""
        self.say(f"CHƯA GHI: {text}")
        self.warn("Chưa ghi", text)

    def _session_folders(self):
        text = self.root.text().strip()
        try:
            return sorted(path for path in Path(text).iterdir() if path.is_dir()) if text and Path(text).is_dir() else []
        except OSError:
            return []

    def _announce(self, folders):
        """Nhắc về clip bị bỏ dở hoặc chưa có số hạt nhặt lại của những lần chạy trước (mỗi clip một lần)."""
        mine = {Path(path).with_suffix(".avi").name for path in self.clip_jsons}
        for folder in folders:
            for kind, names in (("dở", unfinished_clips(folder)), ("đếm", uncounted_clips(folder))):
                for name in names:
                    key = (kind, str(folder), name)
                    if key in self.announced or name in mine:
                        continue
                    self.announced.add(key)
                    if kind == "dở":
                        # Clip của buổi trước thì hạt có thể không còn: không ra lệnh "ghi lại" vô điều kiện.
                        self.say(
                            f"LƯU Ý: clip {name} trong thư mục buổi {Path(folder).name} chưa được đóng đúng cách "
                            "(chương trình bị tắt hoặc gặp lỗi khi đang ghi). Đừng dùng clip này; "
                            "nếu còn hạt của nhóm đó thì ghi lại."
                        )
                    else:
                        self.say(
                            f"LƯU Ý: clip {name} trong thư mục buổi {Path(folder).name} chưa có số hạt nhặt lại "
                            "(chương trình đã đóng trước khi lưu số). Công cụ không nhập bù được: "
                            "nếu còn nhớ số thì ghi vào sổ kèm tên clip."
                        )

    def open_camera(self):
        if self.recorder is not None:
            return
        self.camera_text = self.camera.text().strip()
        source = int(self.camera_text) if self.camera_text.isdigit() else self.camera_text
        self.recorder = Recorder(source, self.factory)
        self.recorder.start()
        self.opened = False
        self.open_started = self.last_frame = time.monotonic()
        self.stalled = False
        self.busy_since = None
        self.cut_by = None
        self.rate_said = False
        self.alarms_logged.clear()
        self._idle_status("Đang mở camera…")
        self.say(f"Đang mở camera {source}…")
        self._announce(self._session_folders())
        self._buttons()

    def _retire(self, status):
        """Bỏ camera hiện tại (luồng của nó được giữ tới khi tự kết thúc) và cho phép mở lại."""
        self.recorder.close()
        self.retired.append(self.recorder)
        self.recorder = None
        self.opened = False
        self.stalled = False
        self.camera_size = None
        self.view.clear()
        self._idle_status(status)
        self._buttons()

    def close_camera(self):
        if self.recorder is None or self.recording or self.waiting:
            return
        self._retire("Chưa mở camera.")
        self.say("Đã đóng camera. Sửa Camera ID hoặc Camo nếu cần rồi bấm MỞ CAMERA.")

    def start_clip(self):
        if self.recorder is None or not self.opened or self.recording or self.waiting:
            return
        # Lúc bấm nút, theo đồng hồ của luồng camera: từ lúc này tới khung đầu tiên được lưu mà lâu thì phần đầu
        # clip đã mất (các bước kiểm tra bên dưới cũng tính vào khoảng đó).
        asked = self.recorder.clock()
        if self.stalled:
            return self.refuse("Camera đang không đưa hình (treo). Bấm ĐÓNG CAMERA, kiểm tra Camo và cáp USB rồi MỞ CAMERA lại.")
        if self.count_pending:
            self.refuse("Clip trước chưa có số hạt nhặt lại: nhập số rồi bấm LƯU, hoặc bấm KHÔNG ĐẾM ĐƯỢC.")
            self.count_out.setFocus()
            return
        root = self.root.text().strip()
        group = self.group.currentData()
        if not group:
            return self.refuse("Chọn nhóm hạt cho clip sắp ghi.")
        if not root or not root.isascii():
            return self.refuse("Thư mục lưu chỉ được dùng chữ không dấu, ví dụ D:\\Project\\belt-videos.")
        try:
            stem = clip_stem(root, self.session.text(), group, datetime.now())
        except ValueError as exc:
            return self.refuse(str(exc))
        if len(str(stem)) > 200:
            return self.refuse("Đường dẫn quá dài; chọn thư mục lưu ngắn hơn.")
        if group != EMPTY_GROUP and self.count_in.value() == 0:
            return self.refuse("Nhập số hạt thả vào trước khi ghi (băng tải trống thì chọn nhóm 'Băng tải trống').")
        if group == EMPTY_GROUP and self.count_in.value() != 0:
            return self.refuse("Nhóm 'Băng tải trống' thì số hạt thả vào phải là 0; kiểm tra lại nhóm.")
        try:
            Path(root).mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(root).free
        except OSError as exc:
            return self.refuse(f"Không dùng được thư mục lưu: {error_text(exc)}")
        if free < MIN_FREE_START:
            return self.refuse(f"Ổ đĩa chỉ còn {free / 2**30:.1f} GB; cần ít nhất 10 GB trống để ghi.")
        folder = stem.parent
        known = session_size(folder) if folder.exists() else None
        if known and self.camera_size and known[:2] != self.camera_size:
            w, h = self.camera_size
            if h > w and known[0] >= known[1]:
                # Hình vừa được sửa thành DỌC: không được khuyên quay về cỡ NGANG cũ.
                advice = "hình bây giờ đã DỌC (đúng), nên hãy đổi 'Tên buổi quay' sang một tên mới rồi ghi tiếp."
            else:
                advice = "sửa lại trong Camo cho đúng cỡ cũ, hoặc đổi 'Tên buổi quay' sang một tên mới."
            return self.refuse(
                f"Hình camera đang là {w}×{h} ({'DỌC' if h > w else 'NGANG'}), nhưng các clip đã ghi của buổi "
                f"'{folder.name}' là {known[0]}×{known[1]} (theo {known[2]}). Trong một buổi mọi clip phải cùng cỡ hình: "
                + advice
            )
        empty = usable_empty_clip(folder, self.camera_size) if folder.exists() else None
        if group != EMPTY_GROUP and not empty:
            self.say("LƯU Ý: buổi này chưa có clip 'Băng tải trống' dùng được. Nên ghi nó trước các clip có hạt.")
        self.next_info = {
            "session": safe_name(self.session.text()),
            "session_typed": self.session.text().strip(),
            "group": group,
            "group_label": self.group.currentText(),
            "count_in": self.count_in.value(),
            "count_out": None,
            "note": self.note.text().strip(),
            "belt_speed": self.belt_speed.text().strip(),
            "camera": self.camera_text,
            "empty_belt_clip": empty,
            "belt_direction": BELT_DIRECTION,  # hướng hạt chạy trong video này; KHÔNG lấy từ cấu hình của app
            "app_settings": self._app_settings(),
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "opencv": cv2.__version__,
            "tool": "quay_video.py",
        }
        self.waiting = True
        self._buttons()
        self.recorder.start_clip(stem, self.next_info, known[:2] if known else None, asked=asked)
        # Lời nhắc về clip cũ của buổi không được làm clip này bắt đầu trễ: chỉ nói sau khi yêu cầu đã gửi đi.
        if folder.exists():
            self._announce([folder])

    def stop_clip(self):
        if self.recorder is None or not self.recording or self.waiting:
            return
        self.waiting = True
        self._buttons()
        self.recorder.stop_clip()
        self.say("Đang đóng clip…")

    def _update_parts(self, **fields):
        """Ghi thêm thông tin vào mọi phần của clip vừa ghi. File đã bị xóa/chuyển đi thì bỏ qua, không chặn ai."""
        written, failed = 0, None
        for path in self.clip_jsons:
            with SUMMARY_LOCK:  # không xen vào giữa lúc luồng tính mã đang thay file này
                if not Path(path).exists():
                    self.say(f"LƯU Ý: {Path(path).name} không còn trong thư mục (đã bị xóa hoặc chuyển đi); bỏ qua.")
                    continue
                try:
                    update_summary(path, **fields)
                    written += 1
                except (OSError, ValueError) as exc:
                    # Nói ngắn gọn: lỗi gốc của Windows là tiếng Anh kèm hai đường dẫn dài.
                    failed = f"{Path(path).name} ({error_text(exc)})"
        return written, failed

    def _flag_fields(self):
        """Dấu CẦN SỬA của clip vừa ghi. Mọi lần ghi thêm vào .json của clip đều kèm nó: lần ghi ngay sau clip có thể
        đã bị từ chối (file đang bị chương trình khác giữ), và dấu này không được phép thiếu lặng lẽ."""
        return {"flagged": True, "live_alarms": list(self.clip_live)} if self.clip_flagged else {}

    def _count_done(self):
        self.count_pending = False
        self.count_fixing = False
        self.count_out.clear()
        self.count_note.clear()
        self.save_count.setText("LƯU SỐ HẠT NHẶT LẠI")
        # Khi các nút lưu bị khóa, Qt tự chuyển con trỏ bàn phím sang nút còn mở kế tiếp, tức là CLIP HỎNG – BỎ:
        # một phím cách bấm nhầm sẽ mở hộp đánh dấu hỏng cho clip vừa lưu. Đưa con trỏ về ô chọn nhóm trước.
        self.group.setFocus()
        self._buttons()

    def save_count_out(self):
        if not self.count_pending or self.recording or self.waiting:
            return
        text = self.count_out.text().strip()
        if not text:
            self.say("Nhập số hạt nhặt lại trước khi bấm LƯU.")
            self.count_out.setFocus()
            return
        if not (text.isascii() and text.isdigit()):
            self.say("Số hạt nhặt lại phải là số từ 0 đến 999.")
            self.count_out.setFocus()
            self.count_out.selectAll()
            return
        value = int(text)
        clip = Path(self.clip_jsons[0]).stem if self.clip_jsons else ""
        if self.clip_flagged and not self.keep_confirmed:
            # Gõ số rồi Enter theo thói quen không được biến một clip "phải ghi lại" thành clip dùng được.
            reasons = "\n".join(f"• {reason}" for reason in self._reasons())
            if not self.choose(
                "Clip cần sửa",
                f"Clip {clip} có dòng CẦN SỬA:\n{reasons}\n\nVẫn dùng clip này và lưu số hạt nhặt lại?",
                "Vẫn dùng, lưu số",
                "Trở lại",
            ):
                self.say("Chưa lưu số hạt. Clip không dùng được thì bấm CLIP HỎNG – BỎ rồi ghi lại nhóm này.")
                return
            self.keep_confirmed = True
        count_in = self.clip_info["count_in"]
        reason = self.count_note.text().strip()
        if value != count_in and not reason:
            # Lý do lệch số phải nằm trong chính clip này, không phải trong ghi chú của clip sau.
            # Lệch nhiều (gõ 2 thay vì 20) thì gần như chắc là gõ nhầm: Enter rơi vào 'Sửa lại số', không vào 'Lưu'.
            reason = self.ask_text(
                "Số hạt lệch",
                f"Thả {count_in} hạt nhưng nhặt lại {value}.\nLý do (có thể để trống); bấm 'Sửa lại số' nếu gõ nhầm:",
                accept="Lưu",
                cancel="Sửa lại số",
                safe=abs(value - count_in) > max(3, count_in // 5),
            )
            if reason is None:
                self.count_out.setFocus()
                self.count_out.selectAll()
                return
        fields = {"count_out": value, "count_out_note": reason, **self._flag_fields()}
        if self.clip_flagged:
            fields["kept_flagged"] = True  # người dùng đã đọc các dòng CẦN SỬA và vẫn dùng clip
        if self.count_fixing:
            fields["count_out_corrected"] = True  # số này thay cho một số đã lưu trước đó
        written, failed = self._update_parts(**fields)
        if failed:
            self.say(f"LỖI: không lưu được số hạt vào {failed}. Bấm LƯU lần nữa, hoặc bấm KHÔNG ĐẾM ĐƯỢC để đi tiếp.")
            return
        if written:
            self.say(
                f"{'Đã sửa' if self.count_fixing else 'Đã lưu'} số hạt nhặt lại = {value} vào clip {clip} ({written} file)"
                + (", clip vẫn mang dấu CẦN SỬA." if self.clip_flagged else ".")
            )
            self.count_saved = value
            if value != count_in:
                self.say(f"LƯU Ý: thả {count_in} hạt nhưng nhặt lại {value}." + (f" Lý do đã ghi: {reason}" if reason else ""))
        else:
            self.say("Clip này không còn file nào để lưu số hạt; có thể ghi clip tiếp theo.")
        self.banner = ""  # người dùng đã quyết định về clip này: lời nhắc đỏ không cần đứng mãi
        self._count_done()

    def skip_count_out(self):
        if not self.count_pending or self.recording or self.waiting:
            return
        reason = self.count_note.text().strip()
        written, failed = self._update_parts(
            count_out=None, count_out_note="không đếm được" + (f"; {reason}" if reason else ""), **self._flag_fields()
        )
        if failed:
            self.say(f"LỖI: không ghi được vào {failed}; vẫn cho ghi clip tiếp theo.")
        self.say("Đã ghi nhận: không đếm được số hạt nhặt lại của clip vừa rồi.")
        self.count_saved = None
        self._count_done()  # nút này luôn mở đường cho clip tiếp theo, kể cả khi file đã mất

    def fix_saved_count(self):
        """Gõ nhầm số hạt nhặt lại rồi đã lưu: mở lại ô số với số đã lưu để sửa. Chưa bấm LƯU thì .json chưa đổi."""
        if self.count_saved is None or self.count_pending or self.recording or self.waiting or self.clip_discarded:
            return
        if not self.clip_jsons:
            return
        clip = Path(self.clip_jsons[0]).stem
        self.count_pending = self.count_fixing = True
        self.save_count.setText(f"LƯU SỐ HẠT NHẶT LẠI cho {clip}")
        self._buttons()
        self.count_out.setText(str(self.count_saved))
        self.count_out.setFocus()
        self.count_out.selectAll()
        self.say(f"Sửa số hạt nhặt lại của clip {clip} (đang lưu là {self.count_saved}): gõ số đúng rồi bấm LƯU.")

    def discard_clip(self):
        """Đánh dấu clip vừa ghi là không dùng được. Không xóa, không đổi tên file nào."""
        if not self.clip_jsons or self.recording or self.waiting or self.clip_discarded:
            return
        clip = Path(self.clip_jsons[0]).stem
        # Việc này không hoàn lại được trong công cụ: hỏi trước bằng hộp có nút mặc định là "Không bỏ", để một
        # phím cách hay Enter bấm nhầm không bao giờ đánh dấu hỏng một clip tốt.
        if not self.choose(
            "Clip hỏng",
            f"Đánh dấu clip {clip} là HỎNG (không dùng làm dữ liệu)?\nKhông file nào bị xóa.",
            "Đánh dấu HỎNG",
            "Không bỏ",
        ):
            return
        reason = self.ask_text(
            "Clip hỏng",
            f"Lý do bỏ clip {clip} (ví dụ: chọn nhầm nhóm, hạt rơi ra ngoài):",
            accept="Đánh dấu HỎNG",
            cancel="Không bỏ",
        )
        if reason is None:
            return
        fields = {"usable": False, "discard_reason": reason or "không ghi lý do", **self._flag_fields()}
        if self.count_pending:
            fields.update(count_out=None, count_out_note="clip bị bỏ")
        written, failed = self._update_parts(**fields)
        if failed:
            self.say(f"LỖI: không đánh dấu được {failed}. Bấm CLIP HỎNG – BỎ lần nữa.")
            return
        self.clip_discarded = True
        self.say(f"Đã đánh dấu clip {clip} là HỎNG ({written} file, không xóa file nào); hãy ghi lại nhóm này.")
        self.banner = ""
        self._count_done()

    def _alarms(self, fps, brightness, live, recording):
        """Sự cố camera vẫn đưa hình: báo ngay khi đang xảy ra, không đợi tới lúc dừng clip."""
        found = []
        lead = live.get("lead_ms", 0)
        if recording and lead > LEADING_GAP_MS:
            found.append(
                (
                    "lost_head",
                    "MẤT PHẦN ĐẦU CLIP",
                    f"clip chỉ bắt đầu có hình {lead / 1000:.1f} giây sau khi bấm BẮT ĐẦU GHI; hạt thả trong lúc đó không được ghi",
                )
            )
        if live.get("identical", 0) >= FROZEN_FRAMES:
            found.append(("frozen", "HÌNH ĐỨNG YÊN", "hình từ camera đang đứng yên (Camo treo hoặc điện thoại khóa màn hình)"))
        # Camera chậm / mất khung: đúng tiêu chí và đúng số đo sẽ được ghi vào .json (camera_slow, LONG_GAP_MS). Lúc
        # đang ghi, số đo là của chính clip và giữ quãng chậm dài nhất, nên một quãng chậm đã qua vẫn còn trên màn hình.
        normal = live.get("expected_fps") or NOMINAL_FPS
        slow_now = camera_slow(live.get("slow_for"))
        if slow_now or (recording and camera_slow(live.get("slow_seconds"))):
            if slow_now:
                rate = live.get("rate_fps") or fps
                shown = min(fps, rate) if fps > 0 else rate
                label = f"CHỈ {shown:.0f} KHUNG/GIÂY"
            else:
                shown = live.get("slow_fps") or fps
                label = f"ĐÃ CÓ LÚC CHỈ {shown:.0f} KHUNG/GIÂY"
            found.append(
                (
                    "slow",
                    label,
                    f"camera chỉ đưa {shown:.0f} khung/giây (bình thường khoảng {rate_text(normal)}): đang mất khung; "
                    "đóng bớt chương trình khác, kiểm tra Camo và cáp USB",
                )
            )
        gap = live.get("longest_gap_ms") or 0
        if recording and gap > LONG_GAP_MS:
            found.append(
                (
                    "frames",
                    f"CAMERA ĐÃ NGỪNG {gap:.0f} ms",
                    f"camera ngừng đưa hình {gap:.0f} ms giữa hai khung: đã mất khung; kiểm tra Camo và cáp USB",
                )
            )
        if brightness < BLACK_PICTURE:
            found.append(("black", "ẢNH ĐEN", "ảnh đen: điện thoại khóa màn hình, ống kính bị che hoặc Camo chưa kết nối"))
        if live.get("border_share", 0) > BORDER_SHARE:
            found.append(
                ("border", "HÌNH CÓ VIỀN ĐEN", "hình có viền đen; sửa trong Camo cho hình kín khung, KHÔNG phải thêm đèn")
            )
        for key, _, detail in found:
            if key in self.alarms_logged:
                continue
            self.alarms_logged.add(key)  # mỗi loại chỉ ghi một dòng cho mỗi clip
            if recording:
                # Bảng này được xóa khi clip bắt đầu, nên sự cố nào thấy trong lúc ghi cũng đi qua đây đúng một lần.
                self._flag(
                    detail, live=True, kind=key, line=f"CẦN SỬA (đang xảy ra): {detail}. Clip đang ghi sẽ phải ghi lại."
                )
                self.beep()
            else:
                self.say(f"CẦN SỬA (đang xảy ra): {detail}.")
        return [label for _, label, _ in found]

    def _say_rate(self, live):
        """Một dòng, một lần cho mỗi lần mở camera, khi tốc độ đo được lúc xem trước khác số camera khai báo."""
        measured = live.get("measured_fps")
        if self.rate_said or not measured:
            return
        self.rate_said = True
        reported, normal = live.get("reported_fps"), live.get("expected_fps") or NOMINAL_FPS
        claimed = reported if reported and 20 <= reported <= 120 else None
        reference = claimed or NOMINAL_FPS
        if live.get("rate_source") != "measured":
            # Lệch quá 5 % so với cả số khai báo lẫn 30: không coi là mức bình thường; báo động "CHỈ … KHUNG/GIÂY"
            # (nếu chậm) vẫn so với mức khai báo.
            self.say(
                f"LƯU Ý: camera đang đưa {rate_text(measured)} khung/giây, lệch hơn 5 % so với mức "
                f"{'khai báo' if claimed else 'thường gặp'} {rate_text(reference)}; công cụ vẫn lấy "
                f"{rate_text(normal)} làm mức bình thường."
            )
        elif claimed and not SLOW_SHARE * claimed <= measured <= claimed / SLOW_SHARE:
            self.say(
                f"LƯU Ý: camera khai báo {rate_text(claimed)} khung/giây nhưng thực tế đưa {rate_text(measured)}; "
                f"công cụ lấy {rate_text(normal)} làm mức bình thường để phát hiện mất khung."
            )
        elif abs(measured - reference) > 0.005 * reference:
            self.say(
                f"Camera đưa đều {rate_text(measured)} khung/giây ({'khai báo' if claimed else 'thường gặp'} "
                f"{rate_text(reference)}): công cụ lấy {rate_text(normal)} làm mức bình thường, không coi đó là mất khung."
            )

    def _show_frame(self, message):
        frame, w, h, fps, brightness, writing, live = message
        self.camera_size = (w, h)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], 3 * rgb.shape[1], QImage.Format.Format_RGB888)
        room = QSize(max(self.view.width() - 2 * PREVIEW_BORDER, 16), max(self.view.height() - 2 * PREVIEW_BORDER, 16))
        picture = QPixmap.fromImage(image.copy()).scaled(
            room, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        # Viền mảnh quanh hình, chỉ trên màn hình (không bao giờ vào file): nhờ nó thấy được viền đen của
        # Camo trên nền cửa sổ tối. Không vẽ vạch hay làn của app.
        framed = QPixmap(picture.width() + 2 * PREVIEW_BORDER, picture.height() + 2 * PREVIEW_BORDER)
        framed.fill(QColor(PREVIEW_BORDER_COLOR))
        painter = QPainter(framed)
        painter.drawPixmap(PREVIEW_BORDER, PREVIEW_BORDER, picture)
        painter.end()
        self.view.setPixmap(framed)
        recording = writing is not None
        if recording != self.recording:
            # Khung cũ còn nằm trong hàng đợi từ trước khi clip bắt đầu/kết thúc: vẽ hình, nhưng không để nó
            # ghi đè dòng trạng thái (ví dụ hiện lại 'ĐANG GHI' cho một clip đã đóng).
            return
        self._say_rate(live)
        alarms = self._alarms(fps, brightness, live, recording)
        base = f"{w}×{h} {'DỌC' if h > w else 'NGANG (cần sửa trong Camo)'} | {fps:.1f} khung/giây | độ sáng {brightness:.0f}/255"
        if recording:
            elapsed = int(time.monotonic() - self.clip_started)
            text = (
                f"{base} | ĐANG GHI [{self.clip_info['group_label']} – {self.clip_info['count_in']} hạt] "
                f"{elapsed // 60:02d}:{elapsed % 60:02d}, {writing[0]} khung, {writing[1] / 1e6:.0f} MB"
                + (f", phần {live['part']}" if live.get("part", 1) > 1 else "")
            )
        else:
            text = f"{base} | chỉ xem, chưa ghi"
        if alarms:
            text = " · ".join(alarms) + (" – clip này sẽ phải ghi lại" if recording else "") + " | " + text
        if recording:
            self.status.setStyleSheet(STATUS_ALARM)
            self.status.setText(text)
        else:
            self._idle_status(text, alarm=bool(alarms))

    def _clip_over(self, status):
        """Sau mỗi clip: xóa các ô đã nhập để nhóm và số hạt của clip này không dính sang clip sau."""
        self.recording = False
        self.waiting = False
        self.group.setCurrentIndex(0)
        self.count_in.setValue(0)
        self.note.clear()
        if self.stalled:
            self._show_stall()  # camera vẫn treo: báo động phải còn trên màn hình
        else:
            self._idle_status(status)
        self._buttons()

    def _show_stall(self):
        text = f"KHÔNG CÓ HÌNH MỚI từ camera trong {STALL_SECONDS:.0f} giây. Kiểm tra Camo và cáp USB."
        if self.recording:
            self.status.setStyleSheet(STATUS_ALARM)
            self.status.setText(text + " ĐANG GHI: bấm DỪNG GHI rồi ghi lại nhóm này.")
        else:
            self._idle_status(text + " Nếu không tự hết: bấm ĐÓNG CAMERA rồi MỞ CAMERA lại.", alarm=True)

    def _on_saved(self, summary, json_path, final):
        self.clip_jsons.append(json_path)
        self.clip_frames += summary["frames"]
        self.say(
            f"Đã lưu {summary['file']}: {summary['frames']} khung, {summary['seconds']} giây, "
            f"{summary['fps_measured']} khung/giây, {summary['width']}×{summary['height']}."
        )
        kinds = summary.get("warning_kinds") or []
        for index, note in enumerate(summary["warnings"]):
            self._flag(note, kind=kinds[index] if len(kinds) == len(summary["warnings"]) else None)
        for remark in summary.get("remarks") or []:
            if remark not in self.remarks_said:
                self.remarks_said.add(remark)
                self.say(f"LƯU Ý: {remark}")
        if not final:
            self.say(f"Clip dài: đã chuyển sang phần {(summary.get('part') or 1) + 1}, VẪN ĐANG GHI.")
            return
        for error in summary.get("parts_total_errors", []):
            self.say(f"LỖI: không ghi được tổng số phần vào {error}.")
        if len(self.clip_jsons) > 1:
            self.say(
                f"Clip {summary['clip']} gồm {len(self.clip_jsons)} phần, tổng {self.clip_frames} khung; "
                "số hạt là của cả clip, không phải của từng file."
            )
        clip = summary["clip"]
        fruit = summary["group"] != EMPTY_GROUP
        cut = summary["ended_by"] != "stop"
        self.cut_by = summary["ended_by"] if cut else None
        # Clip bị cắt thì video không còn đủ số hạt đã thả: không đòi số hạt nhặt lại nữa.
        self.count_pending = fruit and not cut
        self.clip_discarded = False
        fields = {}
        if self.count_pending:
            self.save_count.setText(f"LƯU SỐ HẠT NHẶT LẠI cho {clip}")
        elif fruit:
            fields["count_out_note"] = "clip bị cắt; không hỏi số hạt nhặt lại"
        # Dấu của cả clip nằm trong mọi phần của nó, kể cả những gì chỉ cửa sổ thấy lúc đang ghi (hình đứng yên,
        # camera treo…): người làm dữ liệu chỉ đọc file .json chứ không đọc nhật ký trên màn hình.
        fields.update(self._flag_fields())
        if fields:
            failed = self._update_parts(**fields)[1]
            if failed:
                self.say(f"LỖI: không ghi thêm được dấu CẦN SỬA/ghi chú vào {failed}.")
        again = "ghi lại nhóm này" if fruit else "ghi lại clip băng tải trống này"
        reasons = self._reasons()
        if self.clip_flagged:
            self.banner = f"CLIP VỪA RỒI BỊ CẮT – {again}" if cut else "CLIP VỪA GHI CẦN SỬA – xem nhật ký"
            self.say(
                f"Clip có phần CẦN SỬA ({len(reasons)} lý do, ở các dòng CẦN SỬA và LỖI phía trên). "
                + (
                    # Clip bị cắt thì không còn gì để cân nhắc: nó không dùng được, đánh dấu hỏng là tùy chọn.
                    f"Clip này không dùng được: bấm CLIP HỎNG – BỎ (không bắt buộc) rồi {again}."
                    if cut
                    else f"Nếu clip không dùng được, bấm CLIP HỎNG – BỎ rồi {again}."
                )
                + (" Nếu vẫn dùng: nhập số hạt nhặt lại rồi bấm LƯU." if self.count_pending else "")
            )
        elif fruit:
            self.say("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU (hoặc Enter).")
        else:
            self.say("Clip băng tải trống đạt các kiểm tra cơ bản.")
        if cut and summary["ended_by"] != "window_closed":
            # Clip tự dừng trong khi người dùng đang thả hạt: một dòng nhật ký là không đủ, phải bấm mới tắt và có tiếng.
            others = [reason for reason in reasons if not reason.startswith("Clip bị cắt giữa chừng")]
            self.notices.append(
                (
                    "Clip bị cắt",
                    f"Clip {clip} đã DỪNG GIỮA CHỪNG ({CUT_REASONS.get(summary['ended_by'], summary['ended_by'])}).\n"
                    + (
                        "Hạt thả từ lúc đó KHÔNG được ghi. Dừng thả hạt, xử lý sự cố rồi ghi lại nhóm này từ đầu."
                        if fruit
                        else "Xử lý sự cố rồi ghi lại clip băng tải trống này."
                    )
                    + ("\n\nNgoài ra:\n" + "\n".join(f"• {reason}" for reason in others) if others else ""),
                )
            )
            self.beep()
        elif self.clip_flagged and not cut:
            self.notices.append(
                (
                    "Clip cần sửa",
                    f"Clip {clip} có điều CẦN SỬA:\n"
                    + "\n".join(f"• {reason}" for reason in reasons)
                    + f"\n\nNếu clip không dùng được: bấm CLIP HỎNG – BỎ rồi {again}."
                    + (" Nếu vẫn dùng: nhập số hạt nhặt lại rồi bấm LƯU." if self.count_pending else ""),
                )
            )
        self._clip_over("Đã dừng ghi.")
        if self.count_pending and not self.clip_flagged:
            self.count_out.setFocus()  # clip sạch: gõ số rồi Enter được ngay
        elif self.clip_flagged:
            # Clip cần sửa: con trỏ KHÔNG nằm sẵn trong ô số hạt, để "gõ số rồi Enter" theo thói quen không lưu luôn.
            self.log.setFocus()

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
            elif kind == "close_failed":
                self.say(f"(camera trước) LỖI: không đóng được {Path(event[1]).name}: {event[2]}")
            elif kind == "hash_failed":
                self._say_hash_failed(event, "(camera trước) ")
            return
        if kind == "opened":
            self.opened = True
            w, h = event[2], event[3]
            self.camera_size = (w, h)
            self.last_frame = time.monotonic()
            self.say(f"Camera: {event[1]}, {w}×{h} ({'DỌC' if h > w else 'NGANG'}).")
            if event[1] == "DirectShow":
                self.say(f"CẦN SỬA: {DIRECTSHOW_TEXT}")
            if w >= h:
                text = landscape_text(w, h)
                self.say(f"CẦN SỬA: {text}")
                if not self.landscape_warned:
                    self.landscape_warned = True
                    self.notices.append(
                        ("Hình đang NGANG", text + "\n\nVẫn ghi được, nhưng mọi clip ghi kiểu này đều bị đánh dấu CẦN SỬA.")
                    )
            direction = self._app_settings().get("direction")
            if direction != "down":
                self.say(
                    f"LƯU Ý: app đang đặt hướng băng tải là \"{direction}\"; video ghi ở đây luôn theo hướng TRÊN xuống "
                    "DƯỚI. Nhớ đổi lại trong app trước khi chạy AI trên các clip này."
                )
        elif kind == "started":
            self.recording = True
            self.waiting = False
            self.clip_info = self.next_info
            self.clip_jsons = []
            self.clip_frames = 0
            self.clip_flagged = False
            self.clip_reasons = []
            self.clip_live = []
            self.reason_kinds = {}
            self.remarks_said = set()
            self.count_saved = None
            self.count_fixing = False
            self.keep_confirmed = False
            self.cut_by = None
            self.banner = ""  # clip mới bắt đầu: lời nhắc về clip trước đã hết việc
            self.clip_discarded = False
            self.alarms_logged.clear()
            self.clip_started = time.monotonic()
            self.say(f"Bắt đầu ghi: {event[1]}")
        elif kind == "part":
            self._on_saved(event[1], event[2], final=False)
        elif kind == "saved":
            self._on_saved(event[1], event[2], final=True)
        elif kind == "close_failed":
            avi = Path(event[1])
            self.announced.add(("dở", str(avi.parent), avi.name))
            self._flag(
                f"không đóng được {avi.name} ({event[2]})",
                line=f"LỖI: không đóng được {avi.name}: {event[2]}. Clip này bị đánh dấu chưa hoàn tất; hãy ghi lại nhóm đó.",
            )
            if event[3]:
                self.count_pending = False
                self.cut_by = "close_failed"
                self.banner = "CLIP VỪA RỒI CHƯA ĐÓNG ĐƯỢC – ghi lại nhóm này"
                if self.clip_jsons:  # các phần đã đóng xong của clip dài cũng phải mang dấu
                    self._update_parts(**self._flag_fields())
                self.notices.append(
                    (
                        "Clip chưa đóng được",
                        f"Không đóng được {avi.name} ({event[2]}).\nClip này không dùng được: "
                        "kiểm tra ổ đĩa rồi ghi lại nhóm này từ đầu.",
                    )
                )
                self.beep()
                self._clip_over("Đã dừng ghi.")
        elif kind == "rejected":
            self.waiting = False
            self.say(f"CHƯA GHI: {event[1]}")
            self.notices.append(("Chưa ghi", event[1]))
        elif kind == "idle":
            self.waiting = False
            self.say("Không có clip nào đang ghi.")
        elif kind == "hash_failed":
            self._say_hash_failed(event)
        elif kind == "error":
            was_open = self.opened
            self.say(f"LỖI: {event[1]}")
            self.retired.append(recorder)
            self.recorder = None
            self.opened = False
            self.recording = False
            self.waiting = False
            self.stalled = False
            self.camera_size = None
            if self.cut_by != "camera_error":
                # Clip đang ghi bị cắt vì chính lỗi này thì hộp "Clip bị cắt" đã nói rồi. Còn lại (camera mất lúc
                # chỉ xem, hoặc không mở được): phải bấm mới tắt, để không ai thả hạt trước một camera đã dừng.
                self.notices.append(
                    (
                        "Camera đã dừng" if was_open else "Không mở được camera",
                        f"{event[1]}\n\nChưa ghi được gì cho tới khi bấm MỞ CAMERA và thấy hình trở lại.",
                    )
                )
                self.beep()
            self._idle_status(
                "Camera đã dừng. Bấm MỞ CAMERA để mở lại." if was_open else "Chưa mở được camera. Kiểm tra Camo rồi bấm MỞ CAMERA.",
                alarm=True,
            )
        self._buttons()

    def _say_hash_failed(self, event, prefix=""):
        """Mã kiểm tra (SHA-256) không ghi được vào .json sau nhiều lần thử: nói rõ, không để clip lặng lẽ thiếu mã."""
        where = f" Mã đã được lưu riêng ra {event[2]}." if event[2] else " Mã cũng không lưu riêng ra được."
        self.say(
            f"{prefix}LƯU Ý: chưa ghi được mã kiểm tra của {event[1]} vào file .json "
            f"(file đang bị chương trình khác giữ).{where}"
        )

    def _drain_events(self):
        for recorder in [self.recorder, *self.retired]:
            if recorder is None:
                continue
            while True:
                try:
                    event = recorder.events.get_nowait()
                except queue.Empty:
                    break
                self._handle(recorder, event)

    def _watch_camera(self):
        if self.recorder is None:
            return
        now = time.monotonic()
        if not self.opened:
            if now - self.open_started > OPEN_TIMEOUT:
                self.say(
                    f"Camera chưa mở được sau {OPEN_TIMEOUT:.0f} giây; kiểm tra Camo và Camera ID rồi bấm MỞ CAMERA lại."
                )
                self._retire("Chưa mở được camera. Kiểm tra Camo rồi bấm MỞ CAMERA.")
            return
        latest = None
        while True:
            try:
                latest = self.recorder.preview.get_nowait()
            except queue.Empty:
                break
        if latest is not None:
            if self.stalled:
                self.say("Camera đã đưa hình trở lại.")
            self.last_frame = now
            self.stalled = False
            self.busy_since = None
            self._show_frame(latest)
            return
        if self.recorder.busy:
            # Luồng camera đang mở hoặc đóng file của clip (ổ đĩa chậm, diệt virus quét file lớn): lúc đó nó không
            # đọc camera nên không có hình mới, nhưng camera không treo và clip không vì thế mà hỏng.
            self.busy_since = self.busy_since or now
            if now - self.busy_since > BUSY_NOTICE and not self.stalled:
                self.status.setText(
                    f"Đang mở hoặc đóng file của clip, đã {now - self.busy_since:.0f} giây (ổ đĩa đang chậm). "
                    "Camera không treo; chờ tới khi có hình trở lại."
                )
            self.last_frame = now
            return
        self.busy_since = None
        if now - self.last_frame <= STALL_SECONDS:
            return
        if not self.stalled:
            self.stalled = True
            if self.recording:
                reason = f"camera không đưa hình mới trong {STALL_SECONDS:g} giây (camera treo); clip đang ghi thiếu hình"
                self._flag(reason, live=True, line=f"CẦN SỬA: {reason}. Bấm DỪNG GHI rồi ghi lại nhóm này.")
                self.beep()
            else:
                self.say("LỖI: camera không đưa hình mới.")
            self._show_stall()
        if self.waiting and now - self.last_force > 1.0:
            # Đã bấm nút nhưng luồng camera đang kẹt nên không trả lời: cửa sổ tự đóng clip (hoặc hủy
            # yêu cầu bắt đầu) để không ai bị kẹt với các nút bị khóa.
            self.last_force = now
            if self.recorder.force_finish():
                self.say("Camera treo: clip đã được đóng từ cửa sổ để không bỏ dở file.")

    def poll(self):
        if self.polling:
            return
        self.polling = True
        try:
            self._drain_events()
            self._watch_camera()
        finally:
            self.polling = False
        while self.notices:
            self.warn(*self.notices.pop(0))

    def closeEvent(self, event):
        answered = True
        if self.recording and self.waiting and not self.stalled:
            # DỪNG GHI vừa được bấm và luồng camera đang đóng clip: đó là một clip dừng đàng hoàng. Chờ nó được lưu
            # rồi mới xét tiếp, để không hỏi "Đang ghi…", không cắt clip, và vẫn hỏi về số hạt chưa lưu.
            deadline = time.monotonic() + CLOSE_WAIT
            while self.recording and time.monotonic() < deadline:
                self._drain_events()
                if self.recording:
                    time.sleep(0.02)
            answered = not self.recording  # hết giờ mà chưa trả lời: camera đang treo, phía dưới không chờ nó lần nữa
        if self.recording:
            if not self.waiting and not self.confirm_close():
                event.ignore()
                return
        elif self.count_pending and not self.confirm_close_unsaved():
            event.ignore()
            self.count_out.setFocus()
            return
        threads = [t for t in [self.recorder, *self.retired] if t is not None]
        for thread in threads:
            thread.close()
        # Luồng camera tự đóng clip ngay khi cap.read() trả về. Camera treo thì không chờ được nó:
        # sau vài giây cửa sổ tự đóng clip. Cửa sổ không bao giờ chờ chính driver camera.
        deadline = time.monotonic() + (0.5 if self.stalled or not answered else CLOSE_WAIT)
        for thread in threads:
            while thread.writer is not None and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            thread.force_finish(
                "camera_stalled",
                "Camera treo khi đóng chương trình; clip được đóng từ cửa sổ.",
                wait=10,
                # Yêu cầu bắt đầu ghi còn đang chờ bị hủy vì cửa sổ đóng, không phải vì camera treo.
                refusal="Chương trình đang đóng nên clip chưa được ghi.",
            )
            thread.wait_hashes(120)  # tính mã kiểm tra của file vừa đóng: việc này luôn xong
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=RELEASE_WAIT)  # chỉ còn việc trả camera cho hệ thống; driver treo thì bỏ qua
        self._drain_events()  # ghi nốt những gì thuộc về clip vừa đóng (ghi chú, tổng số phần)
        self.timer.stop()
        self.warm.stop()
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
