import ast, contextlib, hashlib, io, json, math, os, queue, shutil, subprocess, sys, tempfile, threading, time, unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import config
import quay_video
import replay
from quay_video import ClipWriter, read_summary, sha256_file, store_summary, update_summary
from video_thread import LatestCamera


# Các cảnh tổng hợp trong tệp này đặt quả theo 4 cột đều nhau và không vẽ vùng làn: chúng được viết khi app còn chia
# ảnh không có vùng làn thành 4 cột. Logic theo vết và chấm điểm không phụ thuộc số cột, nên tệp này giữ 4 cột. Máy
# thật có 3 làn (config.NUM_LANES = 3) được kiểm ở test_app.ThreeLaneTests.
_NUM_LANES = config.NUM_LANES


def setUpModule():
    config.NUM_LANES = 4


def tearDownModule():
    config.NUM_LANES = _NUM_LANES


SIZE = (320, 480)  # rộng, cao; cấu hình mặc định chia ảnh thành 4 làn rộng 80 px
GATE = 0.8 * SIZE[1]
PERIOD = 1 / 30
BELT = (50, 120, 40)  # độ sáng trung bình khoảng 70: công cụ ghi hình báo "Ảnh tối" khi dưới 60
DIM_BELT = (40, 110, 30)  # băng tải thiếu sáng (độ sáng 59): clip ghi trên nền này bị đánh dấu CẦN SỬA
# "V" (vật khác) là ô xanh ngọc: AI giả 5 màu đọc nó là D (model 5 màu không có nhóm vật khác), AI giả 4 nhóm đọc là V.
PAINT = {"U": (0, 230, 230), "R": (0, 0, 230), "D": (230, 0, 0), "X": (230, 230, 230), "V": (230, 230, 0)}
VOTES = {"U": [0, 1, 0, 0, 0], "R": [0, 0, 1, 0, 0], "D": [0, 0, 0, 1, 0], "X": [0.2] * 5}
# Phiếu của AI giả 4 nhóm, theo thứ tự đầu ra U, R, D, V của classifier 4 nhóm.
FOUR_VOTES = {"U": [1, 0, 0, 0], "R": [0, 1, 0, 0], "D": [0, 0, 1, 0], "V": [0, 0, 0, 1], "X": [0.25] * 4}
LAST_AGE = 36  # hạt được vẽ từ y=32, mỗi khung đi 12 px, tới y=464
DARK = "Ảnh tối; thêm đèn hoặc tăng phơi sáng rồi khóa lại."
SHORT = "Clip quá ngắn (dưới 30 khung hình)."
# Những khóa mà cửa sổ ghi hình ghi thêm vào .json sau khi clip đóng, theo việc người ghi làm với clip đó.
OWNER_KEYS = ("count_out", "count_out_note", "count_out_corrected", "flagged", "live_alarms", "kept_flagged", "usable",
              "discard_reason")
# Những khóa mà bản ghi hình cũ (trước khi được gia cố) ghi vào .json; clip của bản đó không có khóa nào khác.
OLD_RECORDER_KEYS = (
    "session", "group", "group_label", "count_in", "count_out", "count_out_note", "note", "app_settings", "clip", "part",
    "backend", "file", "width", "height", "status", "ended_by", "error", "frames", "stored_frames", "bytes", "seconds",
    "fps_measured", "frame_period_ms", "longest_gap_ms", "estimated_missing_frames", "identical_frames",
    "longest_identical_run", "brightness_mean", "brightness_min", "brightness_max", "clipped_share_max", "codec",
    "jpeg_quality", "avi_header_fps", "sha256", "warnings",
)
# Những khóa mà công cụ ghi hình hiện nay (luồng ghi và cửa sổ) viết thêm so với bản cũ.
ADDED_RECORDER_KEYS = (
    "session_typed", "belt_speed", "camera", "empty_belt_clip", "started_at", "opencv", "tool", "camera_fps_reported",
    "camera_fourcc", "orientation", "seconds_offset", "clock_first", "clock_last", "expected_fps", "leading_gap_ms",
    "trailing_gap_ms", "black_border", "black_border_share", "first_frame", "first_frame_error", "parts_total",
    "count_scope", "flagged", "live_alarms", "kept_flagged", "usable", "discard_reason",
    # Thêm sau đó: hướng hạt chạy trong hình, tốc độ bình thường của camera và nó từ đâu ra, quãng camera chậm dài
    # nhất, độ sáng trôi chậm / nhấp nháy nhanh, tên ngắn của từng cảnh báo, các dòng LƯU Ý, và dấu "số đã được sửa".
    "belt_direction", "camera_fps_measured", "expected_fps_source", "slow_seconds", "slow_fps", "brightness_drift",
    "brightness_ripple", "warning_kinds", "remarks", "count_out_corrected",
)
DEV_CLIPS = Path(os.environ.get("COFFEE_DEV_CLIPS", "D:/Project/coffee-sorter-ai/tests/video"))
V2 = DEV_CLIPS / "1791356435320_8819735859428398127_8819735859428398127.mp4"


def belt_frame(index, fruits=(), belt=BELT):
    """Băng tải xanh; số khung nằm trong dải mã vạch tối ở mép trên; mỗi hạt là một ô màu 24 px đi xuống.

    Hạt là (làn, khung bắt đầu, nhóm[, tuổi đầu tiên được thấy]).
    """
    frame = np.full((SIZE[1], SIZE[0], 3), belt, np.uint8)
    for bit in range(10):
        frame[0:12, bit * 16 : bit * 16 + 16] = 100 if index >> bit & 1 else 0
    for lane, start, route, *first_age in fruits:
        age = index - start
        if (first_age[0] if first_age else 0) <= age <= LAST_AGE:
            x, y = 80 * lane - 40, 32 + 12 * age
            frame[y - 12 : y + 12, x - 12 : x + 12] = PAINT[route]
    return frame


def frame_number(frame):
    return sum(1 << bit for bit in range(10) if frame[2:10, bit * 16 + 4 : bit * 16 + 12].mean() > 50)


def frame_digest(frame):
    return hashlib.sha256(frame.tobytes()).hexdigest()


class FakeClock:
    """Thay cho module time của công cụ: giờ chỉ chạy khi AI giả "xử lý" một khung, nên thời gian đo được biết trước."""

    def __init__(self):
        self.now = 0.0

    def perf_counter(self):
        return self.now


class FakeAI:
    """AI giả đọc mọi thứ từ chính khung hình (ô sáng là hạt, màu ô là nhóm) nên không phụ thuộc thứ tự gọi."""

    device = "AI giả"

    def __init__(self):
        self.seen = []  # số khung, đọc từ mã vạch, của từng khung được đưa vào xử lý
        self.digests = []  # mã của đúng mảng điểm ảnh nhận được
        self.clock = None
        self.cost = None  # hàm: số khung -> số giây "xử lý", cộng vào đồng hồ giả

    def detect(self, frame):
        number = frame_number(frame)
        self.seen.append(number)
        self.digests.append(frame_digest(frame))
        if self.clock is not None:
            self.clock.now += self.cost(number)
        mask = cv2.bitwise_not(cv2.inRange(frame, (0, 0, 0), (150, 150, 150)))  # điểm ảnh có kênh nào đó trên 150
        stats = cv2.connectedComponentsWithStats(mask)[2]
        return [((float(x), float(y), float(x + w), float(y + h)), 0.9) for x, y, w, h, area in stats[1:] if area >= 200]

    def classify(self, crops):
        votes = []
        for crop in crops:
            b, g, r = crop[6:-6, 6:-6].reshape(-1, 3).mean(axis=0) > 150
            route = "X" if b and g and r else "U" if g and r else "R" if r else "D" if b else "X"
            votes.append(np.array(VOTES[route], float))
        return votes


class FourGroupAI(FakeAI):
    """AI giả nói mình là classifier 4 nhóm U, R, D, V (như ai_engine.CoffeeAI với model 4 đầu ra): phiếu là vectơ 4
    nhóm, ô xanh ngọc là vật khác."""

    classifier_outputs = 4
    class_names = groups = ("U", "R", "D", "V")
    groups_only = True

    def classify(self, crops):
        votes = []
        for crop in crops:
            b, g, r = crop[6:-6, 6:-6].reshape(-1, 3).mean(axis=0) > 150
            route = "X" if b and g and r else "V" if b and g else "U" if g and r else "R" if r else "D" if b else "X"
            votes.append(np.array(FOUR_VOTES[route], float))
        return votes


def scene_items(fruits, processed):
    """Lệnh mà kịch bản phải sinh ra khi các khung `processed` được xử lý: (khung, làn, nhóm, số lần quan sát)."""
    items = []
    for lane, start, route, *first_age in fruits:
        seen = [f for f in processed if (first_age[0] if first_age else 0) <= f - start <= LAST_AGE]
        for position, frame in enumerate(seen):
            if 32 + 12 * (frame - start) >= GATE:
                # Hạt thấy lần đầu khi đã qua vạch thì không bao giờ được phát lệnh.
                if position:
                    items.append((frame, lane, route if position + 1 >= 3 else "X", position + 1))
                break
    return sorted(items)


def app_frames(times, cost, start=0):
    """Các khung app thật sẽ xử lý, viết thẳng theo lời: một đồng hồ; xong một khung thì lấy khung mới nhất đã tới,
    chưa có khung mới thì chờ khung kế. `cost(số khung)` là số giây xử lý khung đó."""
    processed, index, now = [], start, times[start]
    while index < len(times):
        processed.append(index)
        now += cost(index)
        arrived = [later for later in range(index + 1, len(times)) if times[later] <= now]
        if arrived:
            index = arrived[-1]
        else:
            index += 1
            if index < len(times):
                now = times[index]
    return processed


def live_camera_frames(times, cost):
    """Như app_frames, nhưng khung do chính LatestCamera của app trao: khung k được camera giả đưa ra đúng lúc
    times[k] của một đồng hồ ảo, và vòng lặp gọi take() như VideoAIThread.run."""
    feed = queue.Queue()

    class Camera:
        def isOpened(self):
            return True

        def read(self):
            frame = feed.get()
            return frame is not None, frame

        def release(self):
            pass

    cancel = threading.Event()
    camera = LatestCamera("clip", cancel, factory=lambda *args: Camera())
    camera.start()
    sent = 0

    def deliver(until):
        nonlocal sent
        while sent < len(times) and times[sent] <= until:
            feed.put(np.full((2, 2, 3), sent, np.uint8))
            sent += 1
            with camera.condition:
                if not camera.condition.wait_for(lambda: camera.sequence >= sent, timeout=10):
                    raise AssertionError("LatestCamera không nhận khung")

    taken, sequence, now = [], 0, times[0]
    try:
        while True:
            deliver(now)
            if camera.sequence <= sequence:  # chưa có khung mới: app chờ khung kế tiếp
                if sent == len(times):
                    return taken
                now = times[sent]
                deliver(now)
            sequence, frame, _ = camera.take(sequence, timeout=10)
            taken.append(int(frame[0, 0, 0]))
            now += cost
    finally:
        cancel.set()
        feed.put(None)
        camera.close()


class RecorderClock:
    """Đồng hồ ảo của luồng ghi hình: camera giả đặt giờ của từng khung, nên giờ trong clip không phụ thuộc máy."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class ScriptedCamera:
    """Camera giả cho quay_video.Recorder: đưa đúng các khung và đúng giờ của kịch bản, rồi kết thúc clip theo `end`.

    read() chạy trên chính luồng ghi hình, nên mọi việc ở đây (đặt giờ, cắt sang phần mới, bấm dừng, đóng clip) xảy
    ra đúng giữa hai khung, như với camera thật, và không phụ thuộc máy nhanh hay chậm.
    """

    def __init__(self, recorder, clock, pictures, stamps, splits, end, tail):
        self.recorder, self.clock, self.pictures, self.stamps = recorder, clock, pictures, stamps
        self.splits, self.end, self.tail = set(splits), end, tail
        self.idle = belt_frame(1023)
        self.served = 0

    def isOpened(self):
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: 30.0, cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*"NV12"))}.get(prop, 0.0)

    def read(self):
        index, self.served = self.served - 1, self.served + 1
        if index < 0:
            return True, self.idle  # khung đọc lúc mở camera: clip chưa mở nên khung này không thuộc về clip
        if index < len(self.pictures):
            # Giới hạn -1 byte làm luồng ghi hình cắt sang phần mới ngay trước khung này (Recorder._rollover).
            self.recorder.part_bytes = -1 if index in self.splits else quay_video.PART_BYTES
            self.clock.now = self.stamps[index]
            return True, self.pictures[index]
        if index > len(self.pictures):
            self.recorder.close()  # clip đã đóng: đóng camera
            return True, self.idle
        self.clock.now += self.tail
        if self.end == "stop":
            self.recorder.stop_clip()  # người ghi bấm DỪNG GHI
        elif self.end == "camera_error":
            return False, None  # camera mất hình
        elif self.end == "window_closed":
            self.recorder.close()  # cửa sổ bị đóng khi đang ghi
        elif self.end == "camera_stalled":
            if not self.recorder.force_finish():  # camera treo trong read(): cửa sổ tự đóng clip
                raise AssertionError("luồng ghi hình không đóng được clip")
        elif self.end == "size_changed":
            # Camo đổi độ phân giải giữa clip: khung kế tiếp có cỡ khác. Luồng ghi hình tự dừng clip (không ghi
            # khung đó) còn camera vẫn chạy.
            return True, cv2.resize(self.idle, (SIZE[0] // 2, SIZE[1] // 2))
        elif not self.recorder.force_finish(ended_by=self.end, error=quay_video.CUT_REASONS[self.end]):
            raise AssertionError("luồng ghi hình không đóng được clip")
        return True, self.idle

    def release(self):
        pass


def record_clip(folder, name, info, pictures, stamps, splits=(), end="stop", lead=PERIOD, tail=PERIOD):
    """Ghi một clip bằng luồng Recorder thật của công cụ ghi hình (camera ID 1 như máy của chủ dự án).

    `splits`: số thứ tự những khung mở đầu một phần mới. `end`: "stop" hoặc một lý do bị cắt trong
    quay_video.CUT_REASONS. `lead`: giây từ lúc bấm BẮT ĐẦU GHI tới khung đầu tiên; `tail`: giây từ khung cuối tới
    lúc clip dừng. Trả về đường dẫn .json của từng phần, theo thứ tự công cụ ghi hình báo.
    """
    clock = RecorderClock((stamps[0] if stamps else 50.0) - lead)
    recorder = quay_video.Recorder(1, lambda *args: camera)
    camera = ScriptedCamera(recorder, clock, pictures, stamps, splits, end, tail)
    recorder.clock = clock
    recorder.start_clip(Path(folder) / name, info)
    recorder.start()
    recorder.join(60)  # luồng chỉ kết thúc sau khi mọi phần đã đóng và đã có mã kiểm tra
    if recorder.is_alive():
        raise AssertionError(f"luồng ghi hình không kết thúc khi ghi {name}")
    events = []
    while not recorder.events.empty():
        events.append(recorder.events.get())
    kinds = [event[0] for event in events]
    wanted = ["opened", "started", *["part"] * len(set(splits)), "saved", *["error"] * (end == "camera_error"), "closed"]
    if kinds != wanted:
        raise AssertionError(f"công cụ ghi hình báo {kinds} khi ghi {name}, chờ {wanted}: {events}")
    sidecars = [Path(event[2]) for event in events if event[0] in ("part", "saved")]
    if sidecars[0].stem != name:
        raise AssertionError(f"clip {name} đã có trong thư mục; công cụ ghi hình đặt tên mới {sidecars[0].stem}")
    return sidecars


def owner_marks(sidecars, action, count_out=None, live=(), reason="", corrected=False):
    """Ghi vào mọi phần của clip đúng những gì cửa sổ ghi hình ghi sau khi clip đóng (RecorderWindow._on_saved và các
    nút bên dưới); RecorderWindowTests so từng khóa với cửa sổ thật.

    action: "count" gõ số hạt nhặt lại rồi LƯU (với clip có dấu CẦN SỬA, đó là trả lời "Vẫn dùng, lưu số"),
    "nocount" bấm KHÔNG ĐẾM ĐƯỢC, "discard" bấm CLIP HỎNG – BỎ, None không bấm gì. `live`: sự cố chỉ cửa sổ thấy
    lúc đang ghi (hình đứng yên, camera ngừng đưa hình…). `corrected`: `count_out` là số gõ lại sau khi bấm SỬA SỐ ĐÃ
    LƯU, thay cho một số đã lưu nhầm.
    """
    parts = [read_summary(path) for path in sidecars]
    flag = {"flagged": True, "live_alarms": list(live)} if live or any(part["flagged"] for part in parts) else {}
    fruit, cut = parts[0]["group"] != quay_video.EMPTY_GROUP, parts[-1]["ended_by"] != "stop"
    pending = fruit and not cut  # cửa sổ chỉ hỏi số hạt nhặt lại của clip có hạt không bị cắt
    saved = dict(flag, **({"count_out_note": "clip bị cắt; không hỏi số hạt nhặt lại"} if fruit and cut else {}))
    if action in ("count", "nocount") and not pending:
        raise AssertionError("cửa sổ ghi hình không hỏi số hạt nhặt lại của clip này")
    pressed = {
        None: {},
        "count": dict(flag, count_out=count_out, count_out_note="", **({"kept_flagged": True} if flag else {}),
                      **({"count_out_corrected": True} if corrected else {})),
        "nocount": dict(flag, count_out=None, count_out_note="không đếm được"),
        "discard": dict(flag, usable=False, discard_reason=reason or "không ghi lý do",
                        **({"count_out": None, "count_out_note": "clip bị bỏ"} if pending else {})),
    }[action]
    for path in sidecars:
        for fields in (saved, pressed):
            if fields:
                update_summary(path, **fields)


def write_clip(folder, name, group, frames, fruits=(), count_in=0, count_out=None, split=None, stamps=None,
               end="stop", owner=None, live=(), reason="", belt=BELT, lead=PERIOD, tail=PERIOD, corrected=False,
               **extra):
    """Ghi clip bằng công cụ ghi hình thật rồi làm việc người ghi làm sau clip; trả về file .json của từng phần.

    `split`: số khung của phần 1 (hoặc danh sách khung mở đầu các phần sau) nếu muốn clip nhiều phần.
    `owner`: None là người ghi làm đúng quy trình với một clip sạch: gõ số hạt nhặt lại nếu test đưa `count_out`
    (`corrected`: số đó là số gõ lại sau khi bấm SỬA SỐ ĐÃ LƯU).
    Clip mà công cụ ghi hình đánh dấu CẦN SỬA thì test phải nói rõ người ghi làm gì: "keep" (Vẫn dùng, lưu số),
    "nocount" (KHÔNG ĐẾM ĐƯỢC), "discard" (CLIP HỎNG – BỎ, kèm `reason`) hoặc "left" (không bấm gì). Clip bị cắt
    (`end` khác "stop") thì cửa sổ không hỏi số hạt: chỉ còn None hoặc "discard".
    `belt`: màu băng tải, hoặc một hàm số khung -> màu khi ánh sáng đổi theo thời gian.
    """
    stamps = stamps or [50.0 + i * PERIOD for i in range(frames)]
    # Những gì cửa sổ ghi hình đưa cho luồng ghi (RecorderWindow.start_clip), trừ app_settings: test nào cần thì đưa.
    info = {"session": "buoi1", "session_typed": "buoi1", "group": group, "group_label": dict(quay_video.GROUPS)[group],
            "count_in": count_in, "count_out": None, "note": "", "belt_speed": "", "camera": "1", "empty_belt_clip": None,
            "belt_direction": quay_video.BELT_DIRECTION, "started_at": "2026-10-08T10:15:00", "opencv": cv2.__version__,
            "tool": "quay_video.py", **extra}
    splits = [] if split is None else [split] if isinstance(split, int) else list(split)
    pictures = [belt_frame(index, fruits, belt(index) if callable(belt) else belt) for index in range(frames)]
    sidecars = record_clip(folder, name, info, pictures, stamps, splits, end, lead, tail)
    flagged = any(read_summary(path)["flagged"] for path in sidecars) or bool(live)
    if owner is None and flagged and end == "stop":
        notes = [note for path in sidecars for note in read_summary(path)["warnings"]]
        raise AssertionError(f"clip thử {name} bị công cụ ghi hình đánh dấu CẦN SỬA ({notes}); test phải đưa owner=…")
    if owner == "keep" and not flagged:
        raise AssertionError(f"clip thử {name} không có dấu CẦN SỬA nào để người ghi phải chọn 'Vẫn dùng, lưu số'")
    action = {None: None if count_out is None else "count", "keep": "count", "left": None}.get(owner, owner)
    owner_marks(sidecars, action, count_in if count_out is None else count_out, live, reason, corrected)
    return sidecars


def drop_keys(path, *keys):
    """Xóa các khóa khỏi một file .json của clip."""
    info = read_summary(path)
    store_summary(path, {key: value for key, value in info.items() if key not in keys})


def as_old_recorder(sidecars):
    """Đưa các file của clip về đúng dạng bản ghi hình cũ viết ra: .json chỉ còn những khóa bản đó có (không
    seconds_offset, parts_total, flagged…) và không có ảnh .jpg của khung đầu tiên."""
    for path in sidecars:
        info = read_summary(path)
        store_summary(path, {key: value for key, value in info.items() if key in OLD_RECORDER_KEYS})
        path.with_suffix(".jpg").unlink(missing_ok=True)


def write_plain_video(path, frames, fruits=(), fps=20.0):
    writer = cv2.VideoWriter(str(path), cv2.CAP_OPENCV_MJPEG, cv2.VideoWriter_fourcc(*"MJPG"), fps, SIZE)
    for index in range(frames):
        writer.write(belt_frame(index, fruits))
    writer.release()


def summary(report):
    return [(item["frame"], item["lane"], item["route"], item["observations"]) for item in report["items"]]


def git(folder, *command):
    return subprocess.run(["git", "-C", str(folder), *command], capture_output=True, text=True, encoding="utf-8")


def recorder_endings(source):
    """(các giá trị, những chỗ không đọc được): mọi giá trị ended_by mà mã nguồn của công cụ ghi hình có thể ghi ra.

    Dò cú pháp của `source`, không chạy nó: giá trị mặc định của tham số ended_by, phép gán cho biến ended_by hoặc
    cho khóa "ended_by", đối số ended_by=… và đối số nằm đúng chỗ tham số ended_by trong lời gọi tới những hàm có
    tham số đó. Giá trị phải là chữ viết thẳng, hoặc chính biến ended_by được chuyển tiếp; biểu thức nào khác được
    trả về trong danh sách thứ hai, để test hỏng chứ không lặng lẽ bỏ sót một cách kết thúc mới.
    """
    tree = ast.parse(source)
    values, unclear, takers = set(), [], {}  # takers: tên hàm -> các vị trí (sau self) của tham số ended_by

    def take(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.add(node.value)
        elif not (isinstance(node, ast.Name) and node.id == "ended_by"):
            unclear.append(ast.unparse(node))

    def is_ended_by(target):
        if isinstance(target, ast.Subscript):
            return isinstance(target.slice, ast.Constant) and target.slice.value == "ended_by"
        return isinstance(target, ast.Name) and target.id == "ended_by"

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spec = node.args
            positional = [*spec.posonlyargs, *spec.args]
            for arg, default in (*zip(positional[len(positional) - len(spec.defaults):], spec.defaults),
                                 *zip(spec.kwonlyargs, spec.kw_defaults)):
                if arg.arg == "ended_by" and default is not None:
                    take(default)
            names = [arg.arg for arg in positional if arg.arg not in ("self", "cls")]
            if "ended_by" in names:
                takers.setdefault(node.name, set()).add(names.index("ended_by"))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if is_ended_by(target) and node.value is not None:
                    take(node.value)
                elif isinstance(target, (ast.Tuple, ast.List)) and any(is_ended_by(part) for part in target.elts):
                    unclear.append(ast.unparse(node))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "ended_by":
                    take(value)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            for place in takers.get(name, ()):
                if place < len(node.args):
                    take(node.args[place])
            for keyword in node.keywords:
                if keyword.arg == "ended_by":
                    take(keyword.value)
    return values, unclear


class ReplayCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.clips = self.folder / "buoi1"
        self.reports = self.folder / "reports"
        # Hai file model giả: báo cáo ghi mã kiểm tra của đúng file nằm trong cấu hình đang dùng.
        self.models = [self.folder / "detector.onnx", self.folder / "classifier.onnx"]
        for path in self.models:
            path.write_bytes(path.name.encode())
        self.ai = FakeAI()

    def run_tool(self, *args, out=True):
        """Chạy công cụ như gõ dòng lệnh, với AI giả; trả về (mã thoát, chữ đã in, báo cáo mới nếu có).

        out: True ghi báo cáo vào thư mục riêng của test, False không ghi, hoặc một thư mục khác.
        """
        argv = [str(arg) for arg in args]
        argv += ["--set", f"detector={self.models[0]}", "--set", f"classifier={self.models[1]}"]
        folder = self.reports if out is True else out
        if out:
            argv += ["--out", str(folder)]
        before = set(Path(folder or self.reports).glob("replay_*.json"))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main(argv, ai=self.ai)
        new = sorted(set(Path(folder or self.reports).glob("replay_*.json")) - before)
        self.assertLessEqual(len(new), 1)
        return code, printed.getvalue(), json.loads(new[0].read_text(encoding="utf-8")) if new else None

    def run_session(self, *args, **options):
        """Chạy cả buổi quay; clip trống của test chỉ dài một giây nên ngưỡng thời gian được hạ, các ngưỡng khác giữ nguyên."""
        if "--min-empty-seconds" not in args:
            args = (*args, "--min-empty-seconds", 0.5)
        return self.run_tool(self.clips, *args, **options)

    def fake_time(self, cost):
        """Từ đây công cụ đo thời gian bằng đồng hồ giả: xử lý khung số k tốn đúng cost(k) giây."""
        clock = FakeClock()
        self.ai.clock, self.ai.cost = clock, cost
        patcher = patch.object(replay, "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)


class ClipReadingTests(ReplayCase):
    @staticmethod
    def stalled_stamps(frames, stalls):
        """Giờ của từng khung khi camera đứng `stalls[k]` giây ngay trước khung k (bình thường 1/30 giây)."""
        stamps, stamp = [], 50.0
        for index in range(frames):
            stamp += 0.0 if index == 0 else stalls.get(index, PERIOD)
            stamps.append(stamp)
        return stamps

    def test_two_part_clip_is_read_in_order_with_one_continuous_clock(self):
        # Camera đứng 0,2 giây trước khung 10 và 0,5 giây đúng ở chỗ nối hai phần (trước khung 30). Clip mất khung
        # nên công cụ ghi hình đánh dấu CẦN SỬA; người ghi vẫn dùng nó.
        stamps = self.stalled_stamps(50, {10: 0.2, 30: 0.5})
        first, second = write_clip(self.clips, "chin_a", "chin", 50, count_in=1, split=30, stamps=stamps, owner="keep")
        on_disk = [read_summary(path) for path in (first, second)]
        self.assertEqual([(part["part"], part["parts_total"], part["frames"], part["ended_by"]) for part in on_disk],
                         [(1, 2, 30, "rollover"), (2, 2, 20, "stop")])
        clip = replay.open_clip(second.with_suffix(".avi"))
        self.assertEqual((clip.name, clip.kind, clip.time_source, clip.group), ("chin_a", "recorder", "csv", "chin"))
        self.assertEqual((clip.part_join, clip.describe()["part_join"]), ("seconds_offset", "seconds_offset"))
        self.assertEqual([entry["frames"] for entry in clip.files], [30, 20])
        self.assertEqual([entry["sha256"] for entry in clip.files],
                         [sha256_file(first.with_suffix(".avi")), sha256_file(second.with_suffix(".avi"))])
        # Công cụ ghi hình tự ghi mã kiểm tra của từng phần vào .json; công cụ này tính lại và so.
        self.assertEqual([entry["sha256"] for entry in clip.files], [part["sha256"] for part in on_disk])
        self.assertEqual({entry["sha256_source"] for entry in clip.files}, {"sidecar, verified"})
        read = list(clip.frames())
        self.assertEqual([index for index, _, _ in read], list(range(50)))
        self.assertEqual([frame_number(frame) for _, _, frame in read], list(range(50)))
        # Trong .csv, phần 2 bắt đầu lại từ 0; seconds_offset trong .json của nó đưa nó về đúng chỗ trên đồng hồ
        # của cả clip, nên nửa giây camera đứng ở chỗ nối vẫn còn nguyên.
        with open(second.with_suffix(".csv"), encoding="utf-8") as handle:
            self.assertEqual(handle.read().splitlines()[1].split(",")[:2], ["0", "0.000000"])
        self.assertAlmostEqual(on_disk[1]["seconds_offset"], stamps[30] - stamps[0], places=5)
        for (_, seconds, _), stamp in zip(read, stamps):
            self.assertAlmostEqual(seconds, stamp - stamps[0], places=5)
        self.assertAlmostEqual(clip.times[30] - clip.times[29], 0.5, places=5)
        self.assertAlmostEqual(clip.describe()["seconds"], stamps[-1] - stamps[0], places=5)
        self.assertEqual(replay.open_clip(first).times, clip.times)
        self.assertEqual([frame_number(frame) for _, _, frame in clip.frames(28, 33)], [28, 29, 30, 31, 32])
        # Lệnh của một hạt qua vạch sau chỗ nối mang giờ thật của khung đó, kể cả quãng camera đứng.
        first, second = write_clip(self.clips, "chin_a2", "chin", 60, [(1, 10, "R")], count_in=1, split=30,
                                   stamps=self.stalled_stamps(60, {30: 0.5}), owner="keep")
        code, printed, report = self.run_tool(first)
        self.assertEqual((code, summary(report)), (0, [(40, 1, "R", 31)]))
        self.assertAlmostEqual(report["items"][0]["seconds"], 39 * PERIOD + 0.5, places=5)

    def test_seconds_offset_written_by_the_recorder_wins_and_hash_is_verified(self):
        first, second = write_clip(self.clips, "chin_b", "chin", 40, count_in=1, split=30)
        self.assertAlmostEqual(read_summary(second)["seconds_offset"], 1.0, places=5)
        update_summary(second, seconds_offset=7.5, sha256=None)
        clip = replay.open_clip(first)
        self.assertAlmostEqual(clip.times[29], 29 * PERIOD, places=5)
        self.assertAlmostEqual(clip.times[30], 7.5, places=6)
        self.assertEqual([entry["sha256_source"] for entry in clip.files], ["sidecar, verified", "computed"])
        update_summary(second, seconds_offset=0.5)  # lùi về trước khung cuối của phần 1
        with self.assertRaisesRegex(replay.ClipError, "lùi lại"):
            replay.open_clip(first)
        for wrong in ("abc", float("nan"), True):
            update_summary(second, seconds_offset=wrong)
            with self.assertRaisesRegex(replay.ClipError, "seconds_offset", msg=wrong):
                replay.open_clip(first)
        update_summary(second, seconds_offset=1.0)
        self.assertEqual(len(replay.open_clip(first).times), 40)
        # Phần đầu của clip luôn bắt đầu ở giây 0: số khác nghĩa là .json không phải của file hình này.
        update_summary(first, seconds_offset=0.25)
        with self.assertRaisesRegex(replay.ClipError, "chin_b.json: phần đầu của clip phải có seconds_offset = 0"):
            replay.open_clip(second)
        update_summary(first, seconds_offset=0.0)
        # Một phần có seconds_offset, phần kia không: không được lặng lẽ nối phần đó bằng cách ước lượng.
        for path in (first, second):
            kept = read_summary(path)
            drop_keys(path, "seconds_offset")
            with self.assertRaisesRegex(replay.ClipError, "có phần không ghi", msg=path.name):
                replay.open_clip(first)
            store_summary(path, kept)
        self.assertEqual(replay.open_clip(first).part_join, "seconds_offset")

    def test_clip_of_the_old_recorder_is_still_read(self):
        # Bản ghi hình cũ: .json không có seconds_offset, parts_total, flagged…; .csv của mỗi phần cũng bắt đầu từ 0.
        (single,) = write_clip(self.clips, "chin_cu", "chin", 45, [(1, 0, "R")], count_in=1)
        as_old_recorder([single])
        self.assertEqual(set(read_summary(single)) - set(OLD_RECORDER_KEYS), set())
        for missing in ("seconds_offset", "parts_total", "flagged", "leading_gap_ms", "black_border"):
            self.assertNotIn(missing, read_summary(single))
        clip = replay.open_clip(single)
        self.assertEqual((clip.kind, clip.time_source, clip.part_join, len(clip.times)), ("recorder", "csv", None, 45))
        for index, seconds in enumerate(clip.times):
            self.assertAlmostEqual(seconds, index * PERIOD, places=5)
        code, printed, report = self.run_tool(single)
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 31)]))
        for absent in ("flagged", "kept_flagged", "live_alarms", "part_join", "remarks", "belt_direction",
                       "count_out_corrected"):
            self.assertNotIn(absent, report["clip"])
        # Clip nhiều phần của bản cũ: phần 2 được nối sau khung cuối của phần 1 một chu kỳ trung vị. Camera đứng 0,3
        # giây trước khung 10 (chu kỳ trung vị của phần 1 vẫn là 1/30 giây) và 0,5 giây ở chỗ nối; nửa giây ở chỗ
        # nối thì bản cũ không ghi lại ở đâu cả, nên giờ của phần 2 chỉ là ước lượng và báo cáo nói rõ điều đó.
        # (Một khoảng trống phải dài hơn 200 ms thì công cụ ghi hình mới viết câu "Mất khoảng … khung hình", câu mà
        # bản cũ cũng viết; quãng đứng đúng 0,2 giây thì bản hiện nay viết một câu khác, bản cũ chưa hề có.)
        stamps = self.stalled_stamps(50, {10: 0.3, 30: 0.5})
        first, second = write_clip(self.clips, "chin_cu2", "chin", 50, [(1, 10, "R")], count_in=1, split=30,
                                   stamps=stamps, owner="left")
        as_old_recorder([first, second])
        clip = replay.open_clip(second.with_suffix(".avi"))
        self.assertEqual((clip.part_join, [entry["frames"] for entry in clip.files]), ("median_period", [30, 20]))
        expected = [value - stamps[0] for value in stamps[:30]]
        expected += [expected[-1] + PERIOD + value - stamps[30] for value in stamps[30:]]
        for seconds, wanted in zip(clip.times, expected):
            self.assertAlmostEqual(seconds, wanted, places=5)
        self.assertEqual([frame_number(frame) for _, _, frame in clip.frames(28, 33)], [28, 29, 30, 31, 32])
        # Bản cũ không có dấu flagged và không có cách nào để người ghi nói "vẫn dùng": clip được chạy như trước
        # kia, cảnh báo của lúc quay được in ra và ghi vào báo cáo.
        notes = read_summary(first)["warnings"]
        self.assertTrue(any("Mất khoảng" in note for note in notes))
        code, printed, report = self.run_tool(first)
        self.assertEqual((code, summary(report)), (0, [(40, 1, "R", 31)]))
        self.assertEqual((report["clip"]["part_join"], report["clip"]["warnings"][:len(notes)]), ("median_period", notes))
        self.assertNotIn("flagged", report["clip"])
        self.assertIn("giờ ở chỗ nối hai phần chỉ là ước lượng", printed)
        self.assertIn(f"CẢNH BÁO lúc quay: {notes[0]}", printed)
        self.assertNotIn("CLIP MANG DẤU CẦN SỬA", printed)

    def test_plain_video_takes_time_from_the_file_or_from_index_over_fps(self):
        path = self.folder / "plain.avi"
        write_plain_video(path, 12)
        clip = replay.open_clip(path)
        self.assertEqual((clip.kind, clip.time_source, clip.group, clip.expected_count), ("video", "pos_msec", None, None))
        self.assertEqual([frame_number(frame) for _, _, frame in clip.frames()], list(range(12)))
        for index, seconds in enumerate(clip.times):
            self.assertAlmostEqual(seconds, index / 20, places=6)
        self.assertEqual(clip.files[0]["sha256"], sha256_file(path))
        self.assertEqual(replay.pick_times([0.0, 0.04, 0.08], 25.0), ([0.0, 0.04, 0.08], "pos_msec"))
        self.assertEqual(replay.pick_times([0.0, 0.04, 0.04, 0.0], 20.0), ([0.0, 0.05, 0.1, 0.15], "index/fps"))
        with self.assertRaises(replay.ClipError):
            replay.pick_times([0.0, 0.0], 0.0)

    def test_unfinished_damaged_or_incomplete_clips_are_refused(self):
        (sidecar,) = write_clip(self.clips, "chin_c", "chin", 36, count_in=1)
        self.assertEqual(len(replay.open_clip(sidecar).times), 36)  # clip sạch: mỗi lời từ chối dưới đây có đúng một lý do
        update_summary(sidecar, status="recording")
        with self.assertRaisesRegex(replay.ClipError, "chưa được đóng xong"):
            replay.open_clip(sidecar)
        update_summary(sidecar, status="complete", sha256="0" * 64)
        with self.assertRaisesRegex(replay.ClipError, "đã bị thay đổi"):
            replay.open_clip(sidecar)
        update_summary(sidecar, sha256=None, group="do")
        with self.assertRaisesRegex(replay.ClipError, "nhóm 'do'"):
            replay.open_clip(sidecar)
        update_summary(sidecar, group=5)  # nhóm sai kiểu là lời từ chối, không phải lỗi chương trình
        with self.assertRaisesRegex(replay.ClipError, "nhóm 5"):
            replay.open_clip(sidecar)
        update_summary(sidecar, group="chin")
        table = sidecar.with_suffix(".csv")
        lines = table.read_text(encoding="utf-8").splitlines()
        table.write_text("\n".join(lines[:5] + ["4,nan,60.00,0.0000"] + lines[6:]) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(replay.ClipError, "không phải là số giây"):
            replay.open_clip(sidecar)
        table.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(replay.ClipError, "FILE VIDEO HỎNG: chin_c.avi có 36 khung nhưng .csv có 35"):
            replay.open_clip(sidecar)
        table.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(len(replay.open_clip(sidecar).times), 36)
        update_summary(sidecar, frames=99)  # file .json của một clip khác bị chép đè lên
        with self.assertRaisesRegex(replay.ClipError, "chin_c.json ghi 99 khung nhưng chin_c.avi có 36 khung"):
            replay.open_clip(sidecar)
        first, second = write_clip(self.clips, "chin_d", "chin", 40, count_in=1, split=30)
        update_summary(second, count_in=2)
        with self.assertRaisesRegex(replay.ClipError, "khác phần 1"):
            replay.open_clip(first)
        first.unlink()
        with self.assertRaisesRegex(replay.ClipError, "thiếu phần"):
            replay.open_clip(second)
        first, second = write_clip(self.clips, "chin_n", "chin", 40, count_in=1, split=30)
        second.unlink()  # phần cuối chưa được chép sang: phần 1 kết thúc bằng "rollover" nên biết là còn thiếu
        with self.assertRaisesRegex(replay.ClipError, "thiếu phần"):
            replay.open_clip(first)
        with self.assertRaisesRegex(replay.ClipError, "Không có file"):
            replay.open_clip(self.clips / "khong-co.avi")
        # Clip ghi hình mất file .json không được mở như video thường (thời điểm khung nằm trong .csv, nhóm không còn).
        (lost,) = write_clip(self.clips, "chin_y", "chin", 36, count_in=1)
        lost.unlink()
        with self.assertRaisesRegex(replay.ClipError, "thiếu chin_y.json"):
            replay.open_clip(lost.with_suffix(".avi"), group="chin", count=1)

    def test_parts_must_be_the_parts_the_recorder_wrote_for_this_clip(self):
        # Clip ba phần: công cụ ghi hình ghi tổng số phần (parts_total) vào mọi phần và mỗi phần trước phần cuối
        # kết thúc bằng "rollover".
        parts = write_clip(self.clips, "chin_z", "chin", 70, [(1, 0, "R")], count_in=1, split=[30, 55])
        self.assertEqual([path.name for path in parts], ["chin_z.json", "chin_z_p02.json", "chin_z_p03.json"])
        on_disk = [read_summary(path) for path in parts]
        self.assertEqual([(part["parts_total"], part["count_scope"], part["ended_by"]) for part in on_disk],
                         [(3, "clip", "rollover"), (3, "clip", "rollover"), (3, "clip", "stop")])
        for path in parts:  # đưa phần nào cũng mở ra cả clip, đủ ba phần theo thứ tự
            clip = replay.open_clip(path)
            self.assertEqual(([entry["frames"] for entry in clip.files], len(clip.times)), ([30, 25, 15], 70))
        self.assertEqual(summary(self.run_tool(parts[1].with_suffix(".avi"))[2]), [(30, 1, "R", 31)])
        # Phần cuối bị xóa và phần giữa bị sửa thành "stop": chỉ còn parts_total cho biết clip thiếu một phần.
        kept = read_summary(parts[2])
        for suffix in (".json", ".avi", ".csv"):
            parts[2].with_suffix(suffix).rename(self.folder / f"chin_z_p03{suffix}")
        update_summary(parts[1], ended_by="stop")
        with self.assertRaisesRegex(replay.ClipError, "thiếu phần: chin_z.json ghi tổng số phần là 3 nhưng thư mục có các phần \\[1, 2\\]"):
            replay.open_clip(parts[0])
        # Ít hơn số phần đang có (file của hai lần ghi nằm lẫn nhau), hoặc không phải là một số phần: cũng từ chối.
        for wrong in (1, 2.5, True, "2"):
            for path in parts[:2]:
                update_summary(path, parts_total=wrong)
            with self.assertRaisesRegex(replay.ClipError, "có số phần không khớp|thiếu phần", msg=wrong):
                replay.open_clip(parts[0])
        for path in parts[:2]:
            update_summary(path, parts_total=2)
        self.assertEqual(len(replay.open_clip(parts[0]).times), 55)  # hai phần tự nhận là đủ thì được đọc như một clip
        for suffix in (".json", ".avi", ".csv"):
            (self.folder / f"chin_z_p03{suffix}").rename(parts[2].with_suffix(suffix))
        for path in parts[:2]:
            update_summary(path, parts_total=3)
        # Một phần ở giữa không kết thúc bằng "rollover" mà sau nó vẫn còn phần khác: các file không cùng một lần ghi.
        with self.assertRaisesRegex(replay.ClipError, "chin_z_p02.json kết thúc vì 'stop' nhưng clip chin_z còn phần sau"):
            replay.open_clip(parts[0])
        update_summary(parts[1], ended_by="rollover")
        self.assertEqual(read_summary(parts[2]), kept)
        self.assertEqual(len(replay.open_clip(parts[0]).times), 70)

    def test_every_part_must_be_closed_not_only_the_first(self):
        first, second = write_clip(self.clips, "chin_q", "chin", 40, [(1, 0, "R")], count_in=1, split=30)
        self.assertEqual(len(replay.open_clip(first).times), 40)
        update_summary(second, status="recording")  # chương trình ghi hình bị tắt khi đang ghi phần 2
        for path in (first, second):
            with self.assertRaisesRegex(replay.ClipError, "chin_q_p02.json có trạng thái 'recording'"):
                replay.open_clip(path)
        code, printed, report = self.run_tool(first)
        self.assertEqual((code, report, self.ai.seen), (2, None, []))

    def test_fruit_clip_cut_short_is_refused_because_its_count_is_no_longer_true(self):
        (whole,) = write_clip(self.clips, "chin_r", "chin", 45, [(1, 0, "R")], count_in=1)
        self.assertEqual((self.run_tool(whole)[0], read_summary(whole)["ended_by"]), (0, "stop"))
        # Mọi lý do tự dừng mà công cụ ghi hình biết (camera mất hình, camera treo, cửa sổ bị đóng, ổ đĩa gần đầy,
        # không ghi được vào ổ đĩa, camera đổi cỡ hình giữa clip), mỗi lý do một clip do chính nó ghi và đóng. Công
        # cụ ghi hình có thêm một lý do thì dòng dưới hỏng: ScriptedCamera phải biết gây ra đúng sự cố đó.
        self.assertEqual(set(quay_video.CUT_REASONS),
                         {"camera_error", "camera_stalled", "window_closed", "disk_full", "write_error", "size_changed"})
        for reason, text in quay_video.CUT_REASONS.items():
            self.ai.seen.clear()
            (cut,) = write_clip(self.clips, f"chin_{reason}", "chin", 45, [(1, 0, "R")], count_in=1, end=reason)
            info = read_summary(cut)
            self.assertEqual((info["ended_by"], info["status"], info["frames"], info["flagged"]), (reason, "complete", 45, True))
            self.assertIn(f"Clip bị cắt giữa chừng ({text})", info["warnings"][0])
            with self.assertRaisesRegex(replay.ClipError, f"bị cắt giữa chừng \\(kết thúc vì '{reason}', {text};", msg=reason):
                replay.open_clip(cut)
            code, printed, report = self.run_tool(cut)
            self.assertEqual((code, report, self.ai.seen), (2, None, []), reason)
            self.assertIn("Hãy quay lại nhóm này", printed)
            # Băng tải trống bị cắt sớm vẫn đúng là 0 hạt: clip được chạy, kèm cảnh báo của lúc quay.
            (empty,) = write_clip(self.clips, f"bang-tai-trong_{reason}", "bang-tai-trong", 40, end=reason)
            notes = read_summary(empty)["warnings"]
            self.assertEqual((len(notes), f"Clip bị cắt giữa chừng ({text})" in notes[0]), (1, True))
            code, printed, report = self.run_tool(empty)
            self.assertEqual((code, report["clip"]["ended_by"], report["clip"]["warnings"], len(self.ai.seen)),
                             (0, reason, notes, 40))
            self.assertEqual((report["clip"]["flagged"], report["clip"]["kept_flagged"], report["score"]["items"]),
                             (True, False, 0))
            self.assertIn(f"CẢNH BÁO lúc quay: {notes[0]}", printed)
            self.assertIn("vẫn chạy vì băng tải trống vẫn đúng là 0 hạt", printed)
        # Camera đổi cỡ hình: clip do chính lỗi đó cắt (không phải do test đặt ended_by), và khung cỡ khác không nằm
        # trong file.
        resized = read_summary(self.clips / "chin_size_changed.json")
        self.assertEqual((resized["error"], resized["stored_frames"], resized["width"], resized["height"]),
                         ("Camera đổi độ phân giải giữa clip; clip bị dừng.", 45, *SIZE))
        # Một lý do mà công cụ này chưa biết, hoặc không có lý do nào, cũng là bị cắt: chỉ "stop" mới là dừng đúng.
        # Giá trị không phải là chữ (file bị sửa tay) cũng là một lời từ chối, không làm sập công cụ.
        for reason in ("ly_do_moi", None, "", ["stop"], 5):
            update_summary(whole, ended_by=reason)
            with self.assertRaisesRegex(replay.ClipError, "bị cắt giữa chừng", msg=reason):
                replay.open_clip(whole)
        # Clip nhiều phần: cách kết thúc nằm ở phần cuối, phần 1 luôn ghi "rollover".
        first, second = write_clip(self.clips, "kho_r", "kho", 50, [(1, 0, "D")], count_in=1, split=30)
        self.assertEqual(replay.open_clip(first).describe()["ended_by"], "stop")
        first, second = write_clip(self.clips, "kho_r2", "kho", 50, [(1, 0, "D")], count_in=1, split=30, end="camera_error")
        self.assertEqual([read_summary(path)["ended_by"] for path in (first, second)], ["rollover", "camera_error"])
        for path in (first, second.with_suffix(".avi")):
            with self.assertRaisesRegex(replay.ClipError, "kết thúc vì 'camera_error'"):
                replay.open_clip(path)

    def test_counts_that_cannot_be_true_are_refused(self):
        (sidecar,) = write_clip(self.clips, "chin_s", "chin", 40, [(1, 0, "R")], count_in=3)
        for fields, message in (({"count_out": 0}, "số hạt ghi trong .json là 0"), ({"count_in": 0}, "là 0"),
                                ({"count_in": None}, "không có số hạt"), ({"count_in": 2.5}, "count_in = 2.5"),
                                ({"count_in": -1}, "count_in = -1"), ({"count_out": "3"}, "count_out = '3'")):
            update_summary(sidecar, count_in=3, count_out=None)
            update_summary(sidecar, **fields)
            with self.assertRaisesRegex(replay.ClipError, message, msg=fields):
                replay.open_clip(sidecar)
        (empty,) = write_clip(self.clips, "bang-tai-trong_s", "bang-tai-trong", 30)
        update_summary(empty, count_in=2)
        with self.assertRaisesRegex(replay.ClipError, "băng tải trống nhưng .json ghi 2 hạt"):
            replay.open_clip(empty)

    def test_recording_warnings_and_whole_clip_facts_reach_the_report(self):
        # Băng tải thiếu sáng (cả hai phần đều bị báo "Ảnh tối"), camera đứng 0,3 giây trong phần 1 và 0,5 giây
        # trong phần 2, đứng thêm 0,15 giây ngay trước khi dừng; cửa sổ ghi hình còn thấy hình đứng yên lúc đang
        # ghi. Người ghi đọc các dòng CẦN SỬA rồi vẫn dùng clip.
        frozen = "hình từ camera đang đứng yên (Camo treo hoặc điện thoại khóa màn hình)"
        stamps = self.stalled_stamps(70, {12: 0.3, 50: 0.5})
        first, second = write_clip(self.clips, "chin_t", "chin", 70, [(1, 0, "R")], count_in=1, split=35, stamps=stamps,
                                   belt=DIM_BELT, tail=0.15, owner="keep", live=[frozen])
        one, two = read_summary(first), read_summary(second)
        # Điều công cụ ghi hình đã viết vào từng phần: câu "Ảnh tối" giống nhau, các câu về mất khung thì khác nhau.
        self.assertEqual((one["warnings"][-1], two["warnings"][-1]), (DARK, DARK))
        merged = one["warnings"] + [note for note in two["warnings"] if note not in one["warnings"]]
        self.assertEqual(len(merged), len(one["warnings"]) + len(two["warnings"]) - 1)
        self.assertGreater(len(two["warnings"]), 1)
        self.assertTrue(one["estimated_missing_frames"] > 0 and two["estimated_missing_frames"] > 0)
        self.assertEqual((one["trailing_gap_ms"], two["trailing_gap_ms"], one["leading_gap_ms"]), (0.0, 150.0, 33.3))
        code, printed, report = self.run_tool(first)
        clip = report["clip"]
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 31)]))
        # Cảnh báo của mọi phần, theo thứ tự, mỗi câu một lần.
        self.assertEqual(clip["warnings"], merged)
        self.assertEqual((clip["flagged"], clip["kept_flagged"], clip["live_alarms"]), (True, True, [frozen]))
        # Cách kết thúc và quãng camera đứng trước lúc dừng là của phần cuối; số khung mất là của cả clip.
        self.assertEqual((clip["ended_by"], clip["estimated_missing_frames"]),
                         ("stop", one["estimated_missing_frames"] + two["estimated_missing_frames"]))
        self.assertEqual((clip["leading_gap_ms"], clip["trailing_gap_ms"], clip["black_border_share"]), (33.3, 150.0, 0.0))
        self.assertEqual((clip["count_in"], clip["count_out"], clip["count_out_note"]), (1, 1, ""))
        for note in merged:
            self.assertIn(f"CẢNH BÁO lúc quay: {note}", printed)
        self.assertEqual(printed.count("CẢNH BÁO lúc quay:"), len(merged))
        self.assertIn(f"SỰ CỐ lúc đang ghi: {frozen}", printed)
        self.assertIn("CLIP MANG DẤU CẦN SỬA của công cụ ghi hình; vẫn chạy vì người ghi đã chọn 'Vẫn dùng, lưu số'", printed)
        # Clip sạch: không có dòng nào trong số đó.
        (clean,) = write_clip(self.clips, "chin_t2", "chin", 45, [(1, 0, "R")], count_in=1)
        code, printed, report = self.run_tool(clean)
        clip = report["clip"]
        self.assertEqual((clip["flagged"], clip["kept_flagged"], clip["warnings"], clip["live_alarms"]), (False, False, [], []))
        self.assertNotIn("part_join", clip)
        for absent in ("CẢNH BÁO", "SỰ CỐ", "CẦN SỬA"):
            self.assertNotIn(absent, printed)
        # Cảnh báo do chính công cụ ghi hình viết cũng tới nơi.
        (short,) = write_clip(self.clips, "kho_t", "kho", 12, count_in=1, owner="keep")
        self.assertEqual(self.run_tool(short)[2]["clip"]["warnings"], [SHORT])
        # Người ghi bấm KHÔNG ĐẾM ĐƯỢC cho một clip sạch: số hạt để chấm là số thả vào, và ghi chú đó đi theo clip.
        (uncounted,) = write_clip(self.clips, "kho_t2", "kho", 45, [(1, 0, "D")], count_in=1, owner="nocount")
        code, printed, report = self.run_tool(uncounted)
        self.assertEqual((code, report["clip"]["count_out"], report["clip"]["count_out_note"], report["score"]["expected_count"]),
                         (0, None, "không đếm được", 1))
        self.assertIn("Ghi chú của người ghi về số hạt nhặt lại: không đếm được", printed)

    def test_fast_light_ripple_is_a_note_of_the_recorder_and_not_a_flag(self):
        fruits = [(1, 0, "R")]

        def rippling(index):  # đèn nhấp nháy: độ sáng gợn 1 lần mỗi giây, ±8/255 quanh mức trung bình, không trôi
            return tuple(value + round(8 * math.sin(2 * math.pi * index / 30)) for value in BELT)

        def drifting(index):  # phơi sáng chưa khóa: độ sáng tăng dần 28/255 trong hai giây
            return tuple(value + round(28 * index / 59) for value in BELT)

        # Công cụ ghi hình chỉ viết một dòng LƯU Ý (remarks) cho ánh sáng nhấp nháy nhanh; clip không mang dấu CẦN SỬA.
        first, second = write_clip(self.clips, "chin_gon", "chin", 70, fruits, count_in=1, split=35, belt=rippling)
        one, two = read_summary(first), read_summary(second)
        for part in (one, two):
            self.assertEqual((part["flagged"], part["warnings"], len(part["remarks"])), (False, [], 1))
            self.assertIn("Ánh sáng nhấp nháy nhanh", part["remarks"][0])
            self.assertTrue(part["brightness_drift"] < quay_video.DRIFT_LIMIT < part["brightness_max"] - part["brightness_min"])
        # Clip được chạy như một clip sạch; dòng LƯU Ý của mọi phần tới màn hình và báo cáo, mỗi câu một lần.
        merged = one["remarks"] + [note for note in two["remarks"] if note not in one["remarks"]]
        code, printed, report = self.run_tool(second)
        clip = report["clip"]
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 31)]))
        self.assertEqual((clip["flagged"], clip["kept_flagged"], clip["warnings"], clip["live_alarms"], clip["remarks"]),
                         (False, False, [], [], merged))
        for note in merged:
            self.assertIn(f"LƯU Ý lúc quay: {note}", printed)
        self.assertEqual(printed.count("LƯU Ý lúc quay:"), len(merged))
        for absent in ("CẢNH BÁO", "SỰ CỐ", "CẦN SỬA"):
            self.assertNotIn(absent, printed)
        self.assertEqual(replay.flagged_clips([report]), [])  # trong báo cáo của buổi quay nó cũng không bị nêu tên
        # Độ sáng trôi chậm thì vẫn là CẦN SỬA: clip bị từ chối cho tới khi người ghi chọn "Vẫn dùng, lưu số".
        (drifted,) = write_clip(self.clips, "chin_troi", "chin", 60, fruits, count_in=1, belt=drifting, owner="left")
        info = read_summary(drifted)
        self.assertEqual((info["flagged"], info["warning_kinds"], info["remarks"]), (True, ["light"], []))
        with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA") as caught:
            replay.open_clip(drifted)
        self.assertIn("Độ sáng thay đổi nhiều trong clip", str(caught.exception))
        self.assertEqual((self.run_tool(drifted)[0], len(self.ai.seen)), (2, 70))  # không khung nào của nó được xử lý

    def test_clip_the_owner_marked_as_spoiled_is_not_replayed(self):
        # CLIP HỎNG – BỎ: công cụ ghi hình ghi usable = false và lý do vào mọi phần; không file nào bị xóa.
        why = "chọn nhầm nhóm, thật ra là hạt khô"
        first, second = write_clip(self.clips, "chin_bo", "chin", 50, [(1, 0, "R")], count_in=1, split=30,
                                   owner="discard", reason=why)
        for path in (first, second):
            info = read_summary(path)
            self.assertEqual((info["usable"], info["discard_reason"], info["flagged"], info["warnings"]), (False, why, False, []))
        for path in (first, second, first.with_suffix(".avi")):
            with self.assertRaisesRegex(replay.ClipError, f"đánh dấu clip này là HỎNG \\(usable = false, lý do: {why}\\)"):
                replay.open_clip(path)
        code, printed, report = self.run_tool(first)
        self.assertEqual((code, report, self.ai.seen), (2, None, []))
        self.assertIn("KHÔNG CHẠY: Clip chin_bo: người ghi đã đánh dấu clip này là HỎNG", printed)
        # Một phần mang dấu là đủ: lần ghi dấu vào phần kia có thể đã bị từ chối vì file đang bị chương trình khác giữ.
        for marked, other in ((first, second), (second, first)):
            kept = read_summary(other)
            drop_keys(other, "usable", "discard_reason")
            for path in (first, second):
                with self.assertRaisesRegex(replay.ClipError, "đánh dấu clip này là HỎNG", msg=(marked.name, path.name)):
                    replay.open_clip(path)
            store_summary(other, kept)
        # Chỉ đúng usable = false mới là clip bị bỏ; không có khóa đó, hoặc usable = true, thì clip dùng được.
        for path in (first, second):
            drop_keys(path, "usable", "discard_reason")
        self.assertEqual(len(replay.open_clip(first).times), 50)
        for path in (first, second):
            update_summary(path, usable=True)
        self.assertEqual(summary(self.run_tool(first)[2]), [(30, 1, "R", 31)])
        # Clip băng tải trống bị bỏ cũng không được chạy; người ghi không ghi lý do thì công cụ ghi hình tự ghi câu này.
        (empty,) = write_clip(self.clips, "bang-tai-trong_bo", "bang-tai-trong", 40, owner="discard")
        with self.assertRaisesRegex(replay.ClipError, "usable = false, lý do: không ghi lý do"):
            replay.open_clip(empty)

    def test_flagged_fruit_clip_is_replayed_only_when_the_owner_chose_to_keep_it(self):
        fruits = [(1, 0, "R")]

        def late(name, **more):
            # Camera đứng 1,5 giây ngay sau khi bấm BẮT ĐẦU GHI: phần đầu clip không được ghi.
            return write_clip(self.clips, name, "chin", 45, fruits, count_in=1, lead=1.5, **more)[0]

        left = late("chin_dau", owner="left")
        info = read_summary(left)
        self.assertEqual((info["flagged"], info["live_alarms"], info["leading_gap_ms"], len(info["warnings"])),
                         (True, [], 1500.0, 1))
        self.assertIn("phần đầu clip không được ghi", info["warnings"][0])
        self.assertNotIn("kept_flagged", info)
        with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA .* chưa chọn 'Vẫn dùng, lưu số'") as caught:
            replay.open_clip(left)
        self.assertIn(info["warnings"][0], str(caught.exception))
        code, printed, report = self.run_tool(left)
        self.assertEqual((code, report, self.ai.seen), (2, None, []))
        self.assertIn("Hãy quay lại nhóm này", printed)
        # Bấm KHÔNG ĐẾM ĐƯỢC chưa phải là "vẫn dùng".
        uncounted = late("chin_dau2", owner="nocount")
        self.assertEqual((read_summary(uncounted)["count_out_note"], "kept_flagged" in read_summary(uncounted)),
                         ("không đếm được", False))
        with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA"):
            replay.open_clip(uncounted)
        # "Vẫn dùng, lưu số": clip được chạy; màn hình và báo cáo nói rõ clip mang dấu gì.
        kept = late("chin_dau3", owner="keep")
        self.assertEqual((read_summary(kept)["kept_flagged"], read_summary(kept)["count_out"]), (True, 1))
        code, printed, report = self.run_tool(kept)
        clip = report["clip"]
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 31)]))
        self.assertEqual((clip["flagged"], clip["kept_flagged"], clip["warnings"], clip["live_alarms"], clip["leading_gap_ms"]),
                         (True, True, info["warnings"], [], 1500.0))
        self.assertIn("CLIP MANG DẤU CẦN SỬA của công cụ ghi hình; vẫn chạy vì người ghi đã chọn 'Vẫn dùng, lưu số'", printed)
        self.assertIn(f"CẢNH BÁO lúc quay: {info['warnings'][0]}", printed)
        # kept_flagged phải đúng là true: giá trị na ná không phải là quyết định của người ghi.
        for almost in ("true", 1, None, False):
            update_summary(kept, kept_flagged=almost)
            with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA", msg=almost):
                replay.open_clip(kept)
        # Clip nhiều phần: quyết định nằm trong mọi phần; thiếu ở một phần thì chưa phải là quyết định.
        first, second = write_clip(self.clips, "chin_dau4", "chin", 50, fruits, count_in=1, lead=1.5, split=30, owner="keep")
        self.assertEqual(len(replay.open_clip(second).times), 50)
        for path in (first, second):
            saved = read_summary(path)
            drop_keys(path, "kept_flagged")
            with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA", msg=path.name):
                replay.open_clip(first)
            store_summary(path, saved)
        # Dấu chỉ do cửa sổ ghi hình đặt lúc đang ghi (hình đứng yên, camera treo…): file hình không có cảnh báo nào
        # nhưng clip vẫn mang dấu, và lý do nằm trong live_alarms.
        frozen = "hình từ camera đang đứng yên (Camo treo hoặc điện thoại khóa màn hình)"
        (alarm,) = write_clip(self.clips, "chin_dung", "chin", 45, fruits, count_in=1, owner="left", live=[frozen])
        info = read_summary(alarm)
        self.assertEqual((info["warnings"], info["flagged"], info["live_alarms"]), ([], True, [frozen]))
        with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA") as caught:
            replay.open_clip(alarm)
        self.assertIn(frozen, str(caught.exception))
        owner_marks([alarm], "count", 1, live=[frozen])
        code, printed, report = self.run_tool(alarm)
        self.assertEqual((code, report["clip"]["live_alarms"], report["clip"]["warnings"]), (0, [frozen], []))
        self.assertIn(f"SỰ CỐ lúc đang ghi: {frozen}", printed)
        # Mỗi dấu hiệu tự nó đã đủ để coi là clip có dấu: flagged = true, warnings không rỗng, live_alarms không rỗng.
        (clean,) = write_clip(self.clips, "chin_sach", "chin", 45, fruits, count_in=1)
        self.assertEqual(len(replay.open_clip(clean).times), 45)
        for fields in ({"flagged": True}, {"warnings": [DARK]}, {"live_alarms": [frozen]}):
            update_summary(clean, **{"flagged": False, "warnings": [], "live_alarms": [], **fields})
            with self.assertRaisesRegex(replay.ClipError, "mang dấu CẦN SỬA", msg=fields):
                replay.open_clip(clean)
            update_summary(clean, kept_flagged=True)
            self.assertEqual(len(replay.open_clip(clean).times), 45, fields)
            drop_keys(clean, "kept_flagged")
        # Băng tải trống có dấu (camera đứng 0,6 giây ngay trước khi dừng) vẫn đúng là 0 hạt: được chạy, kèm cảnh báo.
        (empty,) = write_clip(self.clips, "bang-tai-trong_dau", "bang-tai-trong", 40, tail=0.6, owner="left")
        code, printed, report = self.run_tool(empty)
        clip = report["clip"]
        self.assertEqual((code, clip["flagged"], clip["kept_flagged"], clip["trailing_gap_ms"], report["score"]["items"]),
                         (0, True, False, 600.0, 0))
        self.assertEqual((len(clip["warnings"]), "phần cuối clip không được ghi" in clip["warnings"][0]), (1, True))
        self.assertIn("vẫn chạy vì băng tải trống vẫn đúng là 0 hạt", printed)

    def test_hash_saved_beside_the_clip_is_verified_when_the_sidecar_has_none(self):
        (sidecar,) = write_clip(self.clips, "chin_ma", "chin", 45, [(1, 0, "R")], count_in=1)
        digest = sha256_file(sidecar.with_suffix(".avi"))
        self.assertEqual(read_summary(sidecar)["sha256"], digest)
        # Lúc ghi, file .json bị chương trình khác giữ quá lâu: công cụ ghi hình lưu mã ra file .sha256 cạnh clip.
        update_summary(sidecar, sha256=None)
        with patch.object(quay_video, "update_summary", side_effect=PermissionError("file đang bị giữ")), \
                patch.object(quay_video, "HASH_TRIES", 1):
            quay_video.add_hash(sidecar)
        beside = sidecar.with_suffix(".sha256")
        self.assertEqual((read_summary(sidecar)["sha256"], beside.read_text(encoding="utf-8")),
                         (None, f"{digest} *chin_ma.avi\n"))
        clip = replay.open_clip(sidecar)
        self.assertEqual((clip.files[0]["sha256"], clip.files[0]["sha256_source"]), (digest, ".sha256 file, verified"))
        self.assertEqual(self.run_tool(sidecar)[2]["clip"]["files"][0]["sha256_source"], ".sha256 file, verified")
        beside.write_text(f"{'0' * 64} *chin_ma.avi\n", encoding="utf-8")
        with self.assertRaisesRegex(replay.ClipError, "chin_ma.avi đã bị thay đổi sau khi quay: mã kiểm tra khác với mã "
                                                      "ghi trong chin_ma.sha256"):
            replay.open_clip(sidecar)
        # Mã trong .json đứng trước file .sha256.
        update_summary(sidecar, sha256=digest)
        self.assertEqual(replay.open_clip(sidecar).files[0]["sha256_source"], "sidecar, verified")
        # File .sha256 chỉ chứa lời báo không tính được mã: coi như chưa có mã nào được lưu.
        update_summary(sidecar, sha256=None)
        beside.write_text("# chin_ma.avi: OSError: không đọc được file\n", encoding="utf-8")
        self.assertEqual(replay.open_clip(sidecar).files[0]["sha256_source"], "computed")

    def test_sealed_test_clips_need_the_explicit_flag_and_are_not_read_without_it(self):
        fruits = [(1, 0, "R")]
        (sidecar,) = write_clip(self.clips, "kiem-tra-chin_a", "kiem-tra-chin", 45, fruits, count_in=1)
        with self.assertRaisesRegex(replay.ClipError, "niêm phong"):
            replay.open_clip(sidecar)
        code, printed, report = self.run_tool(sidecar.with_suffix(".avi"))
        self.assertEqual((code, report, self.ai.seen), (2, None, []))
        self.assertIn("KHÔNG CHẠY", printed)
        self.assertIn("--sealed-test", printed)
        code, printed, report = self.run_tool(sidecar, "--sealed-test")
        self.assertEqual(code, 0)
        self.assertTrue(report["clip"]["sealed"])
        self.assertEqual((report["score"]["expected_route"], report["score"]["correct"]), ("R", 1))
        plain = self.folder / "plain.avi"
        write_plain_video(plain, 5)
        self.assertEqual(self.run_tool(plain, "--group", "kiem-tra-kho", "--count", 1)[0], 2)

    def test_sealed_clip_is_recognised_by_its_file_name_when_the_sidecar_is_gone_or_edited(self):
        fruits = [(1, 0, "R"), (2, 8, "R"), (3, 16, "R")]
        (sidecar,) = write_clip(self.clips, "kiem-tra-chin_20261008-101500", "kiem-tra-chin", 60, fruits, count_in=3)
        # File hình được chép đi mà không có .json: không được mở như một file video thường.
        lonely = self.folder / "noi-khac" / "Kiem-Tra-chin_20261008-101500.avi"
        lonely.parent.mkdir()
        shutil.copy(sidecar.with_suffix(".avi"), lonely)
        with self.assertRaisesRegex(replay.ClipError, "niêm phong"):
            replay.open_clip(lonely)
        for args in ([], ["--group", "chin", "--count", 3], ["--group", "kiem-tra-chin", "--count", 3]):
            code, printed, report = self.run_tool(lonely, *args)
            self.assertEqual((code, report, self.ai.seen), (2, None, []), args)
            self.assertIn("--sealed-test", printed)
        self.assertEqual(self.run_tool(lonely, "--sealed-test", "--group", "kiem-tra-chin", "--count", 3)[0], 0)
        # Nhóm trong .json bị sửa thành nhóm thường: tên file vẫn nói đây là clip kiểm tra.
        self.ai.seen.clear()
        update_summary(sidecar, group="chin", group_label="Chín")
        for args in ([], ["--sealed-test"]):
            code, printed, report = self.run_tool(sidecar, *args)
            self.assertEqual((code, report, self.ai.seen), (2, None, []), args)
        self.assertIn("không khớp nhau về clip KIỂM TRA", printed)
        # Chiều ngược lại: file mang tên nhóm thường nhưng .json ghi nhóm kiểm tra.
        (renamed,) = write_clip(self.clips, "chin_u", "kiem-tra-chin", 45, [(1, 0, "R")], count_in=1)
        with self.assertRaisesRegex(replay.ClipError, "niêm phong"):
            replay.open_clip(renamed)
        with self.assertRaisesRegex(replay.ClipError, "không khớp nhau về clip KIỂM TRA"):
            replay.open_clip(renamed, sealed_test=True)

    def test_empty_last_part_is_skipped_and_an_empty_clip_is_refused(self):
        # Bản ghi hình cũ: bấm dừng đúng lúc nó vừa cắt sang phần mới thì phần cuối không có khung nào. (Bản hiện
        # nay chỉ mở phần mới khi đã có khung để ghi vào đó.)
        (first,) = write_clip(self.clips, "chin_o", "chin", 35, [(1, 0, "R")], count_in=1)
        update_summary(first, ended_by="rollover")
        info = read_summary(first)
        ClipWriter(self.clips / "chin_o_p02", SIZE, dict(info, part=2)).close("stop")
        second = self.clips / "chin_o_p02.json"
        as_old_recorder([first, second])
        self.assertEqual((read_summary(second)["frames"], read_summary(second)["status"]), (0, "complete"))
        clip = replay.open_clip(first)
        self.assertEqual((len(clip.files), len(clip.times), clip.part_join), (1, 35, None))
        self.assertEqual(summary(self.run_tool(first)[2]), [(30, 1, "R", 31)])
        # Clip không có khung nào: bấm DỪNG GHI trước khi camera đưa khung đầu tiên. Công cụ ghi hình đánh dấu nó
        # "quá ngắn"; kể cả khi người ghi vẫn dùng thì cũng không có gì để chạy.
        (nothing,) = write_clip(self.clips, "chin_p", "chin", 0, count_in=1, owner="keep")
        info = read_summary(nothing)
        self.assertEqual((info["frames"], info["ended_by"], info["seconds_offset"], info["warnings"]), (0, "stop", None, [SHORT]))
        with self.assertRaisesRegex(replay.ClipError, "không có khung hình nào"):
            replay.open_clip(nothing)
        (nothing,) = write_clip(self.clips, "bang-tai-trong_p", "bang-tai-trong", 0, owner="left")
        with self.assertRaisesRegex(replay.ClipError, "không có khung hình nào"):
            replay.open_clip(nothing.with_suffix(".avi"))

    def test_frames_reach_the_pipeline_exactly_as_stored_in_the_clip(self):
        first, second = write_clip(self.clips, "chin_v", "chin", 40, [(1, 0, "R"), (3, 5, "U")], count_in=2, split=25)
        stored = []
        for path in (first, second):
            cap = cv2.VideoCapture(str(path.with_suffix(".avi")))
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                stored.append(frame_digest(frame))
            cap.release()
        self.assertEqual(len(set(stored)), 40)
        self.run_tool(first)
        self.assertEqual(self.ai.digests, stored)
        self.ai.digests.clear()
        self.run_tool(first, "--mode", "every", "--step", 3, "--phase", 1)
        self.assertEqual(self.ai.digests, stored[1::3])

    def test_recorder_groups_are_all_known(self):
        self.assertEqual(set(replay.KNOWN_GROUPS), {slug for slug, _ in quay_video.GROUPS})
        self.assertEqual(replay.EMPTY_GROUP, quay_video.EMPTY_GROUP)
        # Công cụ ghi hình thêm một lý do tự dừng mới thì công cụ này phải biết gọi tên nó.
        self.assertEqual(replay.CUT_REASONS, quay_video.CUT_REASONS)
        # Hướng hạt chạy mà công cụ ghi hình ghi vào mọi clip: công cụ này phải biết nó ứng với direction nào của app.
        self.assertEqual(replay.BELT_DIRECTIONS[quay_video.BELT_DIRECTION], "down")
        self.assertEqual({replay.base_group(group) for group in replay.KNOWN_GROUPS if replay.is_sealed(group)},
                         set(replay.FRUIT_GROUPS))
        self.assertEqual([replay.name_group(stem) for stem in ("chin_20261008-101500", "Kiem-tra-kho_1_p02", "plain", "do_1")],
                         ["chin", "kiem-tra-kho", None, None])

    def test_every_way_the_recorder_can_end_a_part_is_known_to_replay(self):
        # Dò chính mã nguồn của công cụ ghi hình: mọi giá trị nó có thể ghi vào ended_by. Thêm một cách kết thúc
        # mới ở đó (kể cả khi quên thêm vào CUT_REASONS của nó) thì test này hỏng cho tới khi tools/replay.py biết
        # giá trị đó và quyết định nó là dừng đúng hay bị cắt.
        source = Path(quay_video.__file__).read_text(encoding="utf-8")
        written, unclear = recorder_endings(source)
        self.assertEqual(unclear, [])  # chỗ nào ghi ended_by cũng đọc được: không có giá trị nào bị bỏ sót
        self.assertEqual(written, set(replay.ENDED_BY), "công cụ ghi hình và tools/replay.py (ENDED_BY, CUT_REASONS) "
                                                        "không còn biết cùng những giá trị ended_by")
        self.assertEqual(written, {"stop", "rollover", "camera_error", "camera_stalled", "window_closed", "disk_full",
                                   "write_error", "size_changed"})
        self.assertEqual(len(replay.ENDED_BY), len(set(replay.ENDED_BY)))
        # Chỉ "stop" và "rollover" không phải là bị cắt; mọi giá trị còn lại có tên trong bảng của cả hai công cụ.
        self.assertEqual(written - {"stop", "rollover"}, set(quay_video.CUT_REASONS))
        self.assertEqual(written - {"stop", "rollover"}, set(replay.CUT_REASONS))
        # Phép dò tự nó phải thấy một giá trị mới, viết theo cách nào cũng vậy; nếu không thì các dòng trên vô nghĩa.
        for added in ('self._finish("ly_do_moi", "lỗi mới")', 'writer.close("ly_do_moi")',
                      'self.force_finish(ended_by="ly_do_moi")', 'self._close_last("ly_do_moi", None, 0.0)',
                      'ended_by = "ly_do_moi"', 'summary["ended_by"] = "ly_do_moi"',
                      'summary.update({"ended_by": "ly_do_moi"})', 'update_summary(path, ended_by="ly_do_moi")',
                      'pass\n\ndef cut_clip(self, error, ended_by="ly_do_moi"):\n    pass'):
            grown, unclear = recorder_endings(f"{source}\n\ndef them(self, writer, summary, path):\n    {added}\n")
            self.assertEqual((grown - written, unclear), ({"ly_do_moi"}, []), added)
        # Giá trị không viết thẳng thì phép dò nói rõ là nó không đọc được, chứ không coi như không có gì.
        for hidden in ("self._finish(why)", "writer.close(REASONS[0])", "ended_by, error = why, None"):
            grown, unclear = recorder_endings(f"{source}\n\ndef them(self, writer, why):\n    {hidden}\n")
            self.assertEqual((grown, len(unclear)), (written, 1), hidden)
        # Công cụ này xử lý từng giá trị thế nào, trên một clip hai phần do công cụ ghi hình ghi: phần trước phần cuối
        # phải là "rollover"; ở phần cuối, "stop" là dừng đúng, "rollover" là còn thiếu phần sau, mọi giá trị khác
        # là bị cắt và được gọi đúng tên. (Ở đây chỉ đổi giá trị ended_by để đi hết bảng; clip do chính từng sự cố
        # cắt thì nằm trong test_fruit_clip_cut_short_is_refused_because_its_count_is_no_longer_true.)
        first, second = write_clip(self.clips, "chin_ket", "chin", 50, [(1, 0, "R")], count_in=1, split=30)
        for ended in replay.ENDED_BY:
            update_summary(second, ended_by=ended)
            if ended == "stop":
                self.assertEqual(replay.open_clip(first).describe()["ended_by"], "stop")
                continue
            wanted = ("thiếu phần" if ended == "rollover"
                      else f"bị cắt giữa chừng \\(kết thúc vì '{ended}', {replay.CUT_REASONS[ended]};")
            with self.assertRaisesRegex(replay.ClipError, wanted, msg=ended):
                replay.open_clip(first)
        update_summary(second, ended_by="stop")
        for ended in replay.ENDED_BY:
            update_summary(first, ended_by=ended)
            if ended == "rollover":
                self.assertEqual(len(replay.open_clip(second).times), 50)
                continue
            with self.assertRaisesRegex(replay.ClipError, f"chin_ket.json kết thúc vì '{ended}' nhưng clip chin_ket còn "
                                                          "phần sau", msg=ended):
                replay.open_clip(second)


class ModeTests(ReplayCase):
    FRUITS = [(1, 2, "U"), (2, 21, "R"), (3, 30, "D")]
    # 30 khung/giây, mỗi khung tốn 47 ms: app xử lý khoảng 21 khung mỗi giây, chứ không phải cách một khung.
    AT_47_MS = [0, 1, 2, 4, 5, 7, 8, 9, 11, 12, 14, 15, 16, 18, 19, 21]

    def test_all_and_every_process_exactly_the_expected_frames(self):
        (sidecar,) = write_clip(self.clips, "khong-chac_a", "khong-chac", 80, self.FRUITS, count_in=3)
        code, printed, report = self.run_tool(sidecar)
        self.assertEqual(code, 0)
        self.assertEqual(self.ai.seen, list(range(80)))
        self.assertEqual(report["mode"], {"name": "all", "step": 1, "process_ms": None, "phase": 0})
        self.assertEqual(report["frames"], {"clip": 80, "first": 0, "last": 79, "read": 80, "processed": 80, "skipped": 0})
        # Hạt qua vạch (y=384) ở tuổi 30 và đã được thấy 31 lần.
        self.assertEqual(summary(report), [(32, 1, "U", 31), (51, 2, "R", 31), (60, 3, "D", 31)])
        self.assertEqual(summary(report), scene_items(self.FRUITS, range(80)))
        # Clip "không chắc": số lệnh vẫn được so với số hạt, nhưng không có nhóm kỳ vọng.
        score = report["score"]
        self.assertEqual((score["expected_route"], score["expected_count"], score["correct"], score["wrong"]), (None, 3, None, None))
        self.assertEqual((score["extra"], score["missing"]), (0, 0))
        self.assertIn("Kỳ vọng 3 lệnh, không có nhóm kỳ vọng: lệch số lượng 0 (số lệnh trừ số hạt).", printed)
        self.assertNotIn("phụ thuộc khung bắt đầu", printed)
        for step in (2, 3):
            for phase in range(step):
                self.ai.seen.clear()
                code, printed, report = self.run_tool(sidecar, "--mode", "every", "--step", step, "--phase", phase)
                processed = list(range(phase, 80, step))
                self.assertEqual(self.ai.seen, processed)
                self.assertEqual(report["mode"], {"name": "every", "step": step, "process_ms": None, "phase": phase})
                self.assertEqual(report["frames"], {"clip": 80, "first": 0, "last": 79, "read": 80,
                                                    "processed": len(processed), "skipped": 80 - len(processed)})
                self.assertEqual(summary(report), scene_items(self.FRUITS, processed))
                self.assertEqual(len(report["items"]), 3)
                self.assertAlmostEqual(report["timing"]["processed_fps"], 30.0 / step, places=1)
                self.assertIn(f"bỏ {80 - len(processed)}", printed)
                self.assertIn("phụ thuộc khung bắt đầu", printed)
        # Không có --phase thì bắt đầu từ khung 0.
        self.ai.seen.clear()
        self.run_tool(sidecar, "--mode", "every", "--step", 2)
        self.assertEqual(self.ai.seen, list(range(0, 80, 2)))

    def test_realtime_rule_is_the_one_clock_rule_of_the_app_camera(self):
        times = [0.0, 0.03, 0.07, 0.09, 0.50, 0.52, 0.56]
        # Xử lý khung 0 từ giây 0 hết 50 ms: lúc xong, khung 1 (0,03) là khung mới nhất đã tới; bắt đầu nó lúc 0,05.
        self.assertEqual(replay.after_realtime(times, 0, 0.0, 0.05), (1, 0.05))
        # Bắt đầu khung 1 lúc 0,05, xong lúc 0,10: khung 2 và 3 đã tới, lấy khung 3 và bỏ khung 2.
        self.assertEqual(replay.after_realtime(times, 1, 0.05, 0.05), (3, 0.1))
        # Xong khung 3 lúc 0,15 mà chưa có khung nào mới: chờ khung 4, bắt đầu nó đúng lúc nó tới.
        self.assertEqual(replay.after_realtime(times, 3, 0.10, 0.05), (4, 0.5))
        # Khung tới đúng lúc xử lý xong được coi là đã tới.
        self.assertEqual(replay.after_realtime([0.0, 0.25, 0.5, 0.75], 0, 0.0, 0.5), (2, 0.5))
        # Xử lý nhanh hơn camera (hoặc tốn 0 giây) thì không bỏ khung nào và không xử lý lại khung cũ.
        self.assertEqual([replay.after_realtime(times, index, times[index], 0.0)[0] for index in range(6)], [1, 2, 3, 4, 5, 6])
        # Khung cuối: khung kế tiếp nằm ngoài clip.
        self.assertEqual(replay.after_realtime(times, 6, 0.56, 0.05)[0], 7)
        # Trễ dồn lại: camera 30 ms, xử lý 41 ms. Đồng hồ chạy suốt (0, 41, 82, 123, … ms), không đặt lại ở mỗi
        # khung; nếu đặt lại thì app chỉ còn xử lý cách một khung.
        steady = [index * 0.03 for index in range(12)]
        processed, index, clock = [], 0, 0.0
        while index < 12:
            processed.append(index)
            index, clock = replay.after_realtime(steady, index, clock, 0.041)
        self.assertEqual(processed, [0, 1, 2, 4, 5, 6, 8, 9, 10, 11])
        self.assertEqual(app_frames(steady, lambda index: 0.041), processed)

    def test_realtime_with_a_fixed_process_time_takes_the_frames_the_app_would_take(self):
        (sidecar,) = write_clip(self.clips, "khong-chac_c", "khong-chac", 80, self.FRUITS, count_in=3)
        times = replay.open_clip(sidecar).times
        # 10 ms: nhanh hơn camera, không bỏ khung nào. 47 ms: 58 khung (cứ 47 ms một khung trong 2,63 giây), không
        # phải 40 khung của "cách một khung". 70 ms: 39 khung.
        for milliseconds, count in ((10, 80), (47, 58), (70, 39)):
            self.ai.seen.clear()
            code, printed, report = self.run_tool(sidecar, "--mode", "realtime", "--process-ms", milliseconds)
            processed = app_frames(times, lambda index: milliseconds / 1000)
            self.assertEqual(self.ai.seen, processed)
            self.assertEqual(len(processed), count)
            self.assertEqual(report["mode"], {"name": "realtime", "step": None, "process_ms": milliseconds, "phase": 0})
            self.assertEqual(report["frames"]["processed_indices"], processed)
            self.assertEqual((report["frames"]["processed"], report["frames"]["skipped"]), (count, 80 - count))
            self.assertEqual(summary(report), scene_items(self.FRUITS, processed))
            self.assertIn(f"xử lý {count}, bỏ {80 - count}", printed)
        self.ai.seen.clear()
        self.run_tool(sidecar, "--mode", "realtime", "--process-ms", 47)
        self.assertEqual(self.ai.seen[:16], self.AT_47_MS)
        # Chính lớp LatestCamera của app, chạy với cùng thời điểm khung, trao đúng các khung đó.
        self.assertEqual(live_camera_frames(times, 0.047), self.ai.seen)
        self.assertEqual(live_camera_frames(times, 0.070), app_frames(times, lambda index: 0.070))
        # --phase dời khung bắt đầu, và với nó cả dãy khung được xử lý.
        self.ai.seen.clear()
        code, printed, report = self.run_tool(sidecar, "--mode", "realtime", "--process-ms", 47, "--phase", 1)
        self.assertEqual(self.ai.seen, app_frames(times, lambda index: 0.047, start=1))
        self.assertEqual(self.ai.seen[:6], [1, 2, 3, 5, 6, 8])
        self.assertEqual((report["mode"]["phase"], report["frames"]["first"], report["frames"]["read"]), (1, 0, 80))
        self.assertEqual(report["frames"]["processed"] + report["frames"]["skipped"], 80)

    def test_realtime_follows_the_recorded_frame_times_not_the_frame_numbers(self):
        # Camera đứng 0,3 giây trước khung 40, rồi khung 70–75 dồn về cách nhau 2 ms (lúc đó băng tải đã trống).
        stamps, stamp = [], 50.0
        for index in range(80):
            stamp += 0.0 if index == 0 else 0.3 if index == 40 else 0.002 if 70 <= index < 76 else PERIOD
            stamps.append(stamp)
        # Clip mất khung như vậy (một khoảng trống dài hơn 200 ms) bị công cụ ghi hình đánh dấu CẦN SỬA; người ghi
        # vẫn dùng nó.
        (sidecar,) = write_clip(self.clips, "khong-chac_b", "khong-chac", 80, self.FRUITS, count_in=3, stamps=stamps,
                                owner="keep")
        self.assertIn("khoảng trống dài nhất 300 ms", read_summary(sidecar)["warnings"][0])
        times = replay.open_clip(sidecar).times
        for index, stamp in enumerate(stamps):
            self.assertAlmostEqual(times[index], stamp - stamps[0], places=5)
        processed = app_frames(times, lambda index: 0.047)
        # Sau quãng camera đứng, app chờ rồi lấy khung 40 ngay khi nó tới; trong cụm khung dồn, nó chỉ lấy khung mới nhất.
        self.assertTrue({39, 40, 41}.issubset(processed))
        self.assertLess(len(set(range(69, 76)).intersection(processed)), 3)
        self.assertNotEqual(processed, app_frames([index * PERIOD for index in range(80)], lambda index: 0.047))
        code, printed, report = self.run_tool(sidecar, "--mode", "realtime", "--process-ms", 47)
        self.assertEqual(self.ai.seen, processed)
        self.assertEqual(report["frames"]["skipped"], 80 - len(processed))
        self.assertEqual(summary(report), scene_items(self.FRUITS, processed))
        self.assertEqual([item["seconds"] for item in report["items"]],
                         [round(times[item["frame"]], 6) for item in report["items"]])
        self.assertEqual(live_camera_frames(times, 0.047), processed)

    def test_measured_realtime_uses_the_time_the_pipeline_really_took(self):
        (sidecar,) = write_clip(self.clips, "khong-chac_d", "khong-chac", 80, self.FRUITS, count_in=3)
        times = replay.open_clip(sidecar).times
        self.fake_time(lambda number: 0.047)
        code, printed, report = self.run_tool(sidecar, "--mode", "realtime")
        self.assertEqual(report["mode"], {"name": "realtime", "step": None, "process_ms": None, "phase": 0})
        self.assertEqual(self.ai.seen, app_frames(times, lambda index: 0.047))
        self.assertEqual(self.ai.seen[:16], self.AT_47_MS)
        self.assertEqual(report["frames"]["processed_indices"], self.ai.seen)
        self.assertEqual((report["frames"]["processed"], report["frames"]["skipped"]), (58, 22))
        self.assertEqual(summary(report), scene_items(self.FRUITS, self.ai.seen))
        self.assertEqual((report["timing"]["p50_ms"], report["timing"]["max_ms"]), (47.0, 47.0))
        self.assertIn("kết quả thay đổi theo máy", printed)
        # Một khung chậm 210 ms giữa các khung 10 ms: chỉ các khung tới trong lúc đó bị bỏ.
        self.ai.seen.clear()
        self.ai.cost = lambda number: 0.21 if number == 10 else 0.01
        code, printed, report = self.run_tool(sidecar, "--mode", "realtime")
        self.assertEqual(self.ai.seen, list(range(11)) + list(range(16, 80)))
        self.assertEqual(report["frames"]["processed_indices"], self.ai.seen)
        self.assertEqual((report["timing"]["max_ms"], report["timing"]["p50_ms"]), (210.0, 10.0))

    def test_processing_time_is_measured_around_the_pipeline_call(self):
        (sidecar,) = write_clip(self.clips, "khong-chac_e", "khong-chac", 101, count_in=1)
        self.fake_time(lambda number: (number + 1) / 1000)  # khung k tốn k+1 ms: 1, 2, …, 101 ms
        code, printed, report = self.run_tool(sidecar)
        timing = report["timing"]
        self.assertEqual({key: timing[key] for key in ("p50_ms", "p95_ms", "p99_ms", "mean_ms", "max_ms", "first_ms")},
                         {"p50_ms": 51.0, "p95_ms": 96.0, "p99_ms": 100.0, "mean_ms": 51.0, "max_ms": 101.0, "first_ms": 1.0})
        self.assertAlmostEqual(timing["processed_fps"], 30.0, places=2)
        self.assertIn("p50 51.0 ms, p95 96.0 ms, p99 100.0 ms (khung đầu 1.0 ms); xử lý 30.0 khung mỗi giây", printed)
        self.ai.seen.clear()
        timing = self.run_tool(sidecar, "--mode", "every", "--step", 4, "--phase", 2)[2]["timing"]
        self.assertEqual(self.ai.seen, list(range(2, 101, 4)))  # 25 khung: 3, 7, …, 99 ms
        self.assertEqual((timing["p50_ms"], timing["max_ms"], timing["mean_ms"], timing["first_ms"]), (51.0, 99.0, 51.0, 3.0))
        self.assertAlmostEqual(timing["processed_fps"], 7.5, places=2)

    def test_multi_part_clip_is_replayed_across_the_part_boundary(self):
        first, _ = write_clip(self.clips, "chin_e", "chin", 50, [(2, 5, "R")], count_in=1, split=31)
        code, printed, report = self.run_tool(first, "--mode", "every", "--step", 3)
        self.assertEqual(self.ai.seen, list(range(0, 50, 3)))
        self.assertEqual(summary(report), [(36, 2, "R", 11)])
        self.assertAlmostEqual(report["items"][0]["seconds"], 36 * PERIOD, places=4)

    def test_contradictory_mode_arguments_are_refused(self):
        # Clip 5 khung thì "quá ngắn" với công cụ ghi hình; người ghi vẫn dùng, nên chỉ còn tham số là lý do từ chối.
        (sidecar,) = write_clip(self.clips, "chin_f", "chin", 5, count_in=1, owner="keep")
        for args in (["--mode", "every"], ["--step", 2], ["--process-ms", 50], ["--mode", "every", "--step", 0],
                     ["--mode", "realtime", "--process-ms", -1], ["--frames", "0:3"], ["--phase", 1],
                     ["--mode", "every", "--step", 2, "--phase", 2], ["--mode", "every", "--step", 2, "--phase", -1],
                     ["--mode", "realtime", "--phase", 5], ["--tolerance", -0.1]):
            code, printed, report = self.run_tool(sidecar, *args)
            self.assertEqual((code, report, self.ai.seen), (2, None, []), args)
            self.assertIn("KHÔNG CHẠY", printed)
            self.assertNotIn("CẦN SỬA", printed)
        self.assertEqual((self.run_tool(sidecar, "--mode", "realtime", "--phase", 4)[0], self.ai.seen), (0, [4]))


class SettingsTests(ReplayCase):
    def test_precedence_is_defaults_then_clip_then_file_then_set(self):
        used = {key: config.DEFAULTS[key] for key in replay.REPLAY_KEYS}
        self.assertEqual(replay.build_settings(), (used, ["config.DEFAULTS"]))
        info = {"app_settings": {"lanes": None, "trigger_fraction": 0.6, "direction": "up"}}
        self.assertEqual(replay.build_settings(info)[0], used)  # không có --use-clip-settings thì không đụng tới
        settings, sources = replay.build_settings(info, True)
        self.assertEqual((settings["trigger_fraction"], settings["direction"], settings["lanes"]), (0.6, "up", []))
        self.assertEqual(sources[1], "clip app_settings: trigger_fraction, direction")
        path = self.folder / "cau-hinh.json"
        path.write_text(json.dumps({"direction": "down", "trigger_fraction": 0.5, "group_conf": 0.8, "camera": "1"}),
                        encoding="utf-8")
        settings, sources = replay.build_settings(info, True, path)
        self.assertEqual((settings["trigger_fraction"], settings["direction"], settings["group_conf"]), (0.5, "down", 0.8))
        self.assertNotIn("camera", settings)
        lanes = [[[0, 0], [0.5, 0], [0.5, 1], [0, 1]]]
        settings, sources = replay.build_settings(
            info, True, path, ["trigger_fraction=0.7", "min_observations=2", f"lanes={json.dumps(lanes)}"])
        self.assertEqual((settings["trigger_fraction"], settings["direction"], settings["group_conf"]), (0.7, "down", 0.8))
        self.assertEqual((settings["min_observations"], settings["lanes"]), (2, lanes))
        self.assertEqual(len(sources), 6)
        self.assertEqual(config.DEFAULTS["lanes"], [])  # cấu hình gốc không bị sửa theo

    def test_slips_are_refused_instead_of_running_with_a_meaningless_setting(self):
        path = self.folder / "cau-hinh.json"
        path.write_text(json.dumps({"direction": "down", "trigger": 0.5}), encoding="utf-8")
        with self.assertRaisesRegex(replay.ClipError, "khóa lạ: trigger"):
            replay.build_settings(None, False, path)
        # Vùng làn theo pixel thay vì tỉ lệ 0–1 sẽ loại mọi hạt mà không báo gì.
        for text in ("camera=1", "trigger=0.5", "direction", "direction=sideways", "trigger_fraction=abc",
                     "trigger_fraction=1.5", "min_observations=2.5", "lanes=[[[0,0],[1,1]]]", "detector=7",
                     "lanes=[[[0,0],[160,0],[160,480],[0,480]]]", "lanes=[[[0,0],[0.5,0],[0.5,-0.1]]]"):
            with self.assertRaises(replay.ClipError, msg=text):
                replay.build_settings(overrides=[text])
        with self.assertRaisesRegex(replay.ClipError, "không có app_settings"):
            replay.build_settings({"group": "chin"}, True)
        with self.assertRaisesRegex(replay.ClipError, "không có app_settings"):
            replay.build_settings(None, True)
        # Lúc quay app chưa lưu cấu hình: --use-clip-settings không được lặng lẽ chạy bằng mặc định.
        with self.assertRaisesRegex(replay.ClipError, "không có giá trị nào"):
            replay.build_settings({"app_settings": {"lanes": None, "trigger_fraction": None, "direction": None}}, True)

    def test_saved_app_settings_file_is_never_read_implicitly(self):
        saved = self.folder / "settings.json"
        saved.write_text(json.dumps({"direction": "up", "trigger_fraction": 0.1}), encoding="utf-8")
        (sidecar,) = write_clip(self.clips, "chin_g", "chin", 45, [(1, 0, "R")], count_in=1)
        with patch.object(config, "SETTINGS_PATH", saved):
            code, printed, report = self.run_tool(sidecar)
        self.assertEqual((report["settings"]["direction"], report["settings"]["trigger_fraction"]), ("down", 0.8))
        self.assertEqual(summary(report), [(30, 1, "R", 31)])
        self.assertNotIn("SETTINGS_PATH", (ROOT / "tools" / "replay.py").read_text(encoding="utf-8"))
        self.assertNotIn("CHÚ Ý", printed)
        # Đưa đích danh file đó bằng --settings thì nó được dùng, và chiều chạy sai cho ra 0 lệnh. Công cụ ghi hình
        # ghi rõ hạt trong clip chạy từ trên xuống (belt_direction), nên lần chạy đó kèm một dòng CHÚ Ý.
        code, printed, report = self.run_tool(sidecar, "--settings", saved)
        self.assertEqual((report["settings"]["direction"], summary(report)), ("up", []))
        self.assertIn('direction = "up"', printed)
        self.assertEqual((code, report["clip"]["belt_direction"]), (0, "top_to_bottom"))
        self.assertIn("CHÚ Ý: công cụ ghi hình ghi clip này với belt_direction = top_to_bottom (direction = down), nhưng "
                      "cấu hình đang dùng có direction = up", printed)
        self.assertIn("Thêm --set direction=down.", printed)
        # Clip không nói hướng (bản ghi hình trước đó, hoặc một giá trị công cụ này không biết): không có gì để so.
        for stated in ("bottom_to_top", ["top_to_bottom"], None):
            if stated is None:
                drop_keys(sidecar, "belt_direction")
            else:
                update_summary(sidecar, belt_direction=stated)
            code, printed, report = self.run_tool(sidecar, "--settings", saved)
            self.assertEqual((code, "CHÚ Ý" in printed, report["clip"].get("belt_direction")), (0, False, stated))

    def test_effective_settings_reach_the_pipeline_and_the_report(self):
        fruits = [(1, 0, "R"), (2, 3, "R"), (3, 6, "R"), (4, 9, "R")]
        stored = {"lanes": [[[0.25, 0], [0.75, 0], [0.75, 1], [0.25, 1]]], "trigger_fraction": 0.5, "direction": "up"}
        (sidecar,) = write_clip(self.clips, "chin_h", "chin", 50, fruits, count_in=4, app_settings=stored)
        code, printed, report = self.run_tool(sidecar)
        self.assertEqual(report["settings_sources"], ["config.DEFAULTS", "--set detector", "--set classifier"])
        self.assertEqual([item["lane"] for item in report["items"]], [1, 2, 3, 4])
        code, printed, report = self.run_tool(sidecar, "--use-clip-settings")
        self.assertEqual((report["settings"]["direction"], summary(report)), ("up", []))  # chiều lưu trong clip sai
        # app_settings chỉ là cấu hình của app lúc quay; hướng hạt chạy trong clip là belt_direction, và công cụ nói rõ
        # khi hai cái trái nhau.
        self.assertEqual((report["clip"]["app_settings"]["direction"], report["clip"]["belt_direction"]), ("up", "top_to_bottom"))
        self.assertIn("CHÚ Ý: công cụ ghi hình ghi clip này với belt_direction = top_to_bottom", printed)
        code, printed, report = self.run_tool(sidecar, "--use-clip-settings", "--set", "direction=down")
        self.assertNotIn("CHÚ Ý", printed)
        self.assertEqual({key: report["settings"][key] for key in stored}, dict(stored, direction="down"))
        # Một vùng làn phủ nửa giữa ảnh: chỉ hai hạt ở giữa được tính, đều là làn 1; vạch ở y=240, tuổi 18.
        self.assertEqual(summary(report), [(21, 1, "R", 19), (24, 1, "R", 19)])
        self.assertIn("trigger_fraction = 0.5", printed)
        self.assertIn("clip app_settings: lanes, trigger_fraction, direction", printed)

    def test_tracker_choice_and_frame_times_reach_the_pipeline_and_the_report(self):
        # Mỗi khung thứ 10: hạt đi 120 px giữa hai khung được xử lý (0,33 giây). Tracker v2 ghép theo giờ của khung
        # trong clip mà công cụ đưa kèm; nếu giờ không tới được đường xử lý (coi như 1/30 giây) thì bước này quá
        # xa và không có lệnh nào. Tracker v1 chỉ ghép trong 100 px nên không phát được lệnh nào.
        (sidecar,) = write_clip(self.clips, "chin_t", "chin", 60, [(1, 0, "R")], count_in=1)
        code, printed, report = self.run_tool(sidecar, "--mode", "every", "--step", 10)
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 4)]))
        self.assertEqual(report["settings"]["tracker"], "v2")
        self.assertEqual({key: report["settings"][key] for key in replay.TRACK_KEYS},
                         {key: config.DEFAULTS[key] for key in replay.TRACK_KEYS})
        self.assertIn("tracker = \"v2\"", printed)
        code, printed, report = self.run_tool(sidecar, "--mode", "every", "--step", 10, "--set", "tracker=v1")
        self.assertEqual((code, summary(report), report["settings"]["tracker"]), (0, [], "v1"))
        self.assertIn("--set tracker", report["settings_sources"])
        # Tham số của tracker cũng đổi được bằng --set và được ghi vào báo cáo.
        code, printed, report = self.run_tool(sidecar, "--mode", "every", "--step", 10, "--set", "track_max_speed=0.5")
        self.assertEqual((summary(report), report["settings"]["track_max_speed"]), ([], 0.5))
        for wrong in ("tracker=v3", "tracker=2", "track_max_speed=-1", "track_gap_seconds=\"lâu\""):
            code, printed, report = self.run_tool(sidecar, "--set", wrong)
            self.assertEqual((code, report), (2, None), wrong)

    def test_frame_numbers_reach_the_pipeline_and_arrival_stamps_do_not_change_the_items(self):
        # Công cụ đưa số thứ tự của từng khung cho đường xử lý, như app đưa số thứ tự khung của camera. Vì vậy giờ
        # khung tới nơi có lệch (mỗi khung muộn ngẫu nhiên tới 20 ms, đồng hồ nhảy nấc 15,6 ms) thì lệnh vẫn y như cũ.
        (sidecar,) = write_clip(self.clips, "chin_s", "chin", 60, [(1, 0, "R"), (2, 6, "U")], count_in=2)
        code, printed, plain = self.run_tool(sidecar)
        self.assertEqual((code, len(plain["items"])), (0, 2))
        self.assertNotIn("stamp_jitter_ms", plain["mode"])
        code, printed, noisy = self.run_tool(sidecar, "--stamp-jitter-ms", 20, "--stamp-tick-ms", 15.6)
        self.assertEqual((code, summary(noisy)), (0, summary(plain)))
        self.assertEqual((noisy["mode"]["stamp_jitter_ms"], noisy["mode"]["stamp_tick_ms"]), (20.0, 15.6))
        calls = []
        original = replay.FramePipeline.process

        def spy(pipeline, frame, **options):
            calls.append((options.get("index"), options.get("when")))
            return original(pipeline, frame, **options)

        with unittest.mock.patch.object(replay.FramePipeline, "process", spy):
            self.run_tool(sidecar, "--mode", "every", "--step", 10, "--stamp-tick-ms", 15.6)
        self.assertEqual([index for index, _ in calls], list(range(0, 60, 10)))
        self.assertTrue(all(abs(when * 1000 / 15.6 - round(when * 1000 / 15.6)) < 1e-6 for _, when in calls))
        self.assertEqual([when for _, when in calls], sorted(when for _, when in calls))
        for wrong in (("--stamp-jitter-ms", -1), ("--stamp-tick-ms", 0)):
            self.assertEqual(self.run_tool(sidecar, *wrong)[0], 2, wrong)
        # Cùng một khung luôn được cùng một giờ: chạy lại là ra đúng kết quả đó.
        mode = {"stamp_jitter_ms": 20.0}
        self.assertEqual(replay.arrival_stamp(1.0, 7, mode), replay.arrival_stamp(1.0, 7, mode))
        self.assertTrue(1.0 <= replay.arrival_stamp(1.0, 7, mode) <= 1.02)
        self.assertEqual(replay.arrival_stamp(1.0, 7, {}), 1.0)


class ScoringTests(ReplayCase):
    ITEMS = [
        {"route": "R", "lane": 1, "observations": 5},
        {"route": "U", "lane": 1, "observations": 4},
        {"route": "X", "lane": 2, "observations": 2},
        {"route": "X", "lane": 3, "observations": 6},
        {"route": "R", "lane": 3, "observations": 3},
    ]

    def test_fruit_empty_and_unsure_clips_are_scored_against_their_own_truth(self):
        score = replay.score_items(self.ITEMS, "chin", 4, 3)
        self.assertEqual((score["expected_route"], score["expected_count"], score["items"]), ("R", 4, 5))
        self.assertEqual(score["per_route"], {"U": 1, "R": 2, "D": 0, "V": 0, "X": 2})
        self.assertEqual(score["per_lane"], {"1": 2, "2": 1, "3": 2})
        self.assertEqual((score["correct"], score["wrong"], score["uncertain"]), (2, 1, 2))
        self.assertEqual((score["correct_capped"], score["correct_share"]), (2, 0.5))
        self.assertEqual((score["extra"], score["missing"]), (1, 0))
        self.assertEqual((score["few_observations"], score["uncertain_by_vote"]), (1, 1))
        self.assertEqual(score["observation_histogram"], {"2": 1, "3": 1, "4": 1, "5": 1, "6": 1})
        self.assertEqual(replay.score_items(self.ITEMS, "chin", 4, 4)["few_observations"], 2)
        self.assertEqual(replay.score_items(self.ITEMS, "kiem-tra-kho", 5, 3)["expected_route"], "D")
        self.assertEqual(replay.score_items(self.ITEMS, "chua-chin", 9, 3)["correct"], 1)
        empty = replay.score_items(self.ITEMS[:2], "bang-tai-trong", 0, 3)
        self.assertEqual((empty["expected_route"], empty["correct"], empty["wrong"]), (None, None, None))
        self.assertEqual((empty["extra"], empty["missing"]), (2, 0))
        unsure = replay.score_items(self.ITEMS, "khong-chac", 6, 3)
        self.assertEqual((unsure["expected_route"], unsure["correct"], unsure["extra"], unsure["missing"]), (None, None, 0, 1))
        self.assertEqual((unsure["correct_capped"], unsure["correct_share"]), (None, None))
        unknown = replay.score_items(self.ITEMS, None, None, 3)
        self.assertEqual((unknown["items"], unknown["extra"], unknown["missing"], unknown["correct"]), (5, None, None, None))

    def test_extra_items_are_not_counted_as_correctly_sorted_fruit(self):
        # 3 hạt chín thật mà app phát 4 lệnh R: nhiều nhất 3 hạt được xếp đúng.
        score = replay.score_items([{"route": "R", "lane": 1, "observations": 5}] * 4, "chin", 3, 3)
        self.assertEqual((score["correct"], score["correct_capped"], score["correct_share"], score["extra"]), (4, 3, 1.0, 1))
        # Không có số hạt (file video thường thiếu --count) thì không có gì để chặn.
        loose = replay.score_items([{"route": "R", "lane": 1, "observations": 5}] * 4, "chin", None, 3)
        self.assertEqual((loose["correct"], loose["correct_capped"], loose["correct_share"]), (4, 4, None))
        self.assertEqual([replay.difference_text(replay.score_items(self.ITEMS, "chin", count, 3)) for count in (4, 5, 7)],
                         ["+1", "0", "-2"])
        self.assertEqual(replay.difference_text({"extra": 2, "missing": 1}), "+2/-1")
        self.assertIsNone(replay.difference_text(loose))

    def test_expected_count_prefers_the_count_picked_up_at_the_end(self):
        self.assertEqual(replay.expected_count({"count_in": 12, "count_out": 11}), 11)
        self.assertEqual(replay.expected_count({"count_in": 12, "count_out": None}), 12)
        self.assertEqual(replay.expected_count({"count_in": 12, "count_out": 0}), 0)
        self.assertIsNone(replay.expected_count({"count_in": None}))
        for wrong in (True, 2.0, -3, "4"):
            with self.assertRaises(replay.ClipError, msg=wrong):
                replay.expected_count({"count_in": 12, "count_out": wrong})

    def test_fruit_first_seen_right_at_the_gate_waits_for_a_third_sighting_with_tracker_v2(self):
        # Cùng kịch bản với test kế tiếp, chạy bằng tracker mặc định (v2). Hạt đỏ cuối cùng chỉ hiện ra một khung
        # trước vạch. v1 phát lệnh ngay ở lần thấy thứ hai (khung 70, 2 lần quan sát nên là "chưa chắc"). v2 chỉ
        # phát lệnh khi vết đã có hai bước xuôi làn rõ ràng, tức ba lần thấy, để hai khung sai nhấp nháy ở hai
        # bên vạch không thành một lệnh: lệnh của hạt này ra muộn một khung (khung 71), đủ 3 phiếu nên đúng nhóm R.
        fruits = [(1, 0, "R"), (2, 5, "R"), (3, 10, "U"), (4, 15, "X"), (1, 40, "R", 29)]
        (sidecar,) = write_clip(self.clips, "chin_i", "chin", 80, fruits, count_in=5, count_out=4)
        code, printed, report = self.run_tool(sidecar.with_suffix(".avi"))
        self.assertEqual(code, 0)
        self.assertEqual(report["settings"]["tracker"], "v2")
        self.assertEqual(summary(report), [(30, 1, "R", 31), (35, 2, "R", 31), (40, 3, "U", 31), (45, 4, "X", 31), (71, 1, "R", 3)])
        score = report["score"]
        self.assertEqual((score["items"], score["correct"], score["wrong"], score["uncertain"]), (5, 3, 1, 1))
        self.assertEqual((score["extra"], score["missing"], score["few_observations"], score["uncertain_by_vote"]), (1, 0, 0, 1))
        self.assertEqual(score["observation_histogram"], {"3": 1, "31": 4})
        self.assertEqual(score["predicted"], 0)
        self.assertEqual([item["predicted"] for item in report["items"]], [False] * 5)
        self.assertIn("Làn 1, 2 lệnh: khung 30 (1.000 s) R, khung 71 (2.367 s) R", printed)
        self.assertIn("Tracker v2; lệnh phát theo vị trí dự đoán (hạt khuất ngay trước vạch): 0.", printed)

    def test_fruit_clip_end_to_end(self):
        # Hai hạt đỏ đúng, một hạt vàng (sai nhóm), một hạt trắng (phiếu không rõ), một hạt đỏ chỉ hiện ra sát vạch.
        # Các con số của test này là của tracker cũ (v1), giữ nguyên; kỳ vọng của v2 nằm ở test ngay phía trên.
        fruits = [(1, 0, "R"), (2, 5, "R"), (3, 10, "U"), (4, 15, "X"), (1, 40, "R", 29)]
        (sidecar,) = write_clip(self.clips, "chin_i", "chin", 80, fruits, count_in=5, count_out=4)
        code, printed, report = self.run_tool(sidecar.with_suffix(".avi"), "--set", "tracker=v1")
        self.assertEqual(code, 0)
        self.assertEqual(summary(report), [(30, 1, "R", 31), (35, 2, "R", 31), (40, 3, "U", 31), (45, 4, "X", 31), (70, 1, "X", 2)])
        self.assertEqual(summary(report), scene_items(fruits, range(80)))
        score = report["score"]
        self.assertEqual((score["expected_route"], score["expected_count"]), ("R", 4))
        self.assertEqual((score["items"], score["correct"], score["wrong"], score["uncertain"]), (5, 2, 1, 2))
        self.assertEqual((score["extra"], score["missing"], score["few_observations"], score["uncertain_by_vote"]), (1, 0, 1, 1))
        self.assertEqual(score["observation_histogram"], {"2": 1, "31": 4})
        self.assertEqual(report["lanes"]["1"], [
            {"seq": 1, "frame": 30, "seconds": 1.0, "route": "R"}, {"seq": 5, "frame": 70, "seconds": round(70 * PERIOD, 6), "route": "X"}])
        self.assertEqual(sorted(report["lanes"]), ["1", "2", "3", "4"])
        first = report["items"][0]
        self.assertEqual((first["seq"], first["color"], first["probabilities"]), (1, "red", [0.0, 0.0, 1.0, 0.0, 0.0]))
        self.assertAlmostEqual(first["confidence"], 1.0)
        for value, wanted in zip(first["bbox"], (28, 380, 52, 404)):  # ô 24 px quanh (40, 392)
            self.assertAlmostEqual(value, wanted, delta=2)
        self.assertEqual(len({item["track_id"] for item in report["items"]}), 5)
        self.assertNotIn("captured", first)
        self.assertEqual((report["clip"]["count_in"], report["clip"]["count_out"], report["clip"]["session"]), (5, 4, "buoi1"))
        self.assertIn("Kỳ vọng 4 lệnh, nhóm R: lệch số lượng +1 (số lệnh trừ số hạt).", printed)
        self.assertIn("Đúng nhóm 2, sai nhóm 1, lỗi (X) 2.", printed)
        self.assertIn("Làn 1, 2 lệnh: khung 30 (1.000 s) R, khung 70 (2.333 s) X", printed)
        self.assertNotIn("thừa", printed)  # không có file tham chiếu thì không có số "thừa", "thiếu" nào được in

    def test_empty_belt_clip_expects_no_item_at_all(self):
        (clean,) = write_clip(self.clips, "bang-tai-trong_a", "bang-tai-trong", 40)
        code, printed, report = self.run_tool(clean)
        self.assertEqual((report["items"], report["score"]["extra"], report["score"]["expected_count"]), ([], 0, 0))
        (dirty,) = write_clip(self.clips, "bang-tai-trong_b", "bang-tai-trong", 40, [(2, 0, "D")])
        code, printed, report = self.run_tool(dirty)
        self.assertEqual((summary(report), report["score"]["extra"], report["score"]["correct"]), ([(30, 2, "D", 31)], 1, None))

    def test_plain_video_takes_group_count_and_frame_range_from_the_caller(self):
        fruits = [(1, 0, "U"), (2, 10, "U"), (3, 40, "U")]
        plain = self.folder / "plain.avi"
        write_plain_video(plain, 80, fruits)
        code, printed, report = self.run_tool(plain, "--group", "chua-chin", "--count", 3)
        self.assertEqual(summary(report), [(30, 1, "U", 31), (40, 2, "U", 31), (70, 3, "U", 31)])
        self.assertEqual((report["score"]["correct"], report["score"]["missing"], report["clip"]["kind"]), (3, 0, "video"))
        self.assertAlmostEqual(report["items"][1]["seconds"], 40 / 20, places=6)
        # --frames 5:50 = khung 5 tới 49: hạt đầu vẫn qua vạch ở khung 30 nhưng chỉ được thấy từ khung 5.
        self.ai.seen.clear()
        code, printed, report = self.run_tool(plain, "--frames", "5:50", "--group", "chua-chin", "--count", 3)
        self.assertEqual(self.ai.seen, list(range(5, 50)))
        self.assertEqual(report["frames"], {"clip": 80, "first": 5, "last": 49, "read": 45, "processed": 45, "skipped": 0})
        self.assertEqual((summary(report), report["score"]["missing"]), ([(30, 1, "U", 26), (40, 2, "U", 31)], 1))
        # --phase tính từ đầu đoạn được chạy, không phải từ đầu file.
        self.ai.seen.clear()
        report = self.run_tool(plain, "--frames", "5:50", "--mode", "every", "--step", 2, "--phase", 1)[2]
        self.assertEqual(self.ai.seen, list(range(6, 50, 2)))
        self.assertEqual((report["frames"]["read"], report["frames"]["processed"], report["frames"]["skipped"]), (45, 22, 23))
        code, printed, report = self.run_tool(plain)
        self.assertEqual((report["score"]["expected_count"], report["score"]["extra"], report["score"]["group"]), (None, None, None))
        self.assertIn("Không có số hạt để chấm", printed)
        score = self.run_tool(plain, "--group", "bang-tai-trong")[2]["score"]  # băng tải trống: kỳ vọng 0 dù không có --count
        self.assertEqual((score["expected_count"], score["extra"], score["correct"]), (0, 3, None))
        for args in (["--frames", "70:90"], ["--frames", "9"], ["--frames", "30:30"], ["--use-clip-settings"],
                     ["--group", "bang-tai-trong", "--count", 2], ["--group", "chin", "--count", -1],
                     ["--group", "chin", "--count", 0], ["--frames", "10:12", "--mode", "realtime", "--phase", 2]):
            self.assertEqual(self.run_tool(plain, *args)[0], 2, args)
        (sidecar,) = write_clip(self.clips, "chin_j", "chin", 36, count_in=1)
        self.assertEqual(self.run_tool(sidecar, "--group", "chin")[0], 2)
        self.assertEqual(self.run_tool(sidecar, "--count", 3)[0], 2)
        self.assertEqual(self.run_tool(sidecar)[0], 0)


class AlignmentTests(ReplayCase):
    def test_greedy_alignment_in_time_order(self):
        self.assertEqual(replay.align_lane([1.0, 2.0, 5.0], [1.2, 3.0, 5.4, 9.0], 0.5), ([(0, 0), (2, 2)], [1], [1, 3]))
        self.assertEqual(replay.align_lane([], [1.0], 0.5), ([], [], [0]))
        self.assertEqual(replay.align_lane([1.0, 1.1], [], 0.5), ([], [0, 1], []))
        # Tham lam: cặp sớm nhất trong khoảng cho phép được ghép trước, dù lệnh sau gần hơn.
        self.assertEqual(replay.align_lane([1.0, 1.4], [1.3], 0.5), ([(0, 0)], [1], []))
        self.assertEqual(replay.align_lane([1.0], [1.6], 0.5), ([], [0], [0]))
        self.assertEqual(replay.align_lane([1.0], [1.6], 0.7), ([(0, 0)], [], []))

    def test_items_are_aligned_per_lane(self):
        items = [
            {"seq": 1, "frame": 30, "seconds": 1.0, "lane": 1, "route": "U"},
            {"seq": 2, "frame": 45, "seconds": 1.5, "lane": 2, "route": "U"},
            {"seq": 3, "frame": 90, "seconds": 3.0, "lane": 1, "route": "X"},
            {"seq": 4, "frame": 99, "seconds": 3.3, "lane": 1, "route": "U"},
        ]
        passages = [{"lane": 1, "seconds": 3.4}, {"lane": 1, "seconds": 1.1}, {"lane": 3, "seconds": 2.0}, {"lane": 2, "seconds": 9.0}]
        result = replay.align_items(items, passages, 0.25)
        self.assertEqual((result["matched"], result["extra"], result["missing"]), (2, 2, 2))
        lane = result["lanes"]["1"]
        self.assertEqual((lane["items"], lane["passages"], lane["matched"], lane["extra"], lane["missing"]), (3, 2, 2, 1, 0))
        self.assertEqual(lane["extra_items"], [{"seq": 3, "frame": 90, "seconds": 3.0, "route": "X"}])
        self.assertEqual(lane["median_difference_seconds"], -0.1)
        self.assertEqual((result["lanes"]["2"]["extra"], result["lanes"]["2"]["missing_passages"]), (1, [9.0]))
        self.assertEqual((result["lanes"]["3"]["items"], result["lanes"]["3"]["missing_passages"]), (0, [2.0]))

    def test_reference_file_end_to_end(self):
        fruits = [(1, 0, "U"), (2, 10, "U"), (1, 40, "U")]
        (sidecar,) = write_clip(self.clips, "chua-chin_a", "chua-chin", 80, fruits, count_in=3)
        digest = sha256_file(sidecar.with_suffix(".avi"))
        # Tham chiếu: hai hạt làn 1 (1,0 và 2,33 giây), không thấy hạt làn 2, thêm một hạt làn 3 mà app bỏ sót.
        passages = [{"lane": 1, "seconds": 1.05}, {"lane": 1, "seconds": 2.30}, {"lane": 3, "seconds": 1.9}]
        reference = self.folder / "tham-chieu.json"
        reference.write_text(json.dumps({"sha256": digest, "passages": passages}), encoding="utf-8")
        code, printed, report = self.run_tool(sidecar, "--reference", reference, "--tolerance", 0.1)
        self.assertEqual(code, 0)
        alignment = report["alignment"]
        self.assertEqual((alignment["tolerance_seconds"], alignment["matched"], alignment["extra"], alignment["missing"]), (0.1, 2, 1, 1))
        self.assertEqual({lane: (row["matched"], row["extra"], row["missing"]) for lane, row in alignment["lanes"].items()},
                         {"1": (2, 0, 0), "2": (0, 1, 0), "3": (0, 0, 1)})
        self.assertEqual((alignment["passages_outside_range"], alignment["range_seconds"]), (0, [0.0, round(79 * PERIOD, 6)]))
        self.assertEqual(alignment["reference"], {"path": str(reference), "sha256": sha256_file(reference)})
        self.assertIn("khớp 2, lệnh thừa 1, lệnh thiếu 1", printed)
        self.assertNotIn("nằm ngoài đoạn đã chạy", printed)
        self.assertIsNone(self.run_tool(sidecar)[2]["alignment"])
        reference.write_text(json.dumps(passages), encoding="utf-8")  # danh sách trần cũng được
        self.assertEqual(self.run_tool(sidecar, "--reference", reference)[2]["alignment"]["matched"], 2)
        reference.write_text(json.dumps({"sha256": "0" * 64, "passages": passages}), encoding="utf-8")
        code, printed, report = self.run_tool(sidecar, "--reference", reference)
        self.assertEqual((code, report), (2, None))
        self.assertIn("clip khác", printed)
        # File tham chiếu sai dạng, sai làn hoặc sai gốc thời gian bị từ chối trước khi khung nào được xử lý.
        self.ai.seen.clear()
        for wrong, message in (([{"lane": "1", "seconds": 1.0}], "phải là danh sách"),
                               ([{"lane": True, "seconds": 1.0}], "phải là danh sách"),
                               ([{"lane": 1, "seconds": float("nan")}], "phải là danh sách"),
                               ([{"lane": 9, "seconds": 1.0}], "chỉ có làn 1 tới 4"),
                               ([{"lane": 0, "seconds": 1.0}], "chỉ có làn 1 tới 4"),
                               ([{"lane": 1, "seconds": 1.0}, {"lane": 2, "seconds": 5.0}], "1 lần đi qua nằm ngoài clip"),
                               ([{"lane": 1, "seconds": -3}], "không cùng gốc thời gian")):
            reference.write_text(json.dumps(wrong), encoding="utf-8")
            code, printed, report = self.run_tool(sidecar, "--reference", reference, "--save-events", self.folder / "anh")
            self.assertEqual((code, report, self.ai.seen), (2, None, []), wrong)
            self.assertIn(message, printed)
            self.assertFalse((self.folder / "anh").exists())
        # Số làn lấy theo cấu hình đang dùng: ba vùng làn thì làn 4 của file tham chiếu là sai.
        reference.write_text(json.dumps([{"lane": 4, "seconds": 1.0}]), encoding="utf-8")
        lanes = [[[i / 4, 0], [(i + 1) / 4, 0], [(i + 1) / 4, 1], [i / 4, 1]] for i in range(3)]
        code, printed, report = self.run_tool(sidecar, "--reference", reference, "--set", f"lanes={json.dumps(lanes)}")
        self.assertEqual(code, 2)
        self.assertIn("chỉ có làn 1 tới 3", printed)

    def test_frame_range_keeps_only_the_passages_inside_the_replayed_stretch(self):
        # 4 hạt qua vạch ở khung 30, 70, 110, 150 của một file 30 khung/giây; tham chiếu có đủ 4 lần đi qua.
        fruits = [(1, 0, "U"), (2, 40, "U"), (3, 80, "U"), (1, 120, "U")]
        plain = self.folder / "plain.avi"
        write_plain_video(plain, 170, fruits, fps=30.0)
        passages = [{"lane": 1, "seconds": 1.0}, {"lane": 2, "seconds": 70 / 30}, {"lane": 3, "seconds": 110 / 30},
                    {"lane": 1, "seconds": 5.0}]
        reference = self.folder / "tham-chieu.json"
        reference.write_text(json.dumps(passages), encoding="utf-8")
        code, printed, report = self.run_tool(plain, "--reference", reference)
        alignment = report["alignment"]
        self.assertEqual((alignment["matched"], alignment["extra"], alignment["missing"]), (4, 0, 0))
        self.assertEqual(alignment["passages_outside_range"], 0)
        # Khung 35 tới 114 là giây 1,167 tới 3,8: hai lần đi qua ở 1,0 và 5,0 giây nằm ngoài, không phải lệnh thiếu.
        code, printed, report = self.run_tool(plain, "--reference", reference, "--frames", "35:115")
        alignment = report["alignment"]
        self.assertEqual(summary(report), [(70, 2, "U", 31), (110, 3, "U", 31)])
        self.assertEqual((alignment["matched"], alignment["extra"], alignment["missing"]), (2, 0, 0))
        self.assertEqual(alignment["passages_outside_range"], 2)
        self.assertEqual(sorted(alignment["lanes"]), ["2", "3"])
        for value, wanted in zip(alignment["range_seconds"], (35 / 30, 114 / 30)):
            self.assertAlmostEqual(value, wanted, places=3)
        self.assertIn("Không so 2 lần hạt đi qua nằm ngoài đoạn đã chạy (1.167–3.800 giây).", printed)
        # Trong đoạn mà app không phát lệnh thì vẫn là thiếu: khung 35 tới 99 dừng trước khi hạt làn 3 qua vạch.
        alignment = self.run_tool(plain, "--reference", reference, "--frames", "35:112", "--mode", "every", "--step", 80)[2]["alignment"]
        self.assertEqual((alignment["matched"], alignment["extra"], alignment["missing"], alignment["passages_outside_range"]),
                         (0, 0, 2, 2))


class SessionTests(ReplayCase):
    FRUITS = {"chua-chin": "U", "chin": "R", "kho": "D"}

    def good_session(self):
        write_clip(self.clips, "bang-tai-trong_1", "bang-tai-trong", 30)
        write_clip(self.clips, "chua-chin_1", "chua-chin", 60, [(1, 0, "U"), (2, 8, "U"), (3, 16, "U")], count_in=3)
        write_clip(self.clips, "chin_1", "chin", 60, [(1, 0, "R"), (3, 8, "R"), (4, 16, "R")], count_in=4, count_out=3,
                   split=35)
        write_clip(self.clips, "kho_1", "kho", 50, [(2, 0, "D"), (2, 12, "D")], count_in=2)
        write_clip(self.clips, "khong-chac_1", "khong-chac", 45, [(4, 0, "X")], count_in=1)
        write_clip(self.clips, "kiem-tra-chin_1", "kiem-tra-chin", 45, [(1, 0, "U")], count_in=1)

    def small_session(self, groups=("chua-chin", "chin", "kho")):
        """Một clip trống và một clip ba hạt đúng nhóm cho mỗi nhóm; trả về file .json của từng clip có hạt."""
        write_clip(self.clips, "bang-tai-trong_1", "bang-tai-trong", 30)
        sidecars = {}
        for group in groups:
            paint = self.FRUITS[group]
            (sidecars[group],) = write_clip(self.clips, f"{group}_1", group, 60,
                                            [(1, 0, paint), (2, 8, paint), (3, 16, paint)], count_in=3)
        return sidecars

    def test_four_output_classifier_counts_other_objects_and_scores_vat_khac_clips(self):
        self.small_session()
        write_clip(self.clips, "vat-khac_1", "vat-khac", 60, [(1, 0, "V"), (2, 8, "V"), (4, 16, "V")], count_in=3)
        self.assertEqual(replay.GROUP_ROUTES["vat-khac"], "V")
        self.assertEqual(replay.GROUP_ROUTES["khong-chac"], None)   # nhóm "không chắc" vẫn không có nhóm kỳ vọng
        # Classifier 4 nhóm: vật khác ra V, được chấm đúng nhóm; nhóm vật khác không bắt buộc phải có clip.
        self.ai = FourGroupAI()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"]), (0, "pass"))
        self.assertEqual(report["provenance"]["classifier_outputs"], 4)
        self.assertIn("Classifier: 4 đầu ra (U, R, D, V).", printed)
        totals = report["totals"]
        self.assertEqual(sorted(totals), ["bang-tai-trong", "chin", "chua-chin", "kho", "vat-khac"])
        self.assertEqual({key: totals["vat-khac"][key] for key in ("expected", "items", "U", "R", "D", "V", "X",
                                                                    "correct", "wrong", "correct_share")},
                         {"expected": 3, "items": 3, "U": 0, "R": 0, "D": 0, "V": 3, "X": 0, "correct": 3, "wrong": 0,
                          "correct_share": 1.0})
        self.assertEqual(totals["kho"]["V"], 0)
        self.assertEqual((report["checks"]["groups"]["value"], report["checks"]["correct"]["value"]), (3, 1.0))
        (clip,) = [clip for clip in report["clips"] if clip["clip"]["name"] == "vat-khac_1"]
        self.assertEqual([item["route"] for item in clip["items"]], ["V", "V", "V"])
        self.assertEqual({len(item["probabilities"]) for item in clip["items"]}, {4})
        self.assertIn("Lệnh ITEM: 3 (U 0, R 0, D 0, V 3, X 0).", printed)
        # clip, nhóm, khung, bỏ, số hạt, lệnh, lệch, U, R, D, V, X, đúng, sai, đúng %, ít quan sát
        self.assertRegex(printed, r"vat-khac_1\s+vat-khac\s+60\s+0\s+3\s+3\s+0\s+0\s+0\s+0\s+3\s+0\s+3\s+0\s+100\.0\s+0\n")
        # Cùng buổi quay với AI 5 màu (không có nhóm V): vật khác thành D, nhóm vật khác sai hết, buổi quay không đạt.
        self.ai = FakeAI()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"]), (1, "fail"))
        vat = report["totals"]["vat-khac"]
        self.assertEqual((vat["D"], vat["V"], vat["correct"], vat["wrong"], vat["correct_share"]), (3, 0, 0, 3, 0.0))
        self.assertFalse(report["checks"]["correct_per_group"]["ok"])

    def test_session_table_totals_and_passing_verdict(self):
        self.good_session()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["kind"], report["verdict"], report["sealed_test"]), (0, "session", "pass", False))
        self.assertEqual([clip["clip"]["name"] for clip in report["clips"]],
                         ["bang-tai-trong_1", "chin_1", "chua-chin_1", "kho_1", "khong-chac_1"])
        self.assertEqual(report["skipped"], [{"clip": "kiem-tra-chin_1", "reason": "clip KIỂM TRA niêm phong"}])
        self.assertEqual(report["refused"], [])
        self.assertEqual(len(self.ai.seen), 30 + 60 + 60 + 50 + 45)  # không khung nào của clip kiểm tra được đọc
        totals = report["totals"]
        self.assertEqual(sorted(totals), ["bang-tai-trong", "chin", "chua-chin", "kho", "khong-chac"])
        self.assertEqual(totals["chin"], {"clips": 1, "expected": 3, "items": 3, "U": 0, "R": 3, "D": 0, "V": 0, "X": 0, "extra": 0,
                                          "missing": 0, "few_observations": 0, "correct": 3, "correct_capped": 3, "wrong": 0,
                                          "correct_share": 1.0, "alignment": None})
        self.assertEqual((totals["khong-chac"]["X"], totals["khong-chac"]["correct"], totals["khong-chac"]["correct_share"]), (1, None, None))
        self.assertEqual((totals["bang-tai-trong"]["items"], totals["bang-tai-trong"]["expected"]), (0, 0))
        checks = report["checks"]
        self.assertEqual({name: entry["ok"] for name, entry in checks.items()},
                         dict.fromkeys(("empty_belt", "count", "groups", "correct", "correct_per_group", "uncertain",
                                        "clips_readable"), True))
        # Hạt "không chắc" không tính vào tỉ lệ đúng nhóm và tỉ lệ chưa chắc: mẫu số là 3 + 3 + 2 hạt.
        self.assertEqual((checks["correct"]["value"], checks["uncertain"]["value"], checks["count"]["value"]), (1.0, 0.0, 0))
        self.assertEqual((checks["groups"]["value"], checks["groups"]["missing"]), (3, []))
        self.assertEqual(report["thresholds"], {"max_empty_items": 0, "min_empty_seconds": 0.5, "max_count_error": 0,
                                                "min_correct": 0.9, "min_correct_group": 0.85, "max_uncertain": 0.15})
        self.assertEqual(set(report["provenance"]["clip_sha256"]), {clip["clip"]["name"] for clip in report["clips"]})
        self.assertEqual(len(report["provenance"]["clip_sha256"]["chin_1"]), 2)
        self.assertIn("KẾT LUẬN: ĐẠT", printed)
        self.assertAlmostEqual(report["empty_belt_seconds"], 29 * PERIOD, places=3)
        self.assertEqual(checks["empty_belt"]["seconds"], report["empty_belt_seconds"])
        self.assertIn("(đã xem 1.0 giây băng tải trống, cần ít nhất 0.5 giây)", printed)
        self.assertIn("Bỏ qua kiem-tra-chin_1: clip KIỂM TRA niêm phong", printed)
        self.assertIn("Không có --reference", printed)
        # clip, nhóm, khung, bỏ, số hạt, lệnh, lệch, U, R, D, X, đúng, sai, đúng %, ít quan sát
        self.assertRegex(printed, r"chin_1\s+chin\s+60\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+0\s+3\s+0\s+100\.0\s+0\n")
        self.assertRegex(printed, r"TỔNG 1 clip\s+kho\s+-\s+-\s+2\s+2\s+0\s+0\s+0\s+2\s+0\s+0\s+2\s+0\s+100\.0\s+0\n")
        self.assertNotIn("lệnh thừa", printed)

    def test_default_empty_belt_time_is_the_five_minutes_of_the_plan(self):
        self.small_session()
        # Mặc định cần 300 giây băng tải trống; một giây không đủ để nói "không có lệnh ma".
        code, printed, report = self.run_tool(self.clips)
        check = report["checks"]["empty_belt"]
        self.assertEqual((code, report["verdict"], check["ok"], check["value"], check["min_seconds"]), (1, "incomplete", None, 0, 300.0))
        self.assertEqual(report["thresholds"]["min_empty_seconds"], 300.0)
        self.assertEqual({name for name, entry in report["checks"].items() if entry["ok"] is not True}, {"empty_belt"})
        self.assertIn("[chưa đo  ] Băng tải trống", printed)
        self.assertIn("(đã xem 1.0 giây băng tải trống, cần ít nhất 300 giây)", printed)
        self.assertIn("KẾT LUẬN: CHƯA ĐỦ DỮ LIỆU", printed)
        # Hai clip trống cộng lại: 29 + 44 khung = 2,43 giây.
        write_clip(self.clips, "bang-tai-trong_2", "bang-tai-trong", 45)
        code, printed, report = self.run_session("--min-empty-seconds", 2.4)
        self.assertEqual((code, report["verdict"]), (0, "pass"))
        self.assertAlmostEqual(report["checks"]["empty_belt"]["seconds"], 73 * PERIOD, places=3)
        self.assertEqual(self.run_session("--min-empty-seconds", 2.5)[2]["verdict"], "incomplete")
        # Có lệnh ma thì không đạt, dù thời gian đã xem còn ngắn.
        write_clip(self.clips, "bang-tai-trong_3", "bang-tai-trong", 45, [(3, 0, "D")])
        report = self.run_tool(self.clips)[2]
        self.assertEqual((report["verdict"], report["checks"]["empty_belt"]["ok"], report["checks"]["empty_belt"]["value"]),
                         ("fail", False, 1))

    def test_every_fruit_group_must_be_present(self):
        self.small_session(("chin",))
        code, printed, report = self.run_session()
        check = report["checks"]["groups"]
        self.assertEqual((code, report["verdict"]), (1, "incomplete"))
        self.assertEqual((check["ok"], check["value"], check["threshold"], check["missing"]), (None, 1, 3, ["chua-chin", "kho"]))
        self.assertEqual({name for name, entry in report["checks"].items() if entry["ok"] is not True}, {"groups"})
        self.assertIn("(thiếu nhóm: chua-chin, kho)", printed)
        self.assertIn("KẾT LUẬN: CHƯA ĐỦ DỮ LIỆU", printed)
        # Clip "không chắc" không thay cho một nhóm.
        write_clip(self.clips, "chua-chin_1", "chua-chin", 45, [(1, 0, "U")], count_in=1)
        write_clip(self.clips, "khong-chac_1", "khong-chac", 45, [(4, 0, "D")], count_in=1)
        report = self.run_session()[2]
        self.assertEqual((report["verdict"], report["checks"]["groups"]["missing"]), ("incomplete", ["kho"]))
        write_clip(self.clips, "kho_1", "kho", 45, [(2, 0, "D")], count_in=1)
        self.assertEqual(self.run_session()[2]["verdict"], "pass")

    def test_clip_with_a_missing_file_is_listed_and_fails_the_session(self):
        sidecars = self.small_session()
        self.assertEqual(self.run_session()[0], 0)
        # Mất file hình của nhóm khô: clip phải hiện trong danh sách không chạy được, không được lặng lẽ biến mất.
        video = sidecars["kho"].with_suffix(".avi")
        hidden = self.folder / "kho_1.avi"
        video.rename(hidden)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["checks"]["clips_readable"]["ok"]), (1, "fail", False))
        self.assertEqual([clip["clip"]["name"] for clip in report["clips"]], ["bang-tai-trong_1", "chin_1", "chua-chin_1"])
        self.assertEqual([entry["clip"] for entry in report["refused"]], ["kho_1"])
        self.assertIn("KHÔNG CHẠY ĐƯỢC kho_1: Thiếu file kho_1.avi", printed)
        self.assertEqual(report["checks"]["groups"]["missing"], ["kho"])
        # Mất file .json: file hình còn đó nhưng không còn nhóm và số hạt.
        hidden.rename(video)
        sidecars["kho"].rename(self.folder / "kho_1.json")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"]), (1, "fail"))
        self.assertEqual(report["refused"], [{"clip": "kho_1", "reason": "Thiếu file kho_1.json của kho_1.avi: không biết nhóm và số hạt"}])
        self.assertIn("KHÔNG CHẠY ĐƯỢC kho_1", printed)
        # File .json hỏng cũng vậy.
        sidecars["kho"].write_text("{", encoding="utf-8")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["kho_1"]))
        self.assertIn("Không đọc được kho_1.json", report["refused"][0]["reason"])

    def test_clips_whose_truth_cannot_be_trusted_are_refused_in_a_session(self):
        sidecars = self.small_session()
        # Clip bị cắt giữa chừng (camera treo): công cụ ghi hình đã báo video không còn đủ số hạt đã thả.
        fruits = [(2, 0, "R"), (3, 8, "R"), (4, 16, "R")]
        cut = write_clip(self.clips, "chin_0", "chin", 60, fruits, count_in=3, end="camera_stalled")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["chin_0"]))
        self.assertIn("bị cắt giữa chừng (kết thúc vì 'camera_stalled', camera treo;", report["refused"][0]["reason"])
        self.assertEqual((report["checks"]["clips_readable"]["ok"], len(self.ai.seen)), (False, 30 + 3 * 60))
        self.assertEqual(report["totals"]["chin"]["clips"], 1)
        # Người ghi bấm CLIP HỎNG – BỎ cho clip đó rồi ghi lại nhóm (chin_1): clip hỏng được bỏ qua, buổi quay đạt.
        owner_marks(cut, "discard", reason="camera treo, đã ghi lại")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["refused"]), (0, "pass", []))
        self.assertEqual(report["skipped"], [{"clip": "chin_0", "reason": "người ghi đã đánh dấu clip này là HỎNG "
                                                                          "(usable = false, lý do: camera treo, đã ghi lại)"}])
        # Số hạt bằng 0 trên clip có hạt: không có gì để chấm, nhóm đó coi như chưa có.
        update_summary(sidecars["kho"], count_in=0)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["kho_1"]))
        update_summary(sidecars["kho"], count_in=3)
        # Nhóm sai kiểu trong .json là một clip bị từ chối, không làm sập cả buổi.
        update_summary(sidecars["chua-chin"], group=5)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["chua-chin_1"]))
        update_summary(sidecars["chua-chin"], group="chua-chin")
        # Cùng một file hình chép thành hai clip: chỉ được tính một lần.
        for suffix in (".avi", ".csv"):
            shutil.copy(sidecars["chin"].with_suffix(suffix), self.clips / f"chin_2{suffix}")
        info = json.loads(sidecars["chin"].read_text(encoding="utf-8"))
        (self.clips / "chin_2.json").write_text(json.dumps(dict(info, clip="chin_2", file="chin_2.avi")), encoding="utf-8")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["chin_2"]))
        self.assertIn("trùng nội dung với clip chin_1", report["refused"][0]["reason"])
        self.assertEqual(report["totals"]["chin"]["expected"], 3)
        for suffix in (".avi", ".csv", ".json"):
            (self.clips / f"chin_2{suffix}").unlink()
        self.assertEqual(self.run_session()[2]["verdict"], "pass")

    def test_flagged_and_spoiled_clips_follow_the_owners_decision_in_a_session(self):
        self.small_session()
        fruits = [(4, 0, "R"), (1, 8, "R"), (2, 16, "R")]  # hình khác với chin_1: hai clip trùng hình bị từ chối
        stamps = [50.0 + index * PERIOD + (0.5 if index >= 50 else 0.0) for index in range(60)]  # camera đứng nửa giây
        # Clip chín thứ hai mất khung và người ghi chưa quyết định gì: clip không được chạy, buổi quay không đạt.
        left = write_clip(self.clips, "chin_2", "chin", 60, fruits, count_in=3, stamps=stamps, owner="left")
        self.ai.seen.clear()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]], report["flagged_clips"]),
                         (1, "fail", ["chin_2"], []))
        self.assertIn("mang dấu CẦN SỬA", report["refused"][0]["reason"])
        self.assertIn("KHÔNG CHẠY ĐƯỢC chin_2: Clip chin_2 mang dấu CẦN SỬA", printed)
        self.assertEqual((report["totals"]["chin"]["clips"], len(self.ai.seen)), (1, 30 + 3 * 60))
        # Người ghi chọn "Vẫn dùng, lưu số": clip được chạy và được tính, và được nêu tên để người đọc xem cảnh báo.
        # Băng tải trống bị cắt (camera mất hình) cũng được chạy và được nêu tên; thời gian của nó được tính.
        owner_marks(left, "count", 3)
        write_clip(self.clips, "bang-tai-trong_2", "bang-tai-trong", 40, end="camera_error")
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["refused"], report["skipped"]), (0, "pass", [], []))
        self.assertEqual(report["flagged_clips"], ["bang-tai-trong_2", "chin_2"])
        self.assertEqual((report["totals"]["chin"]["clips"], report["totals"]["chin"]["expected"], report["totals"]["chin"]["R"]),
                         (2, 6, 6))
        kept = next(clip["clip"] for clip in report["clips"] if clip["clip"]["name"] == "chin_2")
        self.assertEqual((kept["flagged"], kept["kept_flagged"], kept["warnings"]), (True, True, read_summary(left[0])["warnings"]))
        self.assertIn("CÓ CẢNH BÁO LÚC QUAY chin_2: clip vẫn được chạy", printed)
        self.assertIn("CÓ CẢNH BÁO LÚC QUAY bang-tai-trong_2: clip vẫn được chạy", printed)
        self.assertIn(f"CẢNH BÁO lúc quay: {kept['warnings'][0]}", printed)
        self.assertAlmostEqual(report["empty_belt_seconds"], (29 + 39) * PERIOD, places=3)
        # CLIP HỎNG – BỎ: clip được bỏ qua kèm lý do của người ghi, không file nào của nó được mở, buổi quay vẫn đạt.
        # Clip băng tải trống bị bỏ thì thời gian của nó cũng không được tính.
        spoiled = write_clip(self.clips, "kho_2", "kho", 60, [(1, 0, "D"), (2, 8, "D"), (3, 16, "D")], count_in=4,
                             split=30, owner="discard", reason="hạt rơi ra ngoài")
        spoiled += write_clip(self.clips, "bang-tai-trong_3", "bang-tai-trong", 90, owner="discard", reason="ảnh đen")
        for path in spoiled:
            path.with_suffix(".avi").unlink()
        self.ai.seen.clear()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["refused"]), (0, "pass", []))
        self.assertEqual(report["skipped"], [
            {"clip": "bang-tai-trong_3", "reason": "người ghi đã đánh dấu clip này là HỎNG (usable = false, lý do: ảnh đen)"},
            {"clip": "kho_2", "reason": "người ghi đã đánh dấu clip này là HỎNG (usable = false, lý do: hạt rơi ra ngoài)"}])
        self.assertIn("Bỏ qua kho_2: người ghi đã đánh dấu clip này là HỎNG", printed)
        self.assertEqual((report["totals"]["kho"]["clips"], report["totals"]["kho"]["expected"]), (1, 3))
        self.assertEqual(len(self.ai.seen), 30 + 40 + 4 * 60)
        self.assertNotIn("kho_2", report["provenance"]["clip_sha256"])
        self.assertAlmostEqual(report["empty_belt_seconds"], (29 + 39) * PERIOD, places=3)

    def test_sealed_clips_stay_untouched_in_a_normal_session_whatever_their_sidecar_says(self):
        self.small_session()
        fruits = [(1, 0, "R"), (2, 8, "R"), (3, 16, "R")]
        (sealed,) = write_clip(self.clips, "kiem-tra-chin_20261008-101500", "kiem-tra-chin", 60, fruits, count_in=3)
        normal_frames = 30 + 3 * 60
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], len(self.ai.seen)), (0, "pass", normal_frames))
        self.assertEqual(report["skipped"], [{"clip": "kiem-tra-chin_20261008-101500", "reason": "clip KIỂM TRA niêm phong"}])
        # Nhóm trong .json bị sửa thành "chin": clip không được chạy như một clip thường, và buổi quay không đạt.
        update_summary(sealed, group="chin", group_label="Chín")
        for args in ([], ["--sealed-test"]):
            self.ai.seen.clear()
            code, printed, report = self.run_session(*args)
            self.assertEqual([entry["clip"] for entry in report["refused"]], ["kiem-tra-chin_20261008-101500"], args)
            self.assertIn("không khớp nhau về clip KIỂM TRA", report["refused"][0]["reason"])
            self.assertNotIn("kiem-tra-chin_20261008-101500", [clip["clip"]["name"] for clip in report["clips"]])
            self.assertEqual((code, report["verdict"]), (1, "fail"))
        self.assertEqual(report["totals"].get("chin"), None)  # lần chạy niêm phong: không clip thường nào được chạy
        self.assertEqual(len(self.ai.seen), 30)
        # Mất file .json: tên file vẫn đủ để lần chạy thường bỏ qua nó, và lần chạy niêm phong báo thiếu.
        sealed.unlink()
        self.ai.seen.clear()
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["refused"], len(self.ai.seen)), (0, "pass", [], normal_frames))
        self.assertEqual(report["skipped"], [{"clip": "kiem-tra-chin_20261008-101500", "reason": "clip KIỂM TRA niêm phong"}])
        report = self.run_session("--sealed-test")[2]
        self.assertEqual([entry["clip"] for entry in report["refused"]], ["kiem-tra-chin_20261008-101500"])
        self.assertIn("Thiếu file kiem-tra-chin_20261008-101500.json", report["refused"][0]["reason"])

    def test_session_reference_is_a_folder_with_one_file_per_clip(self):
        self.small_session()
        references = self.folder / "tham-chieu"
        references.mkdir()
        right = [{"lane": 1, "seconds": 1.0}, {"lane": 2, "seconds": 38 / 30}, {"lane": 3, "seconds": 46 / 30}]
        (references / "chin_1.json").write_text(json.dumps(right), encoding="utf-8")
        code, printed, report = self.run_session("--reference", references)
        found = {clip["clip"]["name"]: clip["alignment"] for clip in report["clips"]}
        self.assertEqual((found["chin_1"]["matched"], found["chin_1"]["extra"], found["chin_1"]["missing"]), (3, 0, 0))
        self.assertEqual((found["kho_1"], found["bang-tai-trong_1"]), (None, None))
        self.assertEqual(printed.count("Không có file tham chiếu cho clip này."), 3)
        # Clip có hạt mà chưa có file tham chiếu: chuỗi lệnh từng làn chưa được kiểm, chưa kết luận được.
        check = report["checks"]["lane_sequence"]
        self.assertEqual((code, report["verdict"]), (1, "incomplete"))
        self.assertEqual((check["ok"], check["value"], check["threshold"], check["without_reference"]),
                         (None, 0, 0, ["chua-chin_1", "kho_1"]))
        self.assertIn("(chưa có file tham chiếu: chua-chin_1, kho_1)", printed)
        self.assertEqual(report["totals"]["chin"]["alignment"], {"clips": 1, "matched": 3, "extra": 0, "missing": 0})
        self.assertIsNone(report["totals"]["kho"]["alignment"])
        for name in ("chua-chin_1", "kho_1"):
            (references / f"{name}.json").write_text(json.dumps(right), encoding="utf-8")
        code, printed, report = self.run_session("--reference", references)
        self.assertEqual((code, report["verdict"], report["checks"]["lane_sequence"]["ok"]), (0, "pass", True))
        self.assertNotIn("Không có --reference", printed)
        # clip … ít quan sát, khớp, lệnh thừa, lệnh thiếu
        self.assertRegex(printed, r"chin_1\s+chin\s+60\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+0\s+3\s+0\s+100\.0\s+0\s+3\s+0\s+0\n")
        self.assertRegex(printed, r"bang-tai-trong_1\s+bang-tai-trong\s+30\s+0\s+0\s+0\s+0\s+0\s+0\s+0\s+0\s+0\s+-\s+-\s+-\s+0\s+-\s+-\s+-\n")
        self.assertEqual(self.run_session("--reference", references / "chin_1.json")[0], 2)

    def test_missed_fruit_hidden_by_a_phantom_item_fails_once_a_reference_is_given(self):
        sidecars = self.small_session(("chua-chin", "kho"))
        # Hạt làn 1 chỉ hiện ra sau vạch (không bao giờ có lệnh); một vật ở làn 4 sinh lệnh ma: vẫn đủ 3 lệnh cho 3 hạt.
        write_clip(self.clips, "chin_1", "chin", 80, [(1, 0, "R", 31), (2, 8, "R"), (3, 16, "R"), (4, 30, "R")], count_in=3)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["checks"]["count"]["ok"]), (0, "pass", True))
        self.assertNotIn("lane_sequence", report["checks"])
        self.assertIn("một hạt bị sót và một lệnh ma trong cùng clip sẽ không lộ ra", printed)
        references = self.folder / "tham-chieu"
        references.mkdir()
        right = [{"lane": 1, "seconds": 1.0}, {"lane": 2, "seconds": 38 / 30}, {"lane": 3, "seconds": 46 / 30}]
        for name in ("chua-chin_1", "kho_1", "chin_1"):
            (references / f"{name}.json").write_text(json.dumps(right), encoding="utf-8")
        code, printed, report = self.run_session("--reference", references)
        chin = next(clip for clip in report["clips"] if clip["clip"]["name"] == "chin_1")
        self.assertEqual((chin["score"]["extra"], chin["score"]["missing"]), (0, 0))
        self.assertEqual((chin["alignment"]["matched"], chin["alignment"]["extra"], chin["alignment"]["missing"]), (2, 1, 1))
        check = report["checks"]["lane_sequence"]
        self.assertEqual((code, report["verdict"], check["ok"], check["value"], check["without_reference"]), (1, "fail", False, 2, []))
        self.assertEqual(report["checks"]["count"]["ok"], True)
        self.assertRegex(printed, r"chin_1\s+chin\s+80\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+0\s+3\s+0\s+100\.0\s+0\s+2\s+1\s+1\n")
        self.assertRegex(printed, r"TỔNG 1 clip\s+chin\s+.*\s+2\s+1\s+1\n")
        self.assertIn("[KHÔNG ĐẠT] Lệnh thừa và thiếu so với file tham chiếu trên các clip có hạt, cho phép tối đa 0: đo được 2", printed)

    def test_each_clip_of_a_session_runs_with_its_own_stored_settings(self):
        low = {"lanes": None, "trigger_fraction": 0.5, "direction": "down"}
        high = {"lanes": None, "trigger_fraction": 0.8, "direction": "down"}
        write_clip(self.clips, "bang-tai-trong_1", "bang-tai-trong", 30, app_settings=high)
        write_clip(self.clips, "chua-chin_1", "chua-chin", 45, [(1, 0, "U")], count_in=1, app_settings=high)
        write_clip(self.clips, "chin_1", "chin", 45, [(1, 0, "R")], count_in=1, app_settings=low)
        write_clip(self.clips, "kho_1", "kho", 45, [(1, 0, "D")], count_in=1, app_settings=high)
        code, printed, report = self.run_session()
        found = {clip["clip"]["name"]: clip for clip in report["clips"]}
        self.assertEqual([summary(found[name]) for name in ("chin_1", "kho_1")], [[(30, 1, "R", 31)], [(30, 1, "D", 31)]])
        self.assertEqual({clip["settings"]["trigger_fraction"] for clip in report["clips"]}, {0.8})
        # Vạch của clip chín nằm ở y=240: hạt qua vạch ở tuổi 18 thay vì 30.
        code, printed, report = self.run_session("--use-clip-settings")
        found = {clip["clip"]["name"]: clip for clip in report["clips"]}
        self.assertEqual([summary(found[name]) for name in ("chin_1", "kho_1")], [[(18, 1, "R", 19)], [(30, 1, "D", 31)]])
        self.assertEqual((found["chin_1"]["settings"]["trigger_fraction"], found["kho_1"]["settings"]["trigger_fraction"]), (0.5, 0.8))
        self.assertEqual(found["chin_1"]["settings_sources"][1], "clip app_settings: trigger_fraction, direction")
        self.assertEqual((code, report["verdict"]), (0, "pass"))
        # --set vẫn đứng trên cấu hình của từng clip.
        report = self.run_session("--use-clip-settings", "--set", "trigger_fraction=0.7")[2]
        self.assertEqual({clip["settings"]["trigger_fraction"] for clip in report["clips"]}, {0.7})
        # Clip không lưu cấu hình thì bị từ chối, không chạy bằng cấu hình mặc định.
        write_clip(self.clips, "kho_2", "kho", 45, [(3, 0, "D")], count_in=1)
        code, printed, report = self.run_session("--use-clip-settings")
        self.assertEqual((code, [entry["clip"] for entry in report["refused"]]), (1, ["kho_2"]))
        self.assertIn("không có app_settings", report["refused"][0]["reason"])

    def test_sealed_evaluation_replays_only_test_and_empty_clips(self):
        self.good_session()
        code, printed, report = self.run_session("--sealed-test")
        self.assertEqual([clip["clip"]["name"] for clip in report["clips"]], ["bang-tai-trong_1", "kiem-tra-chin_1"])
        self.assertEqual(len(report["skipped"]), 4)
        self.assertIn("NIÊM PHONG", printed)
        # Clip kiểm tra chín chứa một hạt bị đọc là chưa chín: 0/1 đúng nhóm.
        self.assertEqual((code, report["verdict"], report["totals"]["chin"]["correct_share"]), (1, "fail", 0.0))
        self.assertEqual((report["checks"]["count"]["ok"], report["checks"]["correct"]["ok"]), (True, False))
        self.assertEqual(report["checks"]["groups"]["missing"], ["chua-chin", "kho"])

    def test_failing_session_and_threshold_parameters(self):
        write_clip(self.clips, "bang-tai-trong_1", "bang-tai-trong", 45, [(3, 0, "D")])
        write_clip(self.clips, "chin_1", "chin", 70, [(1, 0, "R"), (2, 8, "R"), (3, 16, "U"), (4, 24, "X")], count_in=5)
        write_clip(self.clips, "kho_1", "kho", 45, [(1, 0, "D")], count_in=1)
        write_clip(self.clips, "chua-chin_1", "chua-chin", 45, [(1, 0, "X")], count_in=1)
        code, printed, report = self.run_session()
        checks = report["checks"]
        self.assertEqual((code, report["verdict"]), (1, "fail"))
        self.assertEqual({name: entry["ok"] for name, entry in checks.items()},
                         {"empty_belt": False, "count": False, "groups": True, "correct": False, "correct_per_group": False,
                          "uncertain": False, "clips_readable": True})
        self.assertEqual((checks["empty_belt"]["value"], checks["count"]["value"]), (1, 1))
        # 7 hạt: 2 + 1 + 0 đúng nhóm; nhóm thấp nhất 0/1; 2 hạt chưa chắc.
        self.assertEqual((checks["correct"]["value"], checks["correct_per_group"]["value"], checks["uncertain"]["value"]),
                         (round(3 / 7, 4), 0.0, round(2 / 7, 4)))
        self.assertEqual((report["totals"]["chin"]["missing"], report["totals"]["chin"]["wrong"]), (1, 1))
        self.assertIn("KẾT LUẬN: KHÔNG ĐẠT", printed)
        self.assertRegex(printed, r"chin_1\s+chin\s+70\s+0\s+5\s+4\s+-1\s+1\s+2\s+0\s+0\s+1\s+2\s+1\s+40\.0\s+0\n")
        self.assertRegex(printed, r"bang-tai-trong_1\s+bang-tai-trong\s+45\s+0\s+0\s+1\s+\+1\s+")
        code, printed, report = self.run_session("--max-empty-items", 1, "--max-count-error", 1, "--min-correct", 0.4,
                                                 "--min-correct-group", 0, "--max-uncertain", 0.3)
        self.assertEqual((code, report["verdict"], report["thresholds"]["max_uncertain"]), (0, "pass", 0.3))

    def test_missing_evidence_or_unreadable_clips_never_give_a_pass(self):
        (sidecar,) = write_clip(self.clips, "chin_1", "chin", 45, [(1, 0, "R")], count_in=1)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], report["checks"]["empty_belt"]["ok"]), (1, "incomplete", None))
        self.assertEqual(report["checks"]["empty_belt"]["seconds"], 0)
        self.assertIn("KẾT LUẬN: CHƯA ĐỦ DỮ LIỆU", printed)
        write_clip(self.clips, "bang-tai-trong_1", "bang-tai-trong", 30)
        write_clip(self.clips, "chua-chin_1", "chua-chin", 45, [(1, 0, "U")], count_in=1)
        (broken,) = write_clip(self.clips, "kho_1", "kho", 45, [(1, 0, "D")], count_in=1)
        update_summary(broken, status="recording")
        code, printed, report = self.run_session(out=self.clips)  # báo cáo nằm lẫn với clip cũng không sao
        self.assertEqual((code, report["verdict"], report["checks"]["clips_readable"]["ok"]), (1, "fail", False))
        self.assertEqual([entry["clip"] for entry in report["refused"]], ["kho_1"])
        self.assertIn("KHÔNG CHẠY ĐƯỢC kho_1", printed)
        update_summary(broken, status="complete")
        # Báo cáo của lần chạy trước đang nằm trong thư mục clip: nó không phải là một clip, cũng không phải clip hỏng.
        self.assertEqual(len(list(self.clips.glob("replay_*.json"))), 1)
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], len(report["clips"]), report["refused"]), (0, "pass", 4, []))
        self.assertEqual(self.run_tool(self.folder / "reports")[0], 2)  # thư mục không có clip nào
        self.assertEqual(self.run_session("--frames", "0:5")[0], 2)

    def test_verdict_rules_on_hand_made_scores(self):
        def clip(group, expected, routes, seconds=60.0, alignment=None, name="clip"):
            items = [{"route": route, "lane": 1, "observations": 5} for route in routes]
            return {"clip": {"name": name, "seconds": seconds}, "alignment": alignment,
                    "score": replay.score_items(items, group, expected, 3)}

        limits = {"max_empty_items": 0, "min_empty_seconds": 60, "max_count_error": 0, "min_correct": 0.9,
                  "min_correct_group": 0.85, "max_uncertain": 0.15}
        session = [clip("bang-tai-trong", 0, ""), clip("chin", 10, "RRRRRRRRRU"), clip("chin", 10, "RRRRRRRRRR"),
                   clip("kho", 10, "DDDDDDDDDX"), clip("chua-chin", 10, "UUUUUUUUUU")]
        result = replay.session_verdict(session, [], limits)
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual((result["checks"]["correct"]["value"], result["checks"]["correct_per_group"]["value"],
                          result["checks"]["uncertain"]["value"]), (0.95, 0.9, 0.025))
        self.assertEqual(result["totals"]["chin"]["clips"], 2)
        self.assertNotIn("lane_sequence", result["checks"])
        # Thiếu một nhóm, hoặc băng tải trống chưa được xem đủ lâu, thì chưa kết luận được.
        self.assertEqual(replay.session_verdict(session[:4], [], limits)["verdict"], "incomplete")
        short = [clip("bang-tai-trong", 0, "", seconds=59.9), *session[1:]]
        self.assertEqual((replay.session_verdict(short, [], limits)["verdict"],
                          replay.session_verdict(short, [], limits)["checks"]["empty_belt"]["ok"]), ("incomplete", None))
        self.assertEqual(replay.session_verdict([*short, clip("bang-tai-trong", 0, "", seconds=0.1)], [], limits)["verdict"], "pass")
        # Thừa một lệnh ở clip này và thiếu một lệnh ở clip kia không được triệt tiêu nhau.
        uneven = [clip("bang-tai-trong", 0, ""), clip("chin", 2, "RRR"), clip("chin", 2, "R")]
        result = replay.session_verdict(uneven, [], limits)
        self.assertEqual((result["checks"]["count"]["ok"], result["checks"]["count"]["value"]), (False, 1))
        self.assertEqual((result["totals"]["chin"]["extra"], result["totals"]["chin"]["missing"]), (1, 1))
        self.assertEqual(replay.difference_text(result["totals"]["chin"]), "+1/-1")
        # Một nhóm dưới 85% làm hỏng kết luận dù tổng vẫn trên 90%.
        weak = [clip("bang-tai-trong", 0, ""), clip("chin", 40, "R" * 40), clip("kho", 10, "DDDDDDDDRR")]
        result = replay.session_verdict(weak, [], limits)
        self.assertEqual((result["checks"]["correct"]["ok"], result["checks"]["correct_per_group"]["ok"], result["verdict"]),
                         (True, False, "fail"))
        # Ngưỡng "chưa chắc" là nhỏ hơn hẳn: đúng 15% thì không đạt.
        edge = [clip("bang-tai-trong", 0, ""), clip("chin", 20, "R" * 17 + "XXX")]
        self.assertFalse(replay.session_verdict(edge, [], dict(limits, min_correct=0.5, min_correct_group=0.5))["checks"]["uncertain"]["ok"])
        self.assertEqual(replay.session_verdict([clip("bang-tai-trong", 0, "")], [], limits)["verdict"], "incomplete")
        # Nới ngưỡng số lệnh không được làm lệnh thừa thành hạt xếp đúng: 4 lệnh R cho 3 hạt, rồi 1 đúng trong 3 hạt
        # là nhiều nhất (3 + 1) / 6 hạt đúng, không phải 5 / 6.
        loose = dict(limits, max_count_error=1, min_correct=0.8, min_correct_group=0.8)
        inflated = [clip("bang-tai-trong", 0, ""), clip("chin", 3, "RRRR"), clip("chin", 3, "RUU"),
                    clip("kho", 3, "DDD"), clip("chua-chin", 3, "UUU")]
        result = replay.session_verdict(inflated, [], loose)
        self.assertEqual((result["totals"]["chin"]["correct"], result["totals"]["chin"]["correct_capped"],
                          result["totals"]["chin"]["correct_share"]), (5, 4, round(4 / 6, 4)))
        self.assertEqual((result["checks"]["count"]["ok"], result["checks"]["correct_per_group"]["ok"], result["verdict"]),
                         (True, False, "fail"))
        self.assertEqual(result["checks"]["correct"]["value"], round(10 / 12, 4))
        # Có file tham chiếu: mọi clip có hạt phải khớp từng làn, và clip nào cũng phải có file.
        exact = {"matched": 10, "extra": 0, "missing": 0}
        checked = [clip(row["score"]["group"], row["score"]["expected_count"], "", alignment=exact) for row in session]
        for row, original in zip(checked, session):
            row["score"] = original["score"]
        checked[0]["alignment"] = None  # clip trống không cần file tham chiếu
        result = replay.session_verdict(checked, [], limits, True)
        self.assertEqual((result["verdict"], result["checks"]["lane_sequence"]["ok"], result["checks"]["lane_sequence"]["value"]),
                         ("pass", True, 0))
        checked[2]["alignment"] = {"matched": 9, "extra": 1, "missing": 1}
        result = replay.session_verdict(checked, [], limits, True)
        self.assertEqual((result["verdict"], result["checks"]["lane_sequence"]["ok"], result["checks"]["lane_sequence"]["value"]),
                         ("fail", False, 2))
        checked[2]["alignment"] = None
        checked[2]["clip"]["name"] = "chin_2"
        result = replay.session_verdict(checked, [], limits, True)
        self.assertEqual((result["verdict"], result["checks"]["lane_sequence"]["ok"], result["checks"]["lane_sequence"]["without_reference"]),
                         ("incomplete", None, ["chin_2"]))
        self.assertEqual(replay.session_verdict(session, [{"clip": "x", "reason": "y"}], limits)["verdict"], "fail")


class WindowCamera:
    """Camera giả cho cửa sổ ghi hình thật: chạy mãi như một camera; khi một clip đang mở thì đưa các khung của kịch
    bản, rồi mất hình (`lose`) hoặc đứng chờ khung kế cho tới khi test đã bấm DỪNG GHI.

    Đồng hồ ảo chỉ chạy theo các khung của kịch bản, nên giờ trong clip không phụ thuộc máy nhanh hay chậm.
    Camera giả đưa khung nhanh hơn nhiều so với nhịp cửa sổ lấy hình xem trước, nên nó chờ cửa sổ ở khung cuối của
    kịch bản (xem `shown`): với camera thật cửa sổ thấy gần như mọi khung, và những gì nó thấy lúc đang ghi (ví dụ
    camera đã ngừng đưa hình quá 200 ms) được ghi vào live_alarms của clip.
    """

    def __init__(self, clock):
        self.clock, self.window, self.script, self.lose = clock, None, None, False
        self.position = self.idle = 0
        self.at_end, self.resume = threading.Event(), threading.Event()
        self.unseen = False  # cửa sổ đã không lấy hình xem trước trong thời gian chờ: clip thử không còn đáng tin

    def shown(self, recorder):
        """Chờ cửa sổ biết clip đang ghi và lấy hết hình xem trước đang nằm trong hàng đợi (hàng đợi đầy thì luồng
        ghi hình bỏ hình xem trước của khung mới)."""
        deadline = time.monotonic() + 30
        while not (self.window.recording and recorder.preview.empty()):
            if recorder.stop_event.is_set():
                return  # cửa sổ đang đóng: không còn ai lấy hình xem trước
            if time.monotonic() > deadline:
                self.unseen = True
                return
            time.sleep(0.001)

    def arm(self, pictures, stamps, lose=False):
        """Kịch bản của clip sắp ghi; khung đầu tiên tới sau lúc bấm BẮT ĐẦU GHI một chu kỳ khung."""
        first = self.clock.now + PERIOD
        self.at_end.clear()
        self.resume.clear()
        self.position, self.lose = 0, lose
        self.script = (pictures, [first + stamp - stamps[0] for stamp in stamps])

    def isOpened(self):
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: 30.0, cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*"NV12"))}.get(prop, 0.0)

    def read(self):
        recorder, script = self.window.recorder, self.script
        if script is not None and recorder is not None and recorder.writer is not None:
            pictures, stamps = script
            if self.position >= len(pictures) - 1:
                # Ngay trước khung cuối: hàng đợi trống thì hình xem trước của khung cuối chắc chắn vào được. Ngay
                # sau khung cuối: cửa sổ đã lấy hình đó, tức là đã thấy mọi số đo của clip lúc nó còn đang ghi.
                self.shown(recorder)
            if self.position < len(pictures):
                self.position += 1
                self.clock.now = stamps[self.position - 1]
                return True, pictures[self.position - 1]
            self.script = None
            self.at_end.set()
            if self.lose:
                self.clock.now += PERIOD
                return False, None
            self.resume.wait(30)
        else:
            time.sleep(0.002)
        self.idle += 1
        return True, belt_frame(self.idle % 1024)  # hình lúc không ghi luôn đổi: không phải "hình đứng yên"

    def release(self):
        pass


class RecorderWindowTests(ReplayCase):
    """Clip do chính cửa sổ của công cụ ghi hình (quay_video.RecorderWindow) ghi và đánh dấu, qua đúng các nút mà
    người ghi bấm. Nếu công cụ ghi hình đổi cách ghi các dấu đó, test ở đây phải hỏng trước tiên."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.clock = RecorderClock(1000.0)
        self.camera = WindowCamera(self.clock)
        self.boxes = []  # hộp thoại đã hiện: (tiêu đề, nội dung hoặc tên nút "làm")
        self.proceed, self.reason = True, ""  # trả lời cho hộp hỏi hai nút và hộp hỏi lý do
        window_class = quay_video.RecorderWindow
        for target, name, value in (
            (quay_video.Recorder, "clock", self.clock),
            # Báo động "camera treo" tính bằng giờ thật của máy; máy đang bận không được làm clip thử mang thêm dấu.
            # ("Camera chậm" thì nay tính bằng giờ của chính các khung, tức là đồng hồ ảo ở trên: không cần tắt.)
            (quay_video, "STALL_SECONDS", 600.0),
            (quay_video, "MIN_FREE_START", 0),
            (config, "SETTINGS_PATH", self.folder / "khong-co" / "settings.json"),
            (window_class, "warn", lambda window, title, text: self.boxes.append((title, text))),
            (window_class, "ask_text", lambda window, title, label, **more: (self.boxes.append((title, label)), self.reason)[1]),
            (window_class, "choose", lambda window, title, text, go, back: (self.boxes.append((title, go)), self.proceed)[1]),
            (window_class, "beep", lambda window: None),
            (window_class, "confirm_close", lambda window: True),
            (window_class, "confirm_close_unsaved", lambda window: True),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = window_class(factory=lambda *args: self.camera)
        self.camera.window = self.window
        self.window.camera.setText("1")  # camera ID 1, như máy của chủ dự án
        self.window.root.setText(str(self.folder))
        self.window.session.setText("buoi1")
        self.addCleanup(self.close_window)
        self.window.open_camera()
        self.pump(lambda: self.window.opened)

    def close_window(self):
        self.camera.resume.set()  # camera giả không còn đứng chờ ở đâu nữa
        self.window.close()

    def pump(self, condition, timeout=30.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            self.window.poll()
            if condition():
                return
            time.sleep(0.005)
        raise AssertionError(f"hết thời gian chờ; hộp thoại: {self.boxes}; nhật ký:\n{self.window.log.toPlainText()}")

    def record(self, group, count, frames, fruits=(), stamps=None, lose=False):
        """Ghi một clip như người ghi: chọn nhóm, nhập số hạt, BẮT ĐẦU GHI, rồi DỪNG GHI sau đúng `frames` khung
        (`lose`: camera mất hình sau khung cuối, không ai kịp bấm dừng). Trả về (tên clip, file .json các phần)."""
        window = self.window
        window.group.setCurrentIndex(window.group.findData(group))
        window.count_in.setValue(count)
        stamps = stamps or [index * PERIOD for index in range(frames)]
        self.camera.arm([belt_frame(index, fruits) for index in range(frames)], stamps, lose)
        window.start_clip()
        if lose:
            # Camera mất hình: luồng camera tự đóng clip rồi kết thúc (sau khi đã ghi mã kiểm tra vào .json).
            self.pump(lambda: self.camera.at_end.is_set() and window.recorder is None and not window.retired)
            self.assertFalse(window.recording)
        else:
            self.pump(lambda: window.recording)  # clip không tự kết thúc được: camera giả chờ ở cuối kịch bản
            self.pump(self.camera.at_end.is_set)
            window.stop_clip()
            self.camera.resume.set()
            self.pump(lambda: not window.recording and not window.waiting)
            window.recorder.wait_hashes(30)
        self.assertFalse(self.camera.unseen)  # cửa sổ đã thấy khung cuối của clip lúc clip còn đang ghi
        sidecars = [Path(path) for path in window.clip_jsons]
        self.assertTrue(all(read_summary(path)["sha256"] for path in sidecars))
        return sidecars[0].stem, sidecars

    def twin(self, name, group, count, frames, fruits=(), stamps=None, **owner):
        """Cùng clip đó ghi bằng write_clip của các test khác, với cùng việc người ghi làm."""
        return write_clip(self.folder / "ban-sao", name, group, frames, fruits, count_in=count, stamps=stamps, **owner)

    def assert_same_marks(self, real, copy):
        """File .json do cửa sổ thật viết và file do write_clip viết có cùng các khóa và cùng dấu của người ghi."""
        self.assertEqual(len(real), len(copy))
        for mine, theirs in zip(copy, real):
            mine, theirs = read_summary(mine), read_summary(theirs)
            self.assertEqual(set(theirs) - set(mine), {"app_settings"})  # cửa sổ luôn chụp cấu hình app lúc ghi
            self.assertEqual(set(mine) - set(theirs), set())
            missing = "(không có)"
            self.assertEqual({key: mine.get(key, missing) for key in OWNER_KEYS},
                             {key: theirs.get(key, missing) for key in OWNER_KEYS})
            for key in ("status", "ended_by", "frames", "part", "parts_total", "count_scope", "seconds_offset", "warnings",
                        "leading_gap_ms", "backend", "group", "group_label", "count_in"):
                self.assertEqual(mine[key], theirs[key], key)

    def refusal(self, path):
        with self.assertRaises(replay.ClipError) as caught:
            replay.open_clip(path)
        return str(caught.exception)

    def test_clips_made_and_marked_through_the_real_recorder_window(self):
        window = self.window
        three = [(1, 0, "R"), (2, 8, "R"), (3, 16, "R")]
        stalled = [index * PERIOD + (0.5 if index >= 50 else 0.0) for index in range(60)]  # camera đứng nửa giây
        # Camera ngừng đưa hình quá 200 ms: cửa sổ báo động ngay lúc đang ghi (dòng trạng thái "CAMERA ĐÃ NGỪNG 533 ms")
        # và ghi câu này vào live_alarms của clip, bên cạnh cảnh báo "Mất khoảng … khung hình" của chính file.
        stopped = "camera ngừng đưa hình 533 ms giữa hai khung: đã mất khung; kiểm tra Camo và cáp USB"
        # 1. Băng tải trống, sạch: không có gì để bấm.
        empty, parts = self.record("bang-tai-trong", 0, 40)
        self.assert_same_marks(parts, self.twin(empty, "bang-tai-trong", 0, 40))
        report = self.run_tool(parts[0])[2]
        self.assertEqual((report["items"], report["clip"]["flagged"], report["clip"]["frames"]), ([], False, 40))
        # 2. Clip chín sạch: gõ số hạt nhặt lại rồi LƯU. Người ghi gõ nhầm 2…
        counted, parts = self.record("chin", 4, 60, three)
        window.count_out.setText("2")
        window.save_count_out()
        self.assert_same_marks(parts, self.twin(f"{counted}-nham", "chin", 4, 60, three, count_out=2))
        self.assertEqual(self.run_tool(parts[0])[2]["score"]["expected_count"], 2)
        #    … rồi bấm SỬA SỐ ĐÃ LƯU và gõ lại 3: số để chấm là số đã sửa, và clip mang dấu "số đã được sửa".
        window.fix_saved_count()
        self.assertEqual((window.count_pending, window.count_out.text()), (True, "2"))
        window.count_out.setText("3")
        window.save_count_out()
        self.assert_same_marks(parts, self.twin(counted, "chin", 4, 60, three, count_out=3, corrected=True))
        code, printed, report = self.run_tool(parts[0])
        self.assertEqual((code, summary(report)), (0, [(30, 1, "R", 31), (38, 2, "R", 31), (46, 3, "R", 31)]))
        self.assertEqual((report["score"]["expected_count"], report["clip"]["count_in"], report["clip"]["count_out"]), (3, 4, 3))
        self.assertEqual((report["clip"]["count_out_corrected"], "số đang dùng là số đã sửa" in printed), (True, True))
        self.assertEqual((report["clip"]["flagged"], report["clip"]["kept_flagged"], report["clip"]["app_settings"]),
                         (False, False, {"lanes": [], "trigger_fraction": 0.8, "direction": "down"}))
        self.assertEqual((report["clip"]["belt_direction"], report["clip"]["remarks"]), ("top_to_bottom", []))
        self.assertNotIn("CHÚ Ý", printed)
        # 3. Clip khô mất khung: cửa sổ báo CẦN SỬA. Người ghi chưa bấm gì: clip chưa được chạy.
        self.boxes.clear()
        kept, parts = self.record("kho", 2, 60, [(2, 0, "D"), (2, 12, "D")], stalled)
        self.assertIn("Clip cần sửa", [title for title, _ in self.boxes])
        self.assert_same_marks(parts, self.twin(kept, "kho", 2, 60, [(2, 0, "D"), (2, 12, "D")], stalled, owner="left",
                                                live=[stopped]))
        self.assertIn("mang dấu CẦN SỬA", self.refusal(parts[0]))
        self.assertIn(stopped, self.refusal(parts[0]))
        #    Gõ số rồi LƯU; hộp hỏi lại, người ghi chọn "Vẫn dùng, lưu số": clip được chạy và mang đủ lời cảnh báo.
        self.boxes.clear()
        window.count_out.setText("2")
        window.save_count_out()
        self.assertEqual(self.boxes, [("Clip cần sửa", "Vẫn dùng, lưu số")])
        self.assert_same_marks(parts, self.twin(f"{kept}-b", "kho", 2, 60, [(2, 0, "D"), (2, 12, "D")], stalled, owner="keep",
                                                live=[stopped]))
        code, printed, report = self.run_tool(parts[0])
        self.assertEqual((code, summary(report)), (0, [(30, 2, "D", 31), (42, 2, "D", 31)]))
        self.assertEqual((report["clip"]["flagged"], report["clip"]["kept_flagged"], report["clip"]["live_alarms"]),
                         (True, True, [stopped]))
        self.assertEqual(report["clip"]["warnings"], read_summary(parts[0])["warnings"])
        self.assertTrue(any("Mất khoảng" in note for note in report["clip"]["warnings"]))
        self.assertNotIn("count_out_corrected", report["clip"])
        self.assertIn("vẫn chạy vì người ghi đã chọn 'Vẫn dùng, lưu số'", printed)
        self.assertIn(f"SỰ CỐ lúc đang ghi: {stopped}", printed)
        # 4. Clip chưa chín mất khung: người ghi trả lời "Trở lại" rồi bấm KHÔNG ĐẾM ĐƯỢC. Chưa phải là "vẫn dùng".
        uncounted, parts = self.record("chua-chin", 3, 60, [(1, 0, "U"), (2, 8, "U"), (3, 16, "U")], stalled)
        self.proceed = False
        window.count_out.setText("3")
        window.save_count_out()
        self.assertTrue(window.count_pending)  # chưa lưu gì
        window.skip_count_out()
        self.proceed = True
        self.assert_same_marks(parts, self.twin(uncounted, "chua-chin", 3, 60, [(1, 0, "U"), (2, 8, "U"), (3, 16, "U")],
                                                stalled, owner="nocount", live=[stopped]))
        self.assertIn("chưa chọn 'Vẫn dùng, lưu số'", self.refusal(parts[0]))
        # 5. Clip chín sạch nhưng thả nhầm nhóm: CLIP HỎNG – BỎ, kèm lý do.
        spoiled, parts = self.record("chin", 3, 60, three)
        self.reason = "thả nhầm túi hạt khô"
        window.discard_clip()
        self.assert_same_marks(parts, self.twin(spoiled, "chin", 3, 60, three, owner="discard", reason=self.reason))
        self.assertIn("đánh dấu clip này là HỎNG (usable = false, lý do: thả nhầm túi hạt khô)", self.refusal(parts[0]))
        # 6. Camera mất hình giữa clip chín: cửa sổ không hỏi số hạt nhặt lại nữa.
        cut, parts = self.record("chin", 5, 45, three, lose=True)
        self.assertFalse(window.count_pending)
        self.assert_same_marks(parts, self.twin(cut, "chin", 5, 45, three, end="camera_error"))
        self.assertIn("bị cắt giữa chừng (kết thúc vì 'camera_error', camera mất hình;", self.refusal(parts[0]))
        # Dạng file hiện nay của công cụ ghi hình, đúng từng khóa. Công cụ ghi hình thêm, bớt hay đổi tên một khóa thì
        # dòng này hỏng trước tiên: xem lại tools/replay.py (open_recorder_clip, CLIP_FACTS) rồi mới sửa hai danh sách.
        written = set().union(*(read_summary(path) for path in self.clips.glob("*.json")))
        self.assertEqual(written, set(OLD_RECORDER_KEYS) | set(ADDED_RECORDER_KEYS))
        # Cả thư mục buổi quay, như chủ dự án sẽ đưa cho công cụ này.
        self.ai.seen.clear()
        code, printed, report = self.run_session()
        self.assertEqual([clip["clip"]["name"] for clip in report["clips"]], sorted([empty, counted, kept]))
        self.assertEqual(report["skipped"], [{"clip": spoiled, "reason": "người ghi đã đánh dấu clip này là HỎNG "
                                                                        "(usable = false, lý do: thả nhầm túi hạt khô)"}])
        self.assertEqual([entry["clip"] for entry in report["refused"]], sorted([uncounted, cut]))
        self.assertEqual((code, report["verdict"], report["flagged_clips"]), (1, "fail", [kept]))
        self.assertEqual((report["checks"]["groups"]["missing"], report["checks"]["count"]["ok"], len(self.ai.seen)),
                         (["chua-chin"], True, 40 + 60 + 60))


class ReportTests(ReplayCase):
    def test_report_carries_provenance_of_code_models_clip_and_run(self):
        Path(f"{self.models[1]}.data").write_bytes(b"trong so")
        (sidecar,) = write_clip(self.clips, "chin_k", "chin", 45, [(1, 0, "R")], count_in=1)
        before = {path.name: sha256_file(path) for path in self.clips.iterdir()}
        started = datetime.now().astimezone().replace(microsecond=0)
        code, printed, report = self.run_tool(sidecar)
        proof = report["provenance"]
        self.assertEqual((report["tool"], report["kind"], report["report_version"]), ("tools/replay.py", "clip", 2))
        self.assertEqual(set(proof["code"]), {"pipeline.py", "domain.py", "ai_engine.py", "config.py", "tools/replay.py"})
        for name, digest in proof["code"].items():
            self.assertEqual(digest, sha256_file(ROOT / name), name)
        self.assertEqual([(entry["role"], entry["sha256"]) for entry in proof["models"]],
                         [("detector", sha256_file(self.models[0])), ("classifier", sha256_file(self.models[1])),
                          ("classifier.data", sha256_file(f"{self.models[1]}.data"))])
        self.assertEqual(proof["clip_sha256"], [sha256_file(sidecar.with_suffix(".avi"))])
        self.assertEqual(proof["clip_sha256"], [entry["sha256"] for entry in report["clip"]["files"]])
        self.assertEqual(proof["device"], "AI giả")
        # Số đầu ra và tên lớp của classifier: AI giả không cho biết (với model thật: tests/test_classifier_outputs.py).
        self.assertEqual((proof["classifier_outputs"], proof["classifier_classes"]), (None, None))
        self.assertNotIn("Classifier:", printed)
        self.assertGreaterEqual(datetime.fromisoformat(proof["date"]), started)
        self.assertEqual(proof["command"][0], str(sidecar))
        self.assertEqual(set(proof["git"]), {"commit", "dirty", "changed"})
        head, status = git(ROOT, "rev-parse", "HEAD"), git(ROOT, "status", "--porcelain")
        if head.returncode == 0 and status.returncode == 0:
            # Báo cáo phải nói đúng commit và đúng tình trạng của chính thư mục mã này.
            self.assertEqual(proof["git"]["commit"], head.stdout.strip())
            self.assertEqual(proof["git"]["dirty"], bool(status.stdout.strip()))
            self.assertEqual(len(proof["git"]["changed"]), len(status.stdout.splitlines()))
            self.assertIn(f"Mã nguồn: commit {head.stdout.strip()[:12]}", printed)
        self.assertEqual(proof["versions"]["opencv"], cv2.__version__)
        self.assertEqual(report["settings"]["detector"], str(self.models[0]))
        # Clip gốc không bị đụng tới và không có gì được ghi cạnh nó.
        self.assertEqual({path.name: sha256_file(path) for path in self.clips.iterdir()}, before)
        self.models[0].unlink()
        self.assertEqual(self.run_tool(sidecar)[0], 2)  # không có model thì không có báo cáo

    def test_git_state_names_the_commit_and_every_uncommitted_change(self):
        if shutil.which("git") is None or any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")):
            self.skipTest("cần git, và không chạy bên trong một lệnh git khác")
        repo = self.folder / "kho-ma"
        repo.mkdir()
        (repo / "a.txt").write_text("1", encoding="utf-8")
        for command in (("init", "-q"), ("add", "a.txt"),
                        ("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                         "commit", "-q", "-m", "dau tien")):
            self.assertEqual(git(repo, *command).returncode, 0, command)
        head = git(repo, "rev-parse", "HEAD").stdout.strip()
        self.assertRegex(head, r"^[0-9a-f]{40}$")
        self.assertEqual(replay.git_state(repo), {"commit": head, "dirty": False, "changed": []})
        (repo / "a.txt").write_text("2", encoding="utf-8")
        (repo / "b.txt").write_text("moi", encoding="utf-8")
        self.assertEqual(replay.git_state(repo), {"commit": head, "dirty": True, "changed": ["a.txt", "b.txt"]})
        self.assertEqual(replay.git_state(self.folder / "khong-co"), {"commit": None, "dirty": None, "changed": []})
        (sidecar,) = write_clip(self.clips, "chin_w", "chin", 45, [(1, 0, "R")], count_in=1)
        with patch.object(replay, "git_state", return_value={"commit": head, "dirty": True, "changed": ["a.txt", "b.txt"]}):
            code, printed, report = self.run_tool(sidecar)
        self.assertEqual(report["provenance"]["git"], {"commit": head, "dirty": True, "changed": ["a.txt", "b.txt"]})
        self.assertIn(f"Mã nguồn: commit {head[:12]}, CÓ 2 thay đổi chưa commit.", printed)
        # Không có git (hoặc thư mục app không phải kho mã): báo cáo nói rõ là không biết, không bịa ra "sạch".
        with patch.object(replay, "git_state", return_value=replay.git_state(self.folder / "khong-co")):
            code, printed, report = self.run_tool(sidecar)
        self.assertEqual((code, report["provenance"]["git"]["dirty"]), (0, None))
        self.assertIn("Mã nguồn: không đọc được trạng thái git.", printed)

    def test_reports_are_never_overwritten(self):
        first = replay.write_report(self.reports, "replay_x", {"run": 1})
        second = replay.write_report(self.reports, "replay_x", {"run": 2})
        self.assertEqual((first.name, second.name), ("replay_x.json", "replay_x-2.json"))
        self.assertEqual(json.loads(first.read_text(encoding="utf-8")), {"run": 1})
        (sidecar,) = write_clip(self.clips, "chin_l", "chin", 45, [(1, 0, "R")], count_in=1)
        frozen = datetime(2026, 10, 8, 9, 30, 0)
        with patch.object(replay, "datetime") as clock:
            clock.now.return_value = frozen
            reports = [self.run_tool(sidecar)[2] for _ in range(2)]
        names = sorted(path.name for path in self.reports.glob("replay_chin_l*"))
        self.assertEqual(names, ["replay_chin_l_all_20261008-093000-2.json", "replay_chin_l_all_20261008-093000.json"])
        self.assertEqual(reports[0]["items"], reports[1]["items"])
        code, printed, report = self.run_tool(sidecar, out=False)
        self.assertEqual((code, report), (0, None))
        self.assertIn("Không ghi báo cáo", printed)

    def test_unusable_report_folder_is_found_before_the_replay_not_after(self):
        (sidecar,) = write_clip(self.clips, "chin_x", "chin", 45, [(1, 0, "R")], count_in=1)
        blocker = self.folder / "khong-phai-thu-muc"
        blocker.write_text("x", encoding="utf-8")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main([str(sidecar), "--out", str(blocker), "--set", f"detector={self.models[0]}",
                                "--set", f"classifier={self.models[1]}"], ai=self.ai)
        self.assertEqual((code, self.ai.seen), (2, []))
        self.assertIn("KHÔNG CHẠY: Không dùng được thư mục báo cáo", printed.getvalue())
        self.assertEqual(blocker.read_text(encoding="utf-8"), "x")
        # Ghi báo cáo thất bại sau khi đã chạy (ổ đĩa đầy…): kết quả đã in ra, mã thoát cho biết không có báo cáo.
        with patch.object(replay, "write_report", side_effect=OSError("het cho")):
            code, printed, report = self.run_tool(sidecar)
        self.assertEqual((code, report, len(self.ai.seen)), (2, None, 45))
        self.assertIn("Lệnh ITEM: 1", printed)
        self.assertIn("KHÔNG GHI ĐƯỢC BÁO CÁO", printed)

    def test_save_events_writes_one_annotated_image_per_item_in_a_new_folder(self):
        fruits = [(1, 0, "R"), (2, 0, "U"), (3, 10, "D")]
        (sidecar,) = write_clip(self.clips, "chin_m", "chin", 60, fruits, count_in=3)
        events = self.folder / "anh"
        frozen = datetime(2026, 10, 8, 9, 30, 0)
        with patch.object(replay, "datetime") as clock:
            clock.now.return_value = frozen
            reports = [self.run_tool(sidecar, "--save-events", events)[2] for _ in range(2)]
        self.assertEqual(sorted(path.name for path in events.iterdir()),
                         ["replay_chin_m_all_20261008-093000", "replay_chin_m_all_20261008-093000-2"])
        for report in reports:
            folder = Path(report["event_images"])
            self.assertEqual(sorted(path.name for path in folder.iterdir()),
                             ["f000030_seq0001_lan1_R.jpg", "f000030_seq0002_lan2_U.jpg", "f000040_seq0003_lan3_D.jpg"])
            for item in report["items"]:
                image = cv2.imdecode(np.frombuffer(Path(item["image"]).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(image.shape, (SIZE[1], SIZE[0], 3))
                self.assertEqual(frame_number(image), item["frame"])
        self.assertEqual(self.run_tool(sidecar)[2]["items"][0].get("image"), None)
        # Lần chạy bị từ chối không để lại thư mục ảnh rỗng.
        self.assertEqual(self.run_tool(sidecar, "--save-events", events, "--frames", "0:5")[0], 2)
        self.assertEqual(len(list(events.iterdir())), 2)


@unittest.skipUnless(os.environ.get("COFFEE_SLOW_TESTS") == "1" and V2.is_file(),
                     "chạy chậm: đặt COFFEE_SLOW_TESTS=1 và cần clip thử v2")
class RealModelRegressionTests(unittest.TestCase):
    def replay_v2_clip(self, *extra):
        with tempfile.TemporaryDirectory() as folder:
            with contextlib.redirect_stdout(io.StringIO()):
                code = replay.main([str(V2), "--out", folder, *extra])
            (path,) = Path(folder).glob("*.json")
            report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"]["name"], "all")
        self.assertEqual((report["settings"]["direction"], report["settings"]["trigger_fraction"], report["settings"]["lanes"]),
                         ("down", 0.8, []))
        self.assertEqual(report["frames"]["processed"], 153)
        return report

    def test_v2_with_the_real_models_emits_the_four_known_items(self):
        # Các con số này là của tracker cũ (v1), giữ nguyên.
        report = self.replay_v2_clip("--set", "tracker=v1")
        self.assertEqual([(item["frame"], item["lane"], item["route"]) for item in report["items"]],
                         [(54, 3, "R"), (71, 2, "U"), (78, 1, "X"), (85, 1, "U")])

    def test_v2_clip_with_the_default_tracker_emits_the_same_four_fruit(self):
        # Tracker mặc định (v2): vẫn bốn hạt đó, đúng làn và đúng nhóm. Hạt đầu tiên nằm yên hơn một giây rồi mới
        # lăn chậm qua vạch; v2 coi vết nằm yên là vết đứng yên, hạt lăn đi thành vết mới và phiếu chỉ tính từ lúc
        # đó. Hạt thứ hai có lệnh muộn một khung (72 thay vì 71): khung của nó dài ra về phía cuối làn đúng lúc qua
        # vạch, v2 tính vị trí theo mép khung còn chạy đúng nhịp nên tâm ước lượng qua vạch ở khung kế.
        report = self.replay_v2_clip()
        self.assertEqual(report["settings"]["tracker"], "v2")
        self.assertEqual([(item["frame"], item["lane"], item["route"]) for item in report["items"]],
                         [(54, 3, "R"), (72, 2, "U"), (78, 1, "X"), (85, 1, "U")])
        self.assertEqual(report["score"]["predicted"], 0)


if __name__ == "__main__":
    unittest.main()
