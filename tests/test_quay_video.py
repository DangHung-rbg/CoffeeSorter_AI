import csv, json, os, sys, tempfile, time, unittest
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


def belt_frame(index, size=(320, 240)):
    """Băng tải xanh, vách trắng và một hạt đỏ chạy ngang; mỗi khung khác khung trước."""
    w, h = size
    frame = np.zeros((h, w, 3), np.uint8)
    frame[:] = (40, 110, 30)
    cv2.circle(frame, (40 + 6 * (index % 40), h // 2), 25, (40, 40, 200), -1)
    cv2.rectangle(frame, (w - 60, 0), (w, h), (235, 235, 235), -1)
    cv2.putText(frame, str(index), (5, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)
    return frame


def textured_frame(index, size=(1280, 720)):
    rng = np.random.default_rng(index)
    noise = rng.integers(0, 255, (size[1] // 4, size[0] // 4, 3), dtype=np.uint8)
    return cv2.resize(noise, size, interpolation=cv2.INTER_LINEAR)


class FakeCapture:
    """Camera giả có nhịp; fail_after: mất hình sau N khung; frozen_after: lặp lại một khung."""

    def __init__(self, *args, frames=10**6, delay=0.002, opened=True, maker=belt_frame):
        self.limit, self.delay, self.opened, self.maker = frames, delay, opened, maker
        self.index = 0

    def isOpened(self):
        return self.opened

    def read(self):
        if self.index >= self.limit:
            return False, None
        time.sleep(self.delay)
        frame = self.maker(self.index)
        self.index += 1
        return True, frame

    def release(self):
        pass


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


def frame_count(path):
    cap = cv2.VideoCapture(str(path))
    count = 0
    while cap.read()[0]:
        count += 1
    cap.release()
    return count


class NamingTests(unittest.TestCase):
    def test_names_are_ascii_and_group_is_checked(self):
        self.assertEqual(safe_name(" 2026-10-07 buổi 1 "), "2026-10-07-bu-i-1")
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


class ClipWriterTests(unittest.TestCase):
    def test_round_trip_keeps_every_frame_and_writes_metadata_first(self):
        with tempfile.TemporaryDirectory() as folder:
            stem = Path(folder) / "buoi1" / "chin_20261007-193005"
            writer = ClipWriter(stem, (320, 240), INFO)
            started = json.loads(Path(f"{stem}.json").read_text(encoding="utf-8"))
            self.assertEqual((started["status"], started["count_in"], started["group"]), ("recording", 12, "chin"))
            self.assertEqual(quay_video.unfinished_clips(stem.parent), ["chin_20261007-193005.avi"])
            for i in range(45):
                writer.write(belt_frame(i), 100.0 + i / 30)
            summary = writer.close("stop")
            self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "stop"))
            self.assertEqual((summary["frames"], summary["stored_frames"]), (45, 45))
            self.assertEqual(summary["estimated_missing_frames"], 0)
            self.assertAlmostEqual(summary["fps_measured"], 30.0, places=1)
            self.assertEqual(summary["warnings"], [])
            self.assertEqual(json.loads(Path(f"{stem}.json").read_text(encoding="utf-8")), summary)
            self.assertEqual(quay_video.unfinished_clips(stem.parent), [])
            with open(f"{stem}.csv", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 45)
            self.assertEqual(rows[0]["seconds"], "0.000000")
            self.assertEqual(frame_count(f"{stem}.avi"), 45)
            cap = cv2.VideoCapture(f"{stem}.avi")
            cap.set(cv2.CAP_PROP_POS_FRAMES, 10)
            decoded = cap.read()[1]
            cap.release()
            self.assertLess(np.abs(decoded.astype(int) - belt_frame(10).astype(int)).mean(), 3.0)

    def test_jpeg_quality_setting_is_really_applied(self):
        sizes = {}
        with tempfile.TemporaryDirectory() as folder:
            for quality in (95, 50):
                with patch.object(quay_video, "JPEG_QUALITY", quality):
                    writer = ClipWriter(Path(folder) / f"q{quality}", (1280, 720), INFO)
                    for i in range(5):
                        writer.write(textured_frame(i), i / 30)
                    sizes[quality] = writer.close("stop")["bytes"]
        self.assertGreater(sizes[95], 1.25 * sizes[50])

    def test_never_overwrites_and_rejects_resolution_change(self):
        with tempfile.TemporaryDirectory() as folder:
            stem = Path(folder) / "kho_20261007-193005"
            first = ClipWriter(stem, (320, 240), INFO)
            first.write(belt_frame(0), 1.0)
            with self.assertRaises(RuntimeError):
                first.write(belt_frame(0, (640, 480)), 1.1)
            first.close("stop")
            with self.assertRaises(FileExistsError):
                ClipWriter(stem, (320, 240), INFO)

    def test_missing_frames_are_estimated_from_time_gaps(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = ClipWriter(Path(folder) / "chin_gap", (320, 240), INFO)
            stamp = 0.0
            for i in range(90):
                stamp += 0.5 if i == 40 else 1 / 30  # camera đứng nửa giây: mất 14 khung
                writer.write(belt_frame(i), stamp)
            summary = writer.close("stop")
        self.assertEqual(summary["estimated_missing_frames"], 14)
        self.assertAlmostEqual(summary["longest_gap_ms"], 500.0, delta=1.0)
        self.assertTrue(any("Mất khoảng 14 khung" in note for note in summary["warnings"]))

    def test_frozen_feed_and_cut_clip_are_flagged(self):
        with tempfile.TemporaryDirectory() as folder:
            writer = ClipWriter(Path(folder) / "chin_frozen", (320, 240), INFO)
            for i in range(60):
                writer.write(belt_frame(min(i, 30)), i / 30)  # từ khung 30 hình đứng yên
            summary = writer.close("camera_error", "Camera không trả ảnh")
        self.assertEqual(summary["longest_identical_run"], 30)
        self.assertTrue(any("Hình đứng yên 30 khung" in note for note in summary["warnings"]))
        self.assertTrue(any("bị cắt giữa chừng (camera mất hình)" in note for note in summary["warnings"]))
        self.assertEqual(summary["error"], "Camera không trả ảnh")

    def test_truncated_file_is_reported_as_broken(self):
        summary = {"frames": 300, "stored_frames": 128, "ended_by": "stop", "fps_measured": 30.0,
                   "brightness_mean": 90.0, "brightness_min": 89.0, "brightness_max": 91.0, "clipped_share_max": 0.0}
        self.assertTrue(any("FILE VIDEO HỎNG: chỉ lưu được 128/300" in note for note in warnings_for(summary)))


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.stem = Path(self.folder.name) / "buoi1" / "chin_20261007-193005"

    def make(self, **capture):
        part_bytes = capture.pop("part_bytes", quay_video.PART_BYTES)
        recorder = Recorder("fake", lambda *a: FakeCapture(*a, **capture), part_bytes)
        self.addCleanup(lambda: (recorder.close(), recorder.join(timeout=10)))
        return recorder

    def test_start_and_stop_on_a_running_camera_are_acknowledged_and_hashed(self):
        recorder = self.make()
        recorder.start()
        self.assertEqual(collect(recorder, "opened")[-1][1:], ("mặc định", 320, 240))
        recorder.start_clip(self.stem, INFO)
        self.assertEqual(collect(recorder, "started")[-1][1], f"{self.stem}.avi")
        time.sleep(0.3)
        recorder.stop_clip()
        _, summary, json_path = collect(recorder, "saved")[-1]
        self.assertEqual((summary["ended_by"], summary["part"], summary["clip"]), ("stop", 1, self.stem.name))
        self.assertGreater(summary["frames"], 30)
        self.assertEqual(summary["frames"], summary["stored_frames"])
        self.assertEqual(frame_count(f"{self.stem}.avi"), summary["frames"])
        recorder.close()
        recorder.join(timeout=10)
        self.assertEqual(json.loads(Path(json_path).read_text(encoding="utf-8"))["sha256"], sha256_file(f"{self.stem}.avi"))

    def test_every_request_gets_an_answer(self):
        recorder = self.make()
        recorder.stop_clip()  # dừng khi chưa ghi gì
        recorder.start_clip(self.stem, INFO)
        recorder.start_clip(self.stem, INFO)  # bấm hai lần
        recorder.stop_clip()
        recorder.start()
        kinds = [event[0] for event in collect(recorder, "saved")]
        self.assertEqual(kinds, ["opened", "idle", "started", "rejected", "saved"])

    def test_camera_loss_closes_the_clip_before_reporting_the_error(self):
        recorder = self.make(frames=50)
        recorder.start_clip(self.stem, INFO)
        recorder.start()
        events = collect(recorder, "closed")
        self.assertEqual([e[0] for e in events], ["opened", "started", "saved", "error", "closed"])
        summary = events[2][1]
        self.assertEqual((summary["ended_by"], summary["frames"]), ("camera_error", 50))
        self.assertTrue(any("bị cắt giữa chừng" in note for note in summary["warnings"]))
        self.assertFalse(recorder.is_alive() and recorder.join(timeout=5))
        self.assertIsNotNone(json.loads(Path(events[2][2]).read_text(encoding="utf-8"))["sha256"])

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
        self.assertEqual(sum(p[1]["frames"] for p in parts), 200)
        self.assertEqual(sum(frame_count(Path(p[2]).with_suffix(".avi")) for p in parts), 200)
        self.assertTrue(all(p[1]["count_in"] == 12 for p in parts))

    def test_unopenable_camera_reports_an_error(self):
        recorder = self.make(opened=False)
        recorder.start()
        self.assertEqual([e[0] for e in collect(recorder, "closed")], ["error", "closed"])


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def window(self, **capture):
        window = quay_video.RecorderWindow(factory=lambda *a: FakeCapture(*a, **capture))
        window.root.setText(self.folder.name)
        window.session.setText("buoi1")
        window.confirm_close = lambda: True
        self.addCleanup(window.close)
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

    def test_recording_is_blocked_until_camera_opens_and_inputs_are_valid(self):
        window = self.window()
        self.assertFalse(window.start_btn.isEnabled())
        window.open_camera()
        self.assertFalse(window.start_btn.isEnabled())  # camera chưa trả hình
        self.pump(window, lambda: window.opened)
        self.assertTrue(window.start_btn.isEnabled())
        for prepare, message in (
            (lambda: None, "Chọn nhóm hạt"),
            (lambda: self.choose(window, "chin", 0), "Nhập số hạt thả vào"),
            (lambda: self.choose(window, "bang-tai-trong", 5), "phải là 0"),
            (lambda: (self.choose(window, "chin", 5), window.root.setText("D:/Dữ liệu")), "chữ không dấu"),
        ):
            prepare()
            window.start_clip()
            self.assertIn(message, window.log.toPlainText().splitlines()[-1])
            self.assertFalse(window.recording or window.waiting)
        self.assertEqual(list(Path(self.folder.name).rglob("*.avi")), [])

    def test_full_clip_flow_resets_inputs_and_binds_counts_to_the_right_clip(self):
        window = self.window()
        window.open_camera()
        self.pump(window, lambda: window.opened)
        self.choose(window, "chin", 12)
        window.note.setText("lo A")
        window.start_clip()
        self.pump(window, lambda: window.recording)
        self.pump(window, lambda: "ĐANG GHI [Chín – 12 hạt]" in window.status.text())
        self.assertFalse(window.browse.isEnabled() or window.start_btn.isEnabled() or window.group.isEnabled())
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        first = Path(window.clip_jsons[-1])
        self.assertEqual((window.group.currentData(), window.count_in.value(), window.note.text()), ("", 0, ""))
        self.assertIn(first.stem, window.save_count.text())
        self.choose(window, "kho", 8)
        window.start_clip()  # clip trước chưa có số hạt nhặt lại
        self.assertIn("chưa có số hạt nhặt lại", window.log.toPlainText().splitlines()[-1])
        self.assertFalse(window.waiting)
        window.save_count_out()  # chưa nhập gì
        self.assertTrue(window.count_pending)
        window.count_out.setValue(11)
        window.save_count_out()
        saved = json.loads(first.read_text(encoding="utf-8"))
        self.assertEqual((saved["group"], saved["count_in"], saved["count_out"], saved["note"]), ("chin", 12, 11, "lo A"))
        self.assertIn("thả 12 hạt nhưng nhặt lại 11", window.log.toPlainText())
        window.start_clip()
        self.pump(window, lambda: window.recording)
        window.stop_clip()
        self.pump(window, lambda: window.count_pending)
        second = json.loads(Path(window.clip_jsons[-1]).read_text(encoding="utf-8"))
        self.assertEqual((second["group"], second["count_in"], second["count_out"], second["note"]), ("kho", 8, None, ""))
        window.skip_count_out()
        self.assertEqual(json.loads(Path(window.clip_jsons[-1]).read_text(encoding="utf-8"))["count_out_note"], "không đếm được")
        self.assertEqual(json.loads(first.read_text(encoding="utf-8"))["count_out"], 11)

    def test_camera_loss_while_recording_saves_a_flagged_clip_and_allows_reopening(self):
        window = self.window(frames=120)
        self.choose(window, "chin", 5)
        window.open_camera()
        self.pump(window, lambda: window.opened)
        window.start_clip()
        self.pump(window, lambda: window.recorder is None)
        self.assertFalse(window.recording or window.waiting)
        self.assertTrue(window.open_btn.isEnabled())
        summary = json.loads(Path(window.clip_jsons[-1]).read_text(encoding="utf-8"))
        self.assertEqual(summary["ended_by"], "camera_error")
        self.assertIn("CẦN SỬA: Clip bị cắt giữa chừng", window.log.toPlainText())
        self.pump(window, lambda: not window.retired)

    def test_closing_while_recording_asks_first_and_finalizes_the_clip(self):
        window = self.window()
        window.open_camera()
        self.pump(window, lambda: window.opened)
        self.choose(window, "chua-chin", 3)
        window.start_clip()
        self.pump(window, lambda: window.recording)
        time.sleep(0.2)
        window.confirm_close = lambda: False
        window.close()
        self.assertTrue(window.recording and window.recorder.is_alive())
        window.confirm_close = lambda: True
        window.close()
        files = list(Path(self.folder.name).rglob("*.json"))
        self.assertEqual(len(files), 1)
        summary = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual((summary["status"], summary["ended_by"]), ("complete", "window_closed"))
        self.assertEqual(summary["sha256"], sha256_file(files[0].with_suffix(".avi")))
        self.assertEqual(summary["frames"], summary["stored_frames"])


if __name__ == "__main__":
    unittest.main()
