import sys, unittest, tempfile, csv, time, threading, json
from pathlib import Path
from unittest.mock import patch
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from domain import route_from_probabilities, LaneTracker, item_command, lane_at
from storage import Store, now
from video_thread import VideoAIThread
from serial_manager import SerialManager


class DomainTests(unittest.TestCase):
    def test_routes_and_unknown(self):
        for p, expected in [
            ([1, 0, 0, 0, 0], "U"),
            ([0, 1, 0, 0, 0], "U"),
            ([0, 0, 1, 0, 0], "R"),
            ([0, 0, 0, 1, 0], "D"),
            ([0, 0, 0, 0, 1], "D"),
            ([0.2] * 5, "X"),
        ]:
            self.assertEqual(route_from_probabilities(p)[0], expected)
        self.assertEqual(
            route_from_probabilities([0, 0, 1, 0, 0], observations=2)[0], "X"
        )
        self.assertEqual(route_from_probabilities([0.4, 0.4, 0.1, 0.05, 0.05])[0], "U")
        with self.assertRaises(ValueError):
            item_command(1, 1, 5, "U")

    def test_track_expiry_lane_isolation_and_crossing(self):
        tr = LaneTracker(max_missing=1)
        a = tr.update([((10, 10, 30, 30), 0.9), ((110, 10, 130, 30), 0.9)], 400, 50)
        ids = [t.id for t, _ in a]
        self.assertEqual([t.lane for t, _ in a], [1, 2])
        b = tr.update([((10, 45, 30, 65), 0.9), ((110, 45, 130, 65), 0.9)], 400, 50)
        self.assertEqual([t.id for t, _ in b], ids)
        self.assertTrue(all(t.crossed for t, _ in b))
        c = tr.update([((10, 60, 30, 80), 0.9)], 400, 50)
        self.assertFalse(c[0][0].crossed)
        tr.update([], 400, 50)
        tr.update([], 400, 50)
        d = tr.update([((10, 10, 30, 30), 0.9)], 400, 50)
        self.assertNotEqual(d[0][0].id, ids[0])

    def test_video_counts_all_groups_once(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])
        s = dict(config.DEFAULTS)
        s["trigger_fraction"] = 0.5
        s["min_observations"] = 3
        worker = VideoAIThread(s)
        events = []
        worker.item_signal.connect(events.append)

        class FakeAI:
            y = 10

            def detect(self, frame):
                return [
                    ((10 + 100 * i, self.y, 30 + 100 * i, self.y + 20), 0.9)
                    for i in range(4)
                ]

            def classify(self, crops):
                return [
                    np.array(p)
                    for p in (
                        [1, 0, 0, 0, 0],
                        [0, 0, 0, 1, 0],
                        [0, 0, 1, 0, 0],
                        [0.2] * 5,
                    )
                ][: len(crops)]

        worker.ai = FakeAI()
        for y in [10, 25, 45, 65, 80]:
            worker.ai.y = y
            worker.process_frame(np.zeros((100, 400, 3), np.uint8))
        self.assertEqual(len(events), 4)
        self.assertEqual([e["route"] for e in events], ["U", "D", "R", "X"])
        self.assertEqual([e["lane"] for e in events], [1, 2, 3, 4])
        self.assertEqual(len({e["seq"] for e in events}), 4)

    def test_lane_regions_drop_boxes_outside_and_number_lanes(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])
        s = dict(config.DEFAULTS)
        s["trigger_fraction"] = 0.5
        # Hai làn xiên ở giữa ảnh; cột trái và cột phải nằm ngoài vùng.
        s["lanes"] = [
            [[0.25, 0], [0.5, 0], [0.5, 1], [0.25, 1]],
            [[0.5, 0], [0.75, 0], [0.75, 1], [0.5, 1]],
        ]
        self.assertEqual(lane_at((0.3, 0.5), s["lanes"]), 1)
        self.assertEqual(lane_at((0.9, 0.5), s["lanes"]), 0)
        worker = VideoAIThread(s)
        events = []
        worker.item_signal.connect(events.append)

        class FakeAI:
            y = 10

            def detect(self, frame):
                return [
                    ((10 + 100 * i, self.y, 30 + 100 * i, self.y + 20), 0.9)
                    for i in range(4)
                ]

            def classify(self, crops):
                return [np.array([0, 0, 1, 0, 0])] * len(crops)

        worker.ai = FakeAI()
        for y in [10, 25, 45, 65, 80]:
            worker.ai.y = y
            worker.process_frame(np.zeros((100, 400, 3), np.uint8))
        self.assertEqual([e["lane"] for e in events], [1, 2])


class RotationTests(unittest.TestCase):
    def test_orient_turns_the_frame_clockwise_and_leaves_unknown_values_alone(self):
        from pipeline import orient

        frame = np.arange(6, dtype=np.uint8).reshape(2, 3)  # [[0,1,2],[3,4,5]]
        self.assertIs(orient(frame, 0), frame)
        self.assertIs(orient(frame, 45), frame)
        self.assertEqual(orient(frame, 90).tolist(), [[3, 0], [4, 1], [5, 2]])
        self.assertEqual(orient(frame, 180).tolist(), [[5, 4, 3], [2, 1, 0]])
        self.assertEqual(orient(frame, 270).tolist(), [[2, 5], [1, 4], [0, 3]])

    def test_live_preview_is_rotated_before_guides_are_drawn(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])
        settings = dict(config.DEFAULTS, rotation=90)
        worker = VideoAIThread(settings)

        class Live:
            def snapshot(self, after):
                return 1, np.zeros((720, 1280, 3), np.uint8), 0.0

        worker.live = Live()
        _, shown, _ = worker.preview_frame(0)
        self.assertEqual(shown.shape[:2], (1280, 720))  # hình ngang 1280x720 thành hình đứng

    def test_rotation_is_saved_and_changing_it_clears_lanes_drawn_for_the_old_view(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        import gui

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            lanes = [[[0.1, 0.1], [0.4, 0.1], [0.4, 0.9], [0.1, 0.9]]]
            (data / "settings.json").write_text(json.dumps({"lanes": lanes}), encoding="utf-8")
            with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"):
                window = gui.MainWindow(db_path=data / "t.sqlite3")
                self.assertEqual((window.rotation.currentData(), window.lanes), (0, lanes))
                window.rotation.setCurrentIndex(window.rotation.findData(90))
                self.assertTrue(window.apply_config())
                saved = json.loads((data / "settings.json").read_text(encoding="utf-8"))
                self.assertEqual((saved["rotation"], saved["lanes"]), (90, []))
                window.store.close()
                again = gui.MainWindow(db_path=data / "t.sqlite3")
                self.assertEqual(again.rotation.currentData(), 90)
                again.store.close()


class TrackerSettingTests(unittest.TestCase):
    def test_tracker_choice_is_shown_saved_and_reloaded_with_its_tuning_keys(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        import gui

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"):
                window = gui.MainWindow(db_path=data / "t.sqlite3")
                self.assertEqual(window.tracker.currentData(), "v2")  # chưa có file cấu hình: mặc định là v2
                window.tracker.setCurrentIndex(window.tracker.findData("v1"))
                self.assertTrue(window.apply_config())
                saved = json.loads((data / "settings.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["tracker"], "v1")
                # Tham số của tracker v2 nằm trong file cấu hình, sửa tay được khi cần.
                self.assertEqual({k: v for k, v in saved.items() if k.startswith("track_")},
                                 {k: v for k, v in config.DEFAULTS.items() if k.startswith("track_")})
                self.assertEqual(window.settings["tracker"], "v1")
                window.store.close()
                again = gui.MainWindow(db_path=data / "t.sqlite3")
                self.assertEqual(again.tracker.currentData(), "v1")
                again.store.close()
            # File cấu hình cũ (chưa có khóa tracker) hoặc có giá trị lạ: app dùng v2.
            for stored in ({"trigger_fraction": 0.7}, {"tracker": "v9"}):
                (data / "settings.json").write_text(json.dumps(stored), encoding="utf-8")
                with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"):
                    window = gui.MainWindow(db_path=data / "t.sqlite3")
                    self.assertEqual(window.tracker.currentData(), "v2")
                    self.assertTrue(window.apply_config())
                    self.assertEqual(json.loads((data / "settings.json").read_text(encoding="utf-8"))["tracker"], "v2")
                    window.store.close()

    def test_frame_time_goes_from_the_camera_thread_to_the_pipeline(self):
        from video_thread import file_time

        worker = VideoAIThread(dict(config.DEFAULTS))
        seen = []

        class Pipeline:
            rejected_settings = []

            def process(self, frame, health=None, draw=True, when=None, index=None):
                seen.append((when, index))
                return frame, []

        worker.pipeline = Pipeline()
        frame = np.zeros((4, 4, 3), np.uint8)
        worker.process_frame(frame, 12.5, 7)  # giờ khung tới nơi và số thứ tự khung của camera
        worker.process_frame(frame)  # không có giờ: đường xử lý tự coi mỗi khung cách nhau 1/30 giây
        self.assertEqual(seen, [(12.5, 7), (None, None)])
        # File video: dùng dấu thời gian của file khi nó tăng, không thì khung trước + 1/30 giây.
        self.assertEqual(file_time(0.0, None), 0.0)
        self.assertEqual(file_time(0.5, 0.4), 0.5)
        self.assertAlmostEqual(file_time(0.0, 0.4), 0.4 + 1 / 30)
        self.assertAlmostEqual(file_time(0.4, 0.4), 0.4 + 1 / 30)

    def test_live_loop_hands_the_capture_time_of_each_frame_to_the_tracker(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])
        import video_thread

        times = []

        class Camera:
            backend = "giả"

            def __init__(self, source, cancel):
                self.cancel, self.count = cancel, 0

            def start(self):
                pass

            def take(self, after, timeout):
                self.count += 1
                if self.count > 3:
                    self.cancel.set()
                    return None
                return self.count, np.zeros((100, 400, 3), np.uint8), 100.0 + 0.05 * self.count

            def check(self):
                pass

            def close(self):
                pass

        class FakeAI:
            device = "giả"

            def __init__(self, *args):
                pass

            def detect(self, frame):
                return []

            def classify(self, crops):
                return []

        worker = VideoAIThread(dict(config.DEFAULTS, camera="0"))
        original = worker.process_frame
        worker.process_frame = lambda frame, when=None, index=None: (
            times.append((when, index)), original(frame, when, index))[1]
        with patch.object(video_thread, "LatestCamera", Camera), patch.object(video_thread, "CoffeeAI", FakeAI):
            worker.run()
        # Giờ khung tới nơi và số thứ tự khung của camera đi cùng từng khung hình.
        self.assertEqual(times, [(100.0 + 0.05 * k, k) for k in (1, 2, 3)])
        # Tracker chạy theo số khung đã qua (mỗi khung một chu kỳ), không theo từng dấu giờ tới nơi.
        self.assertAlmostEqual(worker.pipeline.tracker.clock, 100.05 + 2 / 30, delta=0.01)

    def test_camera_thread_stamps_frames_with_a_fine_clock_and_counts_them(self):
        import time as real_time
        import video_thread

        class Capture:
            def __init__(self, *args):
                self.count = 0

            def isOpened(self):
                return True

            def read(self):
                self.count += 1
                real_time.sleep(0.002)
                return True, np.zeros((4, 4, 3), np.uint8)

            def release(self):
                pass

        cancel = threading.Event()
        camera = video_thread.LatestCamera(0, cancel, factory=Capture)
        # Đồng hồ thô như time.monotonic trên Windows với Python 3.11: đứng yên suốt bài thử.
        with patch.object(video_thread.time, "monotonic", lambda: 50.0):
            camera.start()
            stamps, sequence = [], 0
            for _ in range(6):
                sequence, _, stamp = camera.take(sequence, timeout=5)
                stamps.append((sequence, stamp))
            camera.close()
        self.assertEqual(len({stamp for _, stamp in stamps}), 6)  # sáu khung, sáu giờ khác nhau
        self.assertEqual([stamp for _, stamp in stamps], sorted(stamp for _, stamp in stamps))
        self.assertEqual([seq for seq, _ in stamps], sorted(seq for seq, _ in stamps))
        self.assertEqual(camera.received, 50.0)  # việc kiểm camera mất hình vẫn dùng đồng hồ cũ

    def test_file_playback_hands_frame_time_and_frame_number_to_the_pipeline(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])
        import video_thread

        calls = []

        class Capture:
            def __init__(self, path):
                self.count = 0

            def isOpened(self):
                return True

            def read(self):
                self.count += 1
                return (self.count <= 3), np.zeros((40, 40, 3), np.uint8)

            def get(self, prop):
                return {1: 0.0, 2: 40.0, 3: 40.0}[self.count]  # dấu thời gian của file: 0, 40, 40 ms

            def release(self):
                pass

        class FakeAI:
            device = "giả"

            def __init__(self, *args):
                pass

            def detect(self, frame):
                return []

            def classify(self, crops):
                return []

        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "clip.avi"
            clip.write_bytes(b"x")
            worker = VideoAIThread(dict(config.DEFAULTS, camera=str(clip)))
            original = worker.process_frame
            worker.process_frame = lambda frame, when=None, index=None: (
                calls.append((round(when, 4), index)), original(frame, when, index))[1]
            with patch.object(video_thread.cv2, "VideoCapture", Capture), patch.object(video_thread, "CoffeeAI", FakeAI):
                worker.run()
        self.assertEqual(calls, [(0.0, 0), (0.04, 1), (round(0.04 + 1 / 30, 4), 2)])

    def test_bad_tracker_tuning_in_the_settings_is_logged_not_fatal(self):
        worker = VideoAIThread(dict(config.DEFAULTS, track_slack="abc", track_max_speed=-1))
        logged = []
        worker.log_signal.connect(logged.append)

        class FakeAI:
            def detect(self, frame):
                return []

            def classify(self, crops):
                return []

        worker.ai = FakeAI()
        worker.process_frame(np.zeros((40, 40, 3), np.uint8), 1.0, 0)
        worker.process_frame(np.zeros((40, 40, 3), np.uint8), 1.033, 1)
        self.assertEqual(len(logged), 1)
        self.assertIn("track_slack", logged[0])
        self.assertIn("track_max_speed", logged[0])


class StorageTests(unittest.TestCase):
    def test_persist_dedup_status_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data.db"
            st = Store(path)
            sid = st.start_session("Lô cà phê", "HARDWARE", {})
            for i, r in enumerate("UDRX", 1):
                e = {
                    "seq": i,
                    "track_id": i,
                    "captured": now(),
                    "lane": 1,
                    "color": "red",
                    "route": r,
                    "confidence": 0.9,
                    "probabilities": [0, 0, 1, 0, 0],
                }
                self.assertTrue(st.add_item(sid, e, True))
                self.assertFalse(st.add_item(sid, e, True))
            st.delivered(sid, 1, "block1_ACT")
            st.delivered(sid, 1, "accepted")
            self.assertEqual(
                st.db.execute("SELECT delivery FROM items WHERE seq=1").fetchone()[0],
                "block1_ACT",
            )
            self.assertEqual(st.stats(sid)[1], dict.fromkeys("UDRX", 1))
            csvfile = Path(d) / "session.csv"
            self.assertEqual(st.export_csv(sid, csvfile), 4)
            with csvfile.open(encoding="utf-8-sig") as f:
                self.assertEqual(len(list(csv.DictReader(f))), 4)
            st.close()
            st = Store(path)
            self.assertEqual(st.sessions()[0]["status"], "INTERRUPTED")
            self.assertEqual(st.sessions()[0]["total"], 4)
            sid2 = st.start_session("Phiên mới", "PREVIEW", {})
            self.assertEqual(sum(st.stats(sid2)[1].values()), 0)
            st.end_session(sid2, "STOPPED")
            st.close()


class SerialTests(unittest.TestCase):
    def test_handshake_partial_ack_retry_idempotency(self):
        class FakeSerial:
            def __init__(self, *args, **kw):
                self.rx = bytearray()
                self.items = {}
                self.writes = []
                self.drop = True
                self.closed = False

            @property
            def in_waiting(self):
                return min(3, len(self.rx))  # fragmented packets

            def read(self, n):
                out = bytes(self.rx[:n])
                del self.rx[:n]
                return out

            def write(self, p):
                self.writes.append(p)
                s = p.decode().strip()
                reply = ""
                if s == "<HELLO:2>":
                    reply = "<READY:COFFEE2>"
                elif s == "<PING>":
                    reply = "<PONG>"
                elif s.startswith("<CFG:"):
                    reply = f"<ACK_CFG:{s.split(':')[1]}>"
                elif s.startswith("<ARM:"):
                    reply = f"<ARMED:{s[5:-1]}>"
                elif s.startswith("<ITEM:"):
                    parts = s[1:-1].split(":")
                    self.items[parts[2]] = s
                    if self.drop:
                        self.drop = False
                    else:
                        reply = f"<ACK_ITEM:{parts[1]}:{parts[2]}>"
                if reply:
                    self.rx.extend((reply + "\n").encode())
                return len(p)

            def flush(self):
                pass

            def close(self):
                self.closed = True

        s = dict(config.DEFAULTS)
        worker = SerialManager(s)
        with patch("serial_manager.serial.Serial", FakeSerial):
            worker.start()
            deadline = time.monotonic() + 5
            while not worker.armed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(worker.armed)
            worker.queue_item({"seq": 1, "lane": 1, "route": "U"})
            deadline = time.monotonic() + 3
            while (
                time.monotonic() < deadline
                and sum(b.startswith(b"<ITEM:") for b in worker.ser.writes) < 2
            ):
                time.sleep(0.02)
            self.assertEqual(len(worker.ser.items), 1)
            self.assertGreaterEqual(
                sum(b.startswith(b"<ITEM:") for b in worker.ser.writes), 2
            )
            worker.stop()
            self.assertTrue(worker.wait(2000))
            self.assertIn(b"<ESTOP>\n", worker.ser.writes)

    def test_reject_item_before_arm(self):
        worker = SerialManager(dict(config.DEFAULTS))
        worker.armed = False
        worker.queue_item({"seq": 1, "lane": 1, "route": "U"})
        self.assertTrue(worker.cancel.is_set())
        self.assertFalse(worker.pending)


if __name__ == "__main__":
    unittest.main()
