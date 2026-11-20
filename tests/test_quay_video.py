import csv, json, os, queue, sys, tempfile, threading, time, unittest
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import quay_video
from quay_video import ClipWriter, Recorder, clip_stem, safe_name, sha256_file, unique_stem, warnings_for

INFO = {"session": "buoi1", "group": "chin", "group_label": "Chín", "count_in": 12, "count_out": None}
PORTRAIT = (240, 320)  # (rộng, cao): hình DỌC như điện thoại gắn trên băng tải
Usage = namedtuple("Usage", "total used free")
# Các hàm hiện hộp thoại thật; WindowTests thay chúng bằng bản không chặn, một test riêng kiểm tra bản thật.
REAL = {name: quay_video.RecorderWindow.__dict__[name]
        for name in ("warn", "ask_text", "choose", "confirm_close", "confirm_close_unsaved")}


def belt_frame(index, size=PORTRAIT):
    """Băng tải xanh, vách trắng, một hạt đỏ chạy từ trên xuống; số thứ tự khung nằm trong sáu ô xám ở trên."""
    w, h = size
    frame = np.zeros((h, w, 3), np.uint8)
    frame[:] = (40, 110, 30)
    cv2.circle(frame, (w // 2, 60 + 5 * (index % 40)), 22, (40, 40, 200), -1)
    cv2.rectangle(frame, (w - 30, 0), (w, h), (235, 235, 235), -1)
    for k in range(6):
        frame[0:24, 24 * k : 24 * (k + 1)] = 20 + 20 * ((index // 10**k) % 10)
    return frame


def frame_index(frame):
    """Đọc lại số thứ tự mà belt_frame đã vẽ (sống sót qua nén MJPEG)."""
    return sum(round((float(frame[6:18, 24 * k + 6 : 24 * k + 18].mean()) - 20) / 20) * 10**k for k in range(6))


def letterboxed(index, size=PORTRAIT):
    """Hình thật chỉ chiếm nửa giữa; nửa còn lại là hai dải đen trên và dưới như Camo thêm vào."""
    w, h = size
    frame = np.zeros((h, w, 3), np.uint8)
    frame[h // 4 : h - h // 4] = belt_frame(index, (w, h // 2))
    return frame


def black(index, size=PORTRAIT):
    return np.zeros((size[1], size[0], 3), np.uint8)


def flat_grey(index, size=PORTRAIT):
    return np.full((size[1], size[0], 3), 100 + index % 8, np.uint8)


def lit(level, index, size=PORTRAIT):
    """Hình phẳng có độ sáng `level`; một điểm ảnh đổi theo số thứ tự để hai khung liền nhau không bao giờ giống hệt."""
    frame = np.full((size[1], size[0], 3), level, np.uint8)
    frame[0, 0] = (index % 251, (index // 251) % 251, 7)
    return frame


def textured_frame(index, size=(1280, 720)):
    rng = np.random.default_rng(index)
    noise = rng.integers(0, 255, (size[1] // 4, size[0] // 4, 3), dtype=np.uint8)
    return cv2.resize(noise, size, interpolation=cv2.INTER_LINEAR)


class Clock:
    """Đồng hồ ảo: camera giả cộng thêm một chu kỳ mỗi lần đọc, nên số đo không phụ thuộc máy nhanh hay chậm."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeCapture:
    """Camera giả. frames: mất hình sau N khung. frozen: (từ, tới) lặp lại một hình. periods: chu kỳ riêng (giây)
    cho từng khung. gates: tới các khung này read() đứng chờ như camera treo, cho tới khi test gọi release()."""

    def __init__(self, *args, frames=10**6, delay=0.002, opened=True, maker=belt_frame, size=PORTRAIT, frozen=None,
                 gates=(), clock=None, period=1 / 30, periods=None, hold_release=False, reported=30.0):
        self.args, self.limit, self.delay, self.opened, self.maker, self.size = args, frames, delay, opened, maker, size
        self.reported = reported  # tốc độ khung camera tự khai (CAP_PROP_FPS); tốc độ thật là 1 / period
        self.frozen, self.clock, self.period, self.periods = frozen, clock, period, periods or {}
        self.gates = {index: (threading.Event(), threading.Event()) for index in gates}
        self.release_hold = threading.Event() if hold_release else None  # đóng thiết bị rất chậm
        self.release_called = threading.Event()
        self.index = 0
        self.released = False

    def blocked(self, index):
        return self.gates[index][0].is_set()

    def wait_blocked(self, index, timeout=10):
        return self.gates[index][0].wait(timeout)

    def release_gate(self, index=None):
        for key, (_, gate) in self.gates.items():
            if index is None or key == index:
                gate.set()
        if index is None and self.release_hold is not None:
            self.release_hold.set()

    def isOpened(self):
        return self.opened

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: self.reported, cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*"NV12"))}.get(prop, 0.0)

    def read(self):
        if self.index in self.gates:  # trước cả lúc mất hình: camera có thể đứng một lúc rồi mới báo mất
            blocked, gate = self.gates[self.index]
            blocked.set()
            gate.wait(30)
        if self.index >= self.limit:
            return False, None
        if self.delay:
            time.sleep(self.delay)
        if self.clock is not None:
            self.clock.now += self.periods.get(self.index, self.period)
        shown = self.index
        if self.frozen and self.frozen[0] <= self.index < self.frozen[1]:
            shown = self.frozen[0]
        self.index += 1
        return True, self.maker(shown, self.size)

    def release(self):
        self.release_called.set()
        if self.release_hold is not None:
            self.release_hold.wait(30)
        self.released = True


class DroppingWriter:
    """cv2.VideoWriter thật, nhưng sau `keep` khung thì lặng lẽ bỏ mọi lần ghi: đúng kiểu cv2 khi ổ đĩa đầy."""

    def __init__(self, inner, keep):
        self.inner, self.keep, self.count = inner, keep, 0

    def write(self, frame):
        if self.count < self.keep:
            self.inner.write(frame)
        self.count += 1

    def __getattr__(self, name):
        return getattr(self.inner, name)


def collect(recorder, wanted, timeout=10.0):
    """Đọc sự kiện của luồng ghi cho tới khi gặp loại `wanted`."""
    events, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = recorder.events.get(timeout=0.05)
        except Exception:
            continue
        events.append(event)
        if event[0] == wanted:
            return events
    raise AssertionError(f"không thấy sự kiện {wanted}; đã có {[e[0] for e in events]}")


def stored_indices(path):
    """Số thứ tự của từng khung đọc lại được từ file .avi."""
    cap = cv2.VideoCapture(str(Path(path).with_suffix(".avi")))
    found = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        found.append(frame_index(frame))
    cap.release()
    return found


def load(path):
    # Đọc qua hàm của chương trình (có khóa): trên Windows, mở file đúng lúc luồng tính mã đang đổi tên file tạm
    # đè lên nó thì bị từ chối trong tích tắc.
    return quay_video.read_summary(path)


def csv_rows(path):
    with open(Path(path).with_suffix(".csv"), encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class NamingTests(unittest.TestCase):
    def test_names_are_ascii_keep_their_letters_and_group_is_checked(self):
        self.assertEqual(safe_name(" 2026-10-07 buổi 1 "), "2026-10-07-buoi-1")
        self.assertEqual(safe_name("Đợt 2 – buổi sáng"), "Dot-2-buoi-sang")
        with self.assertRaises(ValueError):
            safe_name("…")
        stem = clip_stem("D:/x", "2026-10-07-buoi1", "chin", datetime(2026, 10, 7, 19, 30, 5))
        self.assertEqual(stem.as_posix(), "D:/x/2026-10-07-buoi1/chin_20261007-193005")
        with self.assertRaises(ValueError):
            clip_stem("D:/x", "a", "do", datetime.now())

    def test_unique_stem_never_reuses_an_existing_name(self):
        with tempfile.TemporaryDirectory() as folder:
            stem = Path(folder) / "chin_x"
            self.assertEqual(unique_stem(stem), stem)
            Path(f"{stem}.json").write_text("{}", encoding="utf-8")
            self.assertEqual(unique_stem(stem).name, "chin_x-2")
            Path(f"{stem}-2.avi").write_bytes(b"")
            self.assertEqual(unique_stem(stem).name, "chin_x-3")
            Path(f"{stem}-3.jpg").write_bytes(b"")  # ảnh khung đầu cũng là file của clip
            self.assertEqual(unique_stem(stem).name, "chin_x-4")

    def test_every_message_says_record_again_not_come_back(self):
        source = Path(quay_video.__file__).read_text(encoding="utf-8").lower()
        self.assertNotIn("quay lại", source)
        self.assertIn("ghi lại nhóm này", source)

    def test_public_interfaces_other_tools_rely_on(self):
        self.assertEqual(
            [slug for slug, _ in quay_video.GROUPS],
            ["bang-tai-trong", "chua-chin", "chin", "kho", "vat-khac", "khong-chac", "kiem-tra-chua-chin", "kiem-tra-chin",
             "kiem-tra-kho"],
        )
        # Tên nhóm trên màn hình ghi hình (30/10/2026): "kho" là quả khô; "vat-khac" là vật không phải quả cà phê.
        labels = dict(quay_video.GROUPS)
        self.assertEqual((labels["kho"], labels["vat-khac"], labels["kiem-tra-kho"]),
                         ("Khô", "Vật khác (không phải cà phê)", "KIỂM TRA: khô (túi kiểm tra)"))
        with tempfile.TemporaryDirectory() as folder:
            writer = ClipWriter(Path(folder) / "chin_api", PORTRAIT, INFO)  # ba tham số như trước
            writer.write(belt_frame(0), 5.0)
            summary = writer.close("stop")  # một tham số như trước
            with open(writer.paths[".csv"], encoding="utf-8") as handle:
                self.assertEqual(handle.readline().strip(), "frame,seconds,brightness,clipped_share")
        for field in ("file", "width", "height", "status", "ended_by", "error", "frames", "stored_frames", "bytes", "seconds",
                      "fps_measured", "frame_period_ms", "longest_gap_ms", "estimated_missing_frames", "identical_frames",
                      "longest_identical_run", "brightness_mean", "brightness_min", "brightness_max", "clipped_share_max",
                      "codec", "jpeg_quality", "avi_header_fps", "sha256", "warnings", *INFO):
            self.assertIn(field, summary)
        for field in ("leading_gap_ms", "trailing_gap_ms", "expected_fps", "flagged"):  # thêm sau; README có nói tới
            self.assertIn(field, summary)
        for field in ("camera_fps_measured", "expected_fps_source", "slow_seconds", "slow_fps", "brightness_drift",
                      "brightness_ripple", "warning_kinds", "remarks"):  # thêm ở lần sửa thứ ba; README có nói tới
            self.assertIn(field, summary)
        self.assertEqual((summary["warning_kinds"], summary["remarks"]), (["short"], []))
        recorder = Recorder("fake", None, None)
        self.assertEqual((recorder.source, recorder.part_bytes), ("fake", quay_video.PART_BYTES))
        self.assertIs(Recorder.clock, time.perf_counter)  # mặc định là đồng hồ thật của máy


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.stem = Path(self.folder.name) / "chin_x"

    def clip(self, frames=10):
        writer = ClipWriter(self.stem, PORTRAIT, INFO)
        for i in range(frames):
            writer.write(belt_frame(i), i / 30)
        writer.close("stop")
        return Path(f"{self.stem}.json")

    def test_count_and_hash_written_at_the_same_moment_are_both_kept(self):
        path = self.clip()
        real_save = quay_video.save_summary
        reading_done = threading.Event()

        def save(target, summary):
            if threading.current_thread().name.startswith("add_hash"):
                reading_done.set()  # luồng tính mã đã đọc .json (chưa có số hạt) và sắp ghi lại bản đó
                time.sleep(0.3)
            return real_save(target, summary)

        with patch.object(quay_video, "save_summary", save):
            hasher = threading.Thread(target=quay_video.add_hash, name="add_hash-test", args=(path,))
            hasher.start()
            self.assertTrue(reading_done.wait(5))
            quay_video.update_summary(path, count_out=11, count_out_note="")
            hasher.join(5)
        final = load(path)
        self.assertEqual(final["count_out"], 11)
        self.assertEqual(final["sha256"], sha256_file(f"{self.stem}.avi"))
        self.assertEqual(list(Path(self.folder.name).glob("*.tmp")), [])

    def test_any_hash_failure_leaves_a_trace_in_the_json(self):
        path = self.clip()
        with patch.object(quay_video, "sha256_file", side_effect=MemoryError("hết bộ nhớ")):
            quay_video.add_hash(path)
        final = load(path)
        self.assertIsNone(final["sha256"])
        self.assertIn("MemoryError", final["sha256_error"])

    def test_hash_is_written_once_a_program_holding_the_json_lets_go(self):
        path = self.clip()
        real_update, calls, events = quay_video.update_summary, [], queue.SimpleQueue()

        def update(target, **fields):  # diệt virus / đồng bộ / xem trước của Explorer giữ file .json một lúc
            calls.append(fields)
            if len(calls) <= 5:
                raise PermissionError(13, "Access is denied", str(target))
            return real_update(target, **fields)

        with patch.object(quay_video, "update_summary", update), patch.object(quay_video, "HASH_RETRY_DELAY", 0):
            quay_video.add_hash(path, events)
        self.assertEqual(len(calls), 6)
        self.assertEqual(load(path)["sha256"], sha256_file(f"{self.stem}.avi"))
        self.assertTrue(events.empty())
        self.assertEqual(list(Path(self.folder.name).glob("*.sha256")), [])
        self.assertGreaterEqual(quay_video.HASH_TRIES * quay_video.HASH_RETRY_DELAY, 5.0)  # thật sự chờ nhiều giây

    def test_a_hash_that_cannot_be_written_goes_to_a_side_file_and_is_reported(self):
        path = self.clip()
        calls, events = [], queue.SimpleQueue()

        def refuse(target, **fields):
            calls.append(fields)
            raise PermissionError(13, "Access is denied", str(target))

        with patch.object(quay_video, "update_summary", refuse), patch.object(quay_video, "HASH_RETRY_DELAY", 0):
            quay_video.add_hash(path, events)
            quay_video.add_hash(path)  # không có hàng đợi sự kiện (gọi kiểu cũ) cũng không được vỡ
        self.assertEqual(len(calls), 2 * quay_video.HASH_TRIES)
        self.assertIsNone(load(path)["sha256"])  # .json không ghi được ...
        digest = sha256_file(f"{self.stem}.avi")
        self.assertEqual(Path(f"{self.stem}.sha256").read_text(encoding="utf-8"), f"{digest} *chin_x.avi\n")  # ... mã vẫn còn
        self.assertEqual(events.get_nowait(), ("hash_failed", "chin_x.avi", "chin_x.sha256"))  # và cửa sổ được báo
        self.assertTrue(events.empty())
        # Clip đã bị người dùng xóa trong lúc tính mã: không còn gì để ghi, không tạo file lạc, không báo gì.
        Path(f"{self.stem}.sha256").unlink()
        path.unlink()
        quay_video.add_hash(path, events)
        self.assertTrue(events.empty())
        self.assertEqual(list(Path(self.folder.name).glob("*.sha256")), [])

    def test_system_errors_are_told_briefly_in_vietnamese(self):
        denied = PermissionError(13, "Access is denied", "D:\\a\\rat\\dai\\chin_x.json.123.tmp", 5, "D:\\a\\rat\\dai\\chin_x.json")
        self.assertEqual(quay_video.error_text(denied), "file đang bị chương trình khác giữ hoặc không được phép ghi")
        self.assertEqual(quay_video.error_text(FileNotFoundError(2, "No such file", "x")), "không tìm thấy file hoặc thư mục")
        try:
            json.loads("{")
        except ValueError as exc:
            self.assertEqual(quay_video.error_text(exc), "file .json bị hỏng, không đọc được")
        self.assertEqual(quay_video.error_text(RuntimeError("Không tạo được file video: x.avi")), "Không tạo được file video: x.avi")
        self.assertNotIn("rat\\dai", quay_video.error_text(OSError(28, "No space left on device", "D:\\a\\rat\\dai\\x")))
        # Các lỗi khác của Windows cũng không tới người dùng bằng tiếng Anh.
        exists = FileExistsError(17, "Cannot create a file when that file already exists", "D:\\a\\x", 183)
        self.assertEqual(quay_video.error_text(exists), "đã có một file trùng tên ở đường dẫn này (không phải thư mục)")
        self.assertEqual(quay_video.error_text(OSError(28, "No space left on device", "D:\\x")), "ổ đĩa đã đầy")
        self.assertEqual(quay_video.error_text(OSError(22, "There is not enough space on the disk", "D:\\x", 112)), "ổ đĩa đã đầy")
        self.assertEqual(quay_video.error_text(OSError(13, "The device is not ready", "E:\\", 21)), "ổ đĩa chưa sẵn sàng")
        self.assertEqual(quay_video.error_text(OSError(5, "Input/output error", "D:\\x")), "lỗi hệ thống (mã 5)")
        self.assertEqual(quay_video.error_text(OSError(22, "The parameter is incorrect", "D:\\x", 87)), "lỗi hệ thống (mã 87)")
        self.assertEqual(quay_video.error_text(FileExistsError("Đã có file, không ghi đè: x.avi")), "Đã có file, không ghi đè: x.avi")
        self.assertEqual(quay_video.error_text(OSError("không nén được ảnh")), "không nén được ảnh")

    def test_a_refused_json_write_is_retried_and_leaves_no_temp_file(self):
        real_save, calls = quay_video.save_summary, []

        def save(target, summary):
            calls.append(summary.get("status"))
            if calls == ["recording", "complete"]:
                raise PermissionError(13, "Access is denied", str(target))
            return real_save(target, summary)

        with patch.object(quay_video, "save_summary", save), patch.object(quay_video, "SAVE_RETRY_DELAY", 0):
            path = self.clip()
        self.assertEqual(calls, ["recording", "complete", "complete"])
        self.assertEqual(load(path)["status"], "complete")
        occupied = Path(self.folder.name) / "la-thu-muc.json"
        occupied.mkdir()
        with self.assertRaises(OSError):  # đổi tên thật sự bị từ chối: không để lại file tạm
            quay_video.save_summary(occupied, {"status": "complete"})
        self.assertEqual(list(Path(self.folder.name).rglob("*.tmp")), [])

    def test_leftovers_of_earlier_runs_are_found(self):
        folder = Path(self.folder.name)
        base = {"status": "complete", "group": "chin", "part": 1, "count_out": None, "width": 240, "height": 320}
        files = {
            "chin_a": base,
            "chin_b": dict(base, count_out=7),
            "chin_c": dict(base, count_out_note="không đếm được"),
            "chin_d": dict(base, usable=False),
            "chin_e_p02": dict(base, part=2),
            "bang-tai-trong_f": dict(base, group="bang-tai-trong"),
            "kho_g": dict(base, status="recording"),
        }
        for name, summary in files.items():
            (folder / f"{name}.json").write_text(json.dumps(summary), encoding="utf-8")
        self.assertEqual(quay_video.uncounted_clips(folder), ["chin_a.avi"])
        self.assertEqual(quay_video.unfinished_clips(folder), ["kho_g.avi"])

    def test_session_size_and_empty_belt_reference_only_use_good_clips(self):
        folder = Path(self.folder.name)
        self.assertIsNone(quay_video.session_size(folder))
        good = {"status": "complete", "ended_by": "stop", "warnings": [], "part": 1, "width": 240, "height": 320}

        def put(name, **fields):
            summary = dict(good, file=f"{name}.avi", **fields)
            (folder / f"{name}.json").write_text(json.dumps(summary), encoding="utf-8")

        put("bang-tai-trong_1", started_at="2026-10-07T10:00:00", status="recording", width=320, height=240)  # chưa đóng
        self.assertIsNone(quay_video.session_size(folder))
        put("bang-tai-trong_2", started_at="2026-10-07T10:05:00", usable=False)  # đã bị đánh dấu hỏng
        self.assertIsNone(quay_video.usable_empty_clip(folder, PORTRAIT))
        put("aa_3", started_at="2026-10-07T10:10:00", width=480, height=640)
        put("bang-tai-trong_4", started_at="2026-10-07T10:20:00")  # clip trống duy nhất dùng làm mốc được
        # Các clip mới hơn, mỗi clip hỏng một kiểu: không cái nào được chọn thay cho clip 4.
        put("bang-tai-trong_5", started_at="2026-10-07T10:30:00", warnings=["Ảnh tối"])
        put("bang-tai-trong_6", started_at="2026-10-07T10:31:00", ended_by="camera_error")
        put("bang-tai-trong_7", started_at="2026-10-07T10:32:00", status="recording")
        put("bang-tai-trong_8", started_at="2026-10-07T10:33:00", usable=False)
        put("bang-tai-trong_8b", started_at="2026-10-07T10:33:30", flagged=True)  # cửa sổ thấy sự cố lúc đang ghi
        put("bang-tai-trong_9", started_at="2026-10-07T10:34:00", width=480, height=640)
        put("bang-tai-trong_9_p02", started_at="2026-10-07T10:34:00", part=2)  # phần sau của một clip dài
        # Clip hoàn chỉnh ĐẦU TIÊN theo giờ bắt đầu (không theo tên file), kể cả khi sau đó nó bị đánh dấu hỏng.
        self.assertEqual(quay_video.session_size(folder), (240, 320, "bang-tai-trong_2.avi"))
        self.assertEqual(quay_video.usable_empty_clip(folder, PORTRAIT), "bang-tai-trong_4.avi")
        self.assertEqual(quay_video.usable_empty_clip(folder, (480, 640)), "bang-tai-trong_9.avi")  # đúng cỡ hình camera


    def test_files_of_a_session_folder_are_read_once_and_again_only_after_they_change(self):
        folder = Path(self.folder.name)
        path = self.clip(40)
        real_read, reads = quay_video.read_summary, []

        def counted(target):
            reads.append(Path(target).name)
            return real_read(target)

        with patch.object(quay_video, "read_summary", counted):
            for _ in range(3):  # ba lượt, như lúc bấm BẮT ĐẦU GHI trước đây
                self.assertEqual(quay_video.unfinished_clips(folder), [])
                self.assertEqual(quay_video.uncounted_clips(folder), ["chin_x.avi"])
                self.assertEqual(quay_video.session_size(folder), (240, 320, "chin_x.avi"))
                self.assertIsNone(quay_video.usable_empty_clip(folder, PORTRAIT))
            self.assertEqual(reads, ["chin_x.json"])  # trước đây: mười hai lần đọc
            # Chính chương trình ghi thêm vào file (số hạt nhặt lại): lần hỏi sau phải thấy nội dung mới.
            quay_video.update_summary(path, count_out=7, count_out_note="")
            seen = len(reads)
            self.assertEqual(quay_video.uncounted_clips(folder), [])
            self.assertEqual(len(reads), seen + 1)
            # Ổ đĩa có dấu giờ thô (exFAT: 2 giây): file do chính chương trình ghi lại, cùng cỡ và cùng giờ sửa, vẫn
            # phải được đọc lại chứ không lấy bản đã nhớ.
            quay_video.update_summary(path, count_out_note="a")
            self.assertEqual([found["count_out_note"] for _, found in quay_video.folder_summaries(folder)], ["a"])
            mark = path.stat()
            quay_video.update_summary(path, count_out_note="b")
            os.utime(path, ns=(mark.st_atime_ns, mark.st_mtime_ns))
            self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), (mark.st_size, mark.st_mtime_ns))
            self.assertEqual([found["count_out_note"] for _, found in quay_video.folder_summaries(folder)], ["b"])
            # Chương trình khác sửa file (cỡ file đổi): cũng được đọc lại. File hỏng thì báo là clip chưa đóng.
            path.write_text(json.dumps({"status": "recording", "group": "chin"}), encoding="utf-8")
            self.assertEqual(quay_video.unfinished_clips(folder), ["chin_x.avi"])
            path.write_text("{", encoding="utf-8")
            self.assertEqual(quay_video.unfinished_clips(folder), ["chin_x.json"])
            self.assertEqual(quay_video.uncounted_clips(folder), [])
            path.unlink()
            self.assertEqual((quay_video.unfinished_clips(folder), quay_video.session_size(folder)), ([], None))
        self.assertEqual(quay_video.unfinished_clips(folder / "khong-co"), [])  # thư mục chưa có thì không lỗi


class ClipWriterTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def stem(self, name):
        return Path(self.folder.name) / name

    def test_round_trip_keeps_every_frame_and_writes_metadata_first(self):
        stem = self.stem("buoi1") / "chin_20261007-193005"
        writer = ClipWriter(stem, PORTRAIT, INFO)
        started = load(f"{stem}.json")
        self.assertEqual((started["status"], started["count_in"], started["group"]), ("recording", 12, "chin"))
        self.assertEqual(quay_video.unfinished_clips(stem.parent), ["chin_20261007-193005.avi"])
        for i in range(45):
            writer.write(belt_frame(i), 100.0 + i / 30)
        summary = writer.close("stop")
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "stop"))
        self.assertEqual((summary["frames"], summary["stored_frames"]), (45, 45))
        self.assertEqual(summary["estimated_missing_frames"], 0)
        self.assertAlmostEqual(summary["fps_measured"], 30.0, places=1)
        self.assertEqual((summary["seconds_offset"], summary["trailing_gap_ms"]), (0.0, 0.0))
        self.assertEqual((summary["width"], summary["height"], summary["orientation"]), (240, 320, "portrait"))
        self.assertEqual(summary["black_border_share"], 0.0)
        self.assertEqual(summary["warnings"], [])
        self.assertEqual(load(f"{stem}.json"), summary)
        self.assertEqual(quay_video.unfinished_clips(stem.parent), [])
        rows = csv_rows(stem)
        self.assertEqual(len(rows), 45)
        self.assertEqual(rows[0]["seconds"], "0.000000")
        self.assertEqual(stored_indices(stem.with_name(stem.name + ".avi")), list(range(45)))
        cap = cv2.VideoCapture(f"{stem}.avi")
        cap.set(cv2.CAP_PROP_POS_FRAMES, 10)
        decoded = cap.read()[1]
        cap.release()
        self.assertLess(np.abs(decoded.astype(int) - belt_frame(10).astype(int)).mean(), 3.0)

    def test_first_frame_is_saved_as_a_picture_next_to_part_one_only(self):
        first = ClipWriter(self.stem("chin_a"), PORTRAIT, dict(INFO, part=1))
        later = ClipWriter(self.stem("chin_a_p02"), PORTRAIT, dict(INFO, part=2))
        for i in range(3):
            first.write(belt_frame(i + 7), i / 30)
            later.write(belt_frame(i + 7), i / 30)
        self.assertEqual((first.close("rollover")["first_frame"], later.close("stop")["first_frame"]), ("chin_a.jpg", None))
        self.assertEqual(sorted(p.name for p in Path(self.folder.name).glob("*.jpg")), ["chin_a.jpg"])
        data = np.frombuffer(self.stem("chin_a.jpg").read_bytes(), np.uint8)
        picture = cv2.imdecode(data, cv2.IMREAD_COLOR)
        self.assertEqual(picture.shape, (320, 240, 3))
        self.assertEqual(frame_index(picture), 7)  # đúng khung đầu tiên, không phải khung sau
        self.assertLess(np.abs(picture.astype(int) - belt_frame(7).astype(int)).mean(), 2.0)
        expected = cv2.imencode(".jpg", belt_frame(7), [cv2.IMWRITE_JPEG_QUALITY, 92])[1]
        self.assertEqual(len(data), len(expected))  # đúng chất lượng 92

    def test_first_frame_picture_never_slows_down_the_writing_thread(self):
        real_encode = cv2.imencode

        def slow_encode(*args, **kwargs):  # nén ảnh rất chậm (máy bận)
            time.sleep(0.3)
            return real_encode(*args, **kwargs)

        with patch.object(quay_video.cv2, "imencode", slow_encode):
            writer = ClipWriter(self.stem("chin_cham"), PORTRAIT, INFO)
            started = time.perf_counter()
            writer.write(belt_frame(0), 0.0)
            self.assertLess(time.perf_counter() - started, 0.2)  # luồng camera không đứng chờ nén ảnh
            summary = writer.close("stop")  # ... còn lúc đóng clip thì chờ ảnh được lưu xong
        self.assertEqual((summary["first_frame"], summary["first_frame_error"]), ("chin_cham.jpg", None))
        self.assertTrue(self.stem("chin_cham.jpg").exists())
        with patch.object(quay_video.cv2, "imencode", side_effect=cv2.error("không nén được")):
            writer = ClipWriter(self.stem("chin_loi"), PORTRAIT, INFO)
            writer.write(belt_frame(0), 0.0)
            summary = writer.close("stop")
        self.assertIsNone(summary["first_frame"])  # thiếu ảnh xem thử không làm hỏng clip, nhưng có ghi lại vì sao
        self.assertIn("không nén được", summary["first_frame_error"])
        self.assertEqual((summary["status"], summary["stored_frames"]), ("complete", 1))

    def test_black_border_counts_dark_rows_and_columns_and_tolerates_stray_pixels(self):
        bars = {"left": 50, "right": 100, "top": 100, "bottom": 100}
        frame = np.zeros((400, 600, 3), np.uint8)
        for colour in ((200, 0, 0), (0, 200, 0), (0, 0, 200)):  # hình chỉ sáng ở một kênh màu vẫn là hình
            frame[100:300, 50:500] = colour
            self.assertEqual(quay_video.black_border(frame), bars)
        self.assertEqual(quay_video.black_border(frame[::8, ::8]),
                         {"left": 7, "right": 12, "top": 13, "bottom": 12})  # cả trên mẫu 1/8 dùng cho hình xem trước
        # Dải "đen" của camera ảo không đen tuyệt đối: mức xám tới 24 vẫn là đen, 25 thì không.
        level = quay_video.BLACK_LEVEL
        self.assertEqual(level, 24)
        pillarbox = np.zeros((400, 600, 3), np.uint8)
        pillarbox[:, 50:500] = (40, 110, 30)
        pillarbox[:, :50] = level
        self.assertEqual(quay_video.black_border(pillarbox), {"left": 50, "right": 100, "top": 0, "bottom": 0})
        pillarbox[:, :50] = level + 1
        self.assertEqual(quay_video.black_border(pillarbox), {"left": 0, "right": 100, "top": 0, "bottom": 0})
        # Vài điểm nhiễu sáng nằm trong dải đen (dưới 1 % của hàng/cột) không làm dải đó bị đo ngắn đi ...
        frame[30, 20] = frame[30, 300] = frame[350, 560] = (255, 255, 255)
        self.assertEqual(quay_video.black_border(frame), bars)
        # ... còn một vệt sáng dài hơn 1 % (7 trên 600 điểm ảnh của hàng) là hình thật: viền dừng ở đó.
        frame[30, 300:307] = (255, 255, 255)
        self.assertEqual(quay_video.black_border(frame), dict(bars, top=30))
        # Hình đen hoàn toàn thì không có viền; hình kín khung cũng không.
        self.assertEqual(quay_video.black_border(np.zeros((400, 600, 3), np.uint8)), {"left": 0, "right": 0, "top": 0, "bottom": 0})
        self.assertEqual(quay_video.black_border(belt_frame(3)), {"left": 0, "right": 0, "top": 0, "bottom": 0})

    def test_jpeg_quality_setting_is_really_applied(self):
        sizes = {}
        for quality in (95, 50):
            with patch.object(quay_video, "JPEG_QUALITY", quality):
                writer = ClipWriter(self.stem(f"q{quality}"), (1280, 720), INFO)
                for i in range(5):
                    writer.write(textured_frame(i), i / 30)
                sizes[quality] = writer.close("stop")["bytes"]
        self.assertGreater(sizes[95], 1.25 * sizes[50])

    def test_never_overwrites_and_rejects_resolution_change(self):
        stem = self.stem("kho_20261007-193005")
        first = ClipWriter(stem, PORTRAIT, INFO)
        first.write(belt_frame(0), 1.0)
        with self.assertRaises(RuntimeError):
            first.write(belt_frame(0, (640, 480)), 1.1)
        first.close("stop")
        with self.assertRaises(FileExistsError):
            ClipWriter(stem, PORTRAIT, INFO)
        self.stem("kho_khac.jpg").write_bytes(b"x")
        with self.assertRaises(FileExistsError):  # ảnh khung đầu đã có cũng không bị ghi đè
            ClipWriter(self.stem("kho_khac"), PORTRAIT, INFO)
        self.assertEqual(self.stem("kho_khac.jpg").read_bytes(), b"x")

    def test_csv_is_flushed_while_recording(self):
        writer = ClipWriter(self.stem("chin_flush"), PORTRAIT, INFO)
        for i in range(30):
            writer.write(belt_frame(i), i / 30)
        on_disk = len(self.stem("chin_flush.csv").read_text(encoding="utf-8").splitlines())
        writer.close("stop")
        self.assertEqual(on_disk, 31)  # chương trình bị tắt ngang thì tối đa mất một giây thời điểm khung

    def test_missing_frames_are_estimated_from_time_gaps(self):
        writer = ClipWriter(self.stem("chin_gap"), PORTRAIT, INFO)
        stamp = 0.0
        for i in range(90):
            stamp += 0.5 if i == 40 else 1 / 30  # camera đứng nửa giây: mất 14 khung
            writer.write(belt_frame(i), stamp)
        summary = writer.close("stop")
        self.assertEqual(summary["estimated_missing_frames"], 14)
        self.assertAlmostEqual(summary["longest_gap_ms"], 500.0, delta=1.0)
        self.assertTrue(any("Mất khoảng 14 khung" in note for note in summary["warnings"]))

    def test_a_slow_spell_loses_frames_without_any_long_gap(self):
        writer = ClipWriter(self.stem("chin_slow"), PORTRAIT, INFO)
        stamp = 0.0
        for i in range(600):
            stamp += 1 / 22 if 100 <= i < 320 else 1 / 30  # 10 giây chỉ có 22 khung/giây: mất 80 khung
            writer.write(belt_frame(i), stamp)
        summary = writer.close("stop")
        self.assertLess(summary["longest_gap_ms"], 50)
        self.assertAlmostEqual(summary["estimated_missing_frames"], 80, delta=3)
        self.assertTrue(any("Mất khoảng" in note for note in summary["warnings"]))

    def test_late_frames_are_not_counted_as_lost(self):
        writer = ClipWriter(self.stem("chin_late"), PORTRAIT, INFO)
        for i in range(300):
            writer.write(belt_frame(i), i / 30 + (0.024 if i % 50 == 25 else 0.0))  # tới trễ 24 ms, không mất khung nào
        summary = writer.close("stop")
        self.assertEqual((summary["estimated_missing_frames"], summary["warnings"]), (0, []))

    def test_a_later_part_measures_the_gap_at_the_boundary_and_its_offset(self):
        writer = ClipWriter(self.stem("chin_p02"), PORTRAIT, dict(INFO, part=2), previous=109.0, clip_first=100.0)
        for i in range(60):
            writer.write(belt_frame(i), 109.5 + i / 30)  # nửa giây mất ở chỗ nối hai phần
        summary = writer.close("stop")
        self.assertEqual(csv_rows(self.stem("chin_p02"))[0]["seconds"], "0.000000")
        self.assertEqual(summary["seconds_offset"], 9.5)
        self.assertAlmostEqual(summary["seconds"], 59 / 30, places=3)
        self.assertAlmostEqual(summary["longest_gap_ms"], 500.0, delta=1.0)
        self.assertEqual(summary["estimated_missing_frames"], 14)
        self.assertEqual((summary["clock_first"], summary["clock_last"]), (109.5, round(109.5 + 59 / 30, 6)))

    def test_a_stall_right_before_the_stop_is_recorded_as_a_lost_tail(self):
        for name, tail, flagged in (("ngan", 0.04, False), ("dai", 3.0, True)):
            writer = ClipWriter(self.stem(f"chin_{name}"), PORTRAIT, INFO)
            for i in range(40):
                writer.write(belt_frame(i), i / 30)
            summary = writer.close("stop", tail=tail)
            self.assertEqual(summary["trailing_gap_ms"], tail * 1000)
            self.assertEqual(any("Camera đứng hình 3.0 giây ngay trước khi dừng" in n for n in summary["warnings"]), flagged)
            self.assertEqual(bool(summary["warnings"]), flagged)

    def test_a_late_first_frame_after_the_start_request_is_recorded_as_a_lost_head(self):
        # `asked`: lúc bấm BẮT ĐẦU GHI. 0,12 giây (mở file + một chu kỳ khung) là bình thường; 1,5 giây là mất phần đầu.
        for name, lead, flagged in (("nhanh", 0.12, False), ("tre", 1.5, True)):
            writer = ClipWriter(self.stem(f"chin_{name}"), PORTRAIT, INFO, asked=50.0)
            for i in range(40):
                writer.write(belt_frame(i), 50.0 + lead + i / 30)
            summary = writer.close("stop")
            self.assertAlmostEqual(summary["leading_gap_ms"], lead * 1000, delta=0.1)
            self.assertEqual(summary["estimated_missing_frames"], 0)  # khoảng này không nằm giữa hai khung nào
            self.assertEqual([n for n in summary["warnings"] if "ngay sau khi bấm BẮT ĐẦU GHI" in n] != [], flagged)
            self.assertEqual((bool(summary["warnings"]), summary["flagged"]), (flagged, flagged))
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("Camera đứng hình 1.5 giây ngay sau khi bấm BẮT ĐẦU GHI", summary["warnings"][0])
        self.assertIn("phần đầu clip không được ghi. Hãy ghi lại nhóm này.", summary["warnings"][0])
        base = {"frames": 100, "stored_frames": 100, "ended_by": "stop", "fps_measured": 30.0, "brightness_mean": 90.0,
                "brightness_min": 89.0, "brightness_max": 91.0, "clipped_share_max": 0.0, "width": 240, "height": 320}
        self.assertEqual(warnings_for(dict(base, leading_gap_ms=400.0)), [])  # đúng ngưỡng thì chưa báo
        self.assertEqual(len(warnings_for(dict(base, leading_gap_ms=401.0))), 1)
        old_style = ClipWriter(self.stem("chin_cu"), PORTRAIT, INFO)  # không cho biết lúc bấm nút: không đo được
        old_style.write(belt_frame(0), 77.0)
        self.assertEqual(old_style.close("stop")["leading_gap_ms"], 0.0)

    def test_a_clip_that_is_slow_from_start_to_end_is_compared_with_the_normal_camera_rate(self):
        # Chậm đều cả clip: chu kỳ của chính clip đã là chu kỳ chậm, nên phải so với tốc độ bình thường của camera.
        def clip(name, rate, reported, frames=600):
            writer = ClipWriter(self.stem(name), PORTRAIT, dict(INFO, camera_fps_reported=reported))
            for i in range(frames):
                writer.write(belt_frame(i), 10.0 + i / rate)
            return writer.close("stop")

        slow = clip("chin_27", 27.0, 30.0)  # camera 30 khung/giây mà chỉ nhận được 27: 22,2 giây mất 66 khung
        self.assertEqual((slow["expected_fps"], slow["fps_measured"]), (30.0, 27.0))
        self.assertAlmostEqual(slow["estimated_missing_frames"], 66, delta=1)
        self.assertLess(slow["longest_gap_ms"], 40)
        self.assertTrue(any("Mất khoảng" in note for note in slow["warnings"]))
        self.assertTrue(any("Camera chỉ đưa 27.0 khung/giây (bình thường khoảng 30)" in note for note in slow["warnings"]))
        self.assertTrue(slow["flagged"])
        nearly = clip("chin_285", 28.4, 30.0)  # ngay dưới 95 % của 30
        self.assertAlmostEqual(nearly["estimated_missing_frames"], 34, delta=1)
        self.assertTrue(any("Camera chỉ đưa 28.4 khung/giây" in note for note in nearly["warnings"]))
        self.assertEqual(clip("chin_2997", 29.97, 30.0)["warnings"], [])  # camera 29,97: không phải mất khung
        # Camera tự khai 25 khung/giây và đưa đủ 25: không mất gì. Số khai vô lý (0, 5, 1000) thì lấy 30 như app đã đo.
        pal = clip("chin_25", 25.0, 25.0)
        self.assertEqual((pal["expected_fps"], pal["estimated_missing_frames"], pal["warnings"]), (25.0, 0, []))
        for number, reported in enumerate((None, 0.0, 5.0, 1000.0)):
            summary = clip(f"chin_khai{number}", 30.0, reported, frames=60)
            self.assertEqual((summary["expected_fps"], summary["estimated_missing_frames"], summary["warnings"]), (30.0, 0, []))
        self.assertEqual(clip("chin_60", 60.0, 60.0)["warnings"], [])  # camera 60 khung/giây thật

    def test_a_clip_slow_for_most_of_its_length_is_not_hidden_by_its_own_median(self):
        writer = ClipWriter(self.stem("chin_60pc"), PORTRAIT, dict(INFO, camera_fps_reported=30.0))
        stamp = 0.0
        for i in range(600):
            stamp += 1 / 22 if 100 <= i < 460 else 1 / 30  # 60 % số khung chỉ có 22 khung/giây: mất khoảng 131 khung
            writer.write(belt_frame(i), stamp)
        summary = writer.close("stop")
        self.assertAlmostEqual(summary["frame_period_ms"], 1000 / 22, delta=0.1)  # trung vị của clip là chu kỳ CHẬM
        self.assertAlmostEqual(summary["estimated_missing_frames"], 131, delta=2)
        self.assertTrue(any("Mất khoảng" in note for note in summary["warnings"]))

    def test_a_picture_that_goes_black_part_way_is_not_blamed_on_the_light(self):
        writer = ClipWriter(self.stem("chin_tat"), PORTRAIT, INFO)
        for i in range(90):  # từ khung 60 điện thoại khóa màn hình: hình đen (mỗi khung khác nhau một điểm ảnh)
            frame = belt_frame(i) if i < 60 else black(i)
            frame[0, 0] = i
            writer.write(frame, i / 30)
        summary = writer.close("stop")
        self.assertLess(summary["brightness_mean"], 60)  # trung bình cả clip đủ thấp để ngày trước bị khuyên "thêm đèn"
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("ẢNH ĐEN trong một phần clip", summary["warnings"][0])
        self.assertIn("điện thoại khóa màn hình", summary["warnings"][0])
        self.assertFalse(any("Ảnh tối" in note or "Độ sáng thay đổi" in note for note in summary["warnings"]))

    def test_black_borders_are_still_found_when_the_first_frames_are_black(self):
        writer = ClipWriter(self.stem("chin_den-dau"), PORTRAIT, INFO)
        for i in range(60):  # ba khung đầu gần như đen (Camo chưa kịp đưa hình), sau đó hình có hai dải đen
            frame = black(i) if i < 3 else letterboxed(i)
            frame[0, 0] = (0, 0, i)
            if i < 3:
                frame[150:158, 100:108] = 255  # một đốm sáng nhỏ trên nền đen không phải là "hình có viền"
            writer.write(frame, i / 30)
        summary = writer.close("stop")
        self.assertEqual(summary["black_border"], {"left": 0, "right": 0, "top": 80, "bottom": 80})
        self.assertEqual(summary["black_border_share"], 0.5)
        inside = float(belt_frame(0, (240, 160))[::8, ::8].mean())
        self.assertAlmostEqual(summary["brightness_max"], inside, delta=4.0)  # đo trong phần có hình, không bị viền kéo xuống
        self.assertTrue(any("viền đen (trái 0, phải 0, trên 80, dưới 80" in note for note in summary["warnings"]))
        self.assertFalse(any("Ảnh tối" in note for note in summary["warnings"]))  # không khuyên thêm đèn
        # Sau 30 khung đầu thì không tìm nữa: một cảnh tối xuất hiện giữa clip không bị coi là viền.
        late = ClipWriter(self.stem("chin_vien-muon"), PORTRAIT, INFO)
        for i in range(80):
            late.write(belt_frame(i) if i < 40 else letterboxed(i), i / 30)
        self.assertEqual(late.close("stop")["black_border_share"], 0.0)

    def test_frozen_feed_and_cut_clip_are_flagged(self):
        writer = ClipWriter(self.stem("chin_frozen"), PORTRAIT, INFO)
        for i in range(60):
            writer.write(belt_frame(min(i, 30)), i / 30)  # từ khung 30 hình đứng yên
        summary = writer.close("camera_error", "Camera không trả ảnh")
        self.assertEqual(summary["longest_identical_run"], 30)
        self.assertTrue(any("Hình đứng yên 30 khung" in note for note in summary["warnings"]))
        self.assertTrue(any("bị cắt giữa chừng (camera mất hình)" in n and "ghi lại nhóm này" in n for n in summary["warnings"]))
        self.assertEqual(summary["error"], "Camera không trả ảnh")

    def test_failed_writes_stop_the_clip_and_the_file_is_reported_as_broken(self):
        writer = ClipWriter(self.stem("chin_full"), PORTRAIT, INFO)
        writer.video = DroppingWriter(writer.video, keep=40)  # từ khung 41 "ổ đĩa đầy"
        with self.assertRaises(quay_video.WriteFailed):
            for i in range(300):
                writer.write(belt_frame(i), i / 30)
        self.assertLessEqual(writer.frames, 120)  # phát hiện trong vài giây, không đợi tới lúc dừng
        summary = writer.close("write_error", "Không ghi được vào ổ đĩa")
        self.assertEqual(summary["stored_frames"], 40)  # đếm lại từ chính file, không tin bộ đếm của chương trình
        self.assertTrue(any(f"FILE VIDEO HỎNG: chỉ lưu được 40/{writer.frames}" in n for n in summary["warnings"]))
        self.assertTrue(any("bị cắt giữa chừng (không ghi được vào ổ đĩa)" in n for n in summary["warnings"]))

    def test_small_frames_never_trigger_the_write_failure_check(self):
        # Khung nhỏ và phẳng (dưới 1 KB): cv2 gom đủ 32 KB mới ghi ra đĩa, nên có lần kiểm tra thấy file chưa lớn
        # thêm dù không có lỗi gì. Chỉ hai lần liên tiếp mới là lỗi ghi.
        size = (96, 128)
        writer = ClipWriter(self.stem("chin_flat"), size, INFO)
        sizes = [0]
        for i in range(600):
            writer.write(flat_grey(i, size), i / 30)
            if writer.frames % 30 == 0:
                sizes.append(writer.bytes)
        self.assertTrue(any(a == b for a, b in zip(sizes, sizes[1:])))  # tình huống đó có thật trong test này
        self.assertEqual(writer.close("stop")["stored_frames"], 600)

    def test_black_borders_are_stored_and_light_is_measured_inside_them(self):
        writer = ClipWriter(self.stem("chin_vien"), PORTRAIT, INFO)
        for i in range(40):
            writer.write(letterboxed(i), i / 30)
        summary = writer.close("stop")
        self.assertEqual(summary["black_border"], {"left": 0, "right": 0, "top": 80, "bottom": 80})
        self.assertEqual(summary["black_border_share"], 0.5)
        inside = float(belt_frame(0, (240, 160))[::8, ::8].mean())
        self.assertGreater(inside, 60)
        self.assertAlmostEqual(summary["brightness_mean"], inside, delta=3.0)  # không bị viền đen kéo xuống một nửa
        self.assertEqual(len(summary["warnings"]), 1)  # đặc biệt: không có lời khuyên "thêm đèn"
        self.assertIn("viền đen (trái 0, phải 0, trên 80, dưới 80", summary["warnings"][0])
        self.assertIn("KHÔNG phải thêm đèn", summary["warnings"][0])
        self.assertAlmostEqual(float(csv_rows(self.stem("chin_vien"))[5]["brightness"]), inside, delta=3.0)

    def test_black_picture_is_named_as_such_and_has_no_border(self):
        writer = ClipWriter(self.stem("chin_den"), PORTRAIT, INFO)
        for i in range(40):
            frame = black(i)
            frame[0, 0] = i  # mỗi khung khác nhau một chút để không tính là hình đứng yên
            writer.write(frame, i / 30)
        summary = writer.close("stop")
        self.assertEqual(summary["black_border_share"], 0.0)
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("ẢNH ĐEN", summary["warnings"][0])

    def test_landscape_picture_is_flagged_in_the_clip_itself(self):
        writer = ClipWriter(self.stem("chin_ngang"), (320, 240), INFO)
        for i in range(40):
            writer.write(belt_frame(i, (320, 240)), i / 30)
        summary = writer.close("stop")
        self.assertEqual(summary["orientation"], "landscape")
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("Hình đang NGANG (320×240)", summary["warnings"][0])
        self.assertIn("băng tải chạy từ trên xuống dưới", summary["warnings"][0])

    def test_warning_wording_for_parts_and_slow_feeds(self):
        base = {"frames": 100, "stored_frames": 100, "ended_by": "stop", "fps_measured": 30.0, "brightness_mean": 90.0,
                "brightness_min": 89.0, "brightness_max": 91.0, "clipped_share_max": 0.0, "width": 240, "height": 320}
        self.assertEqual(warnings_for(base), [])
        self.assertEqual(warnings_for(dict(base, frames=3, stored_frames=3, part=3)), [])  # phần cuối ngắn của clip dài
        self.assertEqual(warnings_for(dict(base, frames=3, stored_frames=3, part=1)), ["Clip quá ngắn (dưới 30 khung hình)."])
        empty_part = dict(base, frames=0, stored_frames=0, part=2, fps_measured=0.0, brightness_mean=0.0, brightness_min=0.0,
                          brightness_max=0.0)
        self.assertEqual(warnings_for(empty_part), [])
        slow = warnings_for(dict(base, frames=5, stored_frames=5, part=2, fps_measured=1.0, longest_gap_ms=1001.0))
        self.assertTrue(any(note.startswith("Camera ngừng đưa hình 1001 ms giữa hai khung") for note in slow))
        self.assertFalse(any("Mất khoảng 0" in note for note in slow))
        self.assertIn("bị cắt giữa chừng (camera treo)", warnings_for(dict(base, ended_by="camera_stalled"))[0])
        # Clip bị cắt: số hạt đã nhập vẫn đúng, cái thiếu là video; clip băng tải trống thì không nói tới hạt.
        self.assertEqual(warnings_for(dict(base, ended_by="disk_full", group="chin")),
                         ["Clip bị cắt giữa chừng (ổ đĩa gần đầy); video không còn đủ số hạt đã thả, hãy ghi lại nhóm này từ đầu."])
        self.assertEqual(warnings_for(dict(base, ended_by="disk_full", group="bang-tai-trong")),
                         ["Clip bị cắt giữa chừng (ổ đĩa gần đầy); hãy ghi lại clip băng tải trống này từ đầu."])
        self.assertIn("ĐÓNG CAMERA", warnings_for(dict(base, backend="DirectShow"))[0])
        self.assertIn("thêm đèn", warnings_for(dict(base, brightness_mean=40.0, brightness_min=39.0, brightness_max=41.0))[0])


    def light_clip(self, name, levels):
        writer = ClipWriter(self.stem(name), PORTRAIT, INFO)
        for i, level in enumerate(levels):
            writer.write(lit(int(round(level)), i), 20.0 + i / 30)
        return writer.close("stop")

    def test_a_fast_ripple_of_the_light_is_a_remark_and_not_a_reason_to_record_again(self):
        # Đèn của người dùng: độ sáng cả hình gợn khoảng 1 Hz, sáng nhất – tối nhất cách nhau 14 (quy tắc cũ báo từ 12),
        # suốt 40 giây. Khóa phơi sáng không sửa được nó, và hình vẫn dùng được.
        for name, hertz, drift, ripple in (("1hz", 1.02, (0, 3), (12.5, 15.5)), ("cham", 0.5, (7, 10.5), (3, 8))):
            clip = self.light_clip(f"chin_gon-{name}", [120 + 7 * np.sin(2 * np.pi * hertz * i / 30) for i in range(1200)])
            span = clip["brightness_max"] - clip["brightness_min"]
            self.assertAlmostEqual(span, 14, delta=0.5)
            self.assertTrue(drift[0] <= clip["brightness_drift"] <= drift[1], clip["brightness_drift"])  # trung bình từng giây
            self.assertTrue(ripple[0] <= clip["brightness_ripple"] <= ripple[1], clip["brightness_ripple"])
            self.assertEqual((clip["warnings"], clip["warning_kinds"], clip["flagged"]), ([], [], False))
            self.assertEqual(clip["remarks"], [
                f"Ánh sáng nhấp nháy nhanh (độ sáng dao động khoảng {100 * span / clip['brightness_mean']:.0f} %): thường do "
                "đèn; thử đổi tốc độ màn trập trong Camo hoặc dùng đèn khác. Clip vẫn dùng được."])
            self.assertIn("khoảng 12 %", clip["remarks"][0])

    def test_a_slow_change_of_the_light_is_still_a_warning(self):
        text = "Độ sáng thay đổi nhiều trong clip; phơi sáng chưa được khóa hoặc đèn thay đổi."
        ramp = self.light_clip("chin_troi", [110 + 15 * i / 599 for i in range(600)])  # sáng dần 15 đơn vị trong 20 giây
        self.assertAlmostEqual(ramp["brightness_drift"], 14.25, delta=0.6)
        self.assertEqual((ramp["warnings"], ramp["warning_kinds"], ramp["remarks"], ramp["flagged"]), ([text], ["light"], [], True))
        step = self.light_clip("chin_bac", [110 if i < 300 else 124 for i in range(600)])  # phơi sáng nhảy một bậc giữa clip
        self.assertEqual((step["warnings"], step["remarks"]), ([text], []))
        both = self.light_clip("chin_ca-hai", [110 + 15 * i / 1199 + 5 * np.sin(2 * np.pi * i / 30) for i in range(1200)])
        self.assertEqual((both["warnings"], both["remarks"]), ([text], []))  # vừa trôi vừa gợn: cảnh báo, không thêm lưu ý
        steady = self.light_clip("chin_deu", [110 + 6 * (i % 2) for i in range(600)])
        self.assertEqual((steady["warnings"], steady["remarks"]), ([], []))
        self.assertEqual(quay_video.brightness_drift([], 30), (0.0, 0.0))
        self.assertEqual(quay_video.brightness_drift([100.0], 30), (0.0, 0.0))
        self.assertEqual(quay_video.brightness_drift([100.0, 120.0], 30), (0.0, 0.0))  # ngắn hơn một giây: không đo được trôi
        # .json của bản trước không có brightness_drift: với nó quy tắc cũ (sáng nhất – tối nhất) vẫn áp dụng.
        base = {"frames": 100, "stored_frames": 100, "ended_by": "stop", "fps_measured": 30.0, "brightness_mean": 90.0,
                "brightness_min": 80.0, "brightness_max": 95.0, "clipped_share_max": 0.0, "width": 240, "height": 320}
        self.assertEqual(warnings_for(base), [text])
        self.assertEqual(warnings_for(dict(base, brightness_drift=3.0, brightness_ripple=14.0)), [])
        self.assertEqual(len(quay_video.remarks_for(dict(base, brightness_drift=3.0, brightness_ripple=14.0))), 1)
        self.assertEqual(quay_video.remarks_for(dict(base, brightness_min=1.0, brightness_drift=3.0)), [])  # hình tắt: chuyện khác

    def rate_clip(self, name, gap, frames, **info):
        writer = ClipWriter(self.stem(name), PORTRAIT, dict(INFO, **info))
        stamp = 10.0
        for i in range(frames):
            writer.write(belt_frame(i), stamp)
            stamp += gap(i)
        return writer.close("stop")

    def test_the_cameras_own_steady_rate_is_not_frame_loss_whatever_it_reports(self):
        # Camo qua Media Foundation khai báo 30 nhưng đưa đều 29,4–29,5 khung/giây; lúc xem trước công cụ đo được 29,45.
        steady = self.rate_clip("chin_2945", lambda i: 1 / 29.45, 1178, camera_fps_reported=30.0, camera_fps_measured=29.45)
        self.assertEqual((steady["expected_fps"], steady["expected_fps_source"], steady["camera_fps_measured"]),
                         (29.45, "measured", 29.45))
        self.assertEqual((steady["estimated_missing_frames"], steady["slow_seconds"], steady["slow_fps"]), (0, 0.0, None))
        self.assertEqual((steady["warnings"], steady["flagged"]), ([], False))
        # Cùng tốc độ trung bình theo kiểu "30 khung/giây, cứ 54 khung thì rớt một": vẫn là mức bình thường của camera.
        skipping = self.rate_clip("chin_rot", lambda i: (2 if i % 54 == 53 else 1) / 30, 1178,
                                  camera_fps_reported=30.0, camera_fps_measured=29.45)
        self.assertAlmostEqual(skipping["fps_measured"], 29.45, delta=0.05)
        self.assertEqual((skipping["estimated_missing_frames"], skipping["warnings"], skipping["flagged"]), (0, [], False))
        # Clip bắt đầu trước khi đo xong: mức so là số camera khai báo. 29,45 so với 30 vẫn không phải "camera chậm";
        # số khung thiếu so với 30 chỉ là một con số trong .json, không phải cảnh báo.
        early = self.rate_clip("chin_som", lambda i: 1 / 29.45, 1178, camera_fps_reported=30.0)
        self.assertEqual((early["expected_fps"], early["expected_fps_source"], early["camera_fps_measured"]),
                         (30.0, "reported", None))
        self.assertAlmostEqual(early["estimated_missing_frames"], 22, delta=2)
        self.assertEqual((early["warnings"], early["flagged"]), ([], False))
        # Camera khai 60 nhưng thật ra đưa 30 (đo lúc xem trước): không phải mất nửa số khung.
        doubled = self.rate_clip("chin_khai60", lambda i: 1 / 30, 300, camera_fps_reported=60.0, camera_fps_measured=30.0)
        self.assertEqual((doubled["expected_fps"], doubled["expected_fps_source"], doubled["warnings"]), (30.0, "measured", []))

    def test_scattered_short_losses_that_add_up_flag_the_clip(self):
        # Cứ 3 giây lại có 1 giây camera chỉ đưa 15 khung/giây: không đợt nào kéo dài quá 2 giây và không khoảng trống nào
        # quá 200 ms, nên hai tiêu chí "camera chậm" và "khoảng trống dài" đều không thấy; nhưng cả clip mất khoảng 1/6 số hình.
        bursts = self.rate_clip("chin_dot", lambda i: 1 / 15 if i % 74 < 15 else 1 / 29.45, 740,
                                camera_fps_reported=30.0, camera_fps_measured=29.45)
        self.assertLess(bursts["fps_measured"], 25.5)
        self.assertLessEqual(bursts["longest_gap_ms"], 200)
        self.assertEqual(len(bursts["warnings"]), 1, bursts["warnings"])
        self.assertIn("rải rác", bursts["warnings"][0])
        self.assertTrue(bursts["flagged"])
        # Thấp hơn bình thường 3 % một cách đều đặn thì chưa phải lý do ghi lại.
        slight = self.rate_clip("chin_hoi_cham", lambda i: 1 / 28.6, 740, camera_fps_reported=30.0, camera_fps_measured=29.45)
        self.assertEqual((slight["warnings"], slight["flagged"]), ([], False))
        # Phần quá ngắn thì không đủ khung để kết luận.
        tiny = dict(bursts, frames=10, stored_frames=10, part=2, ended_by="stop")
        self.assertFalse([text for text in warnings_for(tiny) if "rải rác" in text])

    def test_normal_rate_is_what_the_camera_delivers_during_preview_when_that_is_plausible(self):
        normal = quay_video.normal_rate
        self.assertEqual(normal(30.0, 29.45), (29.45, "measured"))  # Media Foundation
        self.assertEqual(normal(30.0, 30.45), (30.0, "measured"))  # DirectShow: không lấy mức cao hơn số khai báo
        self.assertEqual(normal(30.0, 28.6), (28.6, "measured"))
        self.assertEqual(normal(30.0, 28.4), (30.0, "reported"))  # thấp hơn 5 %: đó là camera đang chậm, không phải mức bình thường
        self.assertEqual(normal(30.0, 10.0), (30.0, "reported"))
        self.assertEqual(normal(60.0, 30.0), (30.0, "measured"))  # khai 60, thật ra đưa 30 như app vẫn nhận
        self.assertEqual(normal(60.0, 59.2), (59.2, "measured"))
        self.assertEqual(normal(60.0, 45.0), (60.0, "reported"))
        self.assertEqual(normal(25.0, 25.0), (25.0, "measured"))
        self.assertEqual(normal(None, 29.45), (29.45, "measured"))
        self.assertEqual(normal(0.0, 22.0), (30.0, "nominal"))
        self.assertEqual(normal(30.0), (30.0, "reported"))
        self.assertEqual(normal(1000.0), (30.0, "nominal"))
        self.assertEqual((quay_video.expected_rate(25.0), quay_video.expected_rate(None)), (25.0, 30.0))
        measured = quay_video.measured_rate
        self.assertIsNone(measured([1 / 30] * 29))  # chưa đủ một đoạn
        self.assertAlmostEqual(measured([0.034] * 150), 1 / 0.034, places=6)
        skipping = [(2 if i % 54 == 53 else 1) / 30 for i in range(150)]
        self.assertAlmostEqual(measured(skipping), 150 / sum(skipping), places=6)  # trung bình, gồm cả những lần rớt đều
        self.assertLess(measured(skipping), 29.7)  # không phải 30 của chu kỳ hay gặp nhất
        stalled = [0.034] * 150
        stalled[40] = 0.5  # camera khựng nửa giây đúng lúc đang đo ...
        stalled[70:100] = [0.017] * 30  # ... rồi dồn khung
        self.assertAlmostEqual(measured(stalled), 1 / 0.034, places=6)

    def test_camera_slow_means_slow_for_more_than_two_seconds_on_end_as_on_screen(self):
        def spell(seconds):  # camera 30 khung/giây chạy 22 khung/giây trong `seconds` giây ở giữa clip
            return lambda i: 1 / 22 if 200 <= i < 200 + round(seconds * 22) else 1 / 30

        self.assertEqual(quay_video.SLOW_SECONDS, 2.0)
        short = self.rate_clip("chin_cham-ngan", spell(1.0), 600, camera_fps_reported=30.0)
        self.assertTrue(0.5 < short["slow_seconds"] < 2.0)
        self.assertAlmostEqual(short["estimated_missing_frames"], 8, delta=1)  # con số vẫn có ...
        self.assertEqual((short["warnings"], short["flagged"]), ([], False))  # ... nhưng không đánh dấu clip
        long = self.rate_clip("chin_cham-dai", spell(4.0), 600, camera_fps_reported=30.0)
        self.assertAlmostEqual(long["slow_seconds"], 4.6, delta=0.3)
        self.assertEqual((long["slow_fps"], long["warning_kinds"], long["flagged"]), (22.0, ["frames", "slow"], True))
        self.assertAlmostEqual(long["estimated_missing_frames"], 32, delta=1)
        self.assertIn("Camera chỉ đưa 22.0 khung/giây (bình thường khoảng 30) suốt 5 giây liền; đóng bớt", long["warnings"][1])
        # Vài khung rớt lẻ tẻ (mỗi giây một khoảng trống 100 ms) không phải là "chậm liên tục" và không có khoảng nào quá 200 ms.
        hiccups = self.rate_clip("chin_le-te", lambda i: 0.1 if i % 60 == 30 else 1 / 30, 600, camera_fps_reported=30.0)
        self.assertEqual((hiccups["warnings"], hiccups["flagged"]), ([], False))
        self.assertGreater(hiccups["estimated_missing_frames"], 15)
        watch = quay_video.RateWatch(30.0)
        for _ in range(100):
            watch.add(1 / 30)
        self.assertEqual((watch.slow_for, watch.longest, watch.longest_fps), (0.0, 0.0, None))
        self.assertAlmostEqual(watch.rate, 30.0, places=6)
        # Chưa đủ một giây khung thì phần còn thiếu được tính như camera chạy đúng tốc độ bình thường: một khung tới
        # trễ ngay đầu clip không biến thành "10 khung/giây".
        first = quay_video.RateWatch(30.0)
        first.add(0.1)
        self.assertAlmostEqual(first.rate, 30 / (0.1 + 29 / 30), places=6)
        self.assertFalse(quay_video.camera_slow(2.0) or quay_video.camera_slow(0.0) or quay_video.camera_slow(None))
        self.assertTrue(quay_video.camera_slow(2.01))

    def test_missing_frames_are_counted_against_the_cameras_normal_rate_not_against_thirty(self):
        # Camera 60 khung/giây thật; 3 giây giữa clip chỉ còn 40: mất 60 khung. So với 30 thì không thấy gì.
        fast = self.rate_clip("chin_60hz", lambda i: 1 / 40 if 300 <= i < 420 else 1 / 60, 900, camera_fps_reported=60.0)
        self.assertEqual(fast["expected_fps"], 60.0)
        self.assertAlmostEqual(fast["estimated_missing_frames"], 60, delta=2)
        self.assertEqual((fast["slow_fps"], fast["warning_kinds"]), (40.0, ["frames", "slow"]))
        self.assertIn("Mất khoảng", fast["warnings"][0])


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.stem = Path(self.folder.name) / "buoi1" / "chin_20261007-193005"
        self.clock = Clock()
        self.captures = []

    def make(self, part_bytes=None, virtual=True, **capture):
        def factory(*args):
            self.captures.append(FakeCapture(*args, clock=self.clock if virtual else None, **capture))
            return self.captures[-1]

        recorder = Recorder("fake", factory, part_bytes)
        if virtual:
            recorder.clock = self.clock
        self.addCleanup(self.stop, recorder)
        return recorder

    def stop(self, recorder):
        for capture in self.captures:
            capture.release_gate()
        recorder.close()
        if recorder.is_alive():
            recorder.join(timeout=10)

    def camera(self):
        deadline = time.monotonic() + 10
        while not self.captures and time.monotonic() < deadline:
            time.sleep(0.005)
        return self.captures[0]

    def test_start_and_stop_on_a_running_camera_are_acknowledged_and_hashed(self):
        recorder = self.make(virtual=False)  # đồng hồ thật, như khi chạy với camera
        before = time.perf_counter()
        recorder.start()
        self.assertEqual(collect(recorder, "opened")[-1][1:], ("mặc định", 240, 320))
        recorder.start_clip(self.stem, INFO)
        self.assertEqual(collect(recorder, "started")[-1][1], f"{self.stem}.avi")
        target, deadline = self.camera().index + 40, time.monotonic() + 10
        while self.camera().index < target and time.monotonic() < deadline:
            time.sleep(0.005)  # chờ theo số khung camera đã đưa, không theo đồng hồ
        recorder.stop_clip()
        _, summary, json_path = collect(recorder, "saved")[-1]
        after = time.perf_counter()
        self.assertEqual((summary["ended_by"], summary["part"], summary["clip"]), ("stop", 1, self.stem.name))
        self.assertEqual((summary["parts_total"], summary["count_scope"]), (1, "clip"))
        self.assertEqual((summary["camera_fps_reported"], summary["camera_fourcc"]), (30.0, "NV12"))
        self.assertGreater(summary["frames"], 30)
        self.assertEqual(summary["frames"], summary["stored_frames"])
        # Dấu thời gian của từng khung là đồng hồ thật của máy, lấy trong lúc clip đang ghi.
        self.assertTrue(before < summary["clock_first"] < summary["clock_last"] < after)
        self.assertAlmostEqual(summary["seconds"], summary["clock_last"] - summary["clock_first"], places=2)
        indices = stored_indices(json_path)
        self.assertEqual(indices, list(range(indices[0], indices[0] + summary["frames"])))
        self.assertTrue(Path(f"{self.stem}.jpg").exists())
        recorder.close()
        recorder.join(timeout=10)
        self.assertEqual(load(json_path)["sha256"], sha256_file(f"{self.stem}.avi"))

    def test_every_request_gets_an_answer(self):
        recorder = self.make()
        recorder.stop_clip()  # dừng khi chưa ghi gì
        recorder.start_clip(self.stem, INFO)
        recorder.start_clip(self.stem, INFO)  # bấm hai lần
        recorder.stop_clip()
        recorder.start()
        kinds = [event[0] for event in collect(recorder, "saved")]
        self.assertEqual(kinds, ["opened", "idle", "started", "rejected", "saved"])

    def test_requests_sent_to_a_running_camera_are_answered_in_order(self):
        recorder = self.make()
        recorder.start()
        collect(recorder, "opened")
        kinds = []
        for round_number in range(5):
            recorder.stop_clip()
            recorder.start_clip(f"{self.stem}-{round_number}", INFO)
            recorder.start_clip(f"{self.stem}-{round_number}", INFO)
            recorder.stop_clip()
            kinds += [event[0] for event in collect(recorder, "saved")]
        self.assertEqual(kinds, ["idle", "started", "rejected", "saved"] * 5)
        self.assertEqual(len(list(self.stem.parent.glob("*.avi"))), 5)
        self.assertEqual(quay_video.unfinished_clips(self.stem.parent), [])

    def test_a_clip_of_another_size_than_the_session_is_refused(self):
        recorder = self.make()
        recorder.start_clip(self.stem, INFO, (480, 640))
        recorder.start_clip(self.stem, INFO, PORTRAIT)
        recorder.start()
        events = collect(recorder, "started")
        self.assertEqual([e[0] for e in events], ["opened", "rejected", "started"])
        self.assertIn("240×320, khác cỡ 480×640", events[1][1])

    def test_camera_loss_closes_the_clip_and_reports_before_hashing_ends(self):
        real_hash, release = quay_video.sha256_file, threading.Event()

        def slow_hash(path):
            release.wait(10)  # đứng thay cho việc tính mã của một file nhiều GB
            return real_hash(path)

        recorder = self.make(frames=50)
        recorder.start_clip(self.stem, INFO)
        with patch.object(quay_video, "sha256_file", slow_hash):
            recorder.start()
            events = collect(recorder, "error", timeout=5)
            self.assertEqual([e[0] for e in events], ["opened", "started", "saved", "error"])
            self.assertTrue(recorder.is_alive())  # luồng còn sống vì đang tính mã; cửa sổ thì đã biết camera mất
            self.assertTrue(self.captures[0].released)
            self.assertIsNone(load(events[2][2])["sha256"])
            release.set()
            self.assertEqual([e[0] for e in collect(recorder, "closed")], ["closed"])
        summary = events[2][1]
        self.assertEqual((summary["ended_by"], summary["frames"]), ("camera_error", 49))  # khung 1..49 (xem test dưới)
        self.assertTrue(any("bị cắt giữa chừng" in note for note in summary["warnings"]))
        recorder.join(timeout=5)
        self.assertFalse(recorder.is_alive())
        self.assertIsNotNone(load(events[2][2])["sha256"])

    def test_long_clip_rolls_over_into_parts_without_losing_frames(self):
        recorder = self.make(frames=200, delay=0.0, part_bytes=150_000)
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        events = collect(recorder, "closed")
        parts = [e for e in events if e[0] in ("part", "saved")]
        self.assertGreaterEqual(len(parts), 3)
        self.assertEqual([p[1]["part"] for p in parts], list(range(1, len(parts) + 1)))
        self.assertTrue(all(p[1]["ended_by"] == "rollover" for p in parts[:-1]))
        self.assertEqual({p[1]["clip"] for p in parts}, {self.stem.name})
        self.assertEqual(Path(parts[1][2]).name, f"{self.stem.name}_p02.json")
        self.assertTrue(all(p[1]["frames"] > 0 for p in parts))
        # Không mất, không lặp khung nào ở chỗ nối: số thứ tự đọc lại từ các file liền nhau từ 1 tới 199
        # (khung 0 được đọc trước khi clip mở nên không thuộc về clip).
        self.assertEqual(sum((stored_indices(p[2]) for p in parts), []), list(range(1, 200)))
        self.assertEqual([p.name for p in self.stem.parent.glob("*.jpg")], [f"{self.stem.name}.jpg"])
        on_disk = [load(p[2]) for p in parts]
        # Số hạt là của cả clip: mọi phần ghi rõ tổng số phần.
        self.assertTrue(all((s["count_in"], s["parts_total"], s["count_scope"]) == (12, len(parts), "clip") for s in on_disk))
        self.assertTrue(all(s["sha256"] for s in on_disk))
        offset = 0.0
        for number, summary in enumerate(on_disk):
            self.assertEqual(csv_rows(parts[number][2])[0]["seconds"], "0.000000")  # mỗi phần tính giây từ 0
            self.assertAlmostEqual(summary["seconds_offset"], offset, places=4)  # ... và biết mình nằm ở đâu trong clip
            self.assertEqual(summary["estimated_missing_frames"], 0)
            self.assertAlmostEqual(summary["fps_measured"], 30.0, places=1)
            offset += summary["frames"] / 30
        self.assertAlmostEqual(on_disk[1]["clock_first"] - on_disk[0]["clock_last"], 1 / 30, places=4)

    def test_frames_lost_between_two_parts_are_measured(self):
        # Phần nào cũng đúng 30 khung (giới hạn 1 byte) và clip bắt đầu từ khung 1, nên khung 31 là khung đầu của
        # phần 2; nó tới trễ nửa giây.
        recorder = self.make(frames=91, delay=0.0, part_bytes=1, periods={31: 0.5})
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        parts = [e[1] for e in collect(recorder, "closed") if e[0] in ("part", "saved")]
        self.assertEqual([p["frames"] for p in parts], [30, 30, 30])
        self.assertEqual([p["estimated_missing_frames"] for p in parts], [0, 14, 0])
        self.assertAlmostEqual(parts[1]["longest_gap_ms"], 500.0, delta=1.0)
        self.assertAlmostEqual(parts[1]["seconds_offset"], 29 / 30 + 0.5, places=4)
        self.assertTrue(any("Mất khoảng 14 khung" in note for note in parts[1]["warnings"]))
        self.assertEqual(csv_rows(self.stem.with_name(self.stem.name + "_p02"))[0]["seconds"], "0.000000")

    def test_time_spent_opening_the_clip_file_is_not_a_hole_in_the_clip(self):
        real_init = ClipWriter.__init__

        def slow_init(writer, *args, **kwargs):  # mở file mất 0,2 giây (ổ đĩa chậm, diệt virus quét file mới)
            real_init(writer, *args, **kwargs)
            self.clock.now += 0.2

        recorder = self.make(frames=60, delay=0.0)
        recorder.start_clip(self.stem, INFO)
        with patch.object(ClipWriter, "__init__", slow_init):
            recorder.start()
            summary = [e for e in collect(recorder, "closed") if e[0] == "saved"][0][1]
        # Khung 0 được đọc trước khi clip mở: nếu ghi nó thì ngay sau khung đầu tiên có một lỗ 0,2 giây.
        self.assertEqual(stored_indices(self.stem), list(range(1, 60)))
        self.assertEqual((summary["frames"], summary["estimated_missing_frames"]), (59, 0))
        self.assertAlmostEqual(summary["longest_gap_ms"], 33.3, delta=0.1)
        self.assertEqual([note for note in summary["warnings"] if "bị cắt giữa chừng" not in note], [])

    def test_closing_a_full_part_never_holds_up_the_camera_and_parts_are_reported_in_order(self):
        real_close = ClipWriter.close
        holds = {1: threading.Event(), 2: threading.Event()}
        self.addCleanup(lambda: [hold.set() for hold in holds.values()])

        def slow_close(writer, ended_by, *args, **kwargs):  # đóng một phần đã đầy rất chậm (file lớn, ổ đĩa bận)
            if ended_by == "rollover" and writer.info["part"] in holds:
                holds[writer.info["part"]].wait(20)
            return real_close(writer, ended_by, *args, **kwargs)

        def wait(condition):
            deadline = time.monotonic() + 10
            while not condition() and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(condition())

        recorder = self.make(part_bytes=1)  # mỗi phần đúng 30 khung
        recorder.start_clip(self.stem, INFO)
        with patch.object(ClipWriter, "close", slow_close):
            recorder.start()
            # Phần 1 và 2 còn chưa đóng xong mà camera đã ghi tới phần 4: luồng camera không bị giữ lại.
            wait(lambda: recorder.writer is not None and recorder.writer.info["part"] >= 4)
            holds[2].set()
            wait(lambda: all(load(f"{self.stem}_p0{n}.json")["status"] == "complete" for n in (2, 3)))
            seen = []
            while not recorder.events.empty():
                seen.append(recorder.events.get()[0])
            self.assertEqual(seen, ["opened", "started"])  # phần 2 và 3 đã đóng nhưng chưa báo: phải chờ phần 1
            recorder.stop_clip()
            time.sleep(0.1)
            self.assertTrue(recorder.events.empty())  # 'saved' cũng chờ, để cửa sổ biết đủ mọi phần trước khi hỏi số hạt
            holds[1].set()
            events = collect(recorder, "saved")
        self.assertEqual([e[0] for e in events], ["part"] * (len(events) - 1) + ["saved"])
        self.assertEqual([e[1]["part"] for e in events], list(range(1, len(events) + 1)))
        recorder.wait_hashes(10)
        self.assertTrue(all(load(e[2])["parts_total"] == len(events) and load(e[2])["sha256"] for e in events))
        indices = sum((stored_indices(e[2]) for e in events), [])
        self.assertEqual(indices, list(range(1, len(indices) + 1)))  # không khung nào mất ở các chỗ nối

    def test_stop_at_a_part_boundary_leaves_no_empty_part(self):
        recorder = Recorder("fake", None, 50_000)  # không chạy luồng: gọi từng bước để dừng đúng lúc sắp chuyển phần
        recorder.clock = self.clock
        recorder.start_clip(self.stem, INFO)
        recorder._handle_requests(belt_frame(0), "mặc định", 0.0)
        count = 0
        while recorder.writer.bytes <= recorder.part_bytes and count < 600:
            recorder._record(belt_frame(count), count / 30)
            count += 1
        self.assertGreater(recorder.writer.bytes, recorder.part_bytes)  # phần 1 đã đủ lớn: khung sau sẽ sang phần 2
        self.clock.now = count / 30
        recorder.stop_clip()
        recorder._handle_requests(belt_frame(count), "mặc định", count / 30)
        events = []
        while not recorder.events.empty():
            events.append(recorder.events.get())
        recorder.wait_hashes(10)
        self.assertEqual([e[0] for e in events], ["started", "saved"])
        summary = events[1][1]
        self.assertEqual((summary["part"], summary["parts_total"], summary["ended_by"], summary["warnings"]), (1, 1, "stop", []))
        self.assertEqual((summary["frames"], summary["stored_frames"]), (count, count))
        self.assertEqual([p.name for p in self.stem.parent.glob("*.avi")], [f"{self.stem.name}.avi"])

    def test_the_recorder_stamps_frames_with_the_clock_after_each_read(self):
        recorder = self.make(frames=120, delay=0.0, periods={60: 0.5})  # camera đứng nửa giây trước khung 60
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        summary = [e for e in collect(recorder, "closed") if e[0] == "saved"][0][1]
        self.assertEqual((summary["frames"], summary["estimated_missing_frames"]), (119, 14))
        self.assertAlmostEqual(summary["longest_gap_ms"], 500.0, delta=1.0)
        self.assertEqual(csv_rows(self.stem)[59]["seconds"], f"{58 / 30 + 0.5:.6f}")  # khung 60 là dòng 59 của clip

    def test_a_slow_spell_of_the_camera_is_reported_by_the_recorder(self):
        recorder = self.make(frames=600, delay=0.0, periods={k: 1 / 22 for k in range(100, 320)})
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        summary = [e for e in collect(recorder, "closed", timeout=30) if e[0] == "saved"][0][1]
        self.assertAlmostEqual(summary["estimated_missing_frames"], 80, delta=3)
        self.assertTrue(any("Mất khoảng" in note for note in summary["warnings"]))

    def test_stop_pressed_while_the_camera_stalls_marks_the_lost_tail(self):
        recorder = self.make(gates=(40,))
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(40))
        self.clock.now += 3.0  # camera đã đứng 3 giây thì người dùng bấm DỪNG GHI
        recorder.stop_clip()
        self.clock.now += 2.0  # 2 giây nữa camera mới đưa hình lại
        self.camera().release_gate()
        summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"], summary["stored_frames"]), ("stop", 39, 39))
        self.assertAlmostEqual(summary["trailing_gap_ms"], 3000.0, delta=0.5)
        self.assertEqual(summary["estimated_missing_frames"], 0)
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("Camera đứng hình 3.0 giây ngay trước khi dừng; phần cuối clip không được ghi", summary["warnings"][0])

    def record_from_gate(self, recorder, first, frames=45):
        """Chờ camera giả đưa thêm `frames` khung kể từ khung `first` rồi dừng clip; trả về (tóm tắt, đường dẫn .json)."""
        deadline = time.monotonic() + 10
        while self.camera().index < first + frames and time.monotonic() < deadline:
            time.sleep(0.005)
        recorder.stop_clip()
        return collect(recorder, "saved")[-1][1:]

    def test_a_stall_right_after_the_start_marks_the_lost_head(self):
        recorder = self.make(gates=(5, 6))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(5))
        recorder.start_clip(self.stem, INFO)  # bấm BẮT ĐẦU GHI
        self.camera().release_gate(5)
        collect(recorder, "started")  # clip đã mở, cửa sổ đã báo "đang ghi" ...
        self.assertTrue(self.camera().wait_blocked(6))
        self.clock.now += 1.5  # ... nhưng camera đứng 1,5 giây trước khi đưa khung đầu tiên của clip
        self.camera().release_gate(6)
        summary, json_path = self.record_from_gate(recorder, 6)
        self.assertEqual(summary["ended_by"], "stop")
        self.assertEqual(stored_indices(json_path)[0], 6)
        self.assertAlmostEqual(summary["leading_gap_ms"], 1500 + 2000 / 30, delta=0.5)  # 1,5 giây + hai chu kỳ khung
        self.assertEqual((summary["estimated_missing_frames"], summary["trailing_gap_ms"] < 40), (0, True))
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("Camera đứng hình 1.6 giây ngay sau khi bấm BẮT ĐẦU GHI", summary["warnings"][0])
        self.assertIn("phần đầu clip không được ghi", summary["warnings"][0])
        self.assertTrue(load(json_path)["flagged"])

    def test_start_pressed_while_the_camera_pauses_marks_the_lost_head(self):
        recorder = self.make(gates=(5,))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(5))
        self.clock.now += 0.35  # camera đã đứng 0,35 giây thì người dùng bấm BẮT ĐẦU GHI
        recorder.start_clip(self.stem, INFO)
        self.clock.now += 1.45  # ... và còn đứng thêm 1,45 giây (tổng 1,8 giây: chưa tới mức báo treo)
        self.camera().release_gate(5)
        summary, json_path = self.record_from_gate(recorder, 5)
        self.assertEqual(stored_indices(json_path)[0], 6)  # khung 5 được đọc trước khi clip mở
        self.assertAlmostEqual(summary["leading_gap_ms"], 1450 + 2000 / 30, delta=0.5)
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("Camera đứng hình 1.5 giây ngay sau khi bấm BẮT ĐẦU GHI", summary["warnings"][0])

    def test_a_normal_start_has_a_short_lead_and_no_warning(self):
        recorder = self.make(gates=(5,))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(5))
        recorder.start_clip(self.stem, INFO)
        self.camera().release_gate(5)
        summary, _ = self.record_from_gate(recorder, 5)
        self.assertAlmostEqual(summary["leading_gap_ms"], 2000 / 30, delta=0.5)  # khung đang đọc dở + khung đầu của clip
        self.assertEqual(summary["warnings"], [])
        # Người gọi tự cho biết lúc bấm nút (cửa sổ làm vậy, vì nó còn kiểm tra thư mục trước khi gửi yêu cầu).
        recorder.start_clip(f"{self.stem}-2", INFO, None, self.clock.now - 0.9)
        collect(recorder, "started")
        late, _ = self.record_from_gate(recorder, self.camera().index)
        self.assertGreater(late["leading_gap_ms"], 900)
        self.assertTrue(any("ngay sau khi bấm BẮT ĐẦU GHI" in note for note in late["warnings"]))

    def test_stop_before_the_first_frame_arrives_is_a_lost_head_not_a_clean_empty_clip(self):
        recorder = self.make(gates=(5, 6))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(5))
        recorder.start_clip(self.stem, INFO)
        self.camera().release_gate(5)
        collect(recorder, "started")
        self.assertTrue(self.camera().wait_blocked(6))
        self.clock.now += 3.0  # camera đứng 3 giây ngay sau khi clip mở thì người dùng bấm DỪNG GHI
        recorder.stop_clip()
        self.clock.now += 1.0
        self.camera().release_gate(6)
        summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"], summary["trailing_gap_ms"]), ("stop", 0, 0.0))
        self.assertAlmostEqual(summary["leading_gap_ms"], 3000 + 1000 / 30, delta=0.5)
        self.assertTrue(any("Camera đứng hình 3.0 giây ngay sau khi bấm BẮT ĐẦU GHI" in note for note in summary["warnings"]))

    def test_a_camera_that_is_slow_for_a_whole_clip_is_reported_by_the_recorder(self):
        recorder = self.make(frames=600, delay=0.0, period=1 / 27)  # camera 30 khung/giây chỉ đưa được 27
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        summary = [e for e in collect(recorder, "closed", timeout=30) if e[0] == "saved"][0][1]
        self.assertEqual((summary["frames"], summary["expected_fps"], summary["fps_measured"]), (599, 30.0, 27.0))
        self.assertLess(summary["longest_gap_ms"], 40)  # không có khoảng trống nào dài bất thường
        self.assertAlmostEqual(summary["estimated_missing_frames"], 66, delta=2)
        self.assertTrue(any("Mất khoảng" in note for note in summary["warnings"]))
        self.assertTrue(any("Camera chỉ đưa 27.0 khung/giây (bình thường khoảng 30)" in note for note in summary["warnings"]))

    def test_a_camera_that_is_slow_for_most_of_a_clip_is_reported_by_the_recorder(self):
        recorder = self.make(frames=600, delay=0.0, periods={k: 1 / 22 for k in range(100, 460)})  # 60 % số khung
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        summary = [e for e in collect(recorder, "closed", timeout=30) if e[0] == "saved"][0][1]
        self.assertAlmostEqual(summary["estimated_missing_frames"], 131, delta=3)
        self.assertTrue(any("Mất khoảng" in note for note in summary["warnings"]))

    def test_the_recorder_says_when_it_is_busy_opening_or_closing_clip_files(self):
        real_init, real_close = ClipWriter.__init__, ClipWriter.close
        seen, hold = [], threading.Event()
        self.addCleanup(hold.set)

        def init(writer, *args, **kwargs):
            seen.append(("mở", recorder.busy))
            real_init(writer, *args, **kwargs)

        def close(writer, *args, **kwargs):
            seen.append(("đóng", recorder.busy))
            hold.wait(10)  # đóng file rất chậm (ổ đĩa ngoài, diệt virus quét file lớn)
            return real_close(writer, *args, **kwargs)

        def settled(condition):
            deadline = time.monotonic() + 10
            while not condition() and time.monotonic() < deadline:
                time.sleep(0.005)
            return condition()

        recorder = self.make()
        self.assertFalse(recorder.busy)
        with patch.object(ClipWriter, "__init__", init), patch.object(ClipWriter, "close", close):
            recorder.start()
            recorder.start_clip(self.stem, INFO)
            collect(recorder, "started")
            self.assertTrue(settled(lambda: not recorder.busy))  # mở xong thì hết bận
            recorder.stop_clip()
            self.assertTrue(settled(lambda: len(seen) == 2))
            self.assertEqual(seen, [("mở", True), ("đóng", True)])
            self.assertTrue(recorder.busy)  # suốt lúc đóng file
            hold.set()
            collect(recorder, "saved")
        self.assertTrue(settled(lambda: not recorder.busy))

    def test_a_hung_camera_does_not_keep_the_clip_open(self):
        recorder = self.make(gates=(50,))
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        collect(recorder, "started")
        self.assertTrue(self.camera().wait_blocked(50))
        self.clock.now += 4.0
        recorder.stop_clip()  # không ai trả lời: luồng camera kẹt trong read()
        self.assertTrue(recorder.force_finish())
        self.assertFalse(recorder.force_finish())  # gọi lại không làm gì
        _, summary, json_path = collect(recorder, "saved")[-1]
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "camera_stalled"))
        self.assertEqual((summary["frames"], summary["stored_frames"]), (49, 49))
        self.assertAlmostEqual(summary["trailing_gap_ms"], 4000.0, delta=0.5)
        self.assertTrue(any("bị cắt giữa chừng (camera treo)" in note for note in summary["warnings"]))
        self.assertEqual(quay_video.unfinished_clips(self.stem.parent), [])
        recorder.wait_hashes(10)
        self.assertEqual(load(json_path)["sha256"], sha256_file(f"{self.stem}.avi"))
        # Camera chạy lại: yêu cầu dừng cũ đã bị hủy (không có 'idle' lạc), clip mới ghi bình thường.
        self.camera().release_gate()
        recorder.start_clip(f"{self.stem}-sau", INFO)
        self.assertEqual([e[0] for e in collect(recorder, "started")], ["started"])
        recorder.stop_clip()
        self.assertEqual(collect(recorder, "saved")[-1][1]["ended_by"], "stop")

    def test_a_start_request_is_cancelled_when_the_camera_hangs(self):
        recorder = self.make(gates=(20,))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(20))
        recorder.start_clip(self.stem, INFO)
        self.assertFalse(recorder.force_finish())
        self.assertEqual(collect(recorder, "rejected")[-1][1], "Camera đang treo nên chưa ghi được.")
        self.assertEqual(list(Path(self.folder.name).rglob("*.avi")), [])

    def test_disk_write_failure_stops_the_clip_but_not_the_camera(self):
        real_writer = cv2.VideoWriter
        recorder = self.make(delay=0.0)
        recorder.start_clip(self.stem, INFO)
        with patch.object(quay_video.cv2, "VideoWriter", lambda *a: DroppingWriter(real_writer(*a), keep=40)):
            recorder.start()
            summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["stored_frames"]), ("write_error", 40))
        self.assertLessEqual(summary["frames"], 120)
        self.assertIn("Không ghi được vào ổ đĩa", summary["error"])
        self.assertTrue(recorder.is_alive())
        recorder.start_clip(f"{self.stem}-sau", INFO)  # camera vẫn mở, ghi tiếp được sau khi dọn ổ đĩa
        collect(recorder, "started")

    def test_disk_nearly_full_stops_the_clip_but_not_the_camera(self):
        recorder = self.make(delay=0.0)
        recorder.start_clip(self.stem, INFO)
        with patch.object(quay_video.shutil, "disk_usage", lambda path: Usage(2**40, 0, 500 * 2**20)):
            recorder.start()
            summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"], summary["stored_frames"]), ("disk_full", 150, 150))
        self.assertTrue(any("bị cắt giữa chừng (ổ đĩa gần đầy)" in note for note in summary["warnings"]))
        self.assertTrue(recorder.is_alive())

    def test_a_failed_close_is_reported_and_the_camera_keeps_running(self):
        real_save = quay_video.save_summary

        def save(target, summary):
            if summary.get("status") == "complete" and "khong-dong" in str(target):
                raise PermissionError(13, "Access is denied", str(target))
            return real_save(target, summary)

        recorder = self.make()
        recorder.start()
        collect(recorder, "opened")
        bad = self.stem.with_name("chin_khong-dong")
        with patch.object(quay_video, "save_summary", save), patch.object(quay_video, "SAVE_RETRY_DELAY", 0):
            recorder.start_clip(bad, INFO)
            collect(recorder, "started")
            recorder.stop_clip()
            event = collect(recorder, "close_failed")[-1]
            self.assertEqual((Path(event[1]).name, event[3]), ("chin_khong-dong.avi", True))
            # Lời báo cho người dùng: tiếng Việt, ngắn, không kèm mã lỗi tiếng Anh và hai đường dẫn dài của Windows.
            self.assertEqual(event[2], "file đang bị chương trình khác giữ hoặc không được phép ghi")
            self.assertTrue(recorder.is_alive())
            self.assertEqual(quay_video.unfinished_clips(bad.parent), ["chin_khong-dong.avi"])  # vẫn bị coi là chưa xong
            recorder.start_clip(self.stem, INFO)
            collect(recorder, "started")
            recorder.stop_clip()
            self.assertEqual(collect(recorder, "saved")[-1][1]["status"], "complete")

    def test_unopenable_camera_reports_an_error(self):
        recorder = self.make(opened=False)
        recorder.start()
        self.assertEqual([e[0] for e in collect(recorder, "closed")], ["error", "closed"])


    def test_the_normal_rate_is_measured_during_the_first_seconds_of_preview(self):
        # Camera khai báo 30, đưa đều 29,45; trong lúc đo có một lần khựng nửa giây (không được làm sai mức bình thường).
        recorder = self.make(period=1 / 29.45, periods={70: 0.5}, gates=(3,))
        recorder.start()
        collect(recorder, "opened")
        self.assertTrue(self.camera().wait_blocked(3))
        self.assertEqual((recorder.expected_fps, recorder.rate_source, recorder.rate_final), (30.0, "reported", False))
        self.camera().release_gate()
        deadline = time.monotonic() + 10
        while not recorder.rate_final and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual((recorder.facts["camera_fps_measured"], recorder.expected_fps, recorder.rate_source),
                         (29.45, 29.45, "measured"))
        # Đo trong khoảng 5,5 giây xem trước đầu tiên (bỏ 15 khung đầu, rồi 5 đoạn 30 khung), sau đó không đo lại.
        self.assertEqual((quay_video.RATE_SKIP, len(recorder.rate_gaps)), (15, 150))
        recorder.start_clip(self.stem, INFO)
        collect(recorder, "started")
        summary, _ = self.record_from_gate(recorder, self.camera().index, frames=300)
        self.assertEqual((summary["camera_fps_reported"], summary["camera_fps_measured"]), (30.0, 29.45))
        self.assertEqual((summary["expected_fps"], summary["expected_fps_source"], summary["fps_measured"]),
                         (29.45, "measured", 29.45))
        self.assertEqual((summary["estimated_missing_frames"], summary["slow_seconds"], summary["warnings"]), (0, 0.0, []))

    def test_a_clip_started_before_the_rate_is_known_uses_what_has_been_measured_so_far(self):
        # Số đo tạm đầu tiên có sau 15 khung bỏ qua và một đoạn 30 khung (quanh khung 47), rồi cứ 30 khung một lần.
        recorder = self.make(period=1 / 29.45, gates=(3, 41, 80, 104))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(3))
        recorder.start_clip(f"{self.stem}-a", INFO)  # ngay sau khi mở camera: chưa đo được gì
        self.camera().release_gate(3)
        collect(recorder, "started")
        self.assertTrue(self.camera().wait_blocked(41))
        recorder.stop_clip()  # clip A dừng trước khi đo được đoạn nào: mức so vẫn là số camera khai báo
        recorder.start_clip(f"{self.stem}-b", INFO)  # clip B cũng bắt đầu khi chưa có số đo ...
        self.camera().release_gate(41)
        first = collect(recorder, "saved")[-1][1]
        self.assertEqual((first["camera_fps_measured"], first["expected_fps"], first["expected_fps_source"]),
                         (None, 30.0, "reported"))
        self.assertEqual((first["frames"], first["warnings"]), (37, []))  # 29,45 so với 30 vẫn không phải là chậm
        collect(recorder, "started")
        self.assertTrue(self.camera().wait_blocked(80))
        recorder.stop_clip()
        recorder.start_clip(f"{self.stem}-c", INFO)  # clip C bắt đầu khi đã đo được hai đoạn (chưa chốt)
        self.camera().release_gate(80)
        second = collect(recorder, "saved")[-1][1]  # ... nhưng số đo tới trong lúc nó đang ghi (khung 46) và được dùng ngay
        self.assertEqual((second["camera_fps_measured"], second["expected_fps"], second["expected_fps_source"]),
                         (29.45, 29.45, "measured"))
        self.assertEqual((second["frames"], second["estimated_missing_frames"], second["warnings"]), (38, 0, []))
        collect(recorder, "started")
        self.assertTrue(self.camera().wait_blocked(104))
        self.assertFalse(recorder.rate_final)
        recorder.stop_clip()
        self.camera().release_gate(104)
        third = collect(recorder, "saved")[-1][1]
        self.assertEqual((third["frames"], third["camera_fps_measured"], third["expected_fps"], third["expected_fps_source"]),
                         (23, 29.45, 29.45, "measured"))

    def test_a_clip_started_right_after_opening_is_not_judged_by_a_wrong_reported_rate(self):
        # Camera khai 60 khung/giây nhưng đưa 30, và clip bắt đầu ngay sau khi mở camera. Trước đây: báo động sau hơn
        # một giây và "mất 179 trên 180 khung". Số đo tạm có sau 1,5 giây, trước khi tiêu chí 2 giây kịp báo.
        recorder = self.make(reported=60.0, gates=(3,))
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(3))
        recorder.start_clip(self.stem, INFO)
        self.camera().release_gate(3)
        collect(recorder, "started")
        seen, deadline = [], time.monotonic() + 10
        while self.camera().index < 200 and time.monotonic() < deadline:
            try:
                seen.append(recorder.preview.get(timeout=0.05)[6])
            except queue.Empty:
                pass
        recorder.stop_clip()
        summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["camera_fps_reported"], summary["camera_fps_measured"], summary["expected_fps"],
                          summary["expected_fps_source"]), (60.0, 30.0, 30.0, "measured"))
        self.assertEqual((summary["estimated_missing_frames"], summary["slow_seconds"], summary["warnings"]), (0, 0.0, []))
        self.assertGreater(len(seen), 20)
        self.assertFalse(any(quay_video.camera_slow(live["slow_for"]) or quay_video.camera_slow(live["slow_seconds"])
                             for live in seen))  # và trong lúc ghi không lúc nào báo động

    def test_a_camera_that_pauses_before_it_fails_or_is_closed_has_its_lost_tail_measured(self):
        recorder = self.make(frames=60, gates=(60,))  # camera đứng một giây rồi mới báo mất hình
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(60))
        self.clock.now += 1.0
        self.camera().release_gate()
        summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"]), ("camera_error", 59))
        self.assertAlmostEqual(summary["trailing_gap_ms"], 1000.0, delta=0.5)
        self.assertTrue(any("Camera đứng hình 1.0 giây ngay trước khi dừng" in note for note in summary["warnings"]))
        recorder.join(timeout=10)
        # Cửa sổ bị đóng trong lúc camera đứng: phần cuối bị mất cũng được đo.
        self.captures.clear()
        second = self.make(gates=(40,))
        second.start_clip(f"{self.stem}-2", INFO)
        second.start()
        self.assertTrue(self.camera().wait_blocked(40))
        self.clock.now += 0.7
        second.close()
        self.camera().release_gate()
        summary = collect(second, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"]), ("window_closed", 39))
        self.assertAlmostEqual(summary["trailing_gap_ms"], 700 + 1000 / 30, delta=0.5)

    def test_a_stop_still_waiting_when_the_thread_is_closed_ends_the_clip_as_a_normal_stop(self):
        recorder = self.make(gates=(40,))
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        self.assertTrue(self.camera().wait_blocked(40))
        recorder.stop_clip()  # DỪNG GHI ...
        recorder.start_clip(f"{self.stem}-2", INFO)
        recorder.close()  # ... và cửa sổ đóng ngay sau đó, trước khi luồng camera kịp đọc yêu cầu
        self.camera().release_gate()
        events = collect(recorder, "closed")
        self.assertEqual([e[0] for e in events], ["opened", "started", "rejected", "saved", "closed"])
        self.assertEqual(events[2][1], "Chương trình đang đóng nên clip chưa được ghi.")
        summary = events[3][1]
        self.assertEqual((summary["ended_by"], summary["frames"], summary["warnings"]), ("stop", 39, []))
        self.assertEqual(summary["trailing_gap_ms"], 0.0)

    def test_a_change_of_picture_size_stops_the_clip_with_its_own_reason_and_the_camera_goes_on(self):
        def resized(index, size):  # từ khung 40 Camo đổi độ phân giải
            return belt_frame(index, size if index < 40 else (480, 640))

        recorder = self.make(maker=resized)
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        summary = collect(recorder, "saved")[-1][1]
        self.assertEqual((summary["ended_by"], summary["frames"], summary["stored_frames"]), ("size_changed", 39, 39))
        self.assertEqual(summary["warning_kinds"], ["cut"])
        self.assertIn("Clip bị cắt giữa chừng (camera đổi cỡ hình giữa clip)", summary["warnings"][0])
        self.assertEqual(summary["error"], "Camera đổi độ phân giải giữa clip; clip bị dừng.")
        self.assertTrue(recorder.is_alive())  # chỉ clip dừng; camera vẫn chạy và ghi được clip mới ở cỡ hình mới
        recorder.start_clip(f"{self.stem}-sau", INFO)
        collect(recorder, "started")
        recorder.stop_clip()
        self.assertEqual(collect(recorder, "saved")[-1][1]["width"], 480)

    def test_time_spent_on_clip_files_is_not_taken_for_a_slow_camera(self):
        real_close = ClipWriter.close

        def slow_close(writer, *args, **kwargs):  # đóng file mất 1,5 giây: lúc đó luồng camera không đọc camera
            self.clock.now += 1.5
            return real_close(writer, *args, **kwargs)

        recorder = self.make(gates=(50,))
        recorder.start_clip(self.stem, INFO)
        with patch.object(ClipWriter, "close", slow_close):
            recorder.start()
            self.assertTrue(self.camera().wait_blocked(50))
            recorder.stop_clip()
            self.camera().release_gate()
            collect(recorder, "saved")
        seen, target = [], self.camera().index + 45
        deadline = time.monotonic() + 10
        while self.camera().index < target and time.monotonic() < deadline:
            try:
                seen.append(recorder.preview.get(timeout=0.05)[6])
            except queue.Empty:
                pass
        self.assertGreater(len(seen), 5)
        self.assertEqual(max(live["slow_for"] for live in seen), 0.0)
        self.assertEqual(max(live["slow_seconds"] for live in seen), 0.0)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = Clock()
        self.captures = []
        self.camera = {}
        self.warned = []  # hộp cảnh báo đã hiện (tiêu đề, nội dung); test không bao giờ bị đứng vì hộp thoại
        self.asked = []
        self.answers = []
        self.choices = []  # hộp hỏi hai nút đã hiện: (tiêu đề, nội dung, nút làm, nút an toàn)
        self.picks = []  # trả lời lần lượt cho các hộp đó; hết thì coi như bấm nút "làm"
        self.beeps = []
        window_class = quay_video.RecorderWindow
        for target, name, value in (
            (Recorder, "clock", self.clock),
            (window_class, "warn", lambda window, title, text: self.warned.append((title, text))),
            (window_class, "ask_text", lambda window, title, label, **kw: (self.asked.append(label), self.answer())[1]),
            (window_class, "choose", lambda window, *box: (self.choices.append(box), self.pick())[1]),
            (window_class, "beep", lambda window: self.beeps.append(1)),
            (window_class, "confirm_close", lambda window: True),
            (window_class, "confirm_close_unsaved", lambda window: True),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self):
        return self.answers.pop(0) if self.answers else ""

    def pick(self):
        return self.picks.pop(0) if self.picks else True

    def titles(self, title):
        return [text for shown, text in self.warned if shown == title]

    def window(self, **capture):
        self.camera = capture

        def factory(*args):
            self.captures.append(FakeCapture(*args, clock=self.clock, **self.camera))
            return self.captures[-1]

        window = quay_video.RecorderWindow(factory=factory)
        window.camera.setText("camera-gia")
        window.root.setText(self.folder.name)
        window.session.setText("buoi1")
        self.addCleanup(window.close)
        self.addCleanup(lambda: [capture.release_gate() for capture in self.captures])
        return window

    def pump(self, window, condition, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            window.poll()
            if condition():
                return
            time.sleep(0.01)
        raise AssertionError("hết thời gian chờ; log:\n" + window.log.toPlainText())

    def choose(self, window, slug, count):
        window.group.setCurrentIndex(window.group.findData(slug))
        window.count_in.setValue(count)

    def open(self, window):
        window.open_camera()
        self.pump(window, lambda: window.opened)

    def start(self, window, slug, count, gate=None):
        """Chọn nhóm rồi bắt đầu ghi. `gate`: camera giả đang đứng ở khung này; clip bắt đầu đúng từ khung đó."""
        self.choose(window, slug, count)
        capture = self.captures[-1]
        if gate is not None:
            self.pump(window, lambda: capture.blocked(gate))
        window.start_clip()
        if gate is not None:
            capture.release_gate(gate)
        self.pump(window, lambda: window.recording)
        return capture

    def record(self, window, slug, count, frames=40, gate=None):
        """Ghi một clip như người dùng: chọn nhóm, bắt đầu, chờ đủ khung, dừng. Trả về đường dẫn .json các phần."""
        capture = self.start(window, slug, count, gate)
        target = capture.index + frames
        self.pump(window, lambda: capture.index >= target)
        window.stop_clip()
        self.pump(window, lambda: not window.recording and not window.waiting)
        return list(window.clip_jsons)

    def lines(self, window):
        return [line[9:] for line in window.log.toPlainText().splitlines()]

    def files(self, pattern="*.avi"):
        return sorted(p.name for p in Path(self.folder.name).rglob(pattern))

    def test_recording_is_blocked_until_camera_opens_and_every_refusal_is_a_modal_warning(self):
        window = self.window()
        self.assertFalse(window.start_btn.isEnabled())
        window.open_camera()
        self.assertFalse(window.start_btn.isEnabled())  # camera chưa trả hình
        window.start_clip()
        self.assertEqual(self.warned, [])
        self.pump(window, lambda: window.opened)
        self.assertTrue(window.start_btn.isEnabled())
        for prepare, message in (
            (lambda: None, "Chọn nhóm hạt"),
            (lambda: self.choose(window, "chin", 0), "Nhập số hạt thả vào"),
            (lambda: self.choose(window, "bang-tai-trong", 5), "phải là 0"),
            (lambda: (self.choose(window, "chin", 5), window.root.setText("D:/Dữ liệu")), "chữ không dấu"),
            (lambda: (window.root.setText(self.folder.name), window.session.setText("…")), "ít nhất một chữ"),
        ):
            prepare()
            shown = len(self.warned)
            window.start_btn.click()
            self.assertEqual(len(self.warned), shown + 1)  # phải bấm mới tắt, không chỉ là một dòng nhật ký
            self.assertEqual(self.warned[-1][0], "Chưa ghi")
            self.assertIn(message, self.warned[-1][1])
            self.assertEqual(self.lines(window)[-1], f"CHƯA GHI: {self.warned[-1][1]}")
            self.assertFalse(window.recording or window.waiting)
        self.assertEqual(self.files("*.*"), [])

    def test_full_clip_flow_resets_inputs_and_binds_counts_and_reasons_to_the_right_clip(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        window = self.window()
        window.show()
        self.open(window)
        self.assertIn("Camera: mặc định, 240×320 (DỌC).", self.lines(window))
        self.assertEqual(self.warned, [])
        self.choose(window, "chin", 12)
        window.note.setText("lo A")
        window.start_clip()
        window.start_clip()  # bấm hai lần liền
        self.pump(window, lambda: window.recording)
        self.pump(window, lambda: "ĐANG GHI [Chín – 12 hạt]" in window.status.text())
        self.assertIn("240×320 DỌC | 30.0 khung/giây", window.status.text())
        self.assertEqual(window.status.styleSheet(), "background:#b00020;color:white;font-weight:bold;padding:4px;")
        self.assertFalse(window.browse.isEnabled() or window.start_btn.isEnabled() or window.group.isEnabled())
        self.assertFalse(window.close_btn.isEnabled() or window.count_out.isEnabled() or window.discard_btn.isEnabled())
        target = self.captures[0].index + 45
        self.pump(window, lambda: self.captures[0].index > target)
        window.stop_clip()
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        self.assertEqual(sum(line.startswith("Bắt đầu ghi") for line in self.lines(window)), 1)
        self.assertFalse(any("Không có clip nào đang ghi" in line or "CHƯA GHI" in line for line in self.lines(window)))
        first = Path(window.clip_jsons[-1])
        self.assertEqual(load(first)["warnings"], [])
        self.assertIn("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU (hoặc Enter).", self.lines(window))
        self.assertEqual((window.group.currentData(), window.count_in.value(), window.note.text()), ("", 0, ""))
        self.assertIn(first.stem, window.save_count.text())
        self.assertIs(window.focusWidget(), window.count_out)  # gõ số được ngay, không phải tìm ô
        self.pump(window, lambda: "chỉ xem" in window.status.text())
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_PLAIN)
        self.choose(window, "kho", 8)
        window.start_clip()  # clip trước chưa có số hạt nhặt lại
        self.assertIn("chưa có số hạt nhặt lại", self.warned[-1][1])
        self.assertFalse(window.waiting)
        QTest.keyClick(window.count_out, Qt.Key.Key_Return)  # Enter khi chưa gõ gì: phải được nhắc, không im lặng
        self.assertEqual(self.lines(window)[-1], "Nhập số hạt nhặt lại trước khi bấm LƯU.")
        self.assertTrue(window.count_pending)
        # Gõ như người dùng: bấm chuột vào ô, gõ số, Enter.
        QTest.mouseClick(window.count_out, Qt.MouseButton.LeftButton)
        QTest.keyClicks(window.count_out, "+")
        self.assertEqual(window.count_out.text(), "")  # dấu cộng không gõ được
        QTest.keyClicks(window.count_out, "-1x.1 ")
        self.assertEqual(window.count_out.text(), "11")  # chỉ nhận chữ số
        self.answers.append("1 hạt rơi ra ngoài")
        QTest.keyClick(window.count_out, Qt.Key.Key_Return)
        self.assertFalse(window.count_pending)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("Thả 12 hạt nhưng nhặt lại 11", self.asked[0])
        self.assertEqual(self.choices, [])  # clip sạch: không hỏi thêm gì
        saved = load(first)
        self.assertEqual((saved["group"], saved["count_in"], saved["count_out"], saved["note"]), ("chin", 12, 11, "lo A"))
        self.assertEqual(saved["count_out_note"], "1 hạt rơi ra ngoài")  # lý do nằm ở đúng clip của nó
        self.assertEqual((saved["flagged"], "kept_flagged" in saved, "live_alarms" in saved), (False, False, False))
        self.assertIn("LƯU Ý: thả 12 hạt nhưng nhặt lại 11. Lý do đã ghi: 1 hạt rơi ra ngoài", self.lines(window))
        self.assertEqual((window.count_out.text(), window.count_note.text()), ("", ""))
        # Sau khi lưu, con trỏ bàn phím không được rơi vào nút CLIP HỎNG – BỎ: phím cách rồi Enter bấm nhầm
        # không được đánh dấu hỏng clip vừa lưu.
        self.assertTrue(window.discard_btn.isEnabled())
        self.assertIs(window.focusWidget(), window.group)
        QTest.keyClick(window.focusWidget(), Qt.Key.Key_Space)
        QTest.keyClick(self.app.focusWidget() or window.focusWidget(), Qt.Key.Key_Return)
        window.group.hidePopup()
        self.assertEqual((self.choices, len(self.asked)), ([], 1))
        self.assertNotIn("usable", load(first))
        self.assertEqual(window.group.currentData(), "kho")  # nhóm đã chọn cho clip sau không bị đổi
        window.start_clip()
        self.pump(window, lambda: window.recording)
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        second = load(window.clip_jsons[-1])
        self.assertEqual((second["group"], second["count_in"], second["count_out"], second["note"]), ("kho", 8, None, ""))
        self.assertNotIn("count_out_note", second)
        window.count_note.setText("đổ hạt ra sàn")
        window.skip_count_out()
        self.assertEqual(load(window.clip_jsons[-1])["count_out_note"], "không đếm được; đổ hạt ra sàn")
        self.assertEqual(load(first)["count_out"], 11)

    def test_reason_typed_in_the_after_note_is_saved_without_another_question(self):
        window = self.window()
        self.open(window)
        clip = self.record(window, "chin", 20)[0]
        window.count_out.setText("19")
        window.count_note.setText("1 hạt kẹt ở vách")
        window.save_count.click()
        self.assertEqual(self.asked, [])
        self.assertEqual((load(clip)["count_out"], load(clip)["count_out_note"]), (19, "1 hạt kẹt ở vách"))
        clip = self.record(window, "chin", 20)[0]
        window.count_out.setText("20")
        window.save_count.click()
        self.assertEqual(self.asked, [])  # số khớp thì không hỏi lý do
        self.assertEqual((load(clip)["count_out"], load(clip)["count_out_note"]), (20, ""))
        clip = self.record(window, "chin", 20)[0]
        window.count_out.setText("2")
        self.answers.append(None)  # bấm "Sửa lại số": gõ nhầm, chưa lưu gì
        window.save_count.click()
        self.assertTrue(window.count_pending)
        self.assertIsNone(load(clip)["count_out"])

    def test_deleting_a_bad_clip_before_its_count_never_blocks_the_next_clip(self):
        for button in ("save_count", "skip_count"):
            with self.subTest(button=button):
                window = self.window()
                self.open(window)
                clip = Path(self.record(window, "chin", 9)[0])
                window.recorder.wait_hashes(10)  # Windows không cho xóa file .avi khi nó còn đang được đọc để tính mã
                for suffix in (".avi", ".csv", ".json", ".jpg"):
                    clip.with_suffix(suffix).unlink()  # người dùng xóa clip hỏng trong Explorer
                window.count_out.setText("9")
                getattr(window, button).click()
                self.assertFalse(window.count_pending)
                self.assertIn(f"LƯU Ý: {clip.name} không còn trong thư mục (đã bị xóa hoặc chuyển đi); bỏ qua.", self.lines(window))
                self.assertEqual(len(self.record(window, "kho", 4)), 1)
                window.close()

    def test_a_json_that_cannot_be_written_keeps_the_count_but_the_skip_button_always_releases(self):
        window = self.window()
        self.open(window)
        clip = self.record(window, "chin", 9)[0]
        window.recorder.wait_hashes(10)
        window.count_out.setText("9")
        with patch.object(quay_video, "update_summary", side_effect=PermissionError(13, "Access is denied")):
            window.save_count.click()
            self.assertTrue(window.count_pending)  # LƯU thử lại được, số vừa gõ vẫn còn
            self.assertEqual(window.count_out.text(), "9")
            name = Path(clip).name
            self.assertEqual(self.lines(window)[-1],
                             f"LỖI: không lưu được số hạt vào {name} (file đang bị chương trình khác giữ hoặc không được phép ghi). "
                             "Bấm LƯU lần nữa, hoặc bấm KHÔNG ĐẾM ĐƯỢC để đi tiếp.")
            window.skip_count.click()
            self.assertFalse(window.count_pending)
            self.assertIn(f"LỖI: không ghi được vào {name} (file đang bị chương trình khác giữ hoặc không được phép ghi); "
                          "vẫn cho ghi clip tiếp theo.", self.lines(window))
        self.assertFalse(any("Access is denied" in line or "Errno" in line for line in self.lines(window)))
        self.assertIsNone(load(clip)["count_out"])

    def test_closing_with_an_unsaved_count_asks_first(self):
        window = self.window()
        self.open(window)
        clip = self.record(window, "chin", 33)[0]
        window.count_out.setText("32")
        asked = []
        with patch.object(quay_video.RecorderWindow, "confirm_close_unsaved", lambda w: bool(asked.append(1))):
            self.assertFalse(window.close())  # trở lại để lưu
            self.assertEqual(len(asked), 1)
            self.assertTrue(window.recorder.is_alive() and window.count_pending)
            self.assertEqual(window.count_out.text(), "32")
            window.save_count.click()
            self.assertTrue(window.close())  # đã lưu thì không hỏi nữa
            self.assertEqual(len(asked), 1)
        self.assertEqual(load(clip)["count_out"], 32)
        self.assertFalse(window.recorder.is_alive())

    def test_question_boxes_are_vietnamese_and_default_to_the_safe_answer(self):
        from PyQt6.QtWidgets import QDialog, QInputDialog, QMessageBox

        window = self.window()
        window.clip_jsons = [str(Path(self.folder.name) / "chin_x.json")]
        seen = []
        real_choose = patch.object(quay_video.RecorderWindow, "choose", REAL["choose"])  # hộp hỏi thật của chương trình
        real_choose.start()
        self.addCleanup(real_choose.stop)

        def press(which):
            def run(box):
                seen.append((box.windowTitle(), sorted(b.text() for b in box.buttons()), box.defaultButton().text()))
                button = {"enter": box.defaultButton(), "esc": box.escapeButton()}.get(which)
                (button or next(b for b in box.buttons() if b.text() == which)).click()
                return 0

            return patch.object(QMessageBox, "exec", run)

        # Hai hộp hỏi mới: đánh dấu clip HỎNG, và lưu số hạt cho clip có dòng CẦN SỬA. Enter/Esc luôn là "không làm".
        Path(window.clip_jsons[0]).write_text(json.dumps({"status": "complete", "count_out": 7}), encoding="utf-8")
        window.clip_info = {"count_in": 7}
        for key in ("enter", "esc"):
            with press(key):
                window.discard_clip()
            self.assertEqual(seen[-1], ("Clip hỏng", ["Không bỏ", "Đánh dấu HỎNG"], "Không bỏ"))
            window.count_pending, window.clip_flagged, window.clip_reasons = True, True, ["Hình đứng yên 40 khung liên tiếp"]
            window._buttons()
            window.count_out.setText("7")
            with press(key):
                window.save_count_out()
            self.assertEqual(seen[-1], ("Clip cần sửa", ["Trở lại", "Vẫn dùng, lưu số"], "Trở lại"))
            window.count_pending = window.clip_flagged = False
        self.assertEqual(self.asked, [])  # chưa tới bước hỏi lý do
        self.assertEqual(load(window.clip_jsons[0]), {"status": "complete", "count_out": 7})  # không gì bị ghi
        with press("Đánh dấu HỎNG"):
            window.discard_clip()
        self.assertEqual(load(window.clip_jsons[0])["usable"], False)
        window.clip_jsons = [str(Path(self.folder.name) / "chin_x.json")]
        for name, title, proceed, safe in (
            ("confirm_close", "Đang ghi", "Dừng ghi và đóng", "Ghi tiếp"),
            ("confirm_close_unsaved", "Chưa lưu số hạt", "Đóng, không lưu", "Trở lại để lưu"),
        ):
            for key in ("enter", "esc"):
                with press(key):
                    self.assertFalse(REAL[name](window))  # Enter hay Esc không bao giờ cắt clip hay bỏ số hạt
                self.assertEqual(seen[-1], (title, sorted([proceed, safe]), safe))
            with press(proceed):
                self.assertTrue(REAL[name](window))
        with press("enter"):
            REAL["warn"](window, "Chưa ghi", "Chọn nhóm hạt cho clip sắp ghi.")
        self.assertEqual(seen[-1], ("Chưa ghi", ["Đã hiểu"], "Đã hiểu"))
        labels = []

        def accept(dialog):
            labels.append((dialog.okButtonText(), dialog.cancelButtonText(), dialog.labelText()))
            dialog.setTextValue("  rơi 1 hạt ")
            return QDialog.DialogCode.Accepted

        with patch.object(QInputDialog, "exec", accept):
            self.assertEqual(REAL["ask_text"](window, "Số hạt lệch", "Lý do:", accept="Lưu", cancel="Sửa lại số"), "rơi 1 hạt")
        with patch.object(QInputDialog, "exec", lambda dialog: QDialog.DialogCode.Rejected):
            self.assertIsNone(REAL["ask_text"](window, "Số hạt lệch", "Lý do:"))
        self.assertEqual(labels, [("Lưu", "Sửa lại số", "Lý do:")])

    def test_camera_loss_while_recording_saves_a_flagged_clip_and_allows_reopening(self):
        window = self.window(frames=120, gates=(5,))
        self.open(window)
        self.start(window, "chin", 5, gate=5)
        self.pump(window, lambda: window.recorder is None)
        self.assertFalse(window.recording or window.waiting)
        self.assertTrue(window.open_btn.isEnabled())
        self.assertFalse(window.start_btn.isEnabled())
        # Lời nhắc về clip bị cắt đứng đầu dòng trạng thái, nền đỏ, chứ không lặng lẽ thành dòng chữ thường.
        self.assertEqual(window.status.text(),
                         "CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | Camera đã dừng. Bấm MỞ CAMERA để mở lại.")
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        summary = load(window.clip_jsons[-1])
        self.assertEqual((summary["ended_by"], summary["frames"]), ("camera_error", 114))  # khung 6..119
        self.assertEqual((summary["flagged"], summary["live_alarms"]), (True, []))
        self.assertIn("CẦN SỬA: Clip bị cắt giữa chừng (camera mất hình)", window.log.toPlainText())
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        # Clip bị cắt thì không có gì để cân nhắc: nhật ký nói thẳng là không dùng được (đánh dấu hỏng là tùy chọn).
        self.assertIn("Clip có phần CẦN SỬA (1 lý do, ở các dòng CẦN SỬA và LỖI phía trên). Clip này không dùng được: "
                      "bấm CLIP HỎNG – BỎ (không bắt buộc) rồi ghi lại nhóm này.", self.lines(window))
        self.assertFalse(any("Nếu clip không dùng được" in line for line in self.lines(window)))
        # Một hộp cảnh báo phải bấm mới tắt (một thôi: không thêm hộp "Camera đã dừng" cho cùng một sự cố) và có tiếng.
        self.assertEqual([title for title, _ in self.warned], ["Clip bị cắt"])
        self.assertIn(f"Clip {Path(window.clip_jsons[-1]).stem} đã DỪNG GIỮA CHỪNG (camera mất hình)", self.warned[0][1])
        self.assertIn("Hạt thả từ lúc đó KHÔNG được ghi. Dừng thả hạt", self.warned[0][1])
        self.assertEqual(len(self.beeps), 1)
        # Clip bị cắt: không đòi số hạt nhặt lại nữa, và ghi rõ vì sao không có.
        self.assertFalse(window.count_pending or window.save_count.isEnabled())
        self.assertEqual(summary["count_out_note"], "clip bị cắt; không hỏi số hạt nhặt lại")
        self.assertEqual((window.group.currentData(), window.count_in.value()), ("", 0))
        self.pump(window, lambda: not window.retired)
        # Mở lại, chưa ghi gì, camera lại mất (lúc chỉ xem): lần này không có hộp "Clip bị cắt" nào nói hộ, nên phải có
        # hộp "Camera đã dừng", kẻo thả hạt trước một camera đã dừng.
        self.camera = {"frames": 30}
        window.open_camera()
        self.pump(window, lambda: window.recorder is None and len(self.warned) == 2)
        self.assertEqual(self.warned[-1][0], "Camera đã dừng")
        self.assertIn("Camera không trả ảnh / đã mất kết nối.", self.warned[-1][1])
        self.assertEqual(len(self.beeps), 2)
        self.assertEqual(window.status.text(),
                         "CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | Camera đã dừng. Bấm MỞ CAMERA để mở lại.")
        self.pump(window, lambda: not window.retired)
        self.camera = {}
        self.open(window)
        self.pump(window, lambda: "chỉ xem" in window.status.text())
        self.assertTrue(window.status.text().startswith("CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | 240×320 DỌC"))  # vẫn còn
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        capture = self.start(window, "chin", 5)  # ghi lại nhóm đó: lời nhắc hết việc
        self.pump(window, lambda: "ĐANG GHI" in window.status.text())
        self.assertNotIn("BỊ CẮT", window.status.text())
        target = capture.index + 40
        self.pump(window, lambda: capture.index > target)
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        self.assertEqual(len(window.clip_jsons), 1)
        self.pump(window, lambda: "chỉ xem" in window.status.text())
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_PLAIN)
        self.assertEqual(len(self.warned), 2)
        # Sau một clip sạch, camera mất lúc chỉ xem: hộp cảnh báo, tiếng báo, dòng trạng thái đỏ (không còn lời nhắc cũ).
        window.skip_count_out()
        window.close_camera()
        self.camera = {"frames": 30}
        window.open_camera()
        self.pump(window, lambda: window.recorder is None and len(self.warned) == 3)
        self.assertEqual(self.warned[-1][0], "Camera đã dừng")
        self.assertEqual(len(self.beeps), 3)
        self.assertEqual((window.status.text(), window.status.styleSheet()),
                         ("Camera đã dừng. Bấm MỞ CAMERA để mở lại.", quay_video.STATUS_ALARM))

    def test_closing_while_recording_asks_first_and_finalizes_the_clip(self):
        window = self.window()
        self.open(window)
        capture = self.start(window, "chua-chin", 3)
        target = capture.index + 40
        self.pump(window, lambda: capture.index > target)
        with patch.object(quay_video.RecorderWindow, "confirm_close", lambda w: False):
            self.assertFalse(window.close())
        self.assertTrue(window.recording and window.recorder.is_alive())
        self.assertTrue(window.close())
        files = list(Path(self.folder.name).rglob("*.json"))
        self.assertEqual(len(files), 1)
        summary = load(files[0])
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "window_closed"))
        self.assertEqual(summary["sha256"], sha256_file(files[0].with_suffix(".avi")))
        self.assertEqual(summary["frames"], summary["stored_frames"])
        self.assertEqual(summary["count_out_note"], "clip bị cắt; không hỏi số hạt nhặt lại")

    def test_stop_during_a_short_stall_is_never_called_a_good_clip(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        window = self.window(gates=(5, 65))
        window.show()
        self.open(window)
        capture = self.start(window, "kho", 33, gate=5)
        self.pump(window, lambda: capture.blocked(65))
        self.clock.now += 0.5  # camera đứng nửa giây (chưa tới mức báo treo) thì người dùng bấm dừng
        window.stop_clip()
        capture.release_gate(65)
        self.pump(window, lambda: not window.recording)
        clip = window.clip_jsons[-1]
        summary = load(clip)
        self.assertEqual((summary["ended_by"], summary["frames"]), ("stop", 59))  # khung 6..64
        self.assertAlmostEqual(summary["trailing_gap_ms"], 500.0, delta=0.5)
        self.assertIn("CẦN SỬA: Camera đứng hình 0.5 giây ngay trước khi dừng", window.log.toPlainText())
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        self.assertIn("Clip có phần CẦN SỬA (1 lý do, ở các dòng CẦN SỬA và LỖI phía trên)", window.log.toPlainText())
        self.assertTrue(window.count_pending)
        self.assertEqual((summary["flagged"], summary["live_alarms"]), (True, []))
        # Clip "phải ghi lại" không được trông giống clip tốt: hộp cảnh báo nêu lý do, dòng trạng thái đỏ ở lại,
        # con trỏ không nằm sẵn trong ô số hạt.
        self.assertEqual([title for title, _ in self.warned], ["Clip cần sửa"])
        self.assertIn("• Camera đứng hình 0.5 giây ngay trước khi dừng", self.warned[0][1])
        self.assertIn("bấm CLIP HỎNG – BỎ rồi ghi lại nhóm này", self.warned[0][1])
        self.assertEqual(self.beeps, [])  # người dùng tự bấm dừng và đang nhìn màn hình: không cần tiếng
        self.pump(window, lambda: "chỉ xem" in window.status.text())
        self.assertTrue(window.status.text().startswith("CLIP VỪA GHI CẦN SỬA – xem nhật ký | 240×320 DỌC"))
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        self.assertIsNot(window.focusWidget(), window.count_out)
        # Thói quen "gõ số rồi Enter" không lưu được gì ...
        QTest.keyClicks(window.focusWidget(), "33")
        QTest.keyClick(window.focusWidget(), Qt.Key.Key_Return)
        self.assertEqual((load(clip)["count_out"], self.choices), (None, []))
        # ... còn cố ý bấm vào ô, gõ số, Enter thì bị hỏi lại, kèm lý do; "Trở lại" thì chưa lưu gì.
        self.picks.append(False)
        QTest.mouseClick(window.count_out, Qt.MouseButton.LeftButton)
        QTest.keyClicks(window.count_out, "33")
        QTest.keyClick(window.count_out, Qt.Key.Key_Return)
        self.assertEqual(len(self.choices), 1)
        self.assertEqual((self.choices[0][0], self.choices[0][2:]), ("Clip cần sửa", ("Vẫn dùng, lưu số", "Trở lại")))
        self.assertIn("• Camera đứng hình 0.5 giây ngay trước khi dừng", self.choices[0][1])
        self.assertTrue(window.count_pending)
        self.assertEqual((load(clip)["count_out"], window.count_out.text()), (None, "33"))
        QTest.keyClick(window.count_out, Qt.Key.Key_Return)  # lần này trả lời "Vẫn dùng, lưu số"
        self.assertEqual(len(self.choices), 2)
        saved = load(clip)
        self.assertEqual((saved["count_out"], saved["kept_flagged"], saved["flagged"]), (33, True, True))
        self.assertFalse(window.count_pending)
        self.assertTrue(any(line.endswith("clip vẫn mang dấu CẦN SỬA.") for line in self.lines(window)))
        self.pump(window, lambda: window.status.text().startswith("240×320 DỌC"))  # đã quyết định: lời nhắc đỏ tắt
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_PLAIN)

    def test_hung_camera_raises_the_alarm_and_stop_still_closes_the_clip(self):
        window = self.window(gates=(5, 65))
        self.open(window)
        capture = self.start(window, "kho", 33, gate=5)
        with patch.object(quay_video, "STALL_SECONDS", 0.15):
            self.pump(window, lambda: capture.blocked(65) and window.stalled)
            self.assertIn("KHÔNG CÓ HÌNH MỚI từ camera", window.status.text())
            self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
            # Dòng nhật ký mang chữ CẦN SỬA (để câu "xem các dòng CẦN SỬA" cuối clip luôn đúng), và có tiếng báo.
            stall = "camera không đưa hình mới trong 0.15 giây (camera treo); clip đang ghi thiếu hình"
            self.assertIn(f"CẦN SỬA: {stall}. Bấm DỪNG GHI rồi ghi lại nhóm này.", self.lines(window))
            self.assertEqual(len(self.beeps), 1)
            self.assertTrue(window.stop_btn.isEnabled())
            self.clock.now += 3.0
            window.stop_btn.click()
            self.pump(window, lambda: not window.recording and not window.waiting)
            summary = load(window.clip_jsons[-1])
            self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "camera_stalled"))
            self.assertAlmostEqual(summary["trailing_gap_ms"], 3000.0, delta=0.5)
            self.assertEqual((summary["frames"], summary["stored_frames"]), (59, 59))
            self.assertEqual((summary["flagged"], summary["live_alarms"]), (True, [stall]))  # điều cửa sổ thấy cũng vào .json
            self.assertNotIn("Clip đạt", window.log.toPlainText())
            self.assertEqual([title for title, _ in self.warned], ["Clip bị cắt"])
            self.assertIn("đã DỪNG GIỮA CHỪNG (camera treo)", self.warned[0][1])
            self.assertIn(f"Ngoài ra:\n• {stall}", self.warned[0][1])
            self.assertEqual(len(self.beeps), 2)
            self.assertFalse(window.count_pending)
            self.assertIn("KHÔNG CÓ HÌNH MỚI từ camera", window.status.text())  # clip đã đóng, báo động vẫn còn
            self.assertIn("bấm ĐÓNG CAMERA rồi MỞ CAMERA lại", window.status.text())
            self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
            # Camera vẫn treo: không nhận clip mới vào một camera chết, nhưng đóng camera được mà không phải tắt chương trình.
            self.choose(window, "kho", 33)
            window.start_btn.click()
            self.assertIn("Camera đang không đưa hình", self.warned[-1][1])
            self.assertFalse(window.waiting)
            self.assertTrue(window.close_btn.isEnabled())
            window.close_btn.click()
            self.assertTrue(window.open_btn.isEnabled() and window.camera.isEnabled())

    def test_closing_the_window_with_a_hung_camera_finalizes_the_clip_quickly(self):
        window = self.window(gates=(5, 65))
        self.open(window)
        capture = self.start(window, "bang-tai-trong", 0, gate=5)
        self.pump(window, lambda: capture.blocked(65))
        started = time.monotonic()
        with patch.object(quay_video, "CLOSE_WAIT", 0.2):
            self.assertTrue(window.close())
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(window.recorder.is_alive())  # luồng camera vẫn kẹt; file thì đã đóng xong
        folder = Path(self.folder.name) / "buoi1"
        summary = load(folder / self.files("*.json")[0])
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "camera_stalled"))
        self.assertEqual((summary["frames"], summary["stored_frames"]), (59, 59))
        self.assertEqual(summary["sha256"], sha256_file(folder / self.files()[0]))

    def test_closing_never_waits_for_a_camera_driver_that_hangs_on_release(self):
        real_hash = quay_video.sha256_file

        def slow_hash(path):
            time.sleep(0.3)
            return real_hash(path)

        window = self.window(frames=60, gates=(5,), hold_release=True)  # camera mất hình rồi treo ở bước đóng thiết bị
        self.open(window)
        with patch.object(quay_video, "sha256_file", slow_hash), patch.object(quay_video, "RELEASE_WAIT", 0.05):
            self.start(window, "chin", 5, gate=5)
            self.pump(window, lambda: not window.recording)
            clip = window.clip_jsons[0]
            started = time.monotonic()
            self.assertTrue(window.close())
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(window.recorder.is_alive())  # luồng camera còn kẹt trong release(); cửa sổ không chờ nó
        summary = load(clip)
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "camera_error"))
        self.assertEqual(summary["sha256"], sha256_file(Path(clip).with_suffix(".avi")))  # mã kiểm tra thì vẫn chờ cho xong
        self.assertEqual(summary["count_out_note"], "clip bị cắt; không hỏi số hạt nhặt lại")

    def test_camera_that_never_opens_is_given_up_and_can_be_opened_again(self):
        release = threading.Event()

        def hanging(*args):
            release.wait(30)
            return FakeCapture(*args, opened=False)

        window = quay_video.RecorderWindow(factory=hanging)
        self.addCleanup(window.close)
        self.addCleanup(release.set)
        window.camera.setText("camera-gia")
        window.root.setText(self.folder.name)
        with patch.object(quay_video, "OPEN_TIMEOUT", 0.1):
            window.open_camera()
            self.assertFalse(window.open_btn.isEnabled())
            self.pump(window, lambda: window.recorder is None)
        self.assertIn("Camera chưa mở được sau", self.lines(window)[-1])
        self.assertTrue(window.open_btn.isEnabled() and window.camera.isEnabled())
        self.assertEqual(len(window.retired), 1)

    @unittest.skipUnless(sys.platform == "win32", "thứ tự Media Foundation / DirectShow chỉ có trên Windows")
    def test_directshow_fallback_is_flagged_and_tells_how_to_get_out(self):
        window = self.window()
        window.factory = lambda *args: FakeCapture(*args, opened=args[1] != cv2.CAP_MSMF, clock=self.clock)
        window.camera.setText("1")
        self.open(window)
        self.assertIn("Camera: DirectShow, 240×320 (DỌC).", self.lines(window))
        self.assertIn(f"CẦN SỬA: {quay_video.DIRECTSHOW_TEXT}", self.lines(window))
        self.assertIn("bấm ĐÓNG CAMERA rồi MỞ CAMERA lại", quay_video.DIRECTSHOW_TEXT)
        self.assertTrue(window.close_btn.isEnabled())

    def test_frozen_and_black_feeds_are_announced_while_they_happen(self):
        window = self.window(gates=(5,), frozen=(40, 10**6))
        self.open(window)
        capture = self.start(window, "chin", 20, gate=5)
        self.pump(window, lambda: "HÌNH ĐỨNG YÊN" in window.status.text())
        self.assertTrue(window.status.text().startswith("HÌNH ĐỨNG YÊN – clip này sẽ phải ghi lại | 240×320"))
        self.assertIn("ĐANG GHI [Chín – 20 hạt]", window.status.text())
        target = capture.index + 100
        self.pump(window, lambda: capture.index > target)
        alarms = [line for line in self.lines(window) if line.startswith("CẦN SỬA (đang xảy ra): hình từ camera đang đứng yên")]
        self.assertEqual(len(alarms), 1)  # một dòng cho mỗi clip, không lặp lại từng khung
        self.assertTrue(alarms[0].endswith("Clip đang ghi sẽ phải ghi lại."))
        self.assertEqual(len(self.beeps), 1)  # người dùng đang đứng ở băng tải: có tiếng báo, một lần
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        # Điều cửa sổ thấy lúc đang ghi được ghi vào .json, cùng với cảnh báo của chính file.
        saved = load(window.clip_jsons[0])
        frozen = "hình từ camera đang đứng yên (Camo treo hoặc điện thoại khóa màn hình)"
        self.assertEqual((saved["flagged"], saved["live_alarms"]), (True, [frozen]))
        self.assertTrue(any(note.startswith("Hình đứng yên") for note in saved["warnings"]))
        self.assertEqual([title for title, _ in self.warned], ["Clip cần sửa"])
        # Hộp cảnh báo kể mỗi sự cố một lần, bằng câu của file (có số đo); câu cửa sổ ghi lúc đang ghi không lặp lại ở đây.
        self.assertEqual(self.warned[0][1].count("•"), 1)
        self.assertIn("• Hình đứng yên", self.warned[0][1])
        self.assertNotIn(frozen, self.warned[0][1])
        self.assertIn("Clip có phần CẦN SỬA (1 lý do, ở các dòng CẦN SỬA và LỖI phía trên)", window.log.toPlainText())
        # Vẫn đứng yên sau clip: báo động còn đó, sau lời nhắc về clip vừa ghi ...
        self.pump(window, lambda: window.status.text().startswith("CLIP VỪA GHI CẦN SỬA – xem nhật ký | HÌNH ĐỨNG YÊN | 240×320"))
        self.assertEqual(sum("đang đứng yên" in line for line in self.lines(window)), 1)  # ... nhưng không ghi lại dòng cũ
        window.skip_count_out()
        window.close_camera()
        self.camera = {"maker": black}
        self.open(window)
        self.pump(window, lambda: "ẢNH ĐEN" in window.status.text())
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        self.assertTrue(any(line.startswith("CẦN SỬA (đang xảy ra): ảnh đen") for line in self.lines(window)))

    def test_an_alarm_during_a_clip_means_the_clip_is_never_called_good(self):
        def late_border(index, size):  # từ khung 60 có một dải đen mỏng; clip bắt đầu sạch nên .json không có cảnh báo
            frame = belt_frame(index, size)
            if index >= 60:
                frame[:16] = 0
            return frame

        window = self.window(gates=(5,), maker=late_border)
        self.open(window)
        capture = self.start(window, "chin", 20, gate=5)
        self.pump(window, lambda: "HÌNH CÓ VIỀN ĐEN – clip này sẽ phải ghi lại" in window.status.text())
        target = capture.index + 20
        self.pump(window, lambda: capture.index > target)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertEqual(saved["warnings"], [])
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        self.assertIn("Clip có phần CẦN SỬA", window.log.toPlainText())
        # File tự nó không có cảnh báo nào, nên dấu của cửa sổ phải được ghi vào .json: người làm dữ liệu không đọc màn hình.
        border = "hình có viền đen; sửa trong Camo cho hình kín khung, KHÔNG phải thêm đèn"
        self.assertEqual((saved["flagged"], saved["live_alarms"]), (True, [border]))
        self.assertIn(f"CẦN SỬA (đang xảy ra): {border}. Clip đang ghi sẽ phải ghi lại.", self.lines(window))
        self.assertEqual(self.titles("Clip cần sửa"), [self.warned[-1][1]])
        self.assertIn(f"• {border}", self.warned[-1][1])

    def test_a_clip_whose_start_was_lost_is_flagged_while_recording_and_afterwards(self):
        window = self.window(gates=(5, 6))
        window.show()
        self.open(window)
        capture = self.start(window, "chin", 20, gate=5)  # 'Bắt đầu ghi' đã hiện, dòng trạng thái đã đỏ ...
        self.pump(window, lambda: capture.blocked(6))
        self.clock.now += 1.5  # ... nhưng camera đứng 1,5 giây (chưa tới mức báo treo) trước khung đầu tiên của clip
        capture.release_gate(6)
        self.pump(window, lambda: "MẤT PHẦN ĐẦU CLIP – clip này sẽ phải ghi lại" in window.status.text())  # báo ngay
        self.assertEqual(len(self.beeps), 1)
        target = capture.index + 40
        self.pump(window, lambda: capture.index > target)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertEqual((saved["ended_by"], saved["estimated_missing_frames"]), ("stop", 0))
        self.assertAlmostEqual(saved["leading_gap_ms"], 1500 + 2000 / 30, delta=0.5)
        self.assertEqual(stored_indices(window.clip_jsons[0])[0], 6)
        lost = [note for note in saved["warnings"] if "ngay sau khi bấm BẮT ĐẦU GHI" in note]
        self.assertEqual(len(lost), 1)
        self.assertIn(f"CẦN SỬA: {lost[0]}", self.lines(window))
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        self.assertTrue(saved["flagged"])
        self.assertEqual(len(self.titles("Clip cần sửa")), 1)
        self.assertIn(f"• {lost[0]}", self.warned[-1][1])
        self.assertIsNot(window.focusWidget(), window.count_out)

    def test_the_start_time_is_the_button_press_not_the_end_of_the_checks_before_recording(self):
        window = self.window(gates=(5,))
        self.open(window)
        self.choose(window, "chin", 20)
        capture = self.captures[-1]
        self.pump(window, lambda: capture.blocked(5))

        def slow_check(path):  # các bước kiểm tra trước khi ghi (ổ đĩa, thư mục buổi nhiều file) mất 0,6 giây
            self.clock.now += 0.6
            return Usage(2**40, 0, 50 * 2**30)

        with patch.object(quay_video.shutil, "disk_usage", slow_check):
            window.start_btn.click()
        capture.release_gate(5)
        self.pump(window, lambda: window.recording)
        target = capture.index + 40
        self.pump(window, lambda: capture.index > target)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertAlmostEqual(saved["leading_gap_ms"], 600 + 2000 / 30, delta=0.5)
        self.assertTrue(any("ngay sau khi bấm BẮT ĐẦU GHI" in note for note in saved["warnings"]))

    def test_status_stops_saying_recording_as_soon_as_a_cut_clip_is_saved(self):
        window = self.window(frames=300, gates=(5,), hold_release=True)  # camera mất hình và đóng thiết bị rất chậm
        self.open(window)
        capture = self.start(window, "chin", 5, gate=5)
        # Cửa sổ chưa xử lý gì cho tới khi luồng camera đã đóng clip: lúc đó sự kiện 'saved' và các khung xem trước
        # cũ (còn ghi 'đang ghi') cùng nằm chờ. Khung cũ không được làm hiện lại 'ĐANG GHI' sau khi clip đã đóng.
        self.assertTrue(capture.release_called.wait(10))
        self.assertEqual(window.recorder.preview.qsize(), 2)
        window.poll()
        self.assertFalse(window.recording)
        self.assertIsNotNone(window.recorder)  # luồng camera chưa báo lỗi vì còn kẹt ở bước đóng thiết bị
        # Không còn chữ 'ĐANG GHI', nhưng cũng không lặng lẽ thành dòng chữ thường: lời nhắc đỏ ở lại.
        self.assertEqual((window.status.text(), window.status.styleSheet()),
                         ("CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | Đã dừng ghi.", quay_video.STATUS_ALARM))
        self.assertEqual(([title for title, _ in self.warned], len(self.beeps)), (["Clip bị cắt"], 1))
        capture.release_gate()
        self.pump(window, lambda: window.recorder is None)
        self.assertEqual(window.status.text(),
                         "CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | Camera đã dừng. Bấm MỞ CAMERA để mở lại.")
        self.assertNotIn("ĐANG GHI", window.status.text())
        self.assertEqual(len(self.warned), 1)

    def test_a_slow_camera_is_announced_while_it_happens(self):
        window = self.window(period=0.1)  # camera chỉ đưa 10 khung/giây
        with patch.object(quay_video, "SLOW_SECONDS", 0.05):
            self.open(window)
            self.pump(window, lambda: "CHỈ 10 KHUNG/GIÂY" in window.status.text())
        self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        self.assertIn("CẦN SỬA (đang xảy ra): camera chỉ đưa 10 khung/giây (bình thường khoảng 30): đang mất khung; "
                      "đóng bớt chương trình khác, kiểm tra Camo và cáp USB.", self.lines(window))

    def test_a_camera_only_slightly_slow_is_announced_too_and_the_clip_is_not_called_good(self):
        # Camera 30 khung/giây chỉ đưa 27: mất một phần mười số khung mà không có khoảng trống nào dài.
        window = self.window(period=1 / 27, gates=(5,))
        with patch.object(quay_video, "SLOW_SECONDS", 0.05):
            self.open(window)
            capture = self.start(window, "chin", 20, gate=5)
            self.pump(window, lambda: "CHỈ 27 KHUNG/GIÂY – clip này sẽ phải ghi lại" in window.status.text())
            target = capture.index + 120
            self.pump(window, lambda: capture.index > target)
            window.stop_clip()
            self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertGreater(saved["estimated_missing_frames"], 10)
        self.assertTrue(any("Camera chỉ đưa 27.0 khung/giây (bình thường khoảng 30)" in note for note in saved["warnings"]))
        self.assertTrue(saved["flagged"])
        self.assertEqual(len(saved["live_alarms"]), 1)
        self.assertIn("camera chỉ đưa 27 khung/giây (bình thường khoảng 30): đang mất khung", saved["live_alarms"][0])
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        # Từ 95 % của 30 (28,5) trở lên thì không báo: camera của app dao động 29,3–30,0.
        window.skip_count_out()
        window.close_camera()
        self.camera = {"period": 1 / 28.6}
        with patch.object(quay_video, "SLOW_SECONDS", 0.05):
            self.open(window)
            clean = load(self.record(window, "chin", 20, frames=120)[0])
        self.assertFalse(any("khung/giây" in note for note in clean["warnings"]))
        self.assertEqual(sum("camera chỉ đưa" in line for line in self.lines(window)), 1)  # chỉ dòng của camera 27

    def test_landscape_picture_warns_once_in_a_modal_and_marks_every_clip(self):
        window = self.window(size=(320, 240))
        self.open(window)
        self.assertIn("Camera: mặc định, 320×240 (NGANG).", self.lines(window))
        fix = [line for line in self.lines(window) if line.startswith("CẦN SỬA: Hình đang NGANG (320×240). Xoay hình trong Camo")]
        self.assertEqual(len(fix), 1)
        self.assertIn("hình DỌC (cao hơn rộng) và băng tải chạy từ trên xuống dưới", fix[0])
        self.assertEqual([title for title, _ in self.warned], ["Hình đang NGANG"])
        self.assertIn("Xoay hình trong Camo", self.warned[0][1])
        self.pump(window, lambda: "NGANG (cần sửa trong Camo)" in window.status.text())
        clip = self.record(window, "bang-tai-trong", 0)[0]  # vẫn ghi được
        self.assertTrue(any("Hình đang NGANG" in note for note in load(clip)["warnings"]))
        self.assertNotIn("đạt các kiểm tra", window.log.toPlainText())
        self.assertEqual(len(self.titles("Clip cần sửa")), 1)  # clip ghi ngang: hộp cảnh báo sau clip nêu lý do
        self.assertIn("• Hình đang NGANG (320×240)", self.titles("Clip cần sửa")[0])
        window.close_camera()
        self.open(window)
        self.assertEqual(len(self.titles("Hình đang NGANG")), 1)  # hộp này chỉ hiện một lần; dòng nhật ký thì lần nào cũng có
        self.assertEqual(sum(line.startswith("CẦN SỬA: Hình đang NGANG") for line in self.lines(window)), 3)
        # Sửa Camo thành hình dọc: buổi này đã có clip ngang (dù đã đánh dấu hỏng) nên phải sang tên buổi mới,
        # và lời khuyên không được bảo quay về cỡ ngang cũ.
        self.assertEqual(window.banner, "CLIP VỪA GHI CẦN SỬA – xem nhật ký")
        window.discard_clip()
        self.assertFalse(load(clip)["usable"])
        self.assertEqual(window.banner, "")  # đã đánh dấu hỏng: lời nhắc đỏ hết việc
        window.close_camera()
        self.assertEqual((window.status.text(), window.status.styleSheet()), ("Chưa mở camera.", quay_video.STATUS_PLAIN))
        self.camera = {}
        self.open(window)
        self.choose(window, "bang-tai-trong", 0)
        window.start_btn.click()
        self.assertFalse(window.recording or window.waiting)
        self.assertIn("240×320 (DỌC), nhưng các clip đã ghi của buổi 'buoi1' là 320×240", self.warned[-1][1])
        self.assertIn("hình bây giờ đã DỌC (đúng), nên hãy đổi 'Tên buổi quay' sang một tên mới", self.warned[-1][1])
        self.assertNotIn("cỡ cũ", self.warned[-1][1])
        self.assertEqual(len(self.files()), 1)

    def test_black_borders_are_shown_live_and_blamed_on_camo_not_on_light(self):
        window = self.window(maker=letterboxed)
        self.open(window)
        self.pump(window, lambda: "HÌNH CÓ VIỀN ĐEN" in window.status.text())
        inside = float(belt_frame(0, (240, 160))[::8, ::8].mean())
        shown = float(window.status.text().split("độ sáng ")[1].split("/")[0])
        self.assertAlmostEqual(shown, inside, delta=4.0)
        summary = load(self.record(window, "bang-tai-trong", 0)[0])
        self.assertEqual(summary["black_border"], {"left": 0, "right": 0, "top": 80, "bottom": 80})
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("KHÔNG phải thêm đèn", summary["warnings"][0])
        self.assertTrue(any(line.startswith("CẦN SỬA: Hình có viền đen") for line in self.lines(window)))

    def test_every_clip_of_a_session_must_have_the_size_of_its_first_clip(self):
        window = self.window()
        self.open(window)
        first = self.record(window, "bang-tai-trong", 0)[0]
        window.close_camera()
        self.camera = {"size": (480, 640)}  # Camo bị đổi độ phân giải giữa buổi
        self.open(window)
        self.choose(window, "chin", 10)
        window.start_btn.click()
        self.assertFalse(window.recording or window.waiting)
        text = self.warned[-1][1]
        self.assertIn("Hình camera đang là 480×640 (DỌC), nhưng các clip đã ghi của buổi 'buoi1' là 240×320", text)
        self.assertIn(Path(first).with_suffix(".avi").name, text)
        self.assertIn("sửa lại trong Camo cho đúng cỡ cũ, hoặc đổi 'Tên buổi quay' sang một tên mới", text)
        self.assertEqual(len(self.files()), 1)
        window.session.setText("buoi2")  # tên buổi mới thì ghi được
        window.start_btn.click()
        self.pump(window, lambda: window.recording)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        self.assertEqual((load(window.clip_jsons[0])["width"], load(window.clip_jsons[0])["session"]), (480, "buoi2"))

    def test_preview_gets_a_thin_border_and_no_guides_and_recorded_frames_get_nothing(self):
        window = self.window(maker=flat_grey)
        window.show()
        self.open(window)
        self.pump(window, lambda: not window.view.pixmap().isNull())
        clip = Path(self.record(window, "bang-tai-trong", 0)[0])
        image = window.view.pixmap().toImage()
        width, height = image.width(), image.height()
        border = quay_video.PREVIEW_BORDER
        for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1), (width // 2, 0), (0, height // 2)):
            self.assertEqual(image.pixelColor(x, y).name(), quay_video.PREVIEW_BORDER_COLOR)
        inner = [image.pixelColor(x, y) for x in range(border, width - border, 7) for y in range(border, height - border, 7)]
        self.assertGreater(len(inner), 500)
        self.assertTrue(all(c.red() == c.green() == c.blue() for c in inner))  # chỉ có hình camera: không vạch, không làn
        cap = cv2.VideoCapture(str(clip.with_suffix(".avi")))
        ok, stored = cap.read()
        cap.release()
        self.assertTrue(ok)
        self.assertLess(int(stored.max()) - int(stored.min()), 6)  # khung đã ghi vẫn phẳng: không có gì được vẽ vào
        picture = cv2.imdecode(np.frombuffer(clip.with_suffix(".jpg").read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(int(picture.max()) - int(picture.min()), 6)

    def test_long_clip_reports_parts_clearly_and_counts_go_to_every_part(self):
        with patch.object(quay_video, "PART_BYTES", 150_000):
            window = self.window(gates=(5,), frozen=(15, 35))  # phần 1 có hình đứng yên, các phần sau sạch
            self.open(window)
        self.start(window, "chin", 60, gate=5)
        self.pump(window, lambda: "phần 3" in window.status.text())
        frames_shown = int(window.status.text().split(" khung, ")[0].split()[-1])
        self.assertGreater(frames_shown, load(window.clip_jsons[0])["frames"])  # tổng cả clip, không quay về 0
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        parts = list(window.clip_jsons)
        self.assertGreaterEqual(len(parts), 3)
        lines = self.lines(window)
        self.assertIn("Clip dài: đã chuyển sang phần 2, VẪN ĐANG GHI.", lines)
        self.assertTrue(any(line.startswith("CẦN SỬA: Hình đứng yên 20 khung") for line in lines))
        self.assertTrue(load(parts[0])["warnings"])
        self.assertEqual(load(parts[-1])["warnings"], [])
        self.assertNotIn("Clip đạt", window.log.toPlainText())  # phần 1 có lỗi thì cả clip không được báo đạt
        self.assertIn("Clip có phần CẦN SỬA", window.log.toPlainText())
        total = sum(load(p)["frames"] for p in parts)
        self.assertTrue(any(f"gồm {len(parts)} phần, tổng {total} khung" in line for line in lines))
        # Dấu CẦN SỬA là của cả clip: phần nào cũng mang nó, kể cả những phần tự nó không có cảnh báo.
        self.assertEqual([load(p)["flagged"] for p in parts], [True] * len(parts))
        self.assertEqual(len(self.titles("Clip cần sửa")), 1)
        self.assertIn("• Hình đứng yên 20 khung", self.titles("Clip cần sửa")[0])
        window.count_out.setText("85")
        self.answers.append(None)  # trả lời "Vẫn dùng", rồi ở bước hỏi lý do lệch số thì bấm "Sửa lại số" vì gõ nhầm
        window.save_count_out()
        self.assertTrue(window.count_pending)
        self.assertIsNone(load(parts[0])["count_out"])
        window.count_out.setText("58")
        window.save_count_out()
        self.assertEqual([box[0] for box in self.choices], ["Clip cần sửa"])  # hỏi một lần cho cả clip, không hỏi lại
        for path in parts:
            summary = load(path)
            self.assertEqual((summary["count_in"], summary["count_out"], summary["parts_total"], summary["count_scope"]),
                             (60, 58, len(parts), "clip"))
            self.assertEqual((summary["flagged"], summary["kept_flagged"]), (True, True))

    def test_leftovers_of_an_earlier_run_are_announced_when_the_camera_opens(self):
        old = Path(self.folder.name) / "buoi-hom-qua"
        old.mkdir()
        (old / "chin_do.json").write_text(json.dumps({"status": "recording", "group": "chin"}), encoding="utf-8")
        (old / "kho_thieu.json").write_text(
            json.dumps({"status": "complete", "group": "kho", "part": 1, "count_out": None}), encoding="utf-8")
        window = self.window()
        window.open_camera()
        lines = self.lines(window)
        # Clip của buổi trước thì hạt có thể không còn: lời nhắc nói phải làm gì, không ra lệnh "ghi lại" vô điều kiện.
        self.assertIn("LƯU Ý: clip chin_do.avi trong thư mục buổi buoi-hom-qua chưa được đóng đúng cách (chương trình bị tắt "
                      "hoặc gặp lỗi khi đang ghi). Đừng dùng clip này; nếu còn hạt của nhóm đó thì ghi lại.", lines)
        self.assertIn("LƯU Ý: clip kho_thieu.avi trong thư mục buổi buoi-hom-qua chưa có số hạt nhặt lại (chương trình đã "
                      "đóng trước khi lưu số). Công cụ không nhập bù được: nếu còn nhớ số thì ghi vào sổ kèm tên clip.", lines)
        self.pump(window, lambda: window.opened)
        self.record(window, "bang-tai-trong", 0)
        window.close_camera()
        self.open(window)
        self.assertEqual(sum("chưa được đóng đúng cách" in line for line in self.lines(window)), 1)  # mỗi clip nhắc một lần
        self.assertEqual(sum("chưa có số hạt nhặt lại" in line for line in self.lines(window)), 1)

    def test_free_disk_space_is_checked_before_and_during_a_clip(self):
        window = self.window()
        self.open(window)
        self.choose(window, "chin", 20)
        with patch.object(quay_video.shutil, "disk_usage", lambda path: Usage(2**40, 0, 6 * 2**30)):
            window.start_btn.click()
        self.assertIn("Ổ đĩa chỉ còn 6.0 GB; cần ít nhất 10 GB trống", self.warned[-1][1])
        self.assertFalse(window.recording or window.waiting)
        self.assertEqual(self.files(), [])
        free = {"bytes": 50 * 2**30}
        with patch.object(quay_video.shutil, "disk_usage", lambda path: Usage(2**40, 0, free["bytes"])):
            window.start_btn.click()
            self.pump(window, lambda: window.recording)
            free["bytes"] = 500 * 2**20
            self.pump(window, lambda: not window.recording)
        summary = load(window.clip_jsons[-1])
        self.assertEqual(summary["ended_by"], "disk_full")
        self.assertIn("CẦN SỬA: Clip bị cắt giữa chừng (ổ đĩa gần đầy)", window.log.toPlainText())
        self.assertFalse(window.count_pending)
        self.assertTrue(window.opened and window.start_btn.isEnabled())  # camera vẫn mở
        # Clip tự dừng trong khi người dùng đang thả hạt: đúng một hộp phải bấm mới tắt, có tiếng, và dòng trạng thái
        # đỏ ở lại (hình xem trước vẽ lại dòng đó 30 lần mỗi giây, nên một câu đặt một lần sẽ mất ngay).
        self.assertEqual(len(self.warned), 2)  # hộp từ chối lúc đầu + hộp này
        self.assertEqual(self.warned[-1][0], "Clip bị cắt")
        self.assertIn(f"Clip {summary['clip']} đã DỪNG GIỮA CHỪNG (ổ đĩa gần đầy)", self.warned[-1][1])
        self.assertIn("Hạt thả từ lúc đó KHÔNG được ghi. Dừng thả hạt, xử lý sự cố rồi ghi lại nhóm này từ đầu.",
                      self.warned[-1][1])
        self.assertEqual(len(self.beeps), 1)
        capture = self.captures[-1]
        for _ in range(3):  # qua nhiều khung xem trước, lời nhắc vẫn đứng đầu
            shown = capture.index
            self.pump(window, lambda: capture.index > shown + 5 and "chỉ xem" in window.status.text())
            self.assertTrue(window.status.text().startswith("CLIP VỪA RỒI BỊ CẮT – ghi lại nhóm này | 240×320 DỌC"))
            self.assertEqual(window.status.styleSheet(), quay_video.STATUS_ALARM)
        self.assertEqual((summary["flagged"], summary["count_out_note"]), (True, "clip bị cắt; không hỏi số hạt nhặt lại"))
        # Clip băng tải trống bị cắt thì lời nhắc không nói tới hạt.
        self.choose(window, "bang-tai-trong", 0)
        free["bytes"] = 50 * 2**30
        with patch.object(quay_video.shutil, "disk_usage", lambda path: Usage(2**40, 0, free["bytes"])):
            window.start_btn.click()
            self.pump(window, lambda: window.recording)
            free["bytes"] = 500 * 2**20
            self.pump(window, lambda: not window.recording)
        self.assertEqual(self.warned[-1][0], "Clip bị cắt")
        self.assertTrue(self.lines(window)[-1].startswith("Clip có phần CẦN SỬA (1 lý do"))  # lý do của clip trước không dính sang
        self.assertIn("Xử lý sự cố rồi ghi lại clip băng tải trống này.", self.warned[-1][1])
        self.assertNotIn("Hạt", self.warned[-1][1])
        self.assertTrue(window.status.text().startswith("CLIP VỪA RỒI BỊ CẮT – ghi lại clip băng tải trống này | "))
        self.assertTrue(any("hãy ghi lại clip băng tải trống này từ đầu" in note
                            for note in load(window.clip_jsons[-1])["warnings"]))

    def test_events_of_a_retired_camera_never_touch_the_current_clip(self):
        window = self.window()
        self.open(window)
        self.start(window, "chin", 7)
        old = Recorder("camera-cu", None)
        window.retired.append(old)
        stale = {"file": "kho_cu.avi", "frames": 5, "seconds": 0.1, "fps_measured": 30.0, "width": 240, "height": 320,
                 "warnings": [], "group": "kho", "ended_by": "stop", "clip": "kho_cu"}
        for event in (("saved", stale, "kho_cu.json"), ("rejected", "x"), ("idle",), ("close_failed", "kho_cu.avi", "y", True),
                      ("hash_failed", "kho_cu.avi", "kho_cu.sha256"), ("error", "Camera cũ mất kết nối"), ("closed",)):
            old.events.put(event)
        self.pump(window, lambda: old not in window.retired)
        self.assertTrue(window.recording and window.recorder is not None and not window.count_pending)
        self.assertEqual(window.clip_jsons, [])
        self.assertEqual((self.warned, self.beeps, window.clip_flagged, window.banner), ([], [], False, ""))
        self.assertIn("(camera trước) LƯU Ý: chưa ghi được mã kiểm tra của kho_cu.avi vào file .json (file đang bị chương trình "
                      "khác giữ). Mã đã được lưu riêng ra kho_cu.sha256.", self.lines(window))
        self.assertIn("(camera trước) đã lưu kho_cu.avi.", self.lines(window))
        self.assertIn("(camera trước) Camera cũ mất kết nối", self.lines(window))

    def test_closing_waits_for_a_retired_camera_that_is_still_hashing(self):
        real_hash = quay_video.sha256_file

        def slow_hash(path):
            time.sleep(0.4)
            return real_hash(path)

        window = self.window(frames=80, gates=(5,))
        self.open(window)
        with patch.object(quay_video, "sha256_file", slow_hash), patch.object(quay_video, "RELEASE_WAIT", 0.05):
            self.start(window, "chin", 7, gate=5)
            self.pump(window, lambda: window.recorder is None)
            old = window.retired[0]
            self.assertTrue(old.is_alive())
            self.assertIsNone(load(window.clip_jsons[0])["sha256"])
            window.close()
        self.assertFalse(old.is_alive())
        self.assertIsNotNone(load(window.clip_jsons[0])["sha256"])

    def test_close_camera_button_lets_the_owner_change_the_camera_without_restarting(self):
        window = self.window()
        self.assertFalse(window.close_btn.isEnabled())
        self.open(window)
        self.assertTrue(window.close_btn.isEnabled())
        self.assertFalse(window.open_btn.isEnabled() or window.camera.isEnabled())
        first = window.recorder
        window.close_btn.click()
        self.assertIsNone(window.recorder)
        self.assertTrue(window.open_btn.isEnabled() and window.camera.isEnabled())
        self.assertFalse(window.start_btn.isEnabled() or window.close_btn.isEnabled())
        self.assertEqual(window.status.text(), "Chưa mở camera.")
        self.pump(window, lambda: not window.retired)
        self.assertFalse(first.is_alive())
        self.assertTrue(self.captures[0].released)
        window.camera.setText("camera-khac")
        self.open(window)
        self.assertEqual(self.captures[-1].args, ("camera-khac",))
        self.assertEqual(load(self.record(window, "bang-tai-trong", 0)[0])["camera"], "camera-khac")

    def test_discard_marks_every_part_unusable_and_deletes_nothing(self):
        with patch.object(quay_video, "PART_BYTES", 150_000):
            window = self.window()
            self.open(window)
        self.assertFalse(window.discard_btn.isEnabled())
        parts = self.record(window, "chin", 25, frames=80)
        self.assertGreaterEqual(len(parts), 2)
        window.recorder.wait_hashes(10)  # sau đó thư mục không còn file tạm nào đang được đổi tên
        before = self.files("*.*")
        self.assertTrue(window.discard_btn.isEnabled() and window.count_pending)
        self.picks.append(False)  # hộp hỏi trước: bấm "Không bỏ" (nút mặc định)
        window.discard_btn.click()
        self.assertEqual(len(self.choices), 1)
        self.assertEqual((self.choices[0][0], self.choices[0][2:]), ("Clip hỏng", ("Đánh dấu HỎNG", "Không bỏ")))
        self.assertIn(f"Đánh dấu clip {Path(parts[0]).stem} là HỎNG", self.choices[0][1])
        self.assertEqual(self.asked, [])  # chưa đồng ý thì chưa hỏi lý do
        self.assertTrue(window.count_pending)
        self.assertNotIn("usable", load(parts[0]))
        self.answers.append(None)  # đồng ý ở hộp đầu nhưng bấm "Không bỏ" ở bước ghi lý do
        window.discard_btn.click()
        self.assertTrue(window.count_pending)
        self.assertNotIn("usable", load(parts[0]))
        self.answers.append("chọn nhầm nhóm, thật ra là hạt khô")
        window.discard_btn.click()
        self.assertEqual(len(self.choices), 3)
        self.assertIn("Lý do bỏ clip", self.asked[-1])
        for path in parts:
            summary = load(path)
            self.assertEqual((summary["usable"], summary["discard_reason"]), (False, "chọn nhầm nhóm, thật ra là hạt khô"))
            self.assertEqual((summary["count_out"], summary["count_out_note"]), (None, "clip bị bỏ"))
        self.assertEqual(self.files("*.*"), before)  # không xóa, không đổi tên
        self.assertFalse(window.count_pending or window.discard_btn.isEnabled())
        self.assertTrue(any("là HỎNG" in line and "hãy ghi lại nhóm này" in line for line in self.lines(window)))
        window.close_camera()
        self.open(window)
        self.assertEqual(len(self.record(window, "kho", 25)), 1)  # ghi lại được ngay
        window.count_out.setText("25")
        window.save_count.click()
        window.discard_btn.click()  # bỏ cả clip đã lưu số: số hạt đã lưu được giữ nguyên
        summary = load(window.clip_jsons[0])
        self.assertEqual((summary["usable"], summary["count_out"], summary["discard_reason"]), (False, 25, "không ghi lý do"))

    def test_mouse_wheel_cannot_change_group_or_count(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent

        window = self.window()
        window.show()
        self.choose(window, "chin", 50)
        for widget in (window.group, window.count_in):
            position = QPointF(widget.rect().center())
            wheel = QWheelEvent(position, widget.mapToGlobal(position), QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            self.app.sendEvent(widget, wheel)
        self.assertEqual((window.group.currentData(), window.count_in.value()), ("chin", 50))

    def test_session_name_with_diacritics_is_kept_and_the_folder_label_follows_both_fields(self):
        window = self.window()
        window.session.setText("2026-10-08 buổi sáng")
        self.assertEqual(Path(window.folder.text()), Path(self.folder.name) / "2026-10-08-buoi-sang")
        other = Path(self.folder.name) / "o-khac"
        window.root.setText(str(other))
        self.assertEqual(Path(window.folder.text()), other / "2026-10-08-buoi-sang")
        self.open(window)
        summary = load(self.record(window, "bang-tai-trong", 0)[0])
        self.assertEqual((summary["session"], summary["session_typed"]), ("2026-10-08-buoi-sang", "2026-10-08 buổi sáng"))
        self.assertEqual(Path(window.clip_jsons[0]).parent, other / "2026-10-08-buoi-sang")

    def test_empty_belt_reference_and_app_settings_stored_with_each_clip(self):
        settings = Path(self.folder.name) / "settings.json"
        settings.write_text(json.dumps({"camera": "3", "trigger_fraction": 0.83}), encoding="utf-8")
        reminder = "LƯU Ý: buổi này chưa có clip 'Băng tải trống' dùng được. Nên ghi nó trước các clip có hạt."
        with patch.object(quay_video.config, "SETTINGS_PATH", settings):
            window = self.window(gates=(3,), frozen=(10, 40))
            self.assertEqual(window._saved_camera(), "3")
            self.open(window)
            bad = load(self.record(window, "bang-tai-trong", 0, frames=60, gate=3)[0])  # clip trống có lỗi (hình đứng yên)
            self.assertTrue(bad["warnings"])
            # Khóa chưa lưu trong settings.json lấy mặc định của app, không phải null.
            self.assertEqual(bad["app_settings"], {"lanes": [], "trigger_fraction": 0.83, "direction": "down"})
            fruit = self.record(window, "chin", 5)[0]
            self.assertIsNone(load(fruit)["empty_belt_clip"])  # không lấy clip trống có lỗi làm mốc
            self.assertEqual(self.lines(window).count(reminder), 1)
            window.skip_count_out()
            good = load(self.record(window, "bang-tai-trong", 0)[0])
            self.assertEqual(good["warnings"], [])
            fruit = self.record(window, "chin", 5)[0]
            self.assertEqual(load(fruit)["empty_belt_clip"], good["file"])
            self.assertEqual(self.lines(window).count(reminder), 1)

    def test_a_start_rejected_by_the_camera_thread_is_a_modal_warning_too(self):
        window = self.window()
        self.open(window)
        self.choose(window, "chin", 5)
        with patch.object(quay_video, "ClipWriter", side_effect=RuntimeError("Không tạo được file video: x.avi")):
            window.start_btn.click()
            self.pump(window, lambda: not window.waiting)
        self.assertFalse(window.recording)
        self.assertEqual(self.warned, [("Chưa ghi", "Không tạo được file video: x.avi")])
        self.assertEqual(self.lines(window)[-1], "CHƯA GHI: Không tạo được file video: x.avi")
        self.assertTrue(window.start_btn.isEnabled())

    def test_a_clip_that_cannot_be_closed_is_reported_and_recording_can_go_on(self):
        real_save = quay_video.save_summary

        def save(target, summary):
            if summary.get("status") == "complete":
                raise PermissionError(13, "Access is denied", str(target))
            return real_save(target, summary)

        window = self.window()
        self.open(window)
        self.start(window, "chin", 5)
        with patch.object(quay_video, "save_summary", save), patch.object(quay_video, "SAVE_RETRY_DELAY", 0):
            window.stop_clip()
            self.pump(window, lambda: not window.recording and not window.waiting)
        name = self.files()[0]
        self.assertIn(f"LỖI: không đóng được {name}: file đang bị chương trình khác giữ hoặc không được phép ghi. "
                      "Clip này bị đánh dấu chưa hoàn tất; hãy ghi lại nhóm đó.", self.lines(window))
        self.assertFalse(any("Access is denied" in line or "Errno" in line for line in self.lines(window)))
        self.assertEqual([title for title, _ in self.warned], ["Clip chưa đóng được"])  # phải bấm mới tắt, và có tiếng
        self.assertEqual(len(self.beeps), 1)
        self.assertTrue(window.status.text().startswith("CLIP VỪA RỒI CHƯA ĐÓNG ĐƯỢC – ghi lại nhóm này | "))
        self.assertFalse(window.count_pending)
        self.assertEqual(window.group.currentData(), "")
        self.assertEqual(len(self.record(window, "chin", 5)), 1)
        self.assertFalse(any("chưa được đóng đúng cách" in line for line in self.lines(window)))  # đã báo rồi, không nhắc lại

    def test_slow_opening_or_closing_of_clip_files_is_not_reported_as_a_hung_camera(self):
        real_init, real_close = ClipWriter.__init__, ClipWriter.close

        def slow_init(writer, *args, **kwargs):  # ổ đĩa ngoài chậm, diệt virus quét file: mở file mất gần một giây
            time.sleep(0.8)
            real_init(writer, *args, **kwargs)

        def slow_close(writer, *args, **kwargs):  # ... và đóng file cũng vậy
            time.sleep(0.9)
            return real_close(writer, *args, **kwargs)

        window = self.window()
        self.open(window)
        self.choose(window, "chin", 20)
        opening, closing = [], []
        with patch.object(quay_video, "STALL_SECONDS", 0.3), patch.object(quay_video, "BUSY_NOTICE", 0.05):
            with patch.object(ClipWriter, "__init__", slow_init):
                window.start_btn.click()
                self.pump(window, lambda: opening.append(window.status.text()) or window.recording)
            capture = self.captures[-1]
            target = capture.index + 40
            self.pump(window, lambda: capture.index > target)
            with patch.object(ClipWriter, "close", slow_close):
                window.stop_clip()
                self.pump(window, lambda: closing.append(window.status.text()) or not window.recording)
            self.pump(window, lambda: "chỉ xem" in window.status.text())
        self.assertFalse(window.stalled)
        # Trong lúc đó dòng trạng thái nói đúng việc đang làm, không báo camera treo.
        for seen in (opening, closing):
            self.assertTrue(any(text.startswith("Đang mở hoặc đóng file của clip") for text in seen))
            self.assertFalse(any("KHÔNG CÓ HÌNH MỚI" in text for text in seen))
        self.assertFalse(any("không đưa hình mới" in line or "treo" in line for line in self.lines(window)))
        saved = load(window.clip_jsons[0])
        self.assertEqual((saved["ended_by"], saved["warnings"], saved["flagged"]), ("stop", [], False))
        self.assertIn("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU (hoặc Enter).", self.lines(window))
        self.assertEqual((self.warned, self.beeps), ([], []))

    def test_a_checksum_that_cannot_be_stored_is_reported_in_the_log(self):
        real_update = quay_video.update_summary

        def update(target, **fields):  # chương trình khác giữ file .json suốt lúc ghi mã kiểm tra
            if "sha256" in fields:
                raise PermissionError(13, "Access is denied", str(target))
            return real_update(target, **fields)

        window = self.window()
        self.open(window)
        with patch.object(quay_video, "update_summary", update), patch.object(quay_video, "HASH_RETRY_DELAY", 0):
            clip = Path(self.record(window, "bang-tai-trong", 0)[0])
            self.pump(window, lambda: any("mã kiểm tra" in line for line in self.lines(window)))
        self.assertIn(f"LƯU Ý: chưa ghi được mã kiểm tra của {clip.stem}.avi vào file .json (file đang bị chương trình khác giữ). "
                      f"Mã đã được lưu riêng ra {clip.stem}.sha256.", self.lines(window))
        self.assertIsNone(load(clip)["sha256"])
        self.assertEqual(clip.with_suffix(".sha256").read_text(encoding="utf-8").split()[0],
                         sha256_file(clip.with_suffix(".avi")))

    def test_a_camera_that_cannot_be_opened_is_a_modal_warning_with_the_right_name(self):
        window = self.window(opened=False)
        window.open_camera()
        self.pump(window, lambda: window.recorder is None and self.warned)
        self.assertEqual(self.warned, [("Không mở được camera", "Không mở được camera camera-gia. Kiểm tra Camera ID, Camo và cáp "
                                        "USB.\n\nChưa ghi được gì cho tới khi bấm MỞ CAMERA và thấy hình trở lại.")])
        self.assertEqual((window.status.text(), window.status.styleSheet()),
                         ("Chưa mở được camera. Kiểm tra Camo rồi bấm MỞ CAMERA.", quay_video.STATUS_ALARM))
        self.assertTrue(window.open_btn.isEnabled() and not window.start_btn.isEnabled())

    def test_the_flag_is_written_again_with_every_later_write_if_its_first_write_was_refused(self):
        def late_border(index, size):  # sự cố chỉ cửa sổ thấy: file .json tự nó không có cảnh báo nào
            frame = belt_frame(index, size)
            if index >= 60:
                frame[:16] = 0
            return frame

        real_update = quay_video.update_summary

        def refuse_flag(target, **fields):  # đúng lúc clip đóng, chương trình khác đang giữ file .json
            if set(fields) == {"flagged", "live_alarms"}:
                raise PermissionError(13, "Access is denied", str(target))
            return real_update(target, **fields)

        for action in ("save_count", "skip_count", "discard_btn"):
            with self.subTest(action=action):
                window = self.window(gates=(5,), maker=late_border)
                self.open(window)
                capture = self.start(window, "chin", 20, gate=5)
                self.pump(window, lambda: "HÌNH CÓ VIỀN ĐEN" in window.status.text())
                target = capture.index + 20
                self.pump(window, lambda: capture.index > target)
                with patch.object(quay_video, "update_summary", refuse_flag):
                    window.stop_clip()
                    self.pump(window, lambda: not window.recording)
                clip = window.clip_jsons[0]
                self.assertEqual((load(clip)["flagged"], "live_alarms" in load(clip)), (False, False))  # lần ghi đầu bị từ chối
                self.assertTrue(any(line.startswith("LỖI: không ghi thêm được dấu CẦN SỬA/ghi chú vào")
                                    for line in self.lines(window)))
                window.count_out.setText("20")
                getattr(window, action).click()  # ... thì lần ghi sau đó (số hạt / không đếm được / clip hỏng) mang dấu theo
                saved = load(clip)
                self.assertEqual((saved["flagged"], len(saved["live_alarms"])), (True, 1))
                self.assertEqual((saved["count_out"], saved.get("kept_flagged"), saved.get("usable")),
                                 {"save_count": (20, True, None), "skip_count": (None, None, None),
                                  "discard_btn": (None, None, False)}[action])
                window.close()

    def test_closing_right_after_start_does_not_blame_a_hung_camera(self):
        window = self.window(gates=(5,))
        self.open(window)
        self.choose(window, "chin", 5)
        capture = self.captures[-1]
        self.pump(window, lambda: capture.blocked(5))  # luồng camera đang chờ khung kế tiếp: yêu cầu bắt đầu còn nằm chờ
        window.start_btn.click()
        self.assertTrue(window.waiting)
        with patch.object(quay_video, "RELEASE_WAIT", 0.05):
            self.assertTrue(window.close())
        self.assertIn("CHƯA GHI: Chương trình đang đóng nên clip chưa được ghi.", self.lines(window))
        self.assertFalse(any("treo" in line for line in self.lines(window)))
        self.assertEqual(self.files("*.*"), [])

    def test_a_count_that_is_not_a_plain_number_is_refused_with_a_message_not_a_crash(self):
        window = self.window()
        self.open(window)
        clip = self.record(window, "chin", 9)[0]
        for text in ("+", "-", "1 2", "²", "١"):  # dán từ nơi khác hoặc bộ gõ chèn ký tự lạ: không qua bộ lọc phím
            window.count_out.setText(text)
            window.save_count.click()
            self.assertEqual(self.lines(window)[-1], "Số hạt nhặt lại phải là số từ 0 đến 999.")
            self.assertTrue(window.count_pending)
            self.assertEqual(window.count_out.text(), text)
        self.assertIsNone(load(clip)["count_out"])
        window.count_out.setText(" 9 ")
        window.save_count.click()
        self.assertEqual((load(clip)["count_out"], window.count_pending), (9, False))

    def test_a_failed_part_of_a_long_clip_flags_the_whole_clip_with_a_reason(self):
        real_save = quay_video.save_summary

        def save(target, summary):  # phần 1 không đóng được (file .json bị giữ); các phần sau bình thường
            if summary.get("status") == "complete" and summary.get("part") == 1:
                raise PermissionError(13, "Access is denied", str(target))
            return real_save(target, summary)

        with patch.object(quay_video, "PART_BYTES", 150_000):
            window = self.window()
            self.open(window)
        with patch.object(quay_video, "save_summary", save), patch.object(quay_video, "SAVE_RETRY_DELAY", 0):
            parts = self.record(window, "chin", 25, frames=80)
        self.assertGreaterEqual(len(parts), 1)
        self.assertNotIn(1, [load(p)["part"] for p in parts])  # phần 1 không nằm trong các phần đã đóng
        lines = self.lines(window)
        failed = [line for line in lines if line.startswith("LỖI: không đóng được")]
        self.assertEqual(len(failed), 1)
        self.assertNotIn("Clip đạt", window.log.toPlainText())
        self.assertTrue(any(line.startswith("Clip có phần CẦN SỬA (1 lý do, ở các dòng CẦN SỬA và LỖI phía trên)") for line in lines))
        self.assertEqual([load(p)["flagged"] for p in parts], [True] * len(parts))
        self.assertEqual(len(self.titles("Clip cần sửa")), 1)
        self.assertIn("• không đóng được", self.titles("Clip cần sửa")[0])


    def test_a_camera_running_at_its_own_normal_rate_raises_no_alarm_and_gets_no_warning(self):
        # Camo qua Media Foundation: khai báo 30, đưa đều 29,2–29,5. Trước đây: không báo gì lúc đang ghi, rồi sau
        # DỪNG GHI clip thành CẦN SỬA ("Mất khoảng … khung hình"). Dòng trạng thái và .json phải nói cùng một điều.
        window = self.window(period=1 / 29.2)
        self.open(window)
        self.pump(window, lambda: window.rate_said)
        self.assertIn("Camera đưa đều 29.2 khung/giây (khai báo 30): công cụ lấy 29.2 làm mức bình thường, "
                      "không coi đó là mất khung.", self.lines(window))
        capture = self.start(window, "chin", 20)
        seen, target = [], capture.index + 350  # 12 giây
        self.pump(window, lambda: seen.append(window.status.text()) or capture.index > target, timeout=30)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertGreater(saved["frames"], 340)
        self.assertTrue(any("29.2 khung/giây" in text for text in seen))
        self.assertFalse(any("KHUNG/GIÂY" in text or "NGỪNG" in text for text in seen))  # không báo động lúc đang ghi ...
        self.assertEqual((saved["warnings"], saved["flagged"], "live_alarms" in saved), ([], False, False))  # ... .json cũng vậy
        self.assertEqual((saved["expected_fps"], saved["expected_fps_source"], saved["estimated_missing_frames"]),
                         (29.2, "measured", 0))
        self.assertIn("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU (hoặc Enter).", self.lines(window))
        self.assertEqual((self.warned, self.beeps), ([], []))
        self.assertEqual(sum(line.startswith("Camera đưa đều") for line in self.lines(window)), 1)

    def test_a_slow_spell_is_judged_the_same_on_screen_and_in_the_json(self):
        # Clip 1: camera 30 khung/giây chạy 22 trong đúng 1 giây: chưa phải "chậm". Clip 2: chạy 27 trong 8 giây.
        # Clip 1 dài 10 giây, nên 1 giây chậm đó chỉ làm cả clip thấp hơn bình thường chưa tới 3 % (dưới ngưỡng "mất hình rải rác").
        periods = {k: 1 / 22 for k in range(260, 282)}
        periods.update({k: 1 / 27 for k in range(620, 840)})
        window = self.window(gates=(240, 590), periods=periods)
        self.open(window)
        capture = self.start(window, "chin", 20, gate=240)
        seen = []
        self.pump(window, lambda: seen.append(window.status.text()) or capture.index > 540, timeout=30)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        brief = load(window.clip_jsons[0])
        self.assertTrue(0.5 < brief["slow_seconds"] < 2.0)
        self.assertFalse(any("KHUNG/GIÂY" in text for text in seen))
        self.assertEqual((brief["warnings"], brief["flagged"], self.warned, self.beeps), ([], False, [], []))
        self.assertIn("Clip đạt các kiểm tra cơ bản. Nhập số hạt nhặt lại rồi bấm LƯU (hoặc Enter).", self.lines(window))
        window.skip_count_out()
        capture = self.start(window, "chin", 20, gate=590)
        self.pump(window, lambda: "CHỈ 27 KHUNG/GIÂY – clip này sẽ phải ghi lại" in window.status.text())  # báo ngay lúc đang chậm
        self.assertEqual(len(self.beeps), 1)
        # Camera chạy lại bình thường: quãng chậm đã qua vẫn còn trên dòng trạng thái cho tới hết clip.
        self.pump(window, lambda: capture.index > 900 and "ĐÃ CÓ LÚC CHỈ 27 KHUNG/GIÂY – clip này sẽ phải ghi lại"
                  in window.status.text())
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertEqual((saved["expected_fps"], saved["slow_fps"], saved["warning_kinds"]), (30.0, 27.0, ["frames", "slow"]))
        self.assertAlmostEqual(saved["slow_seconds"], 8.5, delta=1.0)
        self.assertAlmostEqual(saved["estimated_missing_frames"], 24, delta=2)
        self.assertTrue(saved["warnings"][1].startswith("Camera chỉ đưa 27.0 khung/giây (bình thường khoảng 30) suốt"))
        live = "camera chỉ đưa 27 khung/giây (bình thường khoảng 30): đang mất khung; đóng bớt chương trình khác, kiểm tra Camo và cáp USB"
        self.assertEqual((saved["flagged"], saved["live_alarms"]), (True, [live]))
        # Hộp cảnh báo sau clip kể sự cố này một lần (hai câu của file), không lặp lại câu cửa sổ đã ghi lúc đang ghi.
        self.assertEqual(len(self.titles("Clip cần sửa")), 1)
        box = self.titles("Clip cần sửa")[0]
        self.assertEqual(box.count("•"), 2)
        self.assertIn("• Mất khoảng", box)
        self.assertIn("• Camera chỉ đưa 27.0 khung/giây", box)
        self.assertNotIn(live, box)
        self.assertIn("Clip có phần CẦN SỬA (2 lý do, ở các dòng CẦN SỬA và LỖI phía trên)", window.log.toPlainText())
        self.assertEqual(len(self.beeps), 1)

    def test_a_long_gap_while_recording_is_announced_at_once_and_agrees_with_the_json(self):
        window = self.window(gates=(5,), periods={50: 0.3})  # giữa clip camera ngừng 0,3 giây
        self.open(window)
        capture = self.start(window, "chin", 20, gate=5)
        self.pump(window, lambda: "CAMERA ĐÃ NGỪNG 300 ms – clip này sẽ phải ghi lại" in window.status.text())
        self.assertEqual(len(self.beeps), 1)
        target = capture.index + 60
        self.pump(window, lambda: capture.index > target)
        self.assertIn("CAMERA ĐÃ NGỪNG 300 ms", window.status.text())  # còn đó cho tới hết clip
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        saved = load(window.clip_jsons[0])
        self.assertEqual(saved["warnings"], ["Mất khoảng 8 khung hình (khoảng trống dài nhất 300 ms); đóng bớt chương trình "
                                             "khác, kiểm tra Camo và cáp USB."])
        live = "camera ngừng đưa hình 300 ms giữa hai khung: đã mất khung; kiểm tra Camo và cáp USB"
        self.assertEqual((saved["warning_kinds"], saved["flagged"], saved["live_alarms"]), (["frames"], True, [live]))
        self.assertIn(f"CẦN SỬA (đang xảy ra): {live}. Clip đang ghi sẽ phải ghi lại.", self.lines(window))
        box = self.titles("Clip cần sửa")[0]
        self.assertEqual((box.count("•"), "• Mất khoảng 8 khung hình" in box), (1, True))
        self.assertNotIn("Clip đạt", window.log.toPlainText())

    def test_a_camera_whose_reported_rate_is_wrong_is_judged_by_what_it_delivers(self):
        window = self.window(reported=60.0)  # khai 60 khung/giây, thật ra đưa 30
        self.open(window)
        self.pump(window, lambda: window.rate_said)
        self.assertIn("LƯU Ý: camera khai báo 60 khung/giây nhưng thực tế đưa 30; công cụ lấy 30 làm mức bình thường "
                      "để phát hiện mất khung.", self.lines(window))
        saved = load(self.record(window, "chin", 20, frames=150)[0])
        self.assertEqual((saved["camera_fps_reported"], saved["camera_fps_measured"], saved["expected_fps"], saved["warnings"]),
                         (60.0, 30.0, 30.0, []))
        self.assertFalse(any("camera chỉ đưa" in line for line in self.lines(window)))  # không một lần báo "chậm" nào
        self.assertEqual(self.beeps, [])
        window.skip_count_out()
        window.close_camera()
        self.camera = {"period": 1 / 27}  # khai 30, chỉ đưa 27: không phải mức bình thường, vẫn báo động như trước
        self.open(window)
        self.pump(window, lambda: "CHỈ 27 KHUNG/GIÂY" in window.status.text() and window.rate_said)
        self.assertIn("LƯU Ý: camera đang đưa 27 khung/giây, lệch hơn 5 % so với mức khai báo 30; công cụ vẫn lấy 30 "
                      "làm mức bình thường.", self.lines(window))

    def test_a_thin_black_edge_under_the_limit_is_neither_announced_nor_flagged(self):
        def thin(index, size):  # 4 cột đen trên 240 = 1,7 % (dưới mức 2 %); trên mẫu 1/8 thì thành 1 trên 30 cột = 3,3 %
            frame = belt_frame(index, size)
            frame[:, :4] = 0
            return frame

        window = self.window(maker=thin)
        self.open(window)
        capture, seen = self.captures[-1], []
        target = capture.index + 30
        self.pump(window, lambda: seen.append(window.status.text()) or capture.index > target)
        summary = load(self.record(window, "bang-tai-trong", 0)[0])
        self.assertTrue(any("chỉ xem" in text for text in seen))
        self.assertFalse(any("VIỀN ĐEN" in text for text in seen))
        self.assertEqual((summary["black_border"]["left"], summary["black_border_share"]), (4, 0.0167))
        self.assertEqual((summary["warnings"], summary["flagged"], "live_alarms" in summary), ([], False, False))
        self.assertFalse(any("viền đen" in line for line in self.lines(window)))
        self.assertIn("Clip băng tải trống đạt các kiểm tra cơ bản.", self.lines(window))

    def test_pressing_start_does_not_read_the_files_of_the_session_again(self):
        folder = Path(self.folder.name) / "buoi1"
        folder.mkdir()
        good = {"status": "complete", "ended_by": "stop", "warnings": [], "part": 1, "width": 240, "height": 320,
                "group": "chin", "count_out": 5, "started_at": "2026-10-07T10:00:00"}
        for number in range(60):
            (folder / f"chin_{number:03d}.json").write_text(json.dumps(dict(good, file=f"chin_{number:03d}.avi")), encoding="utf-8")
        (folder / "kho_do.json").write_text(json.dumps({"status": "recording", "group": "kho"}), encoding="utf-8")
        window = self.window()
        self.open(window)  # lúc mở camera mỗi file được đọc một lần (và clip bỏ dở được nhắc)
        self.assertEqual(sum("kho_do.avi" in line and "chưa được đóng đúng cách" in line for line in self.lines(window)), 1)
        self.choose(window, "chin", 5)
        real_read, reads = quay_video.read_summary, []

        def counted(target):
            reads.append(Path(target).name)
            return real_read(target)

        with patch.object(quay_video, "read_summary", counted):
            window.start_btn.click()
            # Trước đây: ba lượt đọc cả thư mục ngay trong lúc bấm nút (gần 1 ms mỗi file), nên với vài trăm file
            # clip nào cũng bắt đầu trễ và bị báo "mất phần đầu".
            self.assertEqual(reads, [])
            self.assertTrue(window.waiting)
        self.pump(window, lambda: window.recording)
        capture = self.captures[-1]
        target = capture.index + 40
        self.pump(window, lambda: capture.index > target)
        window.stop_clip()
        self.pump(window, lambda: not window.recording)
        self.assertEqual(load(window.clip_jsons[0])["warnings"], [])
        self.assertEqual(sum("chưa được đóng đúng cách" in line for line in self.lines(window)), 1)  # vẫn chỉ nhắc một lần
        # File đổi trên đĩa thì lần sau được đọc lại: clip vừa ghi (chưa có số hạt) và một file bị chương trình khác sửa.
        self.assertEqual(quay_video.uncounted_clips(folder), [Path(window.clip_jsons[0]).with_suffix(".avi").name])
        (folder / "chin_000.json").write_text(json.dumps({"status": "recording", "group": "chin", "x": 1}), encoding="utf-8")
        self.assertEqual(quay_video.unfinished_clips(folder), ["chin_000.avi", "kho_do.avi"])

    def test_closing_right_after_stop_keeps_the_clip_a_normal_stop_and_still_asks_for_its_count(self):
        window = self.window(gates=(5, 60))
        self.open(window)
        capture = self.start(window, "chin", 20, gate=5)
        self.pump(window, lambda: capture.blocked(60))
        window.stop_btn.click()  # DỪNG GHI: yêu cầu còn nằm chờ vì luồng camera đang đợi khung kế tiếp ...
        timer = threading.Timer(0.3, capture.release_gate, args=(60,))
        timer.start()
        self.addCleanup(timer.cancel)
        asked = []
        with patch.object(quay_video.RecorderWindow, "confirm_close", lambda w: bool(asked.append("đang ghi")) or True), \
                patch.object(quay_video.RecorderWindow, "confirm_close_unsaved", lambda w: bool(asked.append("chưa lưu số"))):
            self.assertFalse(window.close())  # ... rồi đóng cửa sổ ngay
        # Không hỏi "Đang ghi…" và không cắt clip: clip được lưu như một lần dừng bình thường, rồi mới hỏi về số hạt.
        self.assertEqual(asked, ["chưa lưu số"])
        summary = load(window.clip_jsons[0])
        self.assertEqual((summary["ended_by"], summary["frames"], summary["warnings"]), ("stop", 54, []))  # khung 6..59
        self.assertNotIn("count_out_note", summary)
        self.assertTrue(window.count_pending and window.recorder.is_alive())
        window.count_out.setText("20")
        window.save_count.click()
        self.assertEqual(load(window.clip_jsons[0])["count_out"], 20)

    def test_a_wrongly_saved_count_can_be_corrected_and_a_wild_number_defaults_to_fixing_it(self):
        asked = []
        ask = patch.object(quay_video.RecorderWindow, "ask_text",
                           lambda w, title, label, **kw: (asked.append(kw.get("safe")), "")[1])
        ask.start()
        self.addCleanup(ask.stop)
        window = self.window()
        window.show()
        self.assertFalse(window.fix_count.isEnabled())
        self.open(window)
        clip = self.record(window, "chin", 20)[0]
        self.assertFalse(window.fix_count.isEnabled())  # chưa lưu số nào thì chưa có gì để sửa
        window.count_out.setText("2")  # gõ nhầm 2 thay vì 20
        window.save_count.click()
        self.assertEqual(asked, [True])  # lệch nhiều: trong hộp hỏi lý do, Enter phải rơi vào 'Sửa lại số'
        self.assertEqual((load(clip)["count_out"], window.count_pending), (2, False))  # (test trả lời 'Lưu')
        self.assertTrue(window.fix_count.isEnabled())
        self.assertIs(window.focusWidget(), window.group)  # con trỏ không nằm trên nút mới
        window.fix_count.click()
        self.assertTrue(window.count_pending and window.count_out.isEnabled())
        self.assertFalse(window.fix_count.isEnabled())
        self.assertEqual(window.count_out.text(), "2")
        self.assertIs(window.focusWidget(), window.count_out)
        self.assertIn(Path(clip).stem, window.save_count.text())
        self.assertEqual(load(clip)["count_out"], 2)  # chưa bấm LƯU thì file chưa đổi
        self.choose(window, "kho", 3)
        window.start_btn.click()  # đang sửa dở thì chưa ghi clip mới
        self.assertIn("chưa có số hạt nhặt lại", self.warned[-1][1])
        window.count_out.setText("20")
        window.save_count.click()
        saved = load(clip)
        self.assertEqual((saved["count_out"], saved["count_out_corrected"], window.count_pending), (20, True, False))
        self.assertEqual(len(asked), 1)  # số đã khớp: không hỏi lý do nữa
        self.assertIn(f"Đã sửa số hạt nhặt lại = 20 vào clip {Path(clip).stem} (1 file).", self.lines(window))
        window.fix_count.click()  # lệch ít (19 so với 20) thì 'Lưu' vẫn là nút mặc định
        window.count_out.setText("19")
        window.save_count.click()
        self.assertEqual((asked, load(clip)["count_out"]), ([True, False], 19))
        window.fix_count.click()  # đổi ý: không đếm được. Sau đó không còn số nào để sửa.
        window.skip_count.click()
        self.assertEqual((load(clip)["count_out"], window.fix_count.isEnabled()), (None, False))
        second = self.record(window, "kho", 3)[0]
        self.assertNotIn("count_out_corrected", load(second))
        self.assertFalse(window.fix_count.isEnabled())  # clip mới: số của clip trước không còn sửa được từ đây
        window.count_out.setText("3")
        window.save_count.click()
        self.assertEqual((load(second)["count_out"], "count_out_corrected" in load(second)), (3, False))
        window.discard_btn.click()  # clip đã đánh dấu hỏng thì cũng không sửa số nữa
        self.assertFalse(window.fix_count.isEnabled())

    def test_the_reason_box_makes_the_way_back_its_default_button_when_asked_to(self):
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QInputDialog

        window = self.window()
        seen = []

        def inspect(dialog):  # hộp thoại thật của chương trình, nhưng không bao giờ hiện lên chờ bấm
            box = dialog.findChild(QDialogButtonBox)
            ok = box.button(QDialogButtonBox.StandardButton.Ok)
            cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
            seen.append((ok.text(), ok.isDefault(), cancel.text(), cancel.isDefault()))
            return QDialog.DialogCode.Rejected

        with patch.object(QInputDialog, "exec", inspect):
            self.assertIsNone(REAL["ask_text"](window, "Số hạt lệch", "Lý do:", accept="Lưu", cancel="Sửa lại số", safe=True))
            self.assertIsNone(REAL["ask_text"](window, "Số hạt lệch", "Lý do:", accept="Lưu", cancel="Sửa lại số"))
        self.assertEqual(seen[0], ("Lưu", False, "Sửa lại số", True))
        self.assertEqual((seen[1][0], seen[1][2], seen[1][3]), ("Lưu", "Sửa lại số", False))

    def test_belt_direction_is_always_shown_and_stored_whatever_the_app_is_set_to(self):
        settings = Path(self.folder.name) / "settings.json"
        settings.write_text(json.dumps({"camera": "3", "direction": "up"}), encoding="utf-8")
        with patch.object(quay_video.config, "SETTINGS_PATH", settings):
            window = self.window()
            self.assertEqual(window.direction.text(), "Hạt phải chạy từ TRÊN xuống DƯỚI trong hình.")
            self.open(window)
            note = [line for line in self.lines(window) if line.startswith('LƯU Ý: app đang đặt hướng băng tải là "up"')]
            self.assertEqual(len(note), 1)
            self.assertIn("video ghi ở đây luôn theo hướng TRÊN xuống DƯỚI", note[0])
            summary = load(self.record(window, "bang-tai-trong", 0)[0])
            self.assertEqual((summary["belt_direction"], summary["app_settings"]["direction"]), ("top_to_bottom", "up"))
            window.close_camera()
            settings.write_text(json.dumps({"direction": "down"}), encoding="utf-8")
            self.open(window)
            self.assertEqual(sum("hướng băng tải" in line for line in self.lines(window)), 1)  # app đặt đúng thì không nhắc

    def test_closing_with_a_camera_already_known_to_be_hung_does_not_wait_for_it(self):
        window = self.window(gates=(5, 65))
        self.open(window)
        capture = self.start(window, "bang-tai-trong", 0, gate=5)
        with patch.object(quay_video, "STALL_SECONDS", 0.15):
            self.pump(window, lambda: capture.blocked(65) and window.stalled)
        self.assertEqual(quay_video.CLOSE_WAIT, 5.0)  # mức chờ bình thường; camera đã biết là treo thì không chờ ngần ấy
        started = time.monotonic()
        with patch.object(quay_video, "RELEASE_WAIT", 0.05):
            self.assertTrue(window.close())
        self.assertLess(time.monotonic() - started, 2.5)
        summary = load(Path(self.folder.name) / "buoi1" / self.files("*.json")[0])
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "camera_stalled"))

    def test_a_change_of_picture_size_cuts_the_clip_and_says_so_in_the_warning_box(self):
        def resized(index, size):  # từ khung 60 Camo đổi độ phân giải
            return belt_frame(index, size if index < 60 else (480, 640))

        window = self.window(gates=(5,), maker=resized)
        self.open(window)
        self.start(window, "chin", 20, gate=5)
        self.pump(window, lambda: not window.recording)
        summary = load(window.clip_jsons[0])
        self.assertEqual((summary["ended_by"], summary["frames"]), ("size_changed", 54))
        self.assertEqual([title for title, _ in self.warned], ["Clip bị cắt"])  # một hộp: lý do thật, không phải "camera mất hình"
        self.assertIn("đã DỪNG GIỮA CHỪNG (camera đổi cỡ hình giữa clip)", self.warned[0][1])
        self.assertTrue(window.opened and window.recorder is not None)  # camera vẫn mở, hình xem trước hiện cỡ mới
        self.pump(window, lambda: "480×640 DỌC" in window.status.text())
        self.assertFalse(any(line.startswith("LỖI: Camera") for line in self.lines(window)))


if __name__ == "__main__":
    unittest.main()
