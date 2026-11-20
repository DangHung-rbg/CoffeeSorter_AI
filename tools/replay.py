r"""Chạy lại clip qua đúng đường xử lý của app (pipeline.FramePipeline) và chấm lệnh ITEM theo số hạt đã ghi.

Chạy trong thư mục app, bằng Python của app (không cần file .bat):

  .venv\Scripts\python.exe tools\replay.py D:\Project\belt-videos\buoi1\chin_20261008-101500.avi --out D:\Project\replay-reports
      Một clip của công cụ ghi hình. Đưa .avi hoặc .json của phần nào cũng được; mọi phần được đọc theo thứ tự.
  .venv\Scripts\python.exe tools\replay.py D:\Project\belt-videos\buoi1 --out D:\Project\replay-reports
      Cả buổi quay: một dòng mỗi clip, tổng theo nhóm, kết luận theo ngưỡng. Clip KIỂM TRA bị bỏ qua; clip mà
      người ghi đã bấm CLIP HỎNG – BỎ (usable = false trong .json) cũng bị bỏ qua.
  .venv\Scripts\python.exe tools\replay.py clip.mp4 --frames 700:1500 --group chua-chin --count 9 --set trigger_fraction=0.7
      File video thường (không có .csv/.json): nhóm và số hạt do người chạy đưa; --frames A:B lấy khung A tới B-1.

Tham số thêm:
  --mode all                          xử lý mọi khung (mặc định)
  --mode every --step 2               chỉ xử lý mỗi khung thứ 2
  --mode realtime                     bỏ khung như app đang chạy thật, theo thời gian xử lý đo được trên máy này
  --mode realtime --process-ms 50     như trên nhưng coi mỗi khung tốn đúng 50 ms; kết quả lặp lại được
  --phase 1                           với every và realtime: bắt đầu từ khung thứ 1 thay vì khung 0 (xem dưới)
  --use-clip-settings                 dùng vùng làn, vạch và chiều chạy của app lúc quay (app_settings trong .json của clip)
  --settings file.json                một file cấu hình kiểu data\settings.json, do người chạy chỉ rõ
  --set direction=down --set "lanes=[[[0,0],[0.5,0],[0.5,1],[0,1]]]"
  --set tracker=v1                    chạy bằng tracker cũ để so với tracker mặc định (v2); các tham số track_* của v2
                                      (xem config.py) cũng đổi được bằng --set, ví dụ --set track_coast_seconds=0
  --reference passages.json --tolerance 0.5      so chuỗi lệnh từng làn với các lần hạt đi qua (xem dưới)
  --save-events D:\Project\replay-events         lưu ảnh đã vẽ của khung hình phát mỗi lệnh
  --sealed-test                       mở clip KIỂM TRA niêm phong; chỉ dùng khi chủ dự án đã duyệt lần đánh giá.
                                      Với cả buổi quay, lần chạy này chỉ gồm clip kiểm tra và clip băng tải trống.
  --max-empty-items 0 --min-empty-seconds 300 --max-count-error 0 --min-correct 0.9 --min-correct-group 0.85
  --max-uncertain 0.15                ngưỡng kết luận của buổi quay (giá trị ghi ở đây là mặc định)

Cấu hình luôn bắt đầu từ config.DEFAULTS, rồi tới cấu hình trong clip (chỉ khi có --use-clip-settings), rồi file
--settings, rồi --set. Công cụ không bao giờ tự đọc data\settings.json. Cấu hình đang dùng được in ra và ghi vào báo cáo.

Clip của công cụ ghi hình (mục 8 của README.md): mỗi phần là .avi + .csv + .json. Cột seconds của .csv bắt đầu lại từ
0 ở mỗi phần; giờ của cả clip là seconds cộng seconds_offset ghi trong .json của phần đó (giây tính từ khung đầu tiên
của clip), nên quãng camera đứng ở đúng chỗ nối hai phần vẫn còn nguyên. parts_total phải bằng số phần tìm thấy. Clip
của bản ghi hình cũ không có seconds_offset: phần sau được nối sau khung cuối của phần trước một chu kỳ khung (chỉ là
ước lượng; báo cáo ghi clip.part_join = "median_period").
Những clip sau không được chạy, đúng như quy tắc "khi làm dữ liệu, bỏ qua" của README:
  - usable = false (người ghi đã bấm CLIP HỎNG – BỎ): bị từ chối khi chạy một clip; khi chạy cả buổi thì được bỏ qua
    và ghi lý do, vì đó là quyết định của người ghi, không phải lỗi của buổi quay;
  - status khác complete (chưa đóng xong);
  - clip có hạt mà phần cuối có ended_by khác stop (camera mất hình, camera treo, đóng cửa sổ, đầy ổ đĩa, không ghi
    được vào ổ đĩa, camera đổi cỡ hình giữa clip, hay một giá trị lạ): số hạt đã nhập không còn đúng với hình;
  - clip có hạt mang dấu CẦN SỬA (flagged = true, hoặc warnings / live_alarms không rỗng) mà không có
    kept_flagged = true, tức là người ghi chưa chọn "Vẫn dùng, lưu số".
Clip có dấu mà người ghi vẫn dùng (kept_flagged = true) thì được chạy; mọi dòng warnings và live_alarms được in ra và
ghi vào báo cáo (clip.flagged, clip.kept_flagged, clip.warnings, clip.live_alarms; báo cáo của cả buổi còn nêu tên các
clip đó trong flagged_clips) để người đọc tự quyết định có tin kết quả của clip đó hay không. Clip băng tải trống
luôn đúng là 0 hạt, nên vẫn được chạy dù bị cắt hay có dấu, kèm các cảnh báo đó; thời gian của nó vẫn được tính vào
--min-empty-seconds (clip trống mà ảnh đen hay hình đứng yên thì hãy bấm CLIP HỎNG – BỎ lúc ghi để nó không được tính).
Clip của bản ghi hình cũ (không phần nào có khóa flagged) được chạy như trước: cảnh báo chỉ được in ra.
Các dòng LƯU Ý của công cụ ghi hình (remarks trong .json, ví dụ "Ánh sáng nhấp nháy nhanh") không phải là dấu CẦN
SỬA: clip chỉ có LƯU Ý được chạy như clip sạch, và các dòng đó của mọi phần được in ra ("LƯU Ý lúc quay") và ghi vào
báo cáo (clip.remarks). Số hạt nhặt lại đã được người ghi sửa (SỬA SỐ ĐÃ LƯU) thì count_out là số đã sửa; báo cáo ghi
thêm clip.count_out_corrected = true.
Công cụ ghi hình luôn ghi hạt chạy từ trên xuống dưới và ghi điều đó vào belt_direction (top_to_bottom, tức
direction = down), bất kể app lúc quay đang đặt hướng nào; app_settings.direction chỉ là cấu hình của app lúc đó. Báo
cáo ghi clip.belt_direction, và khi cấu hình đang dùng có direction khác hướng của clip (ví dụ do --use-clip-settings
lấy direction = up mà app đang đặt lúc quay) thì công cụ in một dòng CHÚ Ý: lần chạy vẫn diễn ra đúng với cấu hình
người chạy đã chọn, nhưng số lệnh của nó không nói gì về model; thêm --set direction=down.

Mỗi khung được đưa vào đường xử lý kèm giờ của nó trong clip (cột seconds của .csv, hoặc dấu thời gian của file video)
và số thứ tự của nó, như app đưa giờ khung tới nơi và số thứ tự khung của camera: tracker v2 ghép hạt theo thời gian
trôi qua giữa hai khung được xử lý, tính bằng số khung đã qua nhân chu kỳ khung (domain.FrameClock), nên các chế độ
bỏ khung dưới đây cho nó đúng điều kiện của app thật và dấu thời gian không đều của clip không làm lạc vết.
  --stamp-jitter-ms 8 --stamp-tick-ms 15.6   thử với đồng hồ của app thật: mỗi khung tới muộn ngẫu nhiên 0–8 ms và
                                      đồng hồ chỉ nhảy từng nấc 15,6 ms. Kết quả phải giống lần chạy không có hai tham số này.
Báo cáo ghi tracker đang dùng và, với mỗi lệnh, "predicted": true nếu lệnh được phát theo vị trí dự đoán (hạt khuất
ngay trước vạch); score.predicted là tổng số lệnh như vậy.
Báo cáo cũng ghi classifier có mấy đầu ra (provenance.classifier_outputs: 5 màu, 3 nhóm hoặc 4 nhóm; classifier_classes
là tên lớp theo thứ tự đầu ra). Với classifier 3 nhóm (U, R, D), "color" của mỗi lệnh chỉ là green / red / brown ghi
thay cho nhóm và hai ô yellow, black của "probabilities" luôn bằng 0. Với classifier 4 nhóm (U, R, D, V), "color" là
green / red / brown / other ghi thay cho nhóm và "probabilities" là bốn số theo thứ tự U, R, D, V. Nhóm của lệnh vẫn
là "route": U chưa chín, R chín, D khô, V vật khác, X lỗi (AI chưa đủ chắc).

Chế độ realtime làm như luồng camera của app (video_thread.LatestCamera): một đồng hồ chạy suốt clip; xử lý xong một
khung (tốn d giây) thì lấy ngay khung mới nhất đã tới trước lúc đó, các khung ở giữa bị bỏ; chưa có khung nào mới
thì chờ khung kế tiếp. d là thời gian đo quanh FramePipeline.process có vẽ hình, đúng như app gọi. App thật còn tốn
thêm một ít thời gian giữa hai khung (đưa hình lên giao diện, luồng camera), nên nó có thể xử lý ít khung hơn chế
độ này một chút. Không có --process-ms thì kết quả thay đổi theo máy; báo cáo ghi danh sách khung đã xử lý
(frames.processed_indices) để biết chính xác lần chạy đó đã thấy gì.

Chế độ every và realtime chỉ xử lý một phần số khung, nên kết quả phụ thuộc khung bắt đầu: cùng một clip, đổi pha có
thể đổi vài lệnh. --phase K bắt đầu từ khung thứ K (với every N: K từ 0 tới N-1). Một lần chạy chỉ là một mẫu; muốn
so hai phiên bản thì chạy đủ mọi pha rồi so cả dãy.

Chấm điểm: nhóm kỳ vọng theo nhóm của clip, số hạt là số nhặt lại (count_out) nếu đã nhập, không thì số thả vào.
"Lệch số lượng" là số lệnh trừ số hạt của cả clip: một hạt bị sót và một lệnh ma trong cùng clip triệt tiêu nhau ở
số này, chỉ file tham chiếu mới tách được hai lỗi đó.

File tham chiếu cho --reference (do công cụ theo vết không dùng model ghi): một danh sách
  [{"lane": 1, "seconds": 3.42}, ...]
hoặc {"sha256": "<mã của file video, không bắt buộc>", "passages": [...]}. "seconds" là thời điểm hạt qua vạch, cùng
gốc thời gian với công cụ này (giây tính từ khung đầu tiên của clip: cột seconds của .csv cộng seconds_offset của
từng phần; với file video thường là thời điểm của khung).
Trong từng làn, lệnh và lần đi qua được ghép tham lam theo thời gian: xét cặp sớm nhất chưa ghép; lệch không quá
--tolerance giây thì ghép, nếu không thì bên sớm hơn bị tính là thừa (lệnh) hoặc thiếu (lần đi qua). Với --frames,
chỉ các lần đi qua nằm trong đoạn đã chạy được so (lệnh hoặc lần đi qua sát hai đầu đoạn vẫn có thể bị tính lệch);
chạy cả clip mà file tham chiếu có lần đi qua nằm ngoài clip thì bị từ chối. Ở chế độ buổi quay, --reference là
thư mục chứa <tên clip>.json.

Kết luận của buổi quay chỉ là ĐẠT khi mọi điều sau đều đo được và đạt; thiếu dữ liệu thì là CHƯA ĐỦ DỮ LIỆU:
  - băng tải trống: không quá --max-empty-items lệnh trên mỗi clip trống, và đã xem ít nhất --min-empty-seconds giây;
  - số lệnh bằng số hạt trên từng clip có hạt (lệch không quá --max-count-error);
  - đủ ba nhóm chưa chín, chín, khô (nhóm "vat-khac" được chấm khi có clip, nhưng không bắt buộc phải có);
  - đúng nhóm trên tổng số hạt và trên từng nhóm; tỉ lệ "lỗi" (lệnh X; hạt nhóm "không chắc" được đếm số lệnh nhưng
    không tính vào các tỉ lệ này);
  - khi có --reference: không có lệnh thừa hay thiếu nào so với file tham chiếu, và clip có hạt nào cũng có file;
  - không clip nào bị từ chối. Clip bị từ chối gồm: thiếu .avi/.csv/.json, thiếu phần, chưa đóng xong, clip có hạt
    bị cắt giữa chừng (camera mất hình, camera treo, đóng cửa sổ, đầy ổ đĩa, không ghi được vào ổ đĩa, camera đổi
    cỡ hình giữa clip), clip có hạt mang dấu CẦN SỬA mà người ghi chưa chọn "Vẫn dùng, lưu số", số hạt bằng 0, trùng
    nội dung với clip khác, tên file và nhóm không khớp nhau về clip KIỂM TRA. Clip đã bị người ghi đánh dấu HỎNG
    không tính vào đây.

Báo cáo là file JSON mới trong thư mục --out (không có --out thì chỉ in ra màn hình); không ghi đè file đã có.
Số khung trong báo cáo đếm từ 0 và liên tục qua các phần của clip; "bbox" tính theo pixel của ảnh app xử lý (đã thu
về rộng 960 px nếu ảnh gốc rộng hơn).
Mã thoát: 0 chạy xong, 1 buổi quay không đạt ngưỡng hoặc thiếu dữ liệu, 2 không chạy (clip hoặc tham số bị từ chối)
hoặc không ghi được báo cáo.
"""

import argparse
import bisect
import collections
import copy
import csv
import hashlib
import json
import math
import platform
import random
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from domain import TRACK_KEYS
from pipeline import FramePipeline

EMPTY_GROUP = "bang-tai-trong"
SEALED_PREFIX = "kiem-tra-"
# Ba nhóm mà buổi quay nào cũng phải có thì mới kết luận được.
FRUIT_GROUPS = ("chua-chin", "chin", "kho")
# Nhóm của clip -> nhóm app phải phát ra; None nghĩa là không có nhóm kỳ vọng. "vat-khac" (vật không phải quả cà phê)
# chỉ đúng được với classifier có nhóm V (classifier 4 nhóm); classifier 5 màu hay 3 nhóm không bao giờ phát ra V.
GROUP_ROUTES = {EMPTY_GROUP: None, "chua-chin": "U", "chin": "R", "kho": "D", "vat-khac": "V", "khong-chac": None}
# Các nhóm app có thể phát ra, theo thứ tự cột của bảng và của per_route.
ROUTES = ("U", "R", "D", "V", "X")
KNOWN_GROUPS = tuple(GROUP_ROUTES) + tuple(SEALED_PREFIX + group for group in FRUIT_GROUPS)
CODE_FILES = ("pipeline.py", "domain.py", "ai_engine.py", "config.py", "tools/replay.py")
# Những khóa cấu hình có ảnh hưởng tới kết quả chạy lại; các khóa khác (camera, cổng COM…) bị bỏ qua.
REPLAY_KEYS = (
    "detector",
    "classifier",
    "detector_conf",
    "trigger_fraction",
    "direction",
    "group_conf",
    "group_margin",
    "min_observations",
    "lanes",
    # Tracker đang dùng ("v2" hoặc "v1") và các tham số của tracker v2: đổi là đổi số lệnh, nên báo cáo phải ghi.
    "tracker",
    *TRACK_KEYS,
)
CLIP_KEYS = ("lanes", "trigger_fraction", "direction")
# Vì sao một clip tự dừng giữa chừng: ended_by của phần cuối, như công cụ ghi hình viết (quay_video.CUT_REASONS).
# Giá trị nào khác "stop" cũng là bị cắt, kể cả giá trị chưa có trong bảng này.
CUT_REASONS = {
    "camera_error": "camera mất hình",
    "camera_stalled": "camera treo",
    "window_closed": "cửa sổ bị đóng",
    "disk_full": "ổ đĩa gần đầy",
    "write_error": "không ghi được vào ổ đĩa",
    "size_changed": "camera đổi cỡ hình giữa clip",
}
# Mọi giá trị ended_by mà công cụ ghi hình viết ra: "stop" (người ghi bấm DỪNG GHI: chỉ phần cuối của clip),
# "rollover" (phần đã đầy và clip ghi tiếp sang phần sau: mọi phần trước phần cuối) và các lý do tự dừng ở trên.
# tests/test_replay.py dò mã nguồn của quay_video.py và hỏng khi công cụ ghi hình có một giá trị không nằm ở đây.
ENDED_BY = ("stop", "rollover", *CUT_REASONS)
# Hướng hạt chạy trong hình mà công cụ ghi hình ghi vào belt_direction -> giá trị direction của app cho hướng đó.
BELT_DIRECTIONS = {"top_to_bottom": "down"}
# Những thông tin của clip (trong .json của công cụ ghi hình) được chép vào báo cáo.
CLIP_FACTS = ("session", "group_label", "count_in", "count_out", "count_out_note", "count_out_corrected", "note",
              "width", "height", "fps_measured", "estimated_missing_frames", "leading_gap_ms", "trailing_gap_ms",
              "black_border", "black_border_share", "ended_by", "flagged", "kept_flagged", "warnings", "live_alarms",
              "remarks", "empty_belt_clip", "belt_direction", "app_settings")
ITEM_KEYS = ("lane", "route", "color", "confidence", "probabilities", "observations", "track_id", "predicted")
THRESHOLD_KEYS = ("max_empty_items", "min_empty_seconds", "max_count_error", "min_correct", "min_correct_group",
                  "max_uncertain")
VERDICT_TEXT = {"pass": "ĐẠT", "fail": "KHÔNG ĐẠT", "incomplete": "CHƯA ĐỦ DỮ LIỆU"}


class ClipError(Exception):
    """Clip hoặc tham số không dùng được; nội dung là câu báo cho người chạy."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ClipError(f"Không đọc được {path}: {exc}")


def base_group(group):
    """Clip kiểm tra được chấm như nhóm gốc của nó."""
    return group[len(SEALED_PREFIX):] if is_sealed(group) else group


def is_sealed(group):
    return isinstance(group, str) and group.startswith(SEALED_PREFIX)


def sealed_name(name):
    """Công cụ ghi hình đặt tên file là <nhóm>_<giờ>, nên tên file cũng cho biết đây là clip kiểm tra."""
    return str(name).lower().startswith(SEALED_PREFIX)


def name_group(stem):
    """Nhóm đọc từ tên file <nhóm>_<giờ>; None nếu tên không theo mẫu của công cụ ghi hình."""
    head = stem.lower().partition("_")[0]
    return head if head in KNOWN_GROUPS else None


def sealed_refusal(name, why):
    return ClipError(
        f"{name} là clip KIỂM TRA niêm phong ({why}). Clip này chỉ được chạy trong lần đánh giá "
        "duy nhất đã được chủ dự án duyệt; khi đó thêm --sealed-test."
    )


def check_group(group, sealed_test, name):
    if group not in KNOWN_GROUPS:
        raise ClipError(f"{name}: nhóm {group!r} không có trong danh sách của công cụ ghi hình.")
    if is_sealed(group) and not sealed_test:
        raise sealed_refusal(name, f"nhóm {group}")


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def expected_count(info):
    """Số hạt thật của clip: số nhặt lại nếu đã nhập, không thì số thả vào."""
    for key in ("count_out", "count_in"):
        value = info.get(key)
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ClipError(f"{key} = {value!r} trong file .json không phải là một số hạt.")
        return value
    return None


# ---------------------------------------------------------------- đọc clip


def pick_times(stamps, fps):
    """Thời điểm từng khung của file video thường: dấu thời gian trong file nếu tăng dần, không thì số khung / fps."""
    if all(later > earlier for earlier, later in zip(stamps, stamps[1:])):
        return list(stamps), "pos_msec"
    if not fps > 0:
        raise ClipError("File video không có dấu thời gian tăng dần và cũng không có tốc độ khung.")
    return [index / fps for index in range(len(stamps))], "index/fps"


def video_times(path):
    """Đọc lướt cả file một lần để biết số khung thật và thời điểm từng khung."""
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ClipError(f"Không mở được video: {path}")
        fps = cap.get(cv2.CAP_PROP_FPS)
        stamps = []
        while cap.grab():
            stamps.append(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000)
    finally:
        cap.release()
    if not stamps:
        raise ClipError(f"Video không có khung hình nào: {path}")
    return pick_times(stamps, fps)


def csv_seconds(path):
    try:
        with open(path, newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        seconds = [float(row["seconds"]) for row in rows]
        numbered = [int(row["frame"]) for row in rows]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ClipError(f"Không đọc được thời điểm khung trong {path}: {exc}")
    if numbered != list(range(len(rows))):
        raise ClipError(f"{Path(path).name}: cột frame không liên tục từ 0; file .csv bị hỏng.")
    if not all(math.isfinite(value) for value in seconds):
        raise ClipError(f"{Path(path).name}: cột seconds có giá trị không phải là số giây; file .csv bị hỏng.")
    return seconds


def stored_frames(path):
    cap = cv2.VideoCapture(str(path))
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) if cap.isOpened() else 0
    finally:
        cap.release()


class FrameReader:
    """Lấy khung theo số thứ tự tăng dần, đi qua các phần của clip; khung bị bỏ qua không phải đổi sang ảnh."""

    def __init__(self, clip):
        self.files = clip.files
        self.next_file = 0
        self.cap = None
        self.position = 0  # số thứ tự (trong cả clip) của khung sẽ lấy kế tiếp
        self.file_end = 0

    def _grab(self):
        while self.cap is None or self.position >= self.file_end:
            self.close()
            if self.next_file >= len(self.files):
                raise ClipError(f"Clip không có khung {self.position}.")
            entry = self.files[self.next_file]
            self.next_file += 1
            self.cap = cv2.VideoCapture(entry["path"])
            if not self.cap.isOpened():
                raise ClipError(f"Không mở được video: {entry['path']}")
            self.file_end = self.position + entry["frames"]
        if not self.cap.grab():
            raise ClipError(f"File video thiếu khung {self.position}; clip bị hỏng.")
        self.position += 1

    def read(self, index):
        if index < self.position:
            raise ValueError("FrameReader chỉ đọc tiến")
        while self.position <= index:
            self._grab()
        ok, frame = self.cap.retrieve()
        if not ok or frame is None:
            raise ClipError(f"Không giải mã được khung {index}.")
        return frame

    def close(self):
        if self.cap is not None:
            self.cap.release()
            self.cap = None


class Clip:
    """Một clip đã kiểm tra xong: các file video theo thứ tự, thời điểm từng khung và thông tin đi kèm."""

    def __init__(self, name, kind, files, times, time_source, info, group, count, part_join=None):
        self.name = name
        self.kind = kind  # "recorder" (có .csv/.json) hoặc "video"
        self.files = files  # [{"path", "frames", "sha256", "sha256_source"}]
        self.times = times  # giây của từng khung, liên tục qua các phần
        self.time_source = time_source
        # Clip nhiều phần: giờ của các phần được nối bằng "seconds_offset" (công cụ ghi hình ghi lại) hay bằng
        # "median_period" (bản ghi hình cũ, chỉ là ước lượng); None với clip một phần.
        self.part_join = part_join
        # Nội dung .json của phần 1, với những gì là của cả clip gộp từ mọi phần (warnings, live_alarms, flagged,
        # kept_flagged, số khung mất) hoặc lấy ở phần cuối (ended_by, trailing_gap_ms); None với file video thường.
        self.info = info
        self.group = group
        self.expected_count = 0 if base_group(group) == EMPTY_GROUP else count

    def frames(self, first=0, stop=None):
        """Phát (số khung, giây, ảnh) cho mọi khung từ `first` tới trước `stop`."""
        reader = FrameReader(self)
        try:
            for index in range(first, len(self.times) if stop is None else stop):
                yield index, self.times[index], reader.read(index)
        finally:
            reader.close()

    def describe(self):
        info = self.info or {}
        summary = {
            "name": self.name,
            "kind": self.kind,
            "files": self.files,
            "frames": len(self.times),
            "seconds": round(self.times[-1] - self.times[0], 6),
            "time_source": self.time_source,
            "group": self.group,
            "sealed": is_sealed(self.group),
            "expected_count": self.expected_count,
        }
        if self.part_join:
            summary["part_join"] = self.part_join
        for key in CLIP_FACTS:
            if key in info:
                summary[key] = info[key]
        return summary


def recorder_parts(sidecar, first):
    """Mọi phần có cùng giá trị "clip" trong thư mục của clip, theo thứ tự phần."""
    if "clip" not in first:
        return [(sidecar, first)]
    parts = {}
    for path in sorted(sidecar.parent.glob("*.json")):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(info, dict) or info.get("clip") != first["clip"] or "group" not in info:
            continue
        number = info.get("part", 1)
        if not isinstance(number, int) or isinstance(number, bool):
            raise ClipError(f"{path.name}: số phần {number!r} không hợp lệ.")
        if number in parts:
            raise ClipError(f"Clip {first['clip']} có hai file cùng là phần {number}.")
        parts[number] = (path, info)
    # Phần kết thúc bằng "rollover" luôn có phần kế tiếp; thiếu nó nghĩa là thư mục chưa được chép đủ.
    if sorted(parts) != list(range(1, len(parts) + 1)) or parts[len(parts)][1].get("ended_by") == "rollover":
        raise ClipError(f"Clip {first['clip']} thiếu phần: chỉ thấy các phần {sorted(parts)}.")
    # Công cụ ghi hình ghi tổng số phần (parts_total) vào mọi phần khi clip đóng.
    for path, info in parts.values():
        total = info.get("parts_total")
        if total is not None and (isinstance(total, bool) or total != len(parts)):
            problem = "thiếu phần" if is_number(total) and total > len(parts) else "có số phần không khớp"
            raise ClipError(f"Clip {first['clip']} {problem}: {path.name} ghi tổng số phần là {total!r} nhưng thư mục "
                            f"có các phần {sorted(parts)}.")
    return [parts[number] for number in sorted(parts)]


def discard_note(info):
    """Người ghi đã bấm CLIP HỎNG – BỎ cho clip này (usable = false trong .json): câu nói điều đó; None nếu không."""
    if not isinstance(info, dict) or info.get("usable") is not False:
        return None
    reason = info.get("discard_reason")
    said = f", lý do: {reason.strip()}" if isinstance(reason, str) and reason.strip() else ""
    return f"người ghi đã đánh dấu clip này là HỎNG (usable = false{said})"


def recorded_digest(video, info):
    """Mã SHA-256 mà công cụ ghi hình đã lưu cho file hình, và nơi lưu: (mã, "sidecar") khi nằm trong .json,
    (mã, ".sha256 file") khi nằm trong file .sha256 cạnh clip (lúc ghi, .json bị chương trình khác giữ), không có
    thì (None, None)."""
    if info.get("sha256"):
        return info["sha256"], "sidecar"
    try:
        words = video.with_suffix(".sha256").read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return None, None
    # Cùng dạng với file của sha256sum: "<mã> *<tên file>". Dòng bắt đầu bằng # là lời báo không tính được mã.
    if words and re.fullmatch(r"[0-9a-fA-F]{64}", words[0]):
        return words[0].lower(), ".sha256 file"
    return None, None


def open_recorder_clip(sidecar, sealed_test):
    first = load_json(sidecar)
    if not isinstance(first, dict) or "group" not in first:
        raise ClipError(f"{sidecar.name} không phải file thông tin của công cụ ghi hình.")
    name = first.get("clip") or sidecar.stem
    group = first["group"]
    # Kiểm tra niêm phong trước khi mở bất kỳ file hình nào.
    check_group(group, sealed_test, name)
    if (sealed_name(sidecar.stem) or sealed_name(name)) != is_sealed(group):
        raise ClipError(
            f"{sidecar.name}: tên file và nhóm '{group}' ghi trong .json không khớp nhau về clip KIỂM TRA niêm "
            "phong; không chạy clip này cho tới khi biết nó thật sự thuộc nhóm nào."
        )

    def refuse_discarded(info):
        note = discard_note(info)
        if note:
            raise ClipError(f"Clip {name}: {note}. Clip này không được dùng làm dữ liệu.")

    # Quyết định của người ghi đứng trước mọi kiểm tra khác: clip đã bỏ thì thiếu phần hay hỏng file không còn
    # quan trọng. Một phần mang dấu là đủ.
    refuse_discarded(first)
    parts = recorder_parts(sidecar, first)
    head, last = parts[0][1], parts[-1][1]
    for _, info in parts:
        refuse_discarded(info)
    for path, info in parts:
        if info.get("status") != "complete":
            raise ClipError(
                f"{path.name} có trạng thái '{info.get('status')}', chưa được đóng xong (chương trình ghi hình bị "
                "tắt giữa chừng); không chạy lại clip này."
            )
        if any(info.get(key) != head.get(key) for key in ("group", "count_in", "count_out")):
            raise ClipError(f"{path.name} ghi nhóm hoặc số hạt khác phần 1 của clip {name}.")
    for path, info in parts[:-1]:
        if info.get("ended_by") != "rollover":
            # Công cụ ghi hình chỉ mở phần kế tiếp khi phần trước đầy ("rollover").
            raise ClipError(f"{path.name} kết thúc vì {info.get('ended_by')!r} nhưng clip {name} còn phần sau nó; "
                            "các file này không cùng một lần ghi hình.")
    count = expected_count(head)
    if count is None:
        raise ClipError(f"{name}: file .json không có số hạt (count_in), không chấm được.")
    ended = last.get("ended_by")
    fruit = base_group(group) != EMPTY_GROUP
    # Những gì là của cả clip nằm rải trong các phần: cảnh báo của từng file, sự cố cửa sổ ghi hình thấy lúc đang
    # ghi (live_alarms), dấu CẦN SỬA (flagged) và quyết định "Vẫn dùng, lưu số" của người ghi (kept_flagged).
    # Các dòng LƯU Ý (remarks) cũng được gom như vậy, nhưng chúng không phải là dấu: không làm clip bị từ chối.
    warnings, alarms, remarks = [], [], []
    for _, info in parts:
        for key, found in (("warnings", warnings), ("live_alarms", alarms), ("remarks", remarks)):
            notes = info.get(key)
            found.extend(note for note in (notes if isinstance(notes, list) else []) if note not in found)
    remarked = any("remarks" in info for _, info in parts)  # bản ghi hình trước đó không ghi khóa này
    # Bản ghi hình cũ không có khóa "flagged" và cũng không có cách nào để người ghi nói "vẫn dùng".
    marked = any("flagged" in info for _, info in parts)
    flagged = bool(warnings or alarms) or any(bool(info.get("flagged")) for _, info in parts)
    kept = all(info.get("kept_flagged") is True for _, info in parts)
    if not fruit:
        if count:
            raise ClipError(f"{name}: nhóm băng tải trống nhưng .json ghi {count} hạt; kiểm tra lại nhóm của clip.")
    else:
        if count == 0:
            raise ClipError(f"{name}: số hạt ghi trong .json là 0; clip có hạt phải có ít nhất 1 hạt để chấm.")
        if ended != "stop":
            # Băng tải trống bị cắt sớm vẫn đúng là 0 hạt; clip có hạt bị cắt thì số đã đếm không còn khớp với hình.
            # Giá trị trong file bị sửa tay có thể không phải là chữ (một danh sách, một số): vẫn là lời từ chối.
            known = CUT_REASONS.get(ended) if isinstance(ended, str) else None
            reason = f"{ended!r}" + (f", {known}" if known else "")
            raise ClipError(
                f"Clip {name} bị cắt giữa chừng (kết thúc vì {reason}; không phải do bấm dừng); số hạt đã nhập "
                "không còn đúng với phần hình đã ghi. Hãy quay lại nhóm này."
            )
        if marked and flagged and not kept:
            # Mất phần đầu, mất khung, hình đứng yên…: hạt có thể đã đi qua mà không được ghi. README mục 8: bỏ qua
            # clip như vậy, trừ khi người ghi đã đọc lý do và vẫn dùng (kept_flagged).
            reasons = " | ".join([*warnings, *alarms]) or "công cụ ghi hình không ghi lý do."
            raise ClipError(
                f"Clip {name} mang dấu CẦN SỬA của công cụ ghi hình (flagged) mà người ghi chưa chọn 'Vẫn dùng, "
                "lưu số' (không có kept_flagged), nên số hạt đã nhập chưa chắc còn đúng với hình. Lý do lúc quay: "
                f"{reasons} Hãy quay lại nhóm này."
            )
    files, times, period, stamped = [], [], None, None
    for path, info in parts:
        video, table = path.with_suffix(".avi"), path.with_suffix(".csv")
        for needed in (video, table):
            if not needed.is_file():
                raise ClipError(f"Thiếu file {needed.name} của clip {name}.")
        seconds = csv_seconds(table)
        if not seconds and info.get("frames") == 0:
            continue  # phần rỗng: bấm dừng đúng lúc công cụ ghi hình vừa cắt sang phần mới
        stored = stored_frames(video)
        if not seconds or stored != len(seconds):
            raise ClipError(f"FILE VIDEO HỎNG: {video.name} có {stored} khung nhưng .csv có {len(seconds)} dòng.")
        if is_number(info.get("frames")) and info["frames"] != len(seconds):
            raise ClipError(f"{path.name} ghi {info['frames']} khung nhưng {video.name} có {len(seconds)} khung; "
                            "file .json không phải của file hình này.")
        digest = sha256_file(video)
        wanted, where = recorded_digest(video, info)
        if wanted and wanted != digest:
            source = ".json" if where == "sidecar" else video.with_suffix(".sha256").name
            raise ClipError(f"{video.name} đã bị thay đổi sau khi quay: mã kiểm tra khác với mã ghi trong {source}.")
        # Cột seconds bắt đầu lại từ 0 ở mỗi phần. Công cụ ghi hình ghi seconds_offset vào mọi phần có khung hình:
        # phần đó bắt đầu sau khung đầu tiên của clip bao nhiêu giây. Bản ghi hình cũ không ghi khóa này.
        offset = info.get("seconds_offset")
        if stamped is None:
            stamped = offset is not None
        elif stamped != (offset is not None):
            raise ClipError(f"{path.name}: có phần của clip {name} ghi seconds_offset và có phần không ghi; các "
                            "file này không cùng một lần ghi hình.")
        if stamped:
            if not is_number(offset) or not math.isfinite(offset):
                raise ClipError(f"{path.name}: seconds_offset = {offset!r} không phải là số giây.")
            if not times and offset != 0:
                raise ClipError(f"{path.name}: phần đầu của clip phải có seconds_offset = 0, nhưng .json ghi "
                                f"{offset!r}.")
        elif not times:
            offset = 0.0
        elif period is None:
            raise ClipError(f"Phần trước {path.name} quá ngắn, không nối được thời gian giữa hai phần.")
        else:
            # Bản ghi hình cũ: coi khung đầu của phần này đến sau khung cuối của phần trước một chu kỳ khung.
            offset = times[-1] + period
        times.extend(offset + value for value in seconds)
        if len(seconds) > 1:
            period = statistics.median(later - earlier for earlier, later in zip(seconds, seconds[1:]))
        files.append({
            "path": str(video),
            "frames": len(seconds),
            "sha256": digest,
            "sha256_source": f"{where}, verified" if wanted else "computed",
        })
    if not times:
        raise ClipError(f"Clip {name} không có khung hình nào.")
    if any(later < earlier for earlier, later in zip(times, times[1:])):
        raise ClipError(f"Thời điểm khung của clip {name} có chỗ lùi lại; file .csv hoặc seconds_offset sai.")
    # Cách clip kết thúc và quãng camera đứng trước lúc dừng nằm ở phần cuối; số khung mất là của cả clip.
    lost = [info.get("estimated_missing_frames") for _, info in parts]
    info = dict(head, warnings=warnings, ended_by=ended,
                estimated_missing_frames=sum(value for value in lost if is_number(value)))
    if "trailing_gap_ms" in last:
        info["trailing_gap_ms"] = last["trailing_gap_ms"]
    if marked:
        info.update(flagged=flagged, kept_flagged=kept, live_alarms=alarms)
    if remarked:
        info["remarks"] = remarks
    join = None if len(files) < 2 else "seconds_offset" if stamped else "median_period"
    return Clip(name, "recorder", files, times, "csv", info, group, count, join)


def open_clip(path, sealed_test=False, group=None, count=None):
    """Mở một clip: file .avi/.json của công cụ ghi hình (có .csv và .json đi kèm) hoặc một file video thường."""
    path = Path(path)
    # Clip kiểm tra bị chặn ngay từ tên file, kể cả khi file .json đi kèm đã mất hoặc đã bị sửa nhóm.
    if sealed_name(path.stem) and not sealed_test:
        raise sealed_refusal(path.name, f"tên file bắt đầu bằng {SEALED_PREFIX}")
    if not path.is_file():
        raise ClipError(f"Không có file: {path}")
    sidecar = path.with_suffix(".json")
    if path.suffix.lower() in (".json", ".csv") or (path.suffix.lower() == ".avi" and sidecar.is_file()):
        if group is not None or count is not None:
            raise ClipError("Clip này đã có nhóm và số hạt trong file .json; không dùng --group hay --count.")
        return open_recorder_clip(sidecar, sealed_test)
    if path.suffix.lower() == ".avi" and path.with_suffix(".csv").is_file():
        # Clip ghi hình mất file .json: mở như video thường sẽ dùng tốc độ khung danh nghĩa thay cho thời điểm thật.
        raise ClipError(f"{path.name} là clip của công cụ ghi hình (có file .csv) nhưng thiếu {sidecar.name}.")
    if count is not None and count < 0:
        raise ClipError("--count không được âm.")
    if group is not None:
        check_group(group, sealed_test, path.name)
        if base_group(group) == EMPTY_GROUP and count not in (None, 0):
            raise ClipError("Nhóm băng tải trống thì --count phải là 0.")
        if base_group(group) != EMPTY_GROUP and count == 0:
            raise ClipError("Nhóm có hạt thì --count phải từ 1 trở lên.")
    times, source = video_times(path)
    files = [{"path": str(path), "frames": len(times), "sha256": sha256_file(path), "sha256_source": "computed"}]
    return Clip(path.stem, "video", files, times, source, None, group, count)


# ---------------------------------------------------------------- cấu hình


def check_settings(settings):
    """Dừng ngay khi cấu hình vô nghĩa, thay vì chạy xong ra 0 lệnh rồi mới biết."""

    def fraction(key):
        if not is_number(settings[key]) or not 0 <= settings[key] <= 1:
            raise ClipError(f"Cấu hình {key} phải là số từ 0 tới 1; nhận {settings[key]!r}.")

    for key in ("trigger_fraction", "detector_conf", "group_conf", "group_margin"):
        fraction(key)
    if settings["direction"] not in ("down", "up"):
        raise ClipError(f"Cấu hình direction phải là down hoặc up; nhận {settings['direction']!r}.")
    if not isinstance(settings["min_observations"], int) or isinstance(settings["min_observations"], bool):
        raise ClipError(f"Cấu hình min_observations phải là số nguyên; nhận {settings['min_observations']!r}.")
    for key in ("detector", "classifier"):
        if not isinstance(settings[key], str) or not settings[key]:
            raise ClipError(f"Cấu hình {key} phải là đường dẫn file model.")
    if settings["tracker"] not in ("v1", "v2"):
        raise ClipError(f"Cấu hình tracker phải là v2 hoặc v1; nhận {settings['tracker']!r}.")
    for key in TRACK_KEYS:
        if not is_number(settings[key]) or not math.isfinite(settings[key]) or settings[key] < 0:
            raise ClipError(f"Cấu hình {key} phải là số không âm; nhận {settings[key]!r}.")
    lanes = settings["lanes"]
    valid = isinstance(lanes, list) and all(
        isinstance(polygon, list)
        and len(polygon) >= 3
        and all(
            isinstance(point, list) and len(point) == 2 and all(is_number(v) and 0 <= v <= 1 for v in point)
            for point in polygon
        )
        for polygon in lanes
    )
    if not valid:
        raise ClipError(
            "Cấu hình lanes phải là danh sách vùng, mỗi vùng có ít nhất 3 điểm [x, y] theo tỉ lệ 0–1 của ảnh "
            "(không phải pixel)."
        )


def build_settings(clip_info=None, use_clip_settings=False, settings_file=None, overrides=()):
    """Cấu hình đang dùng và nguồn của nó: config.DEFAULTS < cấu hình trong clip < file --settings < --set."""
    settings = copy.deepcopy({key: config.DEFAULTS[key] for key in REPLAY_KEYS})
    sources = ["config.DEFAULTS"]
    if use_clip_settings:
        saved = (clip_info or {}).get("app_settings")
        if not isinstance(saved, dict):
            raise ClipError("Clip không có app_settings trong .json; bỏ --use-clip-settings và đưa cấu hình bằng --set.")
        applied = {key: saved[key] for key in CLIP_KEYS if saved.get(key) is not None}
        if not applied:
            # Lúc quay chưa có data\settings.json: chạy tiếp bằng mặc định sẽ trái với điều người chạy yêu cầu.
            raise ClipError(
                "app_settings trong .json của clip không có giá trị nào (lúc quay app chưa lưu cấu hình); "
                "bỏ --use-clip-settings và đưa cấu hình bằng --set."
            )
        settings.update(copy.deepcopy(applied))
        sources.append("clip app_settings: " + ", ".join(applied))
    if settings_file:
        data = load_json(settings_file)
        if not isinstance(data, dict):
            raise ClipError(f"{settings_file} phải chứa một bảng cấu hình.")
        unknown = sorted(set(data) - set(config.DEFAULTS))
        if unknown:
            raise ClipError(f"{settings_file} có khóa lạ: {', '.join(unknown)}.")
        used = {key: data[key] for key in REPLAY_KEYS if key in data}
        settings.update(copy.deepcopy(used))
        sources.append(f"--settings {settings_file}: " + (", ".join(used) or "không có khóa nào dùng được"))
    for text in overrides:
        key, separator, value = text.partition("=")
        if not separator or key not in REPLAY_KEYS:
            raise ClipError(f"--set {text}: phải có dạng khóa=giá trị, khóa là một trong: {', '.join(REPLAY_KEYS)}.")
        try:
            settings[key] = json.loads(value)
        except ValueError:
            settings[key] = value  # chuỗi trần như down, up hoặc một đường dẫn
        sources.append(f"--set {key}")
    check_settings(settings)
    return settings, sources


def load_ai(settings):
    from ai_engine import CoffeeAI  # nạp muộn: chỉ khi thật sự cần hai model

    try:
        return CoffeeAI(settings["detector"], settings["classifier"], settings["detector_conf"])
    except (OSError, ValueError) as exc:
        raise ClipError(f"Không nạp được model: {exc}")


# ---------------------------------------------------------------- chạy lại


def after_realtime(times, index, clock, seconds):
    """Khung app lấy sau khi xử lý khung `index` hết `seconds` giây: (số khung, giờ bắt đầu xử lý khung đó).

    `clock` là giờ (theo đồng hồ của clip) app bắt đầu xử lý khung `index`. Như video_thread.LatestCamera.take:
    xử lý xong thì lấy ngay khung mới nhất đã tới; chưa có khung nào mới thì chờ, và khung kế được lấy lúc nó tới.
    """
    done = max(clock, times[index]) + seconds
    newest = bisect.bisect_right(times, done) - 1
    if newest > index:
        return newest, done
    return index + 1, times[index + 1] if index + 1 < len(times) else done


def arrival_stamp(seconds, index, mode):
    """Giờ tới nơi giả lập của một khung hình, để thử tracker với đồng hồ của app thật thay vì giờ đúng của clip.

    --stamp-jitter-ms J: khung tới muộn một quãng ngẫu nhiên từ 0 tới J ms (cùng một khung luôn cho cùng một số).
    --stamp-tick-ms T: đồng hồ chỉ nhảy từng nấc T ms (time.monotonic trên Windows nhảy nấc 15,6 ms).
    """
    jitter, tick = mode.get("stamp_jitter_ms"), mode.get("stamp_tick_ms")
    if jitter:
        seconds += random.Random(index).uniform(0, jitter / 1000)
    if tick:
        seconds = math.floor(seconds * 1000 / tick) * tick / 1000
    return seconds


def save_image(folder, name, image):
    """Ghi ảnh JPEG vào file mới (imencode, vì cv2.imwrite không ghi được đường dẫn có dấu trên Windows)."""
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ClipError(f"Không mã hóa được ảnh {name}.")
    with open(folder / name, "xb") as handle:
        handle.write(data.tobytes())
    return str(folder / name)


def timing_summary(durations, times):
    """Thời gian xử lý mỗi khung và số khung được xử lý trong mỗi giây của clip."""
    milliseconds = np.asarray(durations) * 1000
    span = times[-1] - times[0]
    summary = {
        "p50_ms": float(np.percentile(milliseconds, 50)),
        "p95_ms": float(np.percentile(milliseconds, 95)),
        "p99_ms": float(np.percentile(milliseconds, 99)),
        "mean_ms": float(milliseconds.mean()),
        "max_ms": float(milliseconds.max()),
        # Khung đầu của một lần chạy thường chậm hơn hẳn; ghi riêng để biết nó kéo p99 và max tới đâu.
        "first_ms": float(milliseconds[0]),
    }
    summary = {key: round(value, 3) for key, value in summary.items()}
    summary["processed_fps"] = round((len(times) - 1) / span, 3) if span > 0 else None
    return summary


def replay_clip(clip, settings, ai, mode, first=0, stop=None, image_dir=None, shadow=None):
    """Đưa các khung được chọn qua FramePipeline như app; trả về lệnh đã phát, số khung và thời gian xử lý.

    shadow: decisions_shadow.ShadowRuntime hoặc None. Nhánh shadow chỉ được chép crop và nhận bản sao của event;
    danh sách lệnh, số khung và thời gian xử lý được tính y như khi không có nó (thời gian đo có cả phần của nó).
    """
    observer = shadow.observer if shadow is not None else None
    pipeline = FramePipeline(settings, ai, observer=observer)
    stop = len(clip.times) if stop is None else stop
    items, durations, indices = [], [], []
    reader = FrameReader(clip)
    decisions = None
    try:
        index = first + mode["phase"]
        clock = clip.times[index]
        stamp = None
        while index < stop:
            frame = reader.read(index)
            # Giờ tới nơi không bao giờ lùi, như luồng camera của app.
            arrived = arrival_stamp(clip.times[index], index, mode)
            stamp = arrived if stamp is None else max(stamp, arrived)
            started = time.perf_counter()
            # Vẽ hình như app (draw mặc định), để thời gian đo được là thời gian của process_frame trong app.
            # Giờ và số thứ tự của khung trong clip đi cùng khung hình, như app đưa giờ khung tới nơi và số thứ tự
            # khung của camera: tracker tính thời gian trôi qua từ hai số đó (domain.FrameClock).
            annotated, events = pipeline.process(frame, when=stamp, index=index)
            if observer is not None:
                # Mọi khung, kể cả khi không có lệnh: shadow dọn bộ đệm của vết hết hạn mà không có ITEM.
                from decisions_shadow.observer import observe_events

                observe_events(observer, events, pipeline.tracker, index, stamp)
            elapsed = time.perf_counter() - started
            durations.append(elapsed)
            indices.append(index)
            for event in events:
                item = {"seq": event["seq"], "frame": index, "seconds": round(clip.times[index], 6)}
                item.update((key, event[key]) for key in ITEM_KEYS)
                item["bbox"] = event.get("bbox")
                if image_dir is not None:
                    name = f"f{index:06d}_seq{event['seq']:04d}_lan{event['lane']}_{event['route']}.jpg"
                    item["image"] = save_image(image_dir, name, annotated)
                items.append(item)
            if mode["name"] == "realtime":
                fixed = mode["process_ms"]
                index, clock = after_realtime(clip.times, index, clock, elapsed if fixed is None else fixed / 1000)
            else:
                index += mode["step"]
    finally:
        reader.close()
        if shadow is not None:
            # Chờ worker xử lý hết các ITEM cuối, rồi đóng file kết quả (kế hoạch mục 5.3: drain chỉ có ở replay).
            decisions = shadow.drain()
            decisions["pipeline_observer_errors"] = pipeline.observer_errors
    frames = {
        "clip": len(clip.times),
        "first": first,
        "last": stop - 1,
        "read": stop - first,
        "processed": len(indices),
        "skipped": stop - first - len(indices),
    }
    if mode["name"] == "realtime":
        # Ở hai chế độ kia các khung đã xử lý suy ra được từ first, step và phase; ở đây thì phải ghi lại.
        frames["processed_indices"] = indices
    result = {"items": items, "frames": frames, "timing": timing_summary(durations, [clip.times[i] for i in indices])}
    if decisions is not None:
        result["decisions"] = decisions
    return result


# ---------------------------------------------------------------- chấm điểm


def score_items(items, group, expected, min_observations):
    """So lệnh đã phát với sự thật của clip: nhóm kỳ vọng theo nhóm clip, số hạt theo số đã đếm."""
    route = GROUP_ROUTES.get(base_group(group)) if group else None
    per_route = {name: sum(item["route"] == name for item in items) for name in ROUTES}
    lanes = collections.Counter(item["lane"] for item in items)
    observations = collections.Counter(item["observations"] for item in items)
    few = sum(item["observations"] < min_observations for item in items)
    # Lệnh thừa không phải là hạt xếp đúng: số hạt đúng nhóm không thể nhiều hơn số hạt thật của clip.
    capped = None if not route else per_route[route] if expected is None else min(per_route[route], expected)
    return {
        "group": group,
        "expected_route": route,
        "expected_count": expected,
        "items": len(items),
        "per_route": per_route,
        "per_lane": {str(lane): lanes[lane] for lane in sorted(lanes)},
        "correct": per_route[route] if route else None,
        "correct_capped": capped,
        "correct_share": round(capped / expected, 4) if route and expected else None,
        "wrong": len(items) - per_route[route] - per_route["X"] if route else None,
        "uncertain": per_route["X"],
        # Hạt có ít lần quan sát hơn min_observations luôn bị app xếp "lỗi" (X); phần còn lại là do phiếu.
        "few_observations": few,
        # Lệnh phát theo vị trí dự đoán: hạt khuất ngay trước vạch (chỉ tracker v2 mới có).
        "predicted": sum(bool(item.get("predicted")) for item in items),
        "uncertain_by_vote": per_route["X"] - few,
        # Hai số này là hiệu của cả clip (số lệnh trừ số hạt), không phải số hạt bị thừa hay sót.
        "extra": max(0, len(items) - expected) if expected is not None else None,
        "missing": max(0, expected - len(items)) if expected is not None else None,
        "observation_histogram": {str(count): observations[count] for count in sorted(observations)},
    }


def difference_text(row):
    """Số lệnh trừ số hạt: "+1", "-2" hoặc "0"; với tổng của một nhóm thì thừa và thiếu của các clip đứng riêng."""
    if row["extra"] is None:
        return None
    parts = [f"+{row['extra']}"] if row["extra"] else []
    if row["missing"]:
        parts.append(f"-{row['missing']}")
    return "/".join(parts) or "0"


def lane_sequences(items):
    """Chuỗi lệnh của từng làn theo thứ tự phát: đúng thứ tự bo ESP32 nhận."""
    lanes = {}
    for item in items:
        lanes.setdefault(item["lane"], []).append({key: item[key] for key in ("seq", "frame", "seconds", "route")})
    return {str(lane): lanes[lane] for lane in sorted(lanes)}


def load_reference(path, clip, settings, frames):
    """Các lần hạt đi qua nằm trong đoạn đã chạy ("passages"), kèm những gì báo cáo cần ghi về file tham chiếu."""
    data = load_json(path)
    passages = data.get("passages") if isinstance(data, dict) else data
    lanes = len(settings["lanes"]) or config.NUM_LANES
    valid = isinstance(passages, list) and all(
        isinstance(p, dict)
        and isinstance(p.get("lane"), int)
        and not isinstance(p.get("lane"), bool)
        and is_number(p.get("seconds"))
        and math.isfinite(p["seconds"])
        for p in passages
    )
    if not valid:
        raise ClipError(f"{path}: file tham chiếu phải là danh sách các {{\"lane\": số làn, \"seconds\": giây}}.")
    wanted = data.get("sha256") if isinstance(data, dict) else None
    if wanted and wanted not in [entry["sha256"] for entry in clip.files]:
        raise ClipError(f"{path}: file tham chiếu được làm cho một clip khác (mã kiểm tra không khớp {clip.name}).")
    strange = sorted({p["lane"] for p in passages if not 1 <= p["lane"] <= lanes})
    if strange:
        raise ClipError(f"{path}: file tham chiếu có làn {strange} nhưng cấu hình đang dùng chỉ có làn 1 tới {lanes}.")
    low, high = clip.times[frames[0]], clip.times[frames[1] - 1]
    inside = [p for p in passages if low <= p["seconds"] <= high]
    if len(inside) != len(passages) and (frames[0], frames[1]) == (0, len(clip.times)):
        raise ClipError(
            f"{path}: có {len(passages) - len(inside)} lần đi qua nằm ngoài clip ({low:.3f}–{high:.3f} giây); "
            "file tham chiếu không cùng gốc thời gian với clip này."
        )
    return {
        "passages": inside,
        "passages_outside_range": len(passages) - len(inside),
        "range_seconds": [round(low, 6), round(high, 6)],
        "reference": {"path": str(path), "sha256": sha256_file(path)},
    }


def align_lane(item_times, passage_times, tolerance):
    """Ghép tham lam theo thời gian; trả về (các cặp, chỉ số lệnh thừa, chỉ số lần đi qua thiếu)."""
    pairs, extra, missing = [], [], []
    i = j = 0
    while i < len(item_times) and j < len(passage_times):
        difference = item_times[i] - passage_times[j]
        if abs(difference) <= tolerance:
            pairs.append((i, j))
            i += 1
            j += 1
        elif difference < 0:
            extra.append(i)
            i += 1
        else:
            missing.append(j)
            j += 1
    extra.extend(range(i, len(item_times)))
    missing.extend(range(j, len(passage_times)))
    return pairs, extra, missing


def align_items(items, passages, tolerance):
    """So chuỗi lệnh từng làn với các lần hạt đi qua của file tham chiếu."""
    result = {"tolerance_seconds": tolerance, "matched": 0, "extra": 0, "missing": 0, "lanes": {}}
    for lane in sorted({item["lane"] for item in items} | {p["lane"] for p in passages}):
        mine = sorted((item for item in items if item["lane"] == lane), key=lambda item: item["seconds"])
        theirs = sorted(p["seconds"] for p in passages if p["lane"] == lane)
        pairs, extra, missing = align_lane([item["seconds"] for item in mine], theirs, tolerance)
        differences = [mine[i]["seconds"] - theirs[j] for i, j in pairs]
        result["lanes"][str(lane)] = {
            "items": len(mine),
            "passages": len(theirs),
            "matched": len(pairs),
            "extra": len(extra),
            "missing": len(missing),
            "extra_items": [{key: mine[i][key] for key in ("seq", "frame", "seconds", "route")} for i in extra],
            "missing_passages": [theirs[j] for j in missing],
            # Lệch đều về một phía nghĩa là hai công cụ đặt vạch ở hai chỗ khác nhau.
            "median_difference_seconds": round(statistics.median(differences), 3) if differences else None,
        }
        for key, found in (("matched", pairs), ("extra", extra), ("missing", missing)):
            result[key] += len(found)
    return result


# ---------------------------------------------------------------- buổi quay


def session_clips(folder):
    """Mọi clip trong thư mục buổi quay, kể cả clip hỏng:
    [{"clip", "path", "group", "sealed", "mismatch", "problem", "discarded"}].

    File .json là của công cụ ghi hình khi nó là một bảng có khóa "group"; báo cáo chạy lại nằm lẫn trong thư mục
    thì không phải. Ở đây chưa mở file hình nào: "problem" là lý do clip bị từ chối mà không cần mở, "discarded"
    là lời nói rằng người ghi đã bấm CLIP HỎNG – BỎ cho clip đó (một phần mang dấu là đủ).
    """
    folder = Path(folder)
    clips, lone, known = {}, [], set()

    def lone_file(path, reason):
        # Không có .json đọc được thì chỉ còn tên file <nhóm>_<giờ> cho biết nhóm và có phải clip kiểm tra không.
        lone.append({"clip": path.stem, "path": None, "group": name_group(path.stem),
                     "sealed": sealed_name(path.stem), "mismatch": False, "problem": reason, "discarded": None})

    for path in sorted(folder.glob("*.json")):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            known.add(path.stem)
            lone_file(path, f"Không đọc được {path.name}: {exc}")
            continue
        if not isinstance(info, dict) or "group" not in info:
            continue
        known.add(path.stem)
        group = info["group"]
        name = info["clip"] if isinstance(info.get("clip"), str) and info["clip"] else path.stem
        part = info["part"] if isinstance(info.get("part"), int) else 1
        by_name = sealed_name(path.stem) or sealed_name(name)
        entry = clips.setdefault(name, {"clip": name, "path": path, "group": group, "part": part, "sealed": False,
                                        "mismatch": False, "problem": None, "discarded": None})
        if part < entry["part"]:
            entry.update(path=path, group=group, part=part)
        entry["sealed"] = entry["sealed"] or by_name or is_sealed(group)
        entry["discarded"] = entry["discarded"] or discard_note(info)
        if by_name != is_sealed(group):
            entry.update(mismatch=True, problem=f"tên file {path.name} và nhóm {group!r} ghi trong .json không khớp "
                                                "nhau về clip KIỂM TRA niêm phong; clip không được mở")
    for path in sorted(folder.glob("*.avi")):
        if path.stem not in known:
            lone_file(path, f"Thiếu file {path.stem}.json của {path.name}: không biết nhóm và số hạt")
    return sorted([*clips.values(), *lone], key=lambda entry: entry["clip"])


def group_totals(reports):
    """Cộng theo nhóm; lệnh thừa và thiếu cộng theo từng clip để hai lỗi ngược chiều không triệt tiêu nhau."""
    totals, aligned = {}, {}
    for report in reports:
        score = report["score"]
        group = base_group(score["group"])
        row = totals.setdefault(group, collections.Counter())
        row.update(clips=1, expected=score["expected_count"], items=score["items"], **score["per_route"])
        row.update(extra=score["extra"], missing=score["missing"], few_observations=score["few_observations"])
        if score["expected_route"]:
            row.update(correct=score["correct"], correct_capped=score["correct_capped"], wrong=score["wrong"])
        if report["alignment"] is not None:
            found = aligned.setdefault(group, collections.Counter())
            found.update(clips=1, **{key: report["alignment"][key] for key in ("matched", "extra", "missing")})
    result = {}
    for group, row in totals.items():
        keys = ["clips", "expected", "items", *ROUTES, "extra", "missing", "few_observations"]
        result[group] = {key: row[key] for key in keys}
        routed = GROUP_ROUTES[group] is not None
        for key in ("correct", "correct_capped", "wrong"):
            result[group][key] = row[key] if routed else None
        share = round(row["correct_capped"] / row["expected"], 4) if routed and row["expected"] else None
        result[group]["correct_share"] = share
        found, keys = aligned.get(group), ("clips", "matched", "extra", "missing")
        result[group]["alignment"] = {key: found[key] for key in keys} if found else None
    return result


def flagged_clips(reports):
    """Tên các clip đã chạy mà lúc quay có điều cần sửa (dấu flagged, cảnh báo, sự cố lúc đang ghi)."""
    return [report["clip"]["name"] for report in reports
            if any(report["clip"].get(key) for key in ("flagged", "warnings", "live_alarms"))]


def session_verdict(reports, refused, thresholds, with_reference=False):
    """Kết luận của buổi quay theo các ngưỡng; mẫu số của mọi tỉ lệ là số hạt chủ dự án đã đếm."""
    empty = [report for report in reports if base_group(report["score"]["group"]) == EMPTY_GROUP]
    fruit = [report for report in reports if base_group(report["score"]["group"]) != EMPTY_GROUP]
    totals = group_totals(reports)
    routed = {group: row for group, row in totals.items() if row["correct"] is not None and row["expected"]}
    expected = sum(row["expected"] for row in routed.values())
    checks = {}

    def check(name, ok, value, threshold, **more):
        checks[name] = dict(ok=ok, value=value, threshold=threshold, **more)

    worst = max((report["score"]["items"] for report in empty), default=None)
    seconds = round(sum(report["clip"]["seconds"] for report in empty), 3)
    if not empty:
        ok = None
    elif worst > thresholds["max_empty_items"]:
        ok = False
    else:
        # "0 lệnh" chỉ có nghĩa khi băng tải trống đã được xem đủ lâu.
        ok = True if seconds >= thresholds["min_empty_seconds"] else None
    check("empty_belt", ok, worst, thresholds["max_empty_items"], seconds=seconds,
          min_seconds=thresholds["min_empty_seconds"])
    errors = [abs(report["score"]["items"] - report["score"]["expected_count"]) for report in fruit]
    check("count", max(errors) <= thresholds["max_count_error"] if fruit else None, max(errors, default=None),
          thresholds["max_count_error"])
    absent = [group for group in FRUIT_GROUPS if group not in routed]
    check("groups", None if absent else True, len(FRUIT_GROUPS) - len(absent), len(FRUIT_GROUPS), missing=absent)
    share = round(sum(row["correct_capped"] for row in routed.values()) / expected, 4) if expected else None
    check("correct", share >= thresholds["min_correct"] if expected else None, share, thresholds["min_correct"])
    lowest = min((row["correct_share"] for row in routed.values()), default=None)
    check("correct_per_group", lowest >= thresholds["min_correct_group"] if routed else None, lowest,
          thresholds["min_correct_group"])
    uncertain = round(sum(row["X"] for row in routed.values()) / expected, 4) if expected else None
    check("uncertain", uncertain < thresholds["max_uncertain"] if expected else None, uncertain,
          thresholds["max_uncertain"])
    if with_reference:
        # Số lệnh bằng số hạt chưa đủ: một hạt sót và một lệnh ma trong cùng clip chỉ lộ ra khi so từng làn.
        lacking = [report["clip"]["name"] for report in fruit if report["alignment"] is None]
        found = [report["alignment"] for report in fruit if report["alignment"] is not None]
        wrong = sum(entry["extra"] + entry["missing"] for entry in found)
        ok = False if wrong else None if lacking or not fruit else True
        check("lane_sequence", ok, wrong if found else None, 0, without_reference=lacking)
    check("clips_readable", not refused, len(refused), 0)
    results = [entry["ok"] for entry in checks.values()]
    verdict = "fail" if False in results else "incomplete" if None in results else "pass"
    return {"verdict": verdict, "checks": checks, "totals": totals}


# ---------------------------------------------------------------- báo cáo


def git_state(folder):
    """Commit đang dùng và có thay đổi chưa commit hay không; chỉ đọc, không khóa kho mã."""
    try:
        outputs = [
            subprocess.run(["git", "--no-optional-locks", "-C", str(folder), *command], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
            for command in (("rev-parse", "HEAD"), ("status", "--porcelain"))
        ]
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None, "changed": []}
    if any(output.returncode for output in outputs):
        return {"commit": None, "dirty": None, "changed": []}
    changed = [line[3:] for line in outputs[1].stdout.splitlines() if line.strip()]
    return {"commit": outputs[0].stdout.strip(), "dirty": bool(changed), "changed": changed}


def model_hashes(settings):
    """Mã kiểm tra của hai model, kể cả file trọng số .data nằm cạnh (nếu có)."""
    files = []
    for role in ("detector", "classifier"):
        path = Path(settings[role]).expanduser().resolve()
        if not path.is_file():
            raise ClipError(f"Không có model: {path}")
        for name, candidate in ((role, path), (f"{role}.data", Path(f"{path}.data"))):
            if candidate.is_file():
                files.append({"role": name, "path": str(candidate), "sha256": sha256_file(candidate)})
    return files


def classifier_outputs(ai):
    """Số đầu ra của classifier đang dùng (5 màu, 3 nhóm hoặc 4 nhóm); None nếu AI không cho biết."""
    count = getattr(ai, "classifier_outputs", None)
    return count if isinstance(count, int) and not isinstance(count, bool) else None


def classifier_classes(ai):
    """Tên lớp theo thứ tự đầu ra của classifier đang dùng; None nếu AI không cho biết."""
    names = getattr(ai, "class_names", None)
    if isinstance(names, (list, tuple)) and all(isinstance(name, str) for name in names):
        return list(names)
    return None


def provenance(settings, ai, argv):
    runtime = sys.modules.get("onnxruntime")
    return {
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "command": list(argv),
        "code": {name: sha256_file(config.BASE_DIR / name) for name in CODE_FILES},
        "models": model_hashes(settings),
        # Classifier có mấy đầu ra và chúng là gì (ai_engine.CoffeeAI): 5 màu, 3 nhóm U, R, D hoặc 4 nhóm U, R, D, V.
        # Với 3 nhóm, "color" của mỗi lệnh chỉ là green / red / brown ghi thay cho nhóm, và hai ô yellow, black của
        # "probabilities" luôn bằng 0. Với 4 nhóm, "color" là green / red / brown / other ghi thay cho nhóm và
        # "probabilities" là bốn số U, R, D, V. None: AI đưa vào không cho biết (AI giả của test).
        "classifier_outputs": classifier_outputs(ai),
        "classifier_classes": classifier_classes(ai),
        "git": git_state(config.BASE_DIR),
        "device": ai.device,
        "versions": {
            "python": platform.python_version(),
            "opencv": cv2.__version__,
            "numpy": np.__version__,
            "onnxruntime": getattr(runtime, "__version__", None),
        },
    }


def check_out(folder):
    """Thư mục báo cáo phải dùng được trước khi chạy, không phải sau khi đã chạy xong cả clip."""
    if folder:
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ClipError(f"Không dùng được thư mục báo cáo {folder}: {exc}")


def write_report(folder, name, report):
    """Ghi báo cáo vào một file mới; trùng tên thì thêm số, không bao giờ ghi đè."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    number = 1
    while True:
        path = folder / (f"{name}.json" if number == 1 else f"{name}-{number}.json")
        try:
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(text)
            return path
        except FileExistsError:
            number += 1


def new_folder(parent, name):
    number = 1
    while True:
        folder = Path(parent) / (name if number == 1 else f"{name}-{number}")
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            number += 1


def mode_text(mode):
    start = f", bắt đầu từ khung thứ {mode['phase']} (--phase)" if mode["phase"] else ""
    if mode["name"] == "all":
        return "mọi khung"
    if mode["name"] == "every":
        return f"mỗi khung thứ {mode['step']}{start}"
    if mode["process_ms"] is None:
        return f"thời gian thật, theo thời gian xử lý đo được (kết quả thay đổi theo máy){start}"
    return f"thời gian thật, mỗi khung coi như tốn {mode['process_ms']:g} ms{start}"


def print_settings(settings, sources):
    print("Cấu hình đang dùng (" + "; ".join(sources) + "):")
    for key in REPLAY_KEYS:
        print(f"  {key} = {json.dumps(settings[key], ensure_ascii=False)}")


def print_run(report, ai):
    print(f"AI chạy trên: {ai.device}")
    outputs, classes = report["provenance"]["classifier_outputs"], report["provenance"]["classifier_classes"]
    if outputs is not None:
        named = f" ({', '.join(classes)})" if classes else ""
        print(f"Classifier: {outputs} đầu ra{named}.")
        if outputs == len(config.GROUPS):
            print("  Classifier 3 nhóm không cho màu: color của mỗi lệnh chỉ là green / red / brown ghi thay cho nhóm "
                  "U / R / D.")
        elif outputs == len(config.FOUR_GROUPS):
            print("  Classifier 4 nhóm không cho màu: color của mỗi lệnh chỉ là green / red / brown / other ghi thay "
                  "cho nhóm U / R / D / V; probabilities là bốn số theo thứ tự U, R, D, V.")
    git = report["provenance"]["git"]
    if git["commit"] is None:
        print("Mã nguồn: không đọc được trạng thái git.")
    else:
        state = f"CÓ {len(git['changed'])} thay đổi chưa commit" if git["dirty"] else "không có thay đổi chưa commit"
        print(f"Mã nguồn: commit {git['commit'][:12]}, {state}.")


def print_table(headers, rows):
    cells = [[("-" if value is None else str(value)) for value in row] for row in (headers, *rows)]
    widths = [max(len(row[column]) for row in cells) for column in range(len(headers))]
    for row in cells:
        print("  " + "  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def print_clip(report):
    clip, frames, timing, score = report["clip"], report["frames"], report["timing"], report["score"]
    print(f"Clip {clip['name']}: {len(clip['files'])} file, {clip['frames']} khung, {clip['seconds']:.1f} giây, "
          f"nhóm {clip['group'] or 'không rõ'}.")
    if clip.get("part_join") == "median_period":
        print("  Clip nhiều phần của bản ghi hình cũ (không có seconds_offset): giờ ở chỗ nối hai phần chỉ là ước "
              "lượng.")
    if clip.get("flagged"):
        why = ("người ghi đã chọn 'Vẫn dùng, lưu số' (kept_flagged)" if clip.get("kept_flagged")
               else "băng tải trống vẫn đúng là 0 hạt")
        print(f"  CLIP MANG DẤU CẦN SỬA của công cụ ghi hình; vẫn chạy vì {why}. Đọc các dòng dưới đây rồi mới tin "
              "kết quả của clip này:")
    for note in clip.get("warnings") or []:
        print(f"  CẢNH BÁO lúc quay: {note}")
    for note in clip.get("live_alarms") or []:
        print(f"  SỰ CỐ lúc đang ghi: {note}")
    for note in clip.get("remarks") or []:
        print(f"  LƯU Ý lúc quay: {note}")
    if clip.get("count_out_note"):
        print(f"  Ghi chú của người ghi về số hạt nhặt lại: {clip['count_out_note']}")
    if clip.get("count_out_corrected") is True and clip.get("count_out") is not None:
        print("  Số hạt nhặt lại đã được người ghi sửa sau khi lưu (count_out_corrected); số đang dùng là số đã sửa.")
    stated = clip.get("belt_direction")
    travel = BELT_DIRECTIONS.get(stated) if isinstance(stated, str) else None
    if travel and report["settings"]["direction"] != travel:
        print(f"  CHÚ Ý: công cụ ghi hình ghi clip này với belt_direction = {stated} (direction = {travel}), nhưng cấu "
              f"hình đang dùng có direction = {report['settings']['direction']}: số lệnh của lần chạy này không nói "
              f"gì về model. Thêm --set direction={travel}.")
    print(f"Khung {frames['first']}–{frames['last']}: đọc {frames['read']}, xử lý {frames['processed']}, "
          f"bỏ {frames['skipped']}.")
    rate = "-" if timing["processed_fps"] is None else f"{timing['processed_fps']:.1f}"
    print(f"Thời gian xử lý mỗi khung: p50 {timing['p50_ms']:.1f} ms, p95 {timing['p95_ms']:.1f} ms, "
          f"p99 {timing['p99_ms']:.1f} ms (khung đầu {timing['first_ms']:.1f} ms); xử lý {rate} khung mỗi giây "
          "của clip.")
    routes = score["per_route"]
    print(f"Lệnh ITEM: {score['items']} (" + ", ".join(f"{name} {routes.get(name, 0)}" for name in ROUTES) + ").")
    for lane, sequence in report["lanes"].items():
        entries = ", ".join(f"khung {entry['frame']} ({entry['seconds']:.3f} s) {entry['route']}" for entry in sequence)
        print(f"  Làn {lane}, {len(sequence)} lệnh: {entries}")
    if score["expected_count"] is None:
        print("Không có số hạt để chấm (file video thường: thêm --group và --count).")
    else:
        target = f"nhóm {score['expected_route']}" if score["expected_route"] else "không có nhóm kỳ vọng"
        print(f"Kỳ vọng {score['expected_count']} lệnh, {target}: lệch số lượng {difference_text(score)} "
              "(số lệnh trừ số hạt).")
    if score["expected_route"]:
        print(f"  Đúng nhóm {score['correct']}, sai nhóm {score['wrong']}, lỗi (X) {score['uncertain']}.")
    print(f"  Lệnh có dưới {report['settings']['min_observations']} lần quan sát: {score['few_observations']}; "
          f"số lần quan sát -> số lệnh: {score['observation_histogram']}")
    print(f"  Tracker {report['settings']['tracker']}; lệnh phát theo vị trí dự đoán (hạt khuất ngay trước vạch): "
          f"{score['predicted']}.")
    alignment = report["alignment"]
    if alignment is not None:
        print(f"So với file tham chiếu (lệch tối đa {alignment['tolerance_seconds']:g} giây): khớp "
              f"{alignment['matched']}, lệnh thừa {alignment['extra']}, lệnh thiếu {alignment['missing']}.")
        if alignment["passages_outside_range"]:
            low, high = alignment["range_seconds"]
            print(f"  Không so {alignment['passages_outside_range']} lần hạt đi qua nằm ngoài đoạn đã chạy "
                  f"({low:.3f}–{high:.3f} giây).")
        for lane, row in alignment["lanes"].items():
            print(f"  Làn {lane}: {row['items']} lệnh, {row['passages']} lần hạt đi qua, khớp {row['matched']}, "
                  f"thừa {row['extra']}, thiếu {row['missing']}.")
    decisions = report.get("decisions")
    if decisions:
        sink = decisions["sink"]
        print(f"Shadow Decisions (client {decisions['client']}, KHÔNG điều khiển máy): {sink['written']} bản ghi, "
              f"{decisions['requests_sent']} request, trạng thái {sink['states']}, mức {sink['quality_levels']}.")
        if sink["review_reasons"]:
            print(f"  Lý do review: {sink['review_reasons']}")
        if decisions["gate"]["reasons"]:
            print(f"  Không có mạng vì: {'; '.join(decisions['gate']['reasons'])}")
        if decisions.get("dry_run_upload"):
            print(f"  DRY-RUN, không gửi gì: {decisions.get('upload_manifest_crops', 0)} crop SẼ gửi được ghi vào "
                  "upload manifest.")
        if decisions.get("forced_config"):
            print(f"  Cấu hình bị ép như lô gửi thật: {decisions['forced_config']}.")
        print(f"  Kết quả: {decisions['results']}")


def print_session(reports, skipped, refused, result, with_reference):
    headers = ["clip", "nhóm", "khung", "bỏ", "số hạt", "lệnh", "lệch", *ROUTES, "đúng", "sai", "đúng %",
               "ít quan sát"]
    if with_reference:
        headers += ["khớp", "lệnh thừa", "lệnh thiếu"]

    def row_of(first, group, frames, row, alignment):
        routes = row.get("per_route", row)
        share = None if row["correct_share"] is None else f"{100 * row['correct_share']:.1f}"
        cells = [first, group, *frames, row.get("expected_count", row.get("expected")), row["items"],
                 difference_text(row), *(routes.get(name, 0) for name in ROUTES), row["correct"],
                 row["wrong"], share, row["few_observations"]]
        if with_reference:
            cells += [None] * 3 if alignment is None else [alignment[key] for key in ("matched", "extra", "missing")]
        return cells

    rows = [row_of(report["clip"]["name"], report["score"]["group"],
                   (report["frames"]["processed"], report["frames"]["skipped"]), report["score"], report["alignment"])
            for report in reports]
    rows += [row_of(f"TỔNG {row['clips']} clip", group, (None, None), row, row["alignment"])
             for group, row in result["totals"].items()]
    print()
    print_table(headers, rows)
    print('  "lệch" là số lệnh trừ số hạt của clip; với TỔNG, phần thừa và phần thiếu của các clip đứng riêng.')
    if with_reference:
        print('  "khớp", "lệnh thừa", "lệnh thiếu" là kết quả so từng làn với file tham chiếu.')
    for entry in skipped:
        print(f"  Bỏ qua {entry['clip']}: {entry['reason']}")
    for entry in refused:
        print(f"  KHÔNG CHẠY ĐƯỢC {entry['clip']}: {entry['reason']}")
    for name in flagged_clips(reports):
        print(f"  CÓ CẢNH BÁO LÚC QUAY {name}: clip vẫn được chạy; đọc các dòng CẢNH BÁO / SỰ CỐ của clip này ở trên "
              "rồi mới tin kết quả của nó.")
    labels = {
        "empty_belt": "Băng tải trống: số lệnh nhiều nhất trên một clip trống, cho phép tối đa",
        "count": "Số lệnh so với số hạt: lệch nhiều nhất trên một clip có hạt, cho phép tối đa",
        "groups": "Số nhóm hạt có clip (chưa chín, chín, khô), cần đủ",
        "correct": "Đúng nhóm trên tổng số hạt, cần ít nhất",
        "correct_per_group": "Đúng nhóm của nhóm thấp nhất, cần ít nhất",
        "uncertain": "Lỗi (X, AI chưa đủ chắc) trên tổng số hạt, phải dưới",
        "lane_sequence": "Lệnh thừa và thiếu so với file tham chiếu trên các clip có hạt, cho phép tối đa",
        "clips_readable": "Số clip không chạy được, cho phép tối đa",
    }
    marks = {True: "đạt      ", False: "KHÔNG ĐẠT", None: "chưa đo  "}
    print()
    for name, entry in result["checks"].items():
        value = "-" if entry["value"] is None else f"{entry['value']:g}"
        note = ""
        if name == "empty_belt":
            note = f" (đã xem {entry['seconds']:.1f} giây băng tải trống, cần ít nhất {entry['min_seconds']:g} giây)"
        elif name == "groups" and entry["missing"]:
            note = f" (thiếu nhóm: {', '.join(entry['missing'])})"
        elif name == "lane_sequence" and entry["without_reference"]:
            note = f" (chưa có file tham chiếu: {', '.join(entry['without_reference'])})"
        print(f"  [{marks[entry['ok']]}] {labels[name]} {entry['threshold']:g}: đo được {value}{note}")
    if not with_reference:
        print("  Không có --reference: số lệnh chỉ được so với số hạt của cả clip; một hạt bị sót và một lệnh ma "
              "trong cùng clip sẽ không lộ ra.")
    print(f"KẾT LUẬN: {VERDICT_TEXT[result['verdict']]}")


# ---------------------------------------------------------------- dòng lệnh


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", help="file clip (.avi/.json/.mp4/.MOV) hoặc thư mục của một buổi quay")
    parser.add_argument("--mode", choices=("all", "every", "realtime"), default="all")
    parser.add_argument("--step", type=int, help="với --mode every: xử lý mỗi khung thứ N")
    parser.add_argument("--process-ms", type=float, help="với --mode realtime: thời gian xử lý cố định mỗi khung")
    parser.add_argument("--phase", type=int, help="với every và realtime: bắt đầu từ khung thứ K của đoạn được chạy")
    parser.add_argument("--stamp-jitter-ms", type=float,
                        help="giờ đưa cho tracker = giờ của clip + một quãng muộn ngẫu nhiên từ 0 tới ngần này ms")
    parser.add_argument("--stamp-tick-ms", type=float,
                        help="giờ đưa cho tracker chỉ nhảy từng nấc ngần này ms (đồng hồ thô của Windows: 15.6)")
    parser.add_argument("--frames", help="A:B, chỉ với file video thường: từ khung A tới khung B-1")
    parser.add_argument("--group", choices=KNOWN_GROUPS, help="nhóm của file video thường")
    parser.add_argument("--count", type=int, help="số hạt của file video thường")
    parser.add_argument("--use-clip-settings", action="store_true")
    parser.add_argument("--settings", help="file JSON cấu hình")
    parser.add_argument("--set", action="append", default=[], metavar="KHÓA=GIÁ TRỊ")
    parser.add_argument("--reference", help="file tham chiếu (thư mục, nếu chạy cả buổi quay)")
    parser.add_argument("--tolerance", type=float, default=0.5, help="giây lệch tối đa khi ghép với tham chiếu")
    parser.add_argument("--sealed-test", action="store_true")
    parser.add_argument("--out", help="thư mục ghi báo cáo JSON")
    parser.add_argument("--save-events", metavar="DIR", help="thư mục lưu ảnh của từng lệnh")
    parser.add_argument("--max-empty-items", type=int, default=0)
    parser.add_argument("--min-empty-seconds", type=float, default=300.0,
                        help="thời gian băng tải trống ít nhất phải xem thì ngưỡng 0 lệnh mới có nghĩa")
    parser.add_argument("--max-count-error", type=int, default=0)
    parser.add_argument("--min-correct", type=float, default=0.90)
    parser.add_argument("--min-correct-group", type=float, default=0.85)
    parser.add_argument("--max-uncertain", type=float, default=0.15)
    # Nhánh shadow Decisions (kế hoạch pha 1): mặc định client giả, không mạng. Client http chỉ mở khi đủ 4 khóa:
    # cấu hình, các cờ dưới đây đúng lúc chạy (kể cả --decisions-client http), file duyệt hợp lệ cùng upload manifest
    # đã duyệt, và biến môi trường của key (decisions_shadow/gate.py).
    parser.add_argument("--decisions-config", help="file JSON cấu hình nhánh shadow Decisions")
    parser.add_argument("--decisions-client", choices=("fake", "mock", "http"),
                        help="ghi đè client của cấu hình; gửi thật phải ghi rõ --decisions-client http")
    parser.add_argument("--decisions-out", help="thư mục ghi kết quả shadow (mỗi clip một thư mục mới)")
    parser.add_argument("--decisions-approval", help="file duyệt gửi crop (chỉ dùng với client http)")
    parser.add_argument("--decisions-upload-manifest", metavar="PATH",
                        help="upload manifest đã duyệt, từ lần dry-run của đúng lệnh này (bắt buộc với client http)")
    parser.add_argument("--decisions-max-requests", type=int, help="hạ trần số request của cả lệnh")
    parser.add_argument("--allow-network", action="store_true", help="khóa 2/4 của client http")
    parser.add_argument("--allow-upload", action="store_true", help="khóa 2/4 của client http")
    parser.add_argument("--confirmation", help="khóa 2/4 của client http: SEND_CROPS_TO_OPENAI_DECISIONS")
    parser.add_argument("--dry-run-upload", action="store_true",
                        help="không bao giờ gửi (luôn dùng client giả); ghi MỘT upload manifest cho cả lệnh: các crop "
                             "sẽ gửi, kèm sha256 và chi phí ước tính")
    args = parser.parse_args(argv)
    if args.decisions_config and not args.decisions_out:
        parser.error("--decisions-config cần --decisions-out")
    if not args.decisions_config and any((args.decisions_client, args.decisions_out, args.decisions_approval,
                                          args.decisions_upload_manifest, args.allow_network, args.allow_upload,
                                          args.confirmation, args.dry_run_upload,
                                          args.decisions_max_requests is not None)):
        parser.error("các cờ của nhánh shadow chỉ dùng cùng --decisions-config")
    if args.decisions_max_requests is not None and args.decisions_max_requests < 0:
        parser.error("--decisions-max-requests không được âm")
    return args


def replay_mode(args):
    if args.mode == "every":
        if args.step is None or args.step < 1:
            raise ClipError("--mode every cần --step N với N từ 1 trở lên.")
    elif args.step is not None:
        raise ClipError("--step chỉ dùng với --mode every.")
    if args.process_ms is not None and (args.mode != "realtime" or args.process_ms < 0):
        raise ClipError("--process-ms chỉ dùng với --mode realtime và không được âm.")
    if args.phase is not None:
        if args.mode == "all":
            raise ClipError("--phase chỉ dùng với --mode every hoặc realtime; chế độ all xử lý mọi khung.")
        if args.phase < 0 or (args.mode == "every" and args.phase >= args.step):
            raise ClipError("--phase phải từ 0 trở lên, và nhỏ hơn --step ở chế độ every.")
    if args.tolerance < 0:
        raise ClipError("--tolerance không được âm.")
    step = args.step if args.mode == "every" else 1 if args.mode == "all" else None
    mode = {"name": args.mode, "step": step, "process_ms": args.process_ms, "phase": args.phase or 0}
    for name in ("stamp_jitter_ms", "stamp_tick_ms"):
        value = getattr(args, name, None)
        if value is not None:
            if not (math.isfinite(value) and value > 0):
                raise ClipError("--" + name.replace("_", "-") + " phải là số dương.")
            mode[name] = value
    return mode


def frame_range(text, clip, mode):
    if text is None:
        first, stop = 0, len(clip.times)
    else:
        if clip.kind != "video":
            raise ClipError("--frames chỉ dùng với file video thường; số hạt của clip ghi hình tính cho cả clip.")
        try:
            first, stop = (int(part) if part else None for part in text.split(":"))
        except ValueError:
            raise ClipError("--frames phải có dạng A:B, ví dụ 700:1500 để lấy khung 700 tới 1499.")
        first, stop = first or 0, len(clip.times) if stop is None else stop
        if not 0 <= first < stop <= len(clip.times):
            raise ClipError(f"--frames {text} nằm ngoài clip ({len(clip.times)} khung).")
    if first + mode["phase"] >= stop:
        raise ClipError(f"--phase {mode['phase']} vượt quá đoạn được chạy của {clip.name} ({stop - first} khung).")
    return first, stop


def run_clip(clip, settings, sources, ai, mode, frames, passages, tolerance, image_dir, shadow=None):
    """Chạy một clip và trả về phần báo cáo của riêng nó; `passages` là kết quả của load_reference hoặc None."""
    result = replay_clip(clip, settings, ai, mode, frames[0], frames[1], image_dir, shadow)
    alignment = None
    if passages is not None:
        alignment = align_items(result["items"], passages["passages"], tolerance)
        alignment.update((key, passages[key]) for key in ("passages_outside_range", "range_seconds", "reference"))
    report = {
        "clip": clip.describe(),
        "settings": settings,
        "settings_sources": sources,
        "frames": result["frames"],
        "timing": result["timing"],
        "items": result["items"],
        "lanes": lane_sequences(result["items"]),
        "score": score_items(result["items"], clip.group, clip.expected_count, settings["min_observations"]),
        "alignment": alignment,
    }
    if "decisions" in result:
        report["decisions"] = result["decisions"]
    return report


# ---------------------------------------------------------------- nhánh shadow Decisions (kế hoạch pha 1)


def decisions_refusal(clip):
    """Lý do nhánh shadow không được chạy trên clip này, hoặc None. Clip kiểm tra niêm phong không bao giờ được
    đưa cho nhánh shadow (kể cả với --sealed-test): túi giữ lại riêng của Decisions chỉ mở ở pha 4, với file duyệt riêng."""
    if is_sealed(clip.group) or sealed_name(clip.name) or any(sealed_name(Path(f["path"]).name) for f in clip.files):
        return f"{clip.name} là clip KIỂM TRA niêm phong: nhánh shadow Decisions không bao giờ nhận clip này."
    return None


def decisions_command(args, run_name, client=None, state_dir=None):
    """Phần chung của nhánh shadow cho MỘT lệnh replay (một clip hay cả buổi quay); None nếu không có
    --decisions-config. Cấu hình và lược đồ được đọc một lần, trước khi chạy clip nào. Mọi clip của lệnh dùng chung MỘT
    ngân sách (trần của lượt chạy là trần của cả lệnh), MỘT bộ ngắt mạch (401, 403, 400, 3xx, hết hạn mức hay key bị
    trả lại ở một clip thì các clip sau của lệnh không gửi nữa) và, với --dry-run-upload, MỘT upload manifest: file
    duyệt chỉ gắn với một upload_manifest_sha256. `client`, `state_dir`: chỉ để test (client tiêm vào; thư mục trạng
    thái tạm)."""
    if not args.decisions_config:
        return None
    if args.sealed_test:
        raise ClipError("Không chạy nhánh shadow Decisions cùng --sealed-test.")
    try:
        from decisions_shadow.budget import Budget
        from decisions_shadow.config import load_shadow_config
        from decisions_shadow.gate import GateFlags
        from decisions_shadow.runtime import DryRunManifest
        from decisions_shadow.schema import load_decision_schema
        from decisions_shadow.worker import Breaker

        cfg = load_shadow_config(args.decisions_config)
        schema_path = Path(cfg["decision_schema_file"])
        if not schema_path.is_absolute():
            schema_path = config.BASE_DIR / schema_path
        schema = load_decision_schema(schema_path)
        if not cfg["enabled"]:
            raise ClipError(f"Cấu hình shadow {args.decisions_config} đang tắt (enabled = false).")
        flags = GateFlags(client=args.decisions_client, allow_network=args.allow_network,
                          allow_upload=args.allow_upload, confirmation=args.confirmation or "",
                          approval_path=args.decisions_approval, upload_manifest_path=args.decisions_upload_manifest,
                          dry_run_upload=args.dry_run_upload)
        return {"config": cfg, "schema": schema, "flags": flags, "client": client, "state_dir": state_dir,
                "budget": Budget(cfg, cap_requests=args.decisions_max_requests),
                "breaker": Breaker(cfg["breaker"]["consecutive_failures"], cfg["breaker"]["cooldown_s"]),
                "manifest": DryRunManifest() if args.dry_run_upload else None,
                "out": Path(args.decisions_out), "run_name": run_name}
    except ClipError:
        raise
    except Exception as exc:  # noqa: BLE001 - cấu hình hỏng là câu báo cho người chạy, không phải traceback
        raise ClipError(f"Nhánh shadow Decisions: {exc}")


def decisions_runtime(args, clip, settings, run_name, client=None, ai=None, command=None):
    """Dựng nhánh shadow cho một clip; None nếu không có --decisions-config. `command`: phần chung của lệnh
    (decisions_command); bỏ trống thì dựng riêng cho clip này."""
    if not args.decisions_config:
        return None
    if command is None:
        command = decisions_command(args, run_name, client)
    refusal = decisions_refusal(clip)
    if refusal:
        raise ClipError(refusal)
    models = model_hashes(settings)
    folder = Path(args.decisions_out) / f"{run_name}-{clip.name}"[:120]
    if folder.exists():
        raise ClipError(f"Thư mục kết quả shadow {folder} đã có; không ghi đè.")
    try:
        from decisions_shadow.contract import RunInfo
        from decisions_shadow.gate import SourceInfo
        from decisions_shadow.runtime import ShadowRuntime

        # Tên các file video đi cùng nguồn để nhánh shadow tự từ chối clip niêm phong, độc lập với kiểm tra ở trên.
        source = SourceInfo("clip", clip.name, tuple(f["sha256"] for f in clip.files),
                            files=tuple(Path(f["path"]).name for f in clip.files))
        run = RunInfo("replay", folder.name, None, clip.name,
                      clip.files[0]["sha256"] if len(clip.files) == 1 else None)
        return ShadowRuntime(command["config"], command["schema"], run, folder, flags=command["flags"],
                             source=source, block_submit=args.mode in ("all", "every"), client=command["client"],
                             log=print, models=models, dry_run_upload=args.dry_run_upload, budget=command["budget"],
                             breaker=command["breaker"], manifest=command["manifest"], state_dir=command["state_dir"])
    except Exception as exc:  # noqa: BLE001 - lỗi khi dựng nhánh shadow chỉ làm clip này bị từ chối, không thành traceback
        raise ClipError(f"Không dựng được nhánh shadow: {exc}")


def finish_decisions(command, report, clip_reports):
    """Sau clip cuối của lệnh. Với --dry-run-upload: ghi MỘT upload manifest cho cả lệnh (mọi clip đã chạy) vào
    --decisions-out và in sha256 của nó, là giá trị chủ dự án ghi vào upload_manifest_sha256 của file duyệt.
    False nếu không ghi được manifest."""
    if command is None:
        return True
    breaker = command["breaker"].state()
    report["decisions_command"] = {"budget": command["budget"].state(), "breaker": breaker}
    if breaker["stopped"]:
        print(f"\nShadow Decisions: ngắt mạch đã dừng cả lệnh ({breaker['stopped']}); từ lúc đó không clip nào của "
              "lệnh gửi gì nữa.")
    manifest = command["manifest"]
    if manifest is None or not manifest.runs:
        return True
    name = f"{command['run_name']}-upload-manifest"
    number = 1
    try:
        command["out"].mkdir(parents=True, exist_ok=True)
        while True:
            try:
                path, digest = manifest.write(command["out"] / (f"{name}.json" if number == 1
                                                                else f"{name}-{number}.json"))
                break
            except FileExistsError:
                number += 1
    except OSError as exc:
        print(f"KHÔNG GHI ĐƯỢC UPLOAD MANIFEST vào {command['out']}: {exc}")
        return False
    info = {"path": str(path), "sha256": digest, "count": manifest.count, "estimated_usd": manifest.estimated_usd,
            "clips": len(manifest.runs)}
    report["decisions_command"]["upload_manifest"] = info
    for clip_report in clip_reports:
        if clip_report.get("decisions") is not None:
            clip_report["decisions"].update(upload_manifest=str(path), upload_manifest_sha256=digest)
    print(f"\nUpload manifest của cả lệnh (dry-run, CHƯA gửi gì): {path}")
    print(f"  {manifest.count} crop từ {len(manifest.runs)} clip, ước tính {manifest.estimated_usd} USD; "
          f"sha256 {digest}")
    print("  Chủ dự án duyệt đúng các con số này: ghi sha256 trên vào upload_manifest_sha256 của file duyệt. Lô thật "
          "chạy đúng lệnh này với --decisions-client http, đủ các khóa và --decisions-upload-manifest <file trên>.")
    return True


def run(args, argv, ai, decisions_client=None, decisions_state_dir=None):
    target = Path(args.path)
    mode = replay_mode(args)
    label = {"all": "all", "every": f"every{mode['step']}", "realtime": "realtime"}[mode["name"]]
    run_name = f"replay_{target.stem if target.is_file() else target.name}_{label}_{datetime.now():%Y%m%d-%H%M%S}"
    images = None
    report = {"tool": "tools/replay.py", "report_version": 2, "mode": mode}
    print(f"Chế độ: {mode_text(mode)}.")
    if mode["name"] != "all":
        print("  Chế độ này chỉ xử lý một phần số khung và kết quả phụ thuộc khung bắt đầu: chạy đủ các pha "
              "(--phase) rồi mới so hai phiên bản.")
    # Nhánh shadow: cấu hình đọc một lần cho cả lệnh, trước clip đầu tiên (cấu hình sai thì biết ngay).
    shadow_command = decisions_command(args, run_name, decisions_client, decisions_state_dir)

    if not target.is_dir():
        clip = open_clip(target, args.sealed_test, args.group, args.count)
        frames = frame_range(args.frames, clip, mode)
        settings, sources = build_settings(clip.info, args.use_clip_settings, args.settings, args.set)
        print_settings(settings, sources)
        check_out(args.out)
        ai = ai or load_ai(settings)
        report["provenance"] = provenance(settings, ai, argv)
        report["provenance"]["clip_sha256"] = [entry["sha256"] for entry in clip.files]
        print_run(report, ai)
        # Đọc file tham chiếu trước khi chạy: file sai thì biết ngay, không phải chờ chạy hết clip.
        passages = load_reference(args.reference, clip, settings, frames) if args.reference else None
        images = new_folder(args.save_events, run_name) if args.save_events else None
        shadow = decisions_runtime(args, clip, settings, run_name, command=shadow_command)
        report.update(kind="clip", **run_clip(clip, settings, sources, ai, mode, frames, passages, args.tolerance,
                                              images, shadow))
        print_clip(report)
        clip_reports = [report]
        code = 0
    else:
        if args.frames or args.group or args.count is not None:
            raise ClipError("--frames, --group và --count chỉ dùng với một file video thường.")
        if args.reference and not Path(args.reference).is_dir():
            raise ClipError("Khi chạy cả buổi quay, --reference phải là thư mục chứa <tên clip>.json.")
        settings, sources = build_settings(None, False, args.settings, args.set)
        print_settings(settings, sources)
        found = session_clips(target)
        if not found:
            raise ClipError(f"Thư mục {target} không có clip nào của công cụ ghi hình.")
        if args.sealed_test:
            print("ĐANG MỞ CLIP KIỂM TRA NIÊM PHONG (--sealed-test): chỉ làm khi chủ dự án đã duyệt lần đánh giá.")
        check_out(args.out)
        ai = ai or load_ai(settings)
        report["provenance"] = provenance(settings, ai, argv)
        print_run(report, ai)
        images = new_folder(args.save_events, run_name) if args.save_events else None
        reports, skipped, refused, seen = [], [], [], {}
        for entry in found:
            name = entry["clip"]
            if entry["mismatch"]:
                refused.append({"clip": name, "reason": entry["problem"]})
                continue
            # Lần đánh giá niêm phong chỉ gồm clip kiểm tra và clip băng tải trống; lần chạy thường thì ngược lại.
            if entry["group"] != EMPTY_GROUP and entry["sealed"] != args.sealed_test:
                reason = "clip KIỂM TRA niêm phong" if entry["sealed"] else "không thuộc lần đánh giá niêm phong"
                skipped.append({"clip": name, "reason": reason})
                continue
            if entry["discarded"]:
                # Quyết định của người ghi (CLIP HỎNG – BỎ), không phải lỗi của buổi quay: bỏ qua, không mở file nào.
                skipped.append({"clip": name, "reason": entry["discarded"]})
                continue
            if entry["problem"]:
                refused.append({"clip": name, "reason": entry["problem"]})
                continue
            try:
                clip = open_clip(entry["path"], args.sealed_test)
                # Cùng một file hình dưới hai tên (chép nhầm) không được tính thành hai clip.
                for digest in [file["sha256"] for file in clip.files]:
                    if digest in seen:
                        raise ClipError(f"trùng nội dung với clip {seen[digest]} (cùng mã kiểm tra); mỗi clip chỉ "
                                        "được tính một lần")
                clip_settings, clip_sources = build_settings(clip.info, args.use_clip_settings, args.settings, args.set)
                frames = frame_range(None, clip, mode)
                reference = Path(args.reference) / f"{name}.json" if args.reference else None
                if reference is not None and not reference.is_file():
                    reference = None
                passages = load_reference(reference, clip, clip_settings, frames) if reference else None
                print(f"\nĐang chạy {name}…")
                if args.reference and reference is None:
                    print("  Không có file tham chiếu cho clip này.")
                if args.use_clip_settings:
                    print("  " + clip_sources[1] + ": " + json.dumps({key: clip_settings[key] for key in CLIP_KEYS}))
                shadow = decisions_runtime(args, clip, clip_settings, run_name, command=shadow_command)
                reports.append(run_clip(clip, clip_settings, clip_sources, ai, mode, frames, passages, args.tolerance,
                                        new_folder(images, name) if images else None, shadow))
                seen.update((file["sha256"], name) for file in clip.files)
                print_clip(reports[-1])
            except ClipError as exc:
                refused.append({"clip": name, "reason": str(exc)})
        thresholds = {key: getattr(args, key) for key in THRESHOLD_KEYS}
        result = session_verdict(reports, refused, thresholds, bool(args.reference))
        print_session(reports, skipped, refused, result, bool(args.reference))
        report["empty_belt_seconds"] = result["checks"]["empty_belt"]["seconds"]
        report["provenance"]["clip_sha256"] = {r["clip"]["name"]: [f["sha256"] for f in r["clip"]["files"]]
                                               for r in reports}
        report.update(kind="session", session=str(target), sealed_test=args.sealed_test, clips=reports,
                      skipped=skipped, refused=refused, flagged_clips=flagged_clips(reports), thresholds=thresholds,
                      **result)
        clip_reports = reports
        code = 0 if result["verdict"] == "pass" else 1
    if not finish_decisions(shadow_command, report, clip_reports):
        code = 2
    if images:
        report["event_images"] = str(images)
        print(f"Ảnh của từng lệnh: {images}")
    if args.out:
        try:
            print(f"Báo cáo: {write_report(args.out, run_name, report)}")
        except OSError as exc:
            print(f"KHÔNG GHI ĐƯỢC BÁO CÁO vào {args.out}: {exc}")
            code = 2
    else:
        print("Không ghi báo cáo vì không có --out.")
    return code


def main(argv=None, ai=None, decisions_client=None, decisions_state_dir=None):
    """`ai` và `decisions_client` chỉ để test đưa AI giả và client Decisions giả vào; bỏ trống thì nạp hai model theo
    cấu hình đang dùng, và client của nhánh shadow theo cấu hình shadow (mặc định "fake", không mạng).
    `decisions_state_dir` cũng chỉ để test: thư mục trạng thái tạm thay cho thư mục cố định của máy
    (%LOCALAPPDATA%\\CoffeeSorterAI\\decisions-state, decisions_shadow/budget.py)."""
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    try:
        return run(args, argv, ai, decisions_client, decisions_state_dir)
    except ClipError as exc:
        print(f"KHÔNG CHẠY: {exc}")
        return 2


if __name__ == "__main__":
    # Khi kết quả được chuyển vào file, Windows dùng bảng mã cũ và không in được tiếng Việt.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
