"""Nhánh shadow ở mức pipeline và dưới tải (kế hoạch mục 6.3 tiêu chí 1 và 5, mục 6.4, mục 6.1
test_decisions_no_network). Không cần key, không có kết nối nào ra ngoài 127.0.0.1:

- cảnh dựng sẵn của tests/test_tracker.py (và khung hạt thật của tests/fixtures/demo_fruit.json) chạy qua FramePipeline
  ba cách: không observer, observer luôn ném lỗi, ShadowObserver thật với client giả. Event phải y hệt nhau, lỗi của
  observer chỉ được đếm, mỗi ITEM đúng một bản ghi;
- observer sửa bừa những gì nó nhận (event, danh sách lần thấy và khung hạt, khung hình) không đổi được event của
  pipeline hay danh sách lệnh ITEM của replay;
- cụm 8 ITEM qua server giả 127.0.0.1 trễ 1 s: --mode realtime không mất hạt nào; --mode all chặn ở put() và chờ, kể
  cả với hàng đợi 2 chỗ và 1 worker;
- lượt chạy với client giả không mở một socket nào.
"""

import contextlib
import errno
import io
import json
import random
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, config  # noqa: E402
from test_tracker import H, TWO_LANES, VOTES, W, ScriptAI, path, scene, steps  # noqa: E402

import config as app_config  # noqa: E402
import decisions_mock_server  # noqa: E402
import replay  # noqa: E402
from decisions_shadow.contract import RunInfo  # noqa: E402
from decisions_shadow.gate import GateFlags, SourceInfo  # noqa: E402
from decisions_shadow.observer import observe_events  # noqa: E402
from decisions_shadow.runtime import ShadowRuntime  # noqa: E402
from pipeline import FramePipeline  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "demo_fruit.json"
EVENT_KEYS = ("seq", "track_id", "lane", "route", "color", "confidence", "probabilities", "observations", "bbox",
              "predicted")
# Như tests/test_decisions_replay.py: crop nhỏ của clip tổng hợp vẫn được chọn.
CROP = {"min_side_px": 10, "min_detector_conf": 0.5}


# ---------------------------------------------------------------- cảnh của tracker (tiêu chí 6.3.5)


class ShrinkingBoxAI(ScriptAI):
    """Cảnh cuối của OneItemPerFruitTests: mép dưới khung đứng yên, mép trên co dần (ai.boxes = mép trên)."""

    def detect(self, frame):
        return [((30.0, float(self.boxes), 50.0, 280.0), 0.6)]

    def classify(self, crops):
        return [np.array(VOTES["R"], float) for _ in crops]


class DemoAI:
    """AI của DemoPoseRegressionTests (tests/test_tracker_rules.py): khung thật của detector, crop nào cũng là "R".
    Ảnh có hoa văn thay cho ảnh đen của test gốc, để nhánh shadow chọn và gửi được crop (ảnh đen chỉ cho crop bị
    loại vì quá tối); event của tracker không phụ thuộc nội dung ảnh."""

    def __init__(self, height, width):
        # Không dùng numpy.random (Windows chặn DLL của nó trên laptop này).
        self.image = np.zeros((height, width, 3), np.uint8)
        cv2.setRNGSeed(5)
        cv2.randu(self.image, (40, 40, 40), (220, 220, 220))
        self.boxes = []

    def detect(self, frame):
        return [((b[0], b[1], b[2], b[3]), b[4]) for b in self.boxes]

    def classify(self, crops):
        return [np.array(VOTES["R"], float) for _ in crops]


def tracker_scenes():
    """Các cảnh dựng sẵn của tests/test_tracker.py, dựng lại bằng chính path/scene/steps của file đó với đúng tùy chọn
    test gốc dùng: mọi cảnh của OneItemPerFruitTests và PredictedCrossingTests, cảnh băng chạy lên của
    TrackerChoiceTests. Mỗi phần tử là (tên, các khung, tùy chọn)."""
    cases = []
    both = ("v2", "v1")

    def add(name, frames, trackers=("v2",), **options):
        cases.extend((f"{name} [{tracker}]", frames, dict(options, tracker=tracker)) for tracker in trackers)

    # OneItemPerFruitTests
    add("hạt nhanh", scene(path(40, steps(30, 80, 6))), both)
    for height, width in ((1280, 720), (540, 960), (1707, 960)):
        ys = [round(height * (1 / 16 + k / 6)) for k in range(6)]
        add(f"ảnh {width}x{height}", scene(path(width // 8, ys)), size=(height, width))
    fruit = path(40, steps(30, 20, 22), start=30)
    for conf in (0.4, 0.9):
        still = {k: (40, 250 + k % 3 - 1, "D", conf) for k in range(70)
                 if not (k in fruit and abs(fruit[k][1] - 250) < 25)}
        add(f"khung sai đứng dưới vạch, độ tin {conf}", scene(fruit, still), both)
    top = path(40, steps(40, 20, 14), start=40)
    still = {k: (40, 30 + k % 3 - 1, "D", 0.4) for k in range(80) if not (k in top and abs(top[k][1] - 30) < 35)}
    add("khung sai đứng đầu làn", scene(top, still), both)
    add("hạt đi sát sau hạt đã có lệnh", scene(path(40, steps(30, 20, 12)), path(40, steps(36, 20, 14), start=2)),
        both)
    add("mất dấu giữa làn", scene(path(40, [30, 50, 70, None, None, None, 150, 170, 190, 210, 230, 250])), both)
    lost = scene(path(40, steps(30, 20, 10) + [None, None, None, 290, 310]))
    add("khuất sát vạch, thấy lại dưới vạch", lost, both)
    add("khuất sát vạch, tắt dự đoán", lost, track_coast_seconds=0)
    add("sinh ra dưới vạch", scene(path(40, steps(260, 20, 10))), both)
    add("tâm lệch làn, phần lớn bên trái",
        scene(path(0, [((157, 157, 163)[k % 3], 30 + 20 * k) for k in range(15)])), lanes=TWO_LANES)
    add("tâm lệch làn xen kẽ", scene(path(0, [((157, 163)[k % 2], 30 + 20 * k) for k in range(15)])), both,
        lanes=TWO_LANES)
    rest = lambda y: [y + j % 3 - 1 for j in range(45)]  # noqa: E731 - đứng yên 1,5 giây, khung rung 1 px
    add("dừng trước vạch", scene(path(40, steps(30, 20, 6) + rest(130) + steps(150, 20, 7))))
    add("dừng sau vạch", scene(path(40, steps(30, 20, 12) + rest(250) + steps(270, 20, 4))))
    add("dừng trên vạch", scene(path(40, steps(30, 20, 11) + [(238, 242)[j % 2] for j in range(45)]
                                     + steps(262, 20, 3))))
    add("nảy ngược lên trên vạch", scene(path(40, steps(30, 20, 12) + [220, 190, 200, 220, 240, 260, 280])))
    times = [0, 1 / 30, 2 / 30, 7 / 30, 8 / 30, 9 / 30]
    skipped = scene(path(40, [round(50 + 900 * t) for t in times]))
    add("bỏ khung lúc qua vạch", skipped, both, times=times)
    add("bỏ khung, không có giờ khung, trần tốc độ thấp", skipped, times=None, track_max_speed=4.0)
    add("bỏ khung, có giờ khung, trần tốc độ thấp", skipped, times=times, track_max_speed=4.0)
    kept = [0, 1, 3, 4, 6, 8, 9, 11, 12, 14]
    add("giờ khung không đều", scene(path(40, [30 + 20 * k for k in kept])), times=[k / 30 for k in kept])
    add("không có giờ khung", scene(path(40, steps(30, 20, 14))), both, times=None)
    add("ba hạt qua vạch cùng một khung", scene(path(30, steps(36, 20, 14), vote="R"),
                                                path(56, steps(30, 20, 14), vote="U"),
                                                path(200, steps(32, 20, 14), vote="D")), both)
    rng = random.Random(7)
    flicker = []
    for _ in range(600):
        boxes = []
        for x, y, jitter, conf in ((40, 228, 2, 0.4), (46, 252, 2, 0.35), (120, 240, 3, 0.5), (200, 60, 2, 0.3),
                                   (280, 240, 3, 0.9)):
            if rng.random() < 0.5:
                boxes.append((x + rng.randint(-jitter, jitter), y + rng.randint(-jitter, jitter), "R", conf))
        flicker.append(boxes)
    add("băng trống, khung sai nhấp nháy quanh vạch", flicker, both)
    add("khung chỉ co dần về cuối làn", [170 + 12 * k for k in range(12)], ai=ShrinkingBoxAI)
    # PredictedCrossingTests
    vanish = scene(path(40, steps(30, 20, 11)), length=40)
    add("khuất ngay trước vạch", vanish)
    add("khuất ngay trước vạch, tắt dự đoán", vanish, track_coast_seconds=0)
    add("khuất cách vạch 0,15 giây", scene(path(40, steps(30, 20, 7)), length=60))
    add("khuất giữa làn", scene(path(40, steps(30, 20, 4)), length=60))
    add("chậm dần rồi dừng trước vạch",
        scene(path(40, [30, 70, 110, 150, 185, 210, 225, 232, 235, 236, None, 236, 236]), length=30))
    add("chỉ thấy hai lần", scene(path(40, [150, 230]), length=20))
    add("bay chéo ra khỏi làn", scene(path(0, [(20 + 50 * k, 150 + 20 * k) for k in range(5)]), length=20),
        lanes=TWO_LANES)
    add("đi thẳng rồi khuất", scene(path(0, [(100, 150 + 20 * k) for k in range(5)]), length=20), lanes=TWO_LANES)
    # TrackerChoiceTests
    add("băng chạy lên", scene(path(40, steps(450, -20, 14))), direction="up")
    add("băng chạy lên, sinh ra sau vạch", scene(path(40, steps(220, -20, 8))), direction="up")
    return cases


def demo_scenes():
    """Khung hạt thật của detector quanh các hạt từng bị đếm sai trên hai clip tư thế demo (DemoPoseRegressionTests):
    nhiều hạt, nhiều làn, vết bị gộp nhóm và vết bám đuôi; giờ và số khung là của clip thật."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    width, height = data["size"]
    return [(f"demo {case['clip']} {case['fruit']}", [boxes for _, _, boxes in case["frames"]],
             {"ai": lambda: DemoAI(height, width), "times": [when for _, when, _ in case["frames"]],
              "indices": [index for index, _, _ in case["frames"]], "lanes": data["lanes"],
              "trigger_fraction": case["gate"], "tracker": "v2"})
            for case in data["cases"]]


def play(case, observer=None):
    """Chạy một cảnh qua FramePipeline đúng như replay_clip: process() ở mọi khung, và nếu có observer thì
    observe_events() ngay sau đó với cùng số khung và giờ khung. Trả về ([(khung, event)], đường xử lý).

    Số khung đưa vào là số thứ tự khung camera: cảnh 30 khung/giây (kể cả cảnh bỏ khung) thì là round(giờ x 30), cảnh
    không có giờ thì là số lần gọi; với giờ khung đúng nhịp, FrameClock cho đúng giờ đó, nên tracker chạy như test gốc.
    """
    _, frames, options = case
    options = dict(options)
    size = options.pop("size", (H, W))
    ai = options.pop("ai", lambda: ScriptAI(*size))()
    times = options.pop("times", "30fps")
    indices = options.pop("indices", None)
    settings = dict(app_config.DEFAULTS, trigger_fraction=0.5)
    settings.update(options)
    pipeline = FramePipeline(settings, ai, observer=observer)
    found = []
    for k, boxes in enumerate(frames):
        ai.boxes = boxes
        when = None if times is None else k / 30 if times == "30fps" else times[k]
        index = indices[k] if indices is not None else k if when is None else round(when * 30)
        _, events = pipeline.process(ai.image, draw=False, when=when, index=index)
        if observer is not None:
            observe_events(observer, events, pipeline.tracker, index, when)
        found += [(k, event) for event in events]
    return found, pipeline


def comparable(found):
    """(khung, event) bỏ "captured": giờ đồng hồ lúc dựng event, khác nhau giữa hai lượt chạy."""
    return [(k, {key: value for key, value in event.items() if key != "captured"}) for k, event in found]


def shadow_records(summary):
    """Bản ghi kết quả của một lượt shadow (bỏ dòng run_header và mọi dòng không phải kết quả)."""
    lines = Path(summary["results"]).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    return [row for row in rows if row.get("record_type") == "decisions_shadow_result"]


class RaisingObserver:
    """Observer hỏng: on_crops và on_events luôn ném lỗi."""

    def __init__(self):
        self.calls = {"on_crops": 0, "on_events": 0}

    def on_crops(self, *args, **kwargs):
        self.calls["on_crops"] += 1
        raise RuntimeError("on_crops hỏng")

    def on_events(self, *args, **kwargs):
        self.calls["on_events"] += 1
        raise RuntimeError("on_events hỏng")


class MutatingObserver:
    """Observer phá phách (tiêu chí 6.3.1): sửa tại chỗ mọi thứ nó nhận. Event: đổi probabilities, bbox, route, thêm
    phần tử; danh sách event: thêm event giả; danh sách lần thấy và khung detector: đảo, xóa; bảng nhóm: xóa. Với
    write_frame thì thử tô đen khung hình (khung chỉ đọc thì numpy ném lỗi và lần ghi bị đếm là bị từ chối)."""

    def __init__(self, write_frame=False):
        self.write_frame = write_frame
        self.done = {}
        self.refused = {}

    def _try(self, name, action):
        try:
            action()
        except Exception:  # noqa: BLE001 - thứ được đưa vào là bản chỉ đọc: đúng như mong muốn
            self.refused[name] = self.refused.get(name, 0) + 1
        else:
            self.done[name] = self.done.get(name, 0) + 1

    def on_crops(self, frame, frame_id, when, sightings, raw_boxes):
        def blacken():
            frame[...] = 0

        def shuffle():
            sightings.reverse()
            sightings.append((999, 999, True, 9, 0.0, (0.0, 0.0, 1.0, 1.0)))

        if self.write_frame:
            self._try("frame", blacken)
        self._try("sightings", shuffle)
        self._try("raw_boxes", lambda: raw_boxes.clear())

    def on_events(self, events, groups, frame_id, when):
        for event in events:
            def scramble(event=event):
                event["probabilities"][:] = [1.0, 0.0, 0.0, 0.0, 0.0]
                event["probabilities"].append(9.0)
                event["bbox"][:] = [-1.0, -1.0, -1.0, -1.0]
                event.update(route="X", lane=99)

            self._try("event", scramble)
        self._try("events", lambda: events.append({"seq": -1, "track_id": -1, "lane": 1, "route": "X"}))
        self._try("groups", lambda: groups.clear())

    def tried(self, name):
        """Số lần đã thử sửa `name`, được hay bị từ chối."""
        return self.done.get(name, 0) + self.refused.get(name, 0)


# ---------------------------------------------------------------- clip tổng hợp cho replay (tiêu chí 6.3.1, mục 6.4)


SIZE = (320, 480)
BELT = (50, 120, 40)
PAINT = {"U": (0, 230, 230), "R": (0, 0, 230), "D": (230, 0, 0)}
ROUTE_VOTES = {"U": [0, 1, 0, 0, 0], "R": [0, 0, 1, 0, 0], "D": [0, 0, 0, 1, 0], "X": [0.2] * 5}
LAST_AGE = 36
# Cụm 8 hạt trên 4 làn, cứ 10 khung (1/3 giây) một hạt: 8 ITEM trong khoảng 2,3 giây của clip, dày hơn đỉnh 8 ITEM
# trong 10 giây của phiên S109 (kế hoạch mục 5.3, 6.4).
BURST = [(1 + n % 4, 10 * n, "RUD"[n % 3]) for n in range(8)]
BURST_FRAMES = 10 * 7 + LAST_AGE + 4


def belt_frame(index, fruits):
    """Như tests/test_decisions_replay.py: băng tải xanh, mỗi hạt là ô 24 px đi xuống 12 px mỗi khung. Mỗi hạt có một
    vạch trắng dài theo số thứ tự của nó (nằm ngoài vùng giữa mà AI giả đọc màu), nên không có hai hạt nào cùng các
    byte crop (trùng byte thì shadow coi là gửi lại cùng một hạt: already_sent)."""
    frame = np.full((SIZE[1], SIZE[0], 3), BELT, np.uint8)
    for number, (lane, start, route) in enumerate(fruits):
        age = index - start
        if 0 <= age <= LAST_AGE:
            x, y = 80 * lane - 40, 32 + 12 * age
            frame[y - 12: y + 12, x - 12: x + 12] = PAINT[route]
            frame[y + 7: y + 9, x - 10: x - 8 + 2 * number] = (250, 250, 250)
    return frame


def write_video(path, frames, fruits, fps=30.0):
    writer = cv2.VideoWriter(str(path), cv2.CAP_OPENCV_MJPEG, cv2.VideoWriter_fourcc(*"MJPG"), fps, SIZE)
    for index in range(frames):
        writer.write(belt_frame(index, fruits))
    writer.release()


class FakeAI:
    """Như tests/test_decisions_replay.py: hạt là vùng có một kênh màu trên 150; nhóm theo màu giữa crop."""

    device = "AI giả"

    def detect(self, frame):
        mask = cv2.bitwise_not(cv2.inRange(frame, (0, 0, 0), (150, 150, 150)))
        stats = cv2.connectedComponentsWithStats(mask)[2]
        return [((float(x), float(y), float(x + w), float(y + h)), 0.9) for x, y, w, h, area in stats[1:]
                if area >= 200]

    def classify(self, crops):
        votes = []
        for crop in crops:
            b, g, r = crop[6:-6, 6:-6].reshape(-1, 3).mean(axis=0) > 150
            route = "U" if g and r else "R" if r else "D" if b else "X"
            votes.append(np.array(ROUTE_VOTES[route], float))
        return votes


def play_belt(observer=None):
    """Clip cụm 8 hạt dựng trong bộ nhớ (không qua video) qua FramePipeline như replay --mode all."""
    pipeline = FramePipeline(dict(app_config.DEFAULTS), FakeAI(), observer=observer)
    found = []
    for k in range(BURST_FRAMES):
        when = k / 30
        _, events = pipeline.process(belt_frame(k, BURST), when=when, index=k)
        if observer is not None:
            observe_events(observer, events, pipeline.tracker, k, when)
        found += [(k, event) for event in events]
    return found, pipeline


def guard_sockets(case, allow=lambda address: False):
    """Vá socket.socket.connect (và connect_ex) trong suốt test: địa chỉ nào `allow` không nhận thì bị chặn TRƯỚC khi
    có gói tin nào đi ra. Trả về danh sách mọi địa chỉ đã được thử nối."""
    attempts = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def connect(sock, address):
        attempts.append(address)
        if not allow(address):
            raise OSError(errno.ECONNREFUSED, f"test chặn kết nối tới {address!r}")
        return real_connect(sock, address)

    def connect_ex(sock, address):
        attempts.append(address)
        if not allow(address):
            return errno.ECONNREFUSED
        return real_connect_ex(sock, address)

    for name, replacement in (("connect", connect), ("connect_ex", connect_ex)):
        patcher = mock.patch.object(socket.socket, name, replacement)
        patcher.start()
        case.addCleanup(patcher.stop)
    return attempts


class ReplayCase(ShadowTestCase):
    """Thư mục tạm, hai file model giả (chỉ để replay tính sha256) và clip cụm 8 hạt cho tools/replay.py."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.models = [self.folder / "detector.onnx", self.folder / "classifier.onnx"]
        for model in self.models:
            model.write_bytes(model.name.encode())
        self.video = self.folder / "cum8.avi"
        write_video(self.video, BURST_FRAMES, BURST)
        self.runs = 0

    def replay(self, *extra, shadow=None):
        """Một lượt replay.main với AI giả, trong thư mục riêng (thư mục kết quả shadow mang giờ tới giây, hai lượt
        cùng giây không được dùng chung). shadow: dict cấu hình shadow, hoặc None để tắt. Trả về báo cáo replay."""
        self.runs += 1
        out = self.folder / f"lan{self.runs}"
        argv = [str(self.video), "--group", "chin", "--count", str(len(BURST)),
                "--set", f"detector={self.models[0]}", "--set", f"classifier={self.models[1]}",
                "--out", str(out / "reports"), *[str(a) for a in extra]]
        if shadow is not None:
            out.mkdir(parents=True)
            settings = out / "decisions_shadow.json"
            settings.write_text(json.dumps(shadow), encoding="utf-8")
            argv += ["--decisions-config", str(settings), "--decisions-out", str(out / "decisions")]
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main(argv, ai=FakeAI())
        self.assertEqual(code, 0, printed.getvalue()[-3000:])
        (report,) = (out / "reports").glob("replay_*.json")
        report = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual("decisions" in report, shadow is not None)
        return report


# ---------------------------------------------------------------- test


class PipelineShadowTests(ReplayCase):
    """Tiêu chí 6.3.5 và 6.3.1. Trong suốt mỗi test, mọi lần mở socket đều bị chặn (mục 6.1,
    test_decisions_no_network): lượt chạy với client giả không bao giờ được thử nối mạng."""

    def setUp(self):
        super().setUp()
        self.connects = guard_sockets(self)
        # Tự kiểm: chốt chặn có hiệu lực thật (lần nối thử bị chặn và được ghi lại, không có gói tin nào đi ra).
        probe = socket.socket()
        try:
            with self.assertRaises(OSError):
                probe.connect(("127.0.0.1", 9))
        finally:
            probe.close()
        self.assertEqual(self.connects, [("127.0.0.1", 9)])
        self.connects.clear()

    def assert_no_connection(self):
        self.assertEqual(self.connects, [], "lượt chạy với client giả đã thử mở kết nối mạng")

    def runtime(self, number, name):
        """ShadowRuntime thật với client giả (cấu hình client = "fake", qua cổng như replay); put() chặn như
        replay --mode all, vì cảnh chạy mọi khung."""
        cfg = config(client="fake", crop=CROP, retry={"backoff_base_s": 0.0})
        return ShadowRuntime(cfg, SCHEMA, RunInfo("replay", f"canh-{number:03d}"), self.folder / f"canh{number:03d}",
                             flags=GateFlags(), source=SourceInfo("clip", name, ("0" * 64,)), block_submit=True)

    def test_tracker_scenes_give_the_same_events_without_with_a_broken_and_with_the_real_observer(self):
        items = 0
        for number, case in enumerate(tracker_scenes() + demo_scenes()):
            with self.subTest(case[0]):
                plain, _ = play(case)
                for _, event in plain:
                    self.assertLessEqual(set(EVENT_KEYS), set(event))
                # Observer luôn ném lỗi: lỗi chỉ được đếm, không bao giờ ra khỏi process() hay observe_events().
                broken = RaisingObserver()
                found, pipeline = play(case, broken)
                self.assertEqual(comparable(found), comparable(plain))
                self.assertGreater(pipeline.observer_errors, 0)
                self.assertGreater(broken.calls["on_crops"], 0)
                self.assertGreater(broken.calls["on_events"], 0)
                # ShadowObserver thật, client giả: event y hệt, và mỗi ITEM đúng một bản ghi sau drain().
                runtime = self.runtime(number, case[0])
                found, pipeline = play(case, runtime.observer)
                summary = runtime.drain()
                self.assertEqual(comparable(found), comparable(plain))
                self.assertEqual(pipeline.observer_errors, 0)
                records = sorted(shadow_records(summary), key=lambda r: r["seq"])
                self.assertEqual([(r["seq"], r["track_id"], r["lane"], r["local"]["route"]) for r in records],
                                 [(e["seq"], e["track_id"], e["lane"], e["route"]) for _, e in plain])
                self.assertEqual(summary["decisions_drain"]["abandoned"], 0)
                items += len(plain)
        self.assertGreater(items, 50)  # các cảnh thật sự có lệnh để so
        self.assert_no_connection()

    def test_observer_that_mutates_events_and_lists_changes_neither_events_nor_replay_items(self):
        mutated = 0
        for case in tracker_scenes() + demo_scenes():
            with self.subTest(case[0]):
                plain, _ = play(case)
                observer = MutatingObserver()
                found, _ = play(case, observer)
                # `found` giữ đúng các dict mà process() trả về: observer chỉ được sửa bản sao sâu.
                self.assertEqual(comparable(found), comparable(plain))
                self.assertEqual(observer.tried("event"), len(plain))  # mọi ITEM đều tới tay observer
                mutated += observer.done.get("event", 0)
        self.assertGreater(mutated, 50)  # bản sao event sửa được, và đã bị sửa thật
        # Qua đúng tools/replay.py: lệnh ITEM và số khung không đổi khi observer của shadow sửa mọi thứ nó nhận.
        off = self.replay()
        observer = MutatingObserver()
        with mock.patch("decisions_shadow.observer.ShadowObserver.on_crops",
                        lambda shadow, *args: observer.on_crops(*args)), \
                mock.patch("decisions_shadow.observer.ShadowObserver.on_events",
                           lambda shadow, *args: observer.on_events(*args)):
            on = self.replay(shadow={"enabled": True, "client": "fake", "crop": CROP})
        self.assertEqual(on["items"], off["items"])
        self.assertEqual(on["frames"], off["frames"])
        self.assertEqual(len(on["items"]), len(BURST))
        self.assertEqual(observer.tried("event"), len(BURST))
        self.assertGreater(observer.tried("sightings"), 0)
        self.assert_no_connection()

    @staticmethod
    def frame_note(observer):
        return (f"observer ghi được vào khung {observer.done.get('frame', 0)} lần, bị từ chối "
                f"{observer.refused.get('frame', 0)} lần")

    # Hai test dưới đây ghim việc on_crops chỉ nhận khung CHỈ ĐỌC (hoặc một bản sao). Các crop mà classifier đọc ngay
    # sau on_crops là view NumPy vào chính khung hình đó, nên observer ghi được vào khung là đổi được phiếu, rồi route
    # và probabilities của ITEM: trước khi pipeline đưa view chỉ đọc (2026-10-21), tô đen khung biến lệnh R thành X,
    # cả trong process() lẫn trong danh sách lệnh của replay.
    def test_observer_that_writes_into_the_frame_does_not_change_the_events(self):
        # Clip cụm 8 hạt dựng trong bộ nhớ, AI giả đọc màu giữa crop: tô đen khung trước classify là đổi được phiếu.
        plain, _ = play_belt()
        observer = MutatingObserver(write_frame=True)
        found, _ = play_belt(observer)
        self.assertEqual(len(plain), len(BURST))
        self.assertEqual(observer.tried("frame"), BURST_FRAMES)
        self.assertEqual(comparable(found), comparable(plain), self.frame_note(observer))
        self.assert_no_connection()

    def test_observer_that_writes_into_the_frame_does_not_change_the_replay_items(self):
        off = self.replay()
        observer = MutatingObserver(write_frame=True)
        with mock.patch("decisions_shadow.observer.ShadowObserver.on_crops",
                        lambda shadow, *args: observer.on_crops(*args)), \
                mock.patch("decisions_shadow.observer.ShadowObserver.on_events",
                           lambda shadow, *args: observer.on_events(*args)):
            on = self.replay(shadow={"enabled": True, "client": "fake", "crop": CROP})
        self.assertGreater(observer.tried("frame"), 0)
        self.assertEqual(on["items"], off["items"], self.frame_note(observer))
        self.assert_no_connection()


class MockBurstTests(ReplayCase):
    """Kế hoạch mục 6.4 qua server giả 127.0.0.1 (tools/decisions_mock_server.py) trễ 1 s mỗi request. Replay không
    ngủ theo giờ clip, nên cả cụm ITEM tới hàng đợi trong một phần nhỏ của giây: tải còn dồn hơn ngoài máy thật.
    Mọi kết nối ra địa chỉ khác 127.0.0.1 bị chặn."""

    def setUp(self):
        super().setUp()
        self.connects = guard_sockets(self, allow=lambda address: address[0] == "127.0.0.1")

    def start_mock(self, **scenario):
        server, thread, port = decisions_mock_server.serve(0, scenario)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, port

    @staticmethod
    def mock_config(port, **override):
        data = {"enabled": True, "client": "mock", "mock_endpoint": f"http://127.0.0.1:{port}/v1/decisions",
                "crop": CROP, "retry": {"backoff_base_s": 0.0}}
        data.update(override)
        return data

    def check_one_record_per_item(self, report):
        records = sorted(shadow_records(report["decisions"]), key=lambda r: r["seq"])
        self.assertEqual([(r["seq"], r["track_id"], r["lane"], r["local"]["route"]) for r in records],
                         [(i["seq"], i["track_id"], i["lane"], i["route"]) for i in report["items"]])
        self.assertEqual(report["decisions"]["decisions_drain"]["abandoned"], 0)
        return records

    def test_burst_of_eight_items_in_realtime_mode_loses_no_fruit(self):
        server, port = self.start_mock(latency_s=1.0)
        realtime = ("--mode", "realtime", "--process-ms", "50")
        off = self.replay(*realtime)
        on = self.replay(*realtime, "--decisions-client", "mock", shadow=self.mock_config(port))
        self.assertEqual(on["items"], off["items"])
        self.assertEqual(len(on["items"]), 8)
        self.assertLessEqual(on["items"][-1]["seconds"] - on["items"][0]["seconds"], 10.0)
        decisions = on["decisions"]
        records = self.check_one_record_per_item(on)
        self.assertEqual(decisions["observer"]["queue_full"], 0)
        self.assertEqual([r["seq"] for r in records if "queue_full" in r["derived"]["review_reasons"]], [])
        self.assertEqual([r["request"]["state"] for r in records], ["succeeded"] * 8)
        self.assertEqual(len(server.state.received), len(records))
        self.assertTrue(all(row["auth_ok"] for row in server.state.received))  # key giả cố định của client mock
        self.assertEqual(set(self.connects), {("127.0.0.1", port)})

    def test_mode_all_through_the_mock_with_one_second_latency(self):
        server, port = self.start_mock(latency_s=1.0)
        off = self.replay()
        on = self.replay("--decisions-client", "mock", shadow=self.mock_config(port))
        self.assertEqual(on["items"], off["items"])
        self.assertEqual(on["frames"], off["frames"])
        decisions = on["decisions"]
        records = self.check_one_record_per_item(on)
        self.assertEqual(decisions["observer"]["queue_full"], 0)
        reasons = [reason for r in records for reason in r["derived"]["review_reasons"]]
        self.assertNotIn("queue_full", reasons)
        self.assertNotIn("stale", reasons)
        self.assertEqual([r["request"]["state"] for r in records], ["succeeded"] * len(on["items"]))
        self.assertEqual(len(server.state.received), len(records))
        self.assertEqual(set(self.connects), {("127.0.0.1", port)})

    def test_blocking_put_waits_for_a_two_slot_queue_and_one_worker(self):
        server, port = self.start_mock(latency_s=1.0)
        tiny = self.mock_config(port, queue={"max_size": 2, "workers": 1})
        off = self.replay()
        on = self.replay("--decisions-client", "mock", shadow=tiny)
        self.assertEqual(on["items"], off["items"])
        records = self.check_one_record_per_item(on)
        # 8 hạt tới trong vài chục ms, mỗi request mất 1 s, hàng chỉ có 2 chỗ: không hạt nào bị bỏ, tức put() đã chờ.
        self.assertEqual([r["request"]["state"] for r in records], ["succeeded"] * 8)
        self.assertEqual(on["decisions"]["observer"]["queue_full"], 0)
        self.assertLessEqual(on["decisions"]["max_queue_depth"], 2)
        self.assertEqual(len(server.state.received), 8)
        # Đối chứng: cùng hàng 2 chỗ, nhưng --mode realtime dùng put_nowait: hàng đầy thì hạt ra queue_full ngay.
        control = self.replay("--mode", "realtime", "--process-ms", "50", "--decisions-client", "mock", shadow=tiny)
        records = self.check_one_record_per_item(control)
        full = [r["seq"] for r in records if r["derived"]["review_reasons"] == ["queue_full"]]
        self.assertGreater(len(full), 0)
        self.assertEqual(control["decisions"]["observer"]["queue_full"], len(full))
        self.assertEqual(len(server.state.received), 8 + len(records) - len(full))
        self.assertEqual(set(self.connects), {("127.0.0.1", port)})


if __name__ == "__main__":
    unittest.main()
