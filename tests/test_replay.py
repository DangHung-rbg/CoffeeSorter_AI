import contextlib, hashlib, io, json, os, queue, shutil, subprocess, sys, tempfile, threading, unittest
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
from quay_video import ClipWriter, sha256_file, update_summary
from video_thread import LatestCamera

SIZE = (320, 480)  # rộng, cao; cấu hình mặc định chia ảnh thành 4 làn rộng 80 px
GATE = 0.8 * SIZE[1]
PERIOD = 1 / 30
BELT = (40, 110, 30)
PAINT = {"U": (0, 230, 230), "R": (0, 0, 230), "D": (230, 0, 0), "X": (230, 230, 230)}
VOTES = {"U": [0, 1, 0, 0, 0], "R": [0, 0, 1, 0, 0], "D": [0, 0, 0, 1, 0], "X": [0.2] * 5}
LAST_AGE = 36  # hạt được vẽ từ y=32, mỗi khung đi 12 px, tới y=464
CUT_WARNING = "Clip bị cắt giữa chừng (camera mất hình); số hạt đã nhập không còn đúng, hãy quay lại nhóm này."
DEV_CLIPS = Path(os.environ.get("COFFEE_DEV_CLIPS", "D:/Project/coffee-sorter-ai/tests/video"))
V2 = DEV_CLIPS / "1791356435320_8819735859428398127_8819735859428398127.mp4"


def belt_frame(index, fruits=()):
    """Băng tải xanh; số khung nằm trong dải mã vạch tối ở mép trên; mỗi hạt là một ô màu 24 px đi xuống.

    Hạt là (làn, khung bắt đầu, nhóm[, tuổi đầu tiên được thấy]).
    """
    frame = np.full((SIZE[1], SIZE[0], 3), BELT, np.uint8)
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


def write_clip(folder, name, group, frames, fruits=(), count_in=0, count_out=None, split=None, stamps=None, **extra):
    """Ghi clip bằng ClipWriter của công cụ ghi hình; `split` là số khung của phần 1 nếu muốn clip hai phần."""
    stamps = stamps or [50.0 + i * PERIOD for i in range(frames)]
    info = {"session": "buoi1", "group": group, "group_label": group, "count_in": count_in, "count_out": count_out,
            "note": "", "clip": name, **extra}
    bounds = [0, frames] if split is None else [0, split, frames]
    sidecars = []
    for part, (start, stop) in enumerate(zip(bounds, bounds[1:]), 1):
        stem = Path(folder) / (name if part == 1 else f"{name}_p{part:02d}")
        writer = ClipWriter(stem, SIZE, dict(info, part=part))
        for index in range(start, stop):
            writer.write(belt_frame(index, fruits), stamps[index])
        writer.close("stop" if stop == frames else "rollover")
        sidecars.append(Path(f"{stem}.json"))
    return sidecars


def write_plain_video(path, frames, fruits=(), fps=20.0):
    writer = cv2.VideoWriter(str(path), cv2.CAP_OPENCV_MJPEG, cv2.VideoWriter_fourcc(*"MJPG"), fps, SIZE)
    for index in range(frames):
        writer.write(belt_frame(index, fruits))
    writer.release()


def summary(report):
    return [(item["frame"], item["lane"], item["route"], item["observations"]) for item in report["items"]]


def git(folder, *command):
    return subprocess.run(["git", "-C", str(folder), *command], capture_output=True, text=True, encoding="utf-8")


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
    def test_two_part_clip_is_read_in_order_with_one_continuous_clock(self):
        # Camera đứng 0,2 giây trước khung 10; chu kỳ trung vị của phần 1 vẫn là 1/30 giây.
        stamps, stamp = [], 50.0
        for index in range(50):
            stamp += 0.0 if index == 0 else 0.2 if index == 10 else PERIOD
            stamps.append(stamp)
        first, second = write_clip(self.clips, "chin_a", "chin", 50, count_in=1, split=30, stamps=stamps)
        clip = replay.open_clip(second.with_suffix(".avi"))
        self.assertEqual((clip.name, clip.kind, clip.time_source, clip.group), ("chin_a", "recorder", "csv", "chin"))
        self.assertEqual([entry["frames"] for entry in clip.files], [30, 20])
        self.assertEqual([entry["sha256"] for entry in clip.files],
                         [sha256_file(first.with_suffix(".avi")), sha256_file(second.with_suffix(".avi"))])
        self.assertEqual({entry["sha256_source"] for entry in clip.files}, {"computed"})
        read = list(clip.frames())
        self.assertEqual([index for index, _, _ in read], list(range(50)))
        self.assertEqual([frame_number(frame) for _, _, frame in read], list(range(50)))
        # Phần 2 bắt đầu lại từ 0 trong .csv; công cụ nối nó sau khung cuối của phần 1 một chu kỳ trung vị.
        expected = [value - stamps[0] for value in stamps[:30]]
        expected += [expected[-1] + PERIOD + value - stamps[30] for value in stamps[30:]]
        for (_, seconds, _), wanted in zip(read, expected):
            self.assertAlmostEqual(seconds, wanted, places=5)
        self.assertEqual(replay.open_clip(first).times, clip.times)
        self.assertEqual([frame_number(frame) for _, _, frame in clip.frames(28, 33)], [28, 29, 30, 31, 32])

    def test_seconds_offset_written_by_the_recorder_wins_and_hash_is_verified(self):
        first, second = write_clip(self.clips, "chin_b", "chin", 40, count_in=1, split=30)
        update_summary(second, seconds_offset=7.5)
        quay_video.add_hash(first)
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
        (sidecar,) = write_clip(self.clips, "chin_c", "chin", 12, count_in=1)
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
        with self.assertRaisesRegex(replay.ClipError, "FILE VIDEO HỎNG: chin_c.avi có 12 khung nhưng .csv có 11"):
            replay.open_clip(sidecar)
        table.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(len(replay.open_clip(sidecar).times), 12)
        update_summary(sidecar, frames=99)  # file .json của một clip khác bị chép đè lên
        with self.assertRaisesRegex(replay.ClipError, "chin_c.json ghi 99 khung nhưng chin_c.avi có 12 khung"):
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
        (lost,) = write_clip(self.clips, "chin_y", "chin", 12, count_in=1)
        lost.unlink()
        with self.assertRaisesRegex(replay.ClipError, "thiếu chin_y.json"):
            replay.open_clip(lost.with_suffix(".avi"), group="chin", count=1)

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
        (cut,) = write_clip(self.clips, "chin_r", "chin", 45, [(1, 0, "R")], count_in=1)
        self.assertEqual(self.run_tool(cut)[0], 0)
        for reason in ("camera_error", "window_closed", "disk_full", None):
            update_summary(cut, ended_by=reason, warnings=[CUT_WARNING])
            with self.assertRaisesRegex(replay.ClipError, "bị cắt giữa chừng", msg=reason):
                replay.open_clip(cut)
        self.ai.seen.clear()
        code, printed, report = self.run_tool(cut)
        self.assertEqual((code, report, self.ai.seen), (2, None, []))
        self.assertIn("Hãy quay lại nhóm này", printed)
        # Clip nhiều phần: cách kết thúc nằm ở phần cuối, phần 1 luôn ghi "rollover".
        first, second = write_clip(self.clips, "kho_r", "kho", 50, [(1, 0, "D")], count_in=1, split=30)
        self.assertEqual(replay.open_clip(first).describe()["ended_by"], "stop")
        update_summary(second, ended_by="camera_error")
        with self.assertRaisesRegex(replay.ClipError, "kết thúc vì 'camera_error'"):
            replay.open_clip(first)
        # Băng tải trống bị cắt sớm vẫn đúng là 0 hạt: clip được chạy, kèm cảnh báo của lúc quay.
        (empty,) = write_clip(self.clips, "bang-tai-trong_r", "bang-tai-trong", 40)
        update_summary(empty, ended_by="camera_error", warnings=[CUT_WARNING])
        code, printed, report = self.run_tool(empty)
        self.assertEqual((code, report["clip"]["ended_by"], report["clip"]["warnings"]), (0, "camera_error", [CUT_WARNING]))
        self.assertIn(f"CẢNH BÁO lúc quay: {CUT_WARNING}", printed)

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
        first, second = write_clip(self.clips, "chin_t", "chin", 50, [(1, 0, "R")], count_in=1, split=30)
        update_summary(first, warnings=["Ảnh tối; thêm đèn."], estimated_missing_frames=2)
        update_summary(second, warnings=["Ảnh tối; thêm đèn.", "Mất khoảng 3 khung hình."], estimated_missing_frames=3)
        code, printed, report = self.run_tool(first)
        clip = report["clip"]
        self.assertEqual(clip["warnings"], ["Ảnh tối; thêm đèn.", "Mất khoảng 3 khung hình."])
        self.assertEqual((clip["ended_by"], clip["estimated_missing_frames"]), ("stop", 5))
        self.assertIn("CẢNH BÁO lúc quay: Ảnh tối; thêm đèn.", printed)
        self.assertIn("CẢNH BÁO lúc quay: Mất khoảng 3 khung hình.", printed)
        # Cảnh báo do chính công cụ ghi hình viết cũng tới nơi.
        (short,) = write_clip(self.clips, "kho_t", "kho", 12, count_in=1)
        self.assertIn("Clip quá ngắn (dưới 30 khung hình).", self.run_tool(short)[2]["clip"]["warnings"])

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
        # Bấm dừng đúng lúc công cụ ghi hình vừa cắt sang phần mới: phần cuối không có khung nào.
        (first,) = write_clip(self.clips, "chin_o", "chin", 35, [(1, 0, "R")], count_in=1)
        update_summary(first, ended_by="rollover")
        info = json.loads(first.read_text(encoding="utf-8"))
        ClipWriter(self.clips / "chin_o_p02", SIZE, dict(info, part=2)).close("stop")
        clip = replay.open_clip(first)
        self.assertEqual((len(clip.files), len(clip.times)), (1, 35))
        self.assertEqual(summary(self.run_tool(first)[2]), [(30, 1, "R", 31)])
        ClipWriter(self.clips / "chin_p", SIZE, {"group": "chin", "count_in": 1, "clip": "chin_p", "part": 1}).close("stop")
        with self.assertRaisesRegex(replay.ClipError, "không có khung hình nào"):
            replay.open_clip(self.clips / "chin_p.json")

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
        self.assertEqual({replay.base_group(group) for group in replay.KNOWN_GROUPS if replay.is_sealed(group)},
                         set(replay.FRUIT_GROUPS))
        self.assertEqual([replay.name_group(stem) for stem in ("chin_20261008-101500", "Kiem-tra-kho_1_p02", "plain", "do_1")],
                         ["chin", "kiem-tra-kho", None, None])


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
        # Camera đứng 0,2 giây trước khung 40, rồi khung 70–75 dồn về cách nhau 2 ms (lúc đó băng tải đã trống).
        stamps, stamp = [], 50.0
        for index in range(80):
            stamp += 0.0 if index == 0 else 0.2 if index == 40 else 0.002 if 70 <= index < 76 else PERIOD
            stamps.append(stamp)
        (sidecar,) = write_clip(self.clips, "khong-chac_b", "khong-chac", 80, self.FRUITS, count_in=3, stamps=stamps)
        times = replay.open_clip(sidecar).times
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
        (sidecar,) = write_clip(self.clips, "chin_f", "chin", 5, count_in=1)
        for args in (["--mode", "every"], ["--step", 2], ["--process-ms", 50], ["--mode", "every", "--step", 0],
                     ["--mode", "realtime", "--process-ms", -1], ["--frames", "0:3"], ["--phase", 1],
                     ["--mode", "every", "--step", 2, "--phase", 2], ["--mode", "every", "--step", 2, "--phase", -1],
                     ["--mode", "realtime", "--phase", 5], ["--tolerance", -0.1]):
            code, printed, report = self.run_tool(sidecar, *args)
            self.assertEqual((code, report, self.ai.seen), (2, None, []), args)
            self.assertIn("KHÔNG CHẠY", printed)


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
        # Đưa đích danh file đó bằng --settings thì nó được dùng, và chiều chạy sai cho ra 0 lệnh.
        code, printed, report = self.run_tool(sidecar, "--settings", saved)
        self.assertEqual((report["settings"]["direction"], summary(report)), ("up", []))
        self.assertIn('direction = "up"', printed)

    def test_effective_settings_reach_the_pipeline_and_the_report(self):
        fruits = [(1, 0, "R"), (2, 3, "R"), (3, 6, "R"), (4, 9, "R")]
        stored = {"lanes": [[[0.25, 0], [0.75, 0], [0.75, 1], [0.25, 1]]], "trigger_fraction": 0.5, "direction": "up"}
        (sidecar,) = write_clip(self.clips, "chin_h", "chin", 50, fruits, count_in=4, app_settings=stored)
        code, printed, report = self.run_tool(sidecar)
        self.assertEqual(report["settings_sources"], ["config.DEFAULTS", "--set detector", "--set classifier"])
        self.assertEqual([item["lane"] for item in report["items"]], [1, 2, 3, 4])
        code, printed, report = self.run_tool(sidecar, "--use-clip-settings")
        self.assertEqual((report["settings"]["direction"], summary(report)), ("up", []))  # chiều lưu trong clip sai
        code, printed, report = self.run_tool(sidecar, "--use-clip-settings", "--set", "direction=down")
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
        self.assertEqual(score["per_route"], {"U": 1, "R": 2, "D": 0, "X": 2})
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
        self.assertIn("Đúng nhóm 2, sai nhóm 1, chưa chắc 2.", printed)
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
        (sidecar,) = write_clip(self.clips, "chin_j", "chin", 5, count_in=1)
        self.assertEqual(self.run_tool(sidecar, "--group", "chin")[0], 2)
        self.assertEqual(self.run_tool(sidecar, "--count", 3)[0], 2)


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
        self.assertEqual(totals["chin"], {"clips": 1, "expected": 3, "items": 3, "U": 0, "R": 3, "D": 0, "X": 0, "extra": 0,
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
        self.assertRegex(printed, r"chin_1\s+chin\s+60\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+3\s+0\s+100\.0\s+0\n")
        self.assertRegex(printed, r"TỔNG 1 clip\s+kho\s+-\s+-\s+2\s+2\s+0\s+0\s+0\s+2\s+0\s+2\s+0\s+100\.0\s+0\n")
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
        # Clip bị cắt giữa chừng: công cụ ghi hình đã báo số hạt không còn đúng.
        update_summary(sidecars["chin"], ended_by="camera_error", warnings=[CUT_WARNING])
        code, printed, report = self.run_session()
        self.assertEqual((code, report["verdict"], [entry["clip"] for entry in report["refused"]]), (1, "fail", ["chin_1"]))
        self.assertIn("bị cắt giữa chừng", report["refused"][0]["reason"])
        update_summary(sidecars["chin"], ended_by="stop", warnings=[])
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
        self.assertRegex(printed, r"chin_1\s+chin\s+60\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+3\s+0\s+100\.0\s+0\s+3\s+0\s+0\n")
        self.assertRegex(printed, r"bang-tai-trong_1\s+bang-tai-trong\s+30\s+0\s+0\s+0\s+0\s+0\s+0\s+0\s+0\s+-\s+-\s+-\s+0\s+-\s+-\s+-\n")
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
        self.assertRegex(printed, r"chin_1\s+chin\s+80\s+0\s+3\s+3\s+0\s+0\s+3\s+0\s+0\s+3\s+0\s+100\.0\s+0\s+2\s+1\s+1\n")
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
        self.assertRegex(printed, r"chin_1\s+chin\s+70\s+0\s+5\s+4\s+-1\s+1\s+2\s+0\s+1\s+2\s+1\s+40\.0\s+0\n")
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
