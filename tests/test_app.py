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
    # Cảnh tổng hợp đặt quả theo 4 cột đều nhau, không vẽ vùng làn (viết khi app còn chia ảnh thành 4 cột). Máy thật 3
    # làn được kiểm ở ThreeLaneTests.
    @classmethod
    def setUpClass(cls):
        cls._lanes = patch.object(config, "NUM_LANES", 4)
        cls._lanes.start()

    @classmethod
    def tearDownClass(cls):
        cls._lanes.stop()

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

    def test_four_group_vote_makes_other_objects_their_own_route(self):
        four = config.FOUR_GROUPS
        self.assertEqual(four, ("U", "R", "D", "V"))
        # Vectơ 4 nhóm U, R, D, V: nhóm dẫn đầu thắng với cùng ngưỡng, khoảng cách và số lần quan sát như vectơ 5 màu.
        for p, route, colour in (([1, 0, 0, 0], "U", "green"), ([0, 1, 0, 0], "R", "red"), ([0, 0, 1, 0], "D", "brown"),
                                 ([0, 0, 0, 1], "V", "other"), ([0.05, 0.05, 0.1, 0.8], "V", "other"),
                                 ([0.25] * 4, "X", "green")):
            self.assertEqual(route_from_probabilities(p, groups=four)[:2], (route, colour), p)
        self.assertAlmostEqual(route_from_probabilities([1, 1, 2, 16], groups=four)[2], 0.8)  # chuẩn hóa như trước
        # V chưa đủ chắc: dưới ngưỡng, sát nhóm thứ hai, hoặc chưa đủ số lần quan sát = lỗi (X); color là nhóm dẫn đầu.
        for p, more in (([0.1, 0.1, 0.15, 0.65], {}), ([0, 0, 0.44, 0.56], {"threshold": 0.5}),
                        ([0, 0, 0, 1], {"observations": 2})):
            self.assertEqual(route_from_probabilities(p, groups=four, **more)[:2], ("X", "other"), p)
        self.assertEqual(route_from_probabilities([0, 0, 0.4, 0.6], groups=four, threshold=0.5)[0], "V")
        # D và V không bao giờ bị cộng chung (như nâu + đen của vectơ 5 màu): 0,35 khô + 0,45 vật khác là lỗi, không
        # phải khô.
        self.assertEqual(route_from_probabilities([0.1, 0.1, 0.35, 0.45], groups=four)[0], "X")
        self.assertEqual(route_from_probabilities([0, 0, 0.5, 0.5], groups=four)[0], "X")
        # Cỡ vectơ phải đúng với cách biểu quyết; nhóm lạ bị từ chối.
        for p, groups in (([0.2] * 5, four), ([0.25] * 4, None), ([1, 0, 0], four), ([-1, 1, 1, 1], four),
                          ([0, 0, 0, 0], four), ([0.25] * 4, ("U", "R", "D", "X")), ([1, 0, 0], ("U", "R", "D"))):
            with self.assertRaises(ValueError):
                route_from_probabilities(p, groups=groups)
        # Cách cũ (vectơ 5 màu) không đổi: ô đen vẫn là D.
        self.assertEqual(route_from_probabilities([0, 0, 0, 0, 1]), ("D", "black", 1.0))
        self.assertEqual(route_from_probabilities([0, 0, 0, 0, 1], groups=None), ("D", "black", 1.0))

    def test_track_vote_keeps_the_other_slot_apart(self):
        from domain import Track

        track = Track(1, 1, (0, 0, 1, 1))
        for p in ([0, 0.2, 0, 0.8], [0, 0, 0.6, 0.4], [0, 0, 0, 1]):
            track.vote(p)
        self.assertEqual(track.observations, 3)
        np.testing.assert_allclose(track.probabilities, [0, 0.05, 0.15, 0.8])
        self.assertEqual(route_from_probabilities(track.probabilities, track.observations, groups=config.FOUR_GROUPS)[0],
                         "V")

    def test_other_objects_go_to_the_board_as_d_and_the_protocol_does_not_change(self):
        for route, board in (("U", "U"), ("R", "R"), ("D", "D"), ("X", "X"), ("V", "D")):
            self.assertEqual(item_command(9, 4, 2, route), f"<ITEM:9:4:2:{board}>")
        self.assertEqual(set(config.BOARD_ROUTE.values()), set("UDRX"))   # bo chỉ bao giờ nhận U, D, R, X
        for bad in ("", "UD", "v", "Y", None, 3):
            with self.assertRaises(ValueError):
                item_command(9, 4, 2, bad)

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
            self.assertEqual(st.stats(sid)[1], dict(dict.fromkeys("UDRX", 1), V=0))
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

    @staticmethod
    def _item(seq, lane, route, color="other"):
        return {"seq": seq, "track_id": seq, "captured": now(), "lane": lane, "color": color, "route": route,
                "confidence": 0.9, "probabilities": [0.0, 0.0, 0.1, 0.9]}

    def test_other_objects_are_stored_as_v_and_counted_apart_from_dry(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "data.db")
            try:
                sid = st.start_session("Lô có vật khác", "HARDWARE", {})
                for seq, (lane, route) in enumerate(((1, "V"), (1, "V"), (1, "D"), (2, "V"), (2, "X"), (3, "R")), 1):
                    self.assertTrue(st.add_item(sid, self._item(seq, lane, route), True))
                # Lưu nguyên chữ V (không đổi thành D như lệnh gửi xuống ESP32).
                self.assertEqual([r[0] for r in st.db.execute("SELECT route FROM items ORDER BY seq")], list("VVDVXR"))
                self.assertEqual(st.stats(sid), {1: {"U": 0, "R": 0, "D": 1, "V": 2, "X": 0},
                                                 2: {"U": 0, "R": 0, "D": 0, "V": 1, "X": 1},
                                                 3: {"U": 0, "R": 1, "D": 0, "V": 0, "X": 0}})
                (row,) = st.sessions()
                self.assertEqual((row["total"], row["unripe"], row["ripe"], row["rejected"], row["other"],
                                  row["uncertain"]), (6, 0, 1, 1, 3, 1))
                path = Path(d) / "v.csv"
                self.assertEqual(st.export_csv(sid, path), 6)
                with path.open(encoding="utf-8-sig", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual([(r["route"], r["route_label"], r["color"]) for r in rows[:4]],
                                 [("V", "Vật khác", "other"), ("V", "Vật khác", "other"), ("D", "Không đạt", "other"),
                                  ("V", "Vật khác", "other")])
                self.assertEqual([r["route_label"] for r in rows[4:]], ["Chưa chắc", "Chín"])
            finally:
                st.close()

    def test_sessions_saved_before_group_v_still_load_with_zero_other_objects(self):
        import sqlite3

        def schema_of(path):
            db = sqlite3.connect(path)
            try:
                return db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
            finally:
                db.close()

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.sqlite3"
            # Cơ sở dữ liệu do bản app trước tạo ra: cùng lược đồ, chỉ có bốn nhóm U, R, D, X.
            st = Store(path)
            sid = st.start_session("Lô cũ", "HARDWARE", {})
            for seq, (lane, route) in enumerate(((1, "U"), (1, "D"), (2, "X"), (3, "R")), 1):
                st.add_item(sid, self._item(seq, lane, route, "red"), True)
            empty = st.start_session("Phiên trống", "PREVIEW", {})
            st.close()
            schema = schema_of(path)
            st = Store(path)
            try:
                self.assertEqual(st.stats(sid), {1: {"U": 1, "R": 0, "D": 1, "V": 0, "X": 0},
                                                 2: {"U": 0, "R": 0, "D": 0, "V": 0, "X": 1},
                                                 3: {"U": 0, "R": 1, "D": 0, "V": 0, "X": 0}})
                rows = {row["id"]: row for row in st.sessions()}
                self.assertEqual((rows[sid]["total"], rows[sid]["other"], rows[sid]["rejected"]), (4, 0, 1))
                self.assertEqual((rows[empty]["total"], rows[empty]["other"]), (0, 0))
                self.assertEqual(st.stats(empty), {lane: dict.fromkeys("URDVX", 0) for lane in (1, 2, 3)})
            finally:
                st.close()
            # Mở bằng app mới không đổi lược đồ.
            self.assertEqual(schema_of(path), schema)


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
                if s == "<HELLO:3>":
                    reply = "<READY:COFFEE3>"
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

    def test_other_object_item_reaches_the_board_as_d(self):
        class FakeSerial:
            """ESP32 giả theo giao thức COFFEE3: ACK mọi lệnh, và từ chối (FAULT) nhóm nào ngoài U, D, R, X."""

            def __init__(self, *args, **kw):
                self.rx, self.writes = bytearray(), []

            @property
            def in_waiting(self):
                return len(self.rx)

            def read(self, n):
                out = bytes(self.rx[:n])
                del self.rx[:n]
                return out

            def write(self, p):
                self.writes.append(p)
                s = p.decode().strip()
                reply = {"<HELLO:3>": "<READY:COFFEE3>", "<PING>": "<PONG>"}.get(s, "")
                if s.startswith("<CFG:"):
                    reply = f"<ACK_CFG:{s.split(':')[1]}>"
                elif s.startswith("<ARM:"):
                    reply = f"<ARMED:{s[5:-1]}>"
                elif s.startswith("<ITEM:"):
                    parts = s[1:-1].split(":")
                    reply = f"<ACK_ITEM:{parts[1]}:{parts[2]}>" if parts[4] in "UDRX" else "<FAULT:BAD_ITEM>"
                if reply:
                    self.rx.extend((reply + "\n").encode())
                return len(p)

            def flush(self):
                pass

            def close(self):
                pass

        worker = SerialManager(dict(config.DEFAULTS))
        with patch("serial_manager.serial.Serial", FakeSerial):
            worker.start()
            deadline = time.monotonic() + 5
            while not worker.armed and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(worker.armed)
            for seq, route in enumerate("VDR", 1):
                worker.queue_item({"seq": seq, "lane": 2, "route": route})
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and sum(b.startswith(b"<ITEM:") for b in worker.ser.writes) < 3:
                time.sleep(0.02)
            time.sleep(0.1)   # để lệnh cuối nhận ACK
            self.assertFalse(worker.cancel.is_set())   # không có lỗi nào (ESP32 giả báo FAULT nếu nhận nhóm lạ)
            worker.stop()
            self.assertTrue(worker.wait(2000))
        items = [b.decode().strip() for b in worker.ser.writes if b.startswith(b"<ITEM:")]
        token = worker.token
        self.assertEqual(items, [f"<ITEM:{token}:1:2:D>", f"<ITEM:{token}:2:2:D>", f"<ITEM:{token}:3:2:R>"])

    def test_reject_item_before_arm(self):
        worker = SerialManager(dict(config.DEFAULTS))
        worker.armed = False
        worker.queue_item({"seq": 1, "lane": 1, "route": "U"})
        self.assertTrue(worker.cancel.is_set())
        self.assertFalse(worker.pending)


# Phần nối vào câu của tab Lịch sử khi phiên "khối 2 đánh hết" có lệnh không được xác nhận đã đánh (sau con số).
UNCONFIRMED = ("lệnh không có xác nhận đã đánh (khối bỏ phát, lệnh hết hạn hoặc phiên dừng giữa chừng): "
               "hạt của các lệnh đó có thể đã chạy tới cuối băng.")


class ThreeLaneTests(unittest.TestCase):
    """Máy có 3 làn × 2 khối (làn 4 đã bỏ ngày 23/10/2026): không chỗ nào của app còn tạo ra làn 4."""

    def test_machine_has_three_lanes_and_six_timing_rows(self):
        self.assertEqual(config.NUM_LANES, 3)
        self.assertEqual(len(config.DEFAULTS["timings"]), 6)
        self.assertEqual(config.SENSOR_PINS, (27, 32, 33, 34, 35, 36))
        self.assertEqual(config.MOSFET_PINS, (26, 18, 19, 21, 22, 16))
        self.assertEqual(config.PROTOCOL_VERSION, "COFFEE3")

    def test_no_lane_regions_split_the_picture_into_three_columns_never_a_fourth(self):
        lanes = []
        for x in (5, 99, 101, 199, 201, 295, 299):
            [(track, _)] = LaneTracker().update([((x - 2, 10, x + 2, 14), 0.9)], 300, 50)
            lanes.append(track.lane)
        self.assertEqual(lanes, [1, 1, 2, 2, 3, 3, 3])

    def test_an_item_for_lane_four_is_refused_before_it_reaches_the_board(self):
        self.assertEqual(item_command(7, 1, 3, "R"), "<ITEM:7:1:3:R>")
        for lane in (0, 4):
            with self.assertRaises(ValueError):
                item_command(7, 1, lane, "R")

    def test_old_eight_row_timings_lose_the_rows_of_lane_four(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        import gui

        app = QApplication.instance() or QApplication([])
        old = [[10 + i, 80, 300] for i in range(8)]   # hàng 1..8 của app 4 làn: hàng 4 và 8 là làn 4
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            (data / "settings.json").write_text(json.dumps(dict(config.DEFAULTS, timings=old)), encoding="utf-8")
            with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"):
                window = gui.MainWindow(db_path=data / "t.sqlite3")
                try:
                    self.assertEqual(window.timings.rowCount(), 6)
                    self.assertEqual([window.timings.item(i, 0).text() for i in range(6)],
                                     ["Khối 1 · làn 1", "Khối 1 · làn 2", "Khối 1 · làn 3",
                                      "Khối 2 · làn 1", "Khối 2 · làn 2", "Khối 2 · làn 3"])
                    self.assertEqual([cells[0].value() for cells in window.timing_inputs], [10, 11, 12, 14, 15, 16])
                    self.assertEqual(window.hardware_box.title(), "ESP32: 3 làn × 2 khối")
                    # 3 làn + hàng tổng ở chỗ của làn 4 cũ.
                    self.assertEqual([window.stats_table.verticalHeaderItem(r).text() for r in range(4)],
                                     ["Làn 1", "Làn 2", "Làn 3", "Tổng"])
                    self.assertEqual(window.stats_table.rowCount(), 4)
                finally:
                    window.store.close()

    def test_old_sessions_with_lane_four_still_show_it_in_history(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "t.sqlite3")
            try:
                sid = store.start_session("Máy 4 làn cũ", "PREVIEW", {})
                for seq, lane in enumerate((1, 4, 4), 1):
                    store.add_item(sid, {"seq": seq, "track_id": seq, "captured": now(), "lane": lane, "color": "red",
                                         "route": "R", "confidence": 0.9, "probabilities": [0, 0, 1, 0, 0]})
                stats = store.stats(sid)
                self.assertEqual(list(stats), [1, 2, 3, 4])
                self.assertEqual((stats[1]["R"], stats[4]["R"]), (1, 2))
                self.assertEqual(list(store.stats(store.start_session("Mới", "PREVIEW", {}))), [1, 2, 3])
            finally:
                store.close()


class SortingPlanScreenTests(unittest.TestCase):
    """Chữ trên màn hình của máy ba ngả (kế hoạch 'D', chốt 30/10/2026): ba nhóm chín, chưa chín, không đạt như cũ và cột
    vật khác. Khối 1 đánh chưa chín, khối 2 đánh không đạt (kể cả chưa chắc) và vật khác vào chung một thùng, quả chín
    chạy tới cuối băng. Màn hình có bốn cột theo thứ tự thùng "Chưa chín", "Không đạt" (D + X), "Vật khác", "Chín" và
    cột tổng; dữ liệu đã lưu giữ năm nhóm U, R, D, V, X."""

    # Hạt của một phiên có đủ năm nhóm: làn 1 = 2 U, 1 R, 1 D, 1 X, 1 V; làn 2 = 3 R, 1 X; làn 3 = 1 U, 2 D, 2 X.
    LANES = {1: "UURDXV", 2: "RRRX", 3: "DDXXU"}
    LANE_DETAIL = ("Làn 1: chưa chín 2, không đạt 2, vật khác 1, chín 1 | Làn 2: chưa chín 0, không đạt 1, vật khác 0, "
                   "chín 3 | Làn 3: chưa chín 1, không đạt 4, vật khác 0, chín 0")

    def _open(self, folder, db="t.sqlite3"):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        import gui

        self.app = QApplication.instance() or QApplication([])
        data = Path(folder)
        with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"):
            return gui.MainWindow(db_path=data / db)

    def _fill(self, store, name="Lô A", mode="PREVIEW"):
        sid = store.start_session(name, mode, {})
        seq = 0
        for lane, routes in self.LANES.items():
            for route in routes:
                seq += 1
                self.assertTrue(store.add_item(sid, {
                    "seq": seq, "track_id": seq, "captured": now(), "lane": lane, "color": "red", "route": route,
                    "confidence": 0.9, "probabilities": [0, 0, 1, 0, 0]}))
        return sid

    @staticmethod
    def _headers(table):
        return [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]

    @staticmethod
    def _row(table, r):
        return [table.item(r, c).text() for c in range(table.columnCount())]

    def test_columns_are_unripe_reject_other_ripe_in_belt_order(self):
        import gui

        # Chưa chín | Không đạt (D + X) | Vật khác | Chín | Tổng: thứ tự thùng dọc băng (khối 1; khối 2; cuối băng).
        self.assertEqual(gui.SHOWN_COLUMNS, (("Chưa chín", ("U",)), ("Không đạt", ("D", "X")), ("Vật khác", ("V",)),
                                             ("Chín", ("R",))))
        self.assertEqual(gui.SHOWN_LABELS, ("Chưa chín", "Không đạt", "Vật khác", "Chín"))
        self.assertEqual(gui.shown_counts({"U": 1, "R": 2, "D": 3, "V": 5, "X": 4}), [1, 7, 5, 2, 15])
        self.assertEqual(gui.shown_counts({"U": 5, "R": 0, "D": 0, "V": 0, "X": 0}), [5, 0, 0, 0, 5])
        # Quả AI chưa chắc (X) được đếm vào cột không đạt.
        self.assertEqual(gui.shown_counts({"U": 0, "R": 0, "D": 0, "V": 0, "X": 3}), [0, 3, 0, 0, 3])
        self.assertEqual(gui.shown_counts({"U": 0, "R": 0, "D": 0, "V": 2, "X": 0}), [0, 0, 2, 0, 2])
        self.assertEqual(gui.shown_counts(dict.fromkeys("UDRVX", 0)), [0] * 5)
        # Số đếm của phiên cũ, trước khi có nhóm V: vật khác = 0.
        self.assertEqual(gui.shown_counts({"U": 1, "R": 2, "D": 3, "X": 4}), [1, 7, 0, 2, 10])

    def test_live_table_and_summary_show_the_five_groups(self):
        from PyQt6.QtWidgets import QLabel

        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                window.session_id = self._fill(window.store)
                window._update_stats()
                # Bốn cột theo thứ tự thùng dọc băng + tổng: khối 1 (chưa chín), khối 2 (không đạt, vật khác), cuối
                # băng (chín). Không đạt = D + X.
                self.assertEqual(self._headers(window.stats_table), ["Chưa chín", "Không đạt", "Vật khác", "Chín", "Tổng"])
                self.assertEqual([self._row(window.stats_table, r) for r in range(3)],
                                 [["2", "2", "1", "1", "6"], ["0", "1", "0", "3", "4"], ["1", "4", "0", "0", "5"]])
                # Hàng tổng: cộng từng cột của ba làn, in đậm.
                self.assertEqual(self._row(window.stats_table, 3), ["3", "7", "1", "4", "15"])
                self.assertTrue(window.stats_table.item(3, 0).font().bold())
                # 15 hạt: 3 chưa chín, 7 không đạt (3 D + 4 X), 1 vật khác, 4 chín.
                self.assertEqual(window.summary.text(),
                                 "Tổng: 15\nChưa chín: 3 (20.0%)\nKhông đạt: 7 (46.7%)\nVật khác: 1 (6.7%)\n"
                                 "Chín: 4 (26.7%)")
                texts = [label.text() for label in window.findChildren(QLabel)]
                self.assertIn("KHỐI 1: CHƯA CHÍN → KHỐI 2: KHÔNG ĐẠT + VẬT KHÁC → CUỐI BĂNG: CHÍN", texts)
                self.assertEqual(window.plan_title.text(), "KHỐI 1: CHƯA CHÍN → KHỐI 2: KHÔNG ĐẠT + VẬT KHÁC → CUỐI BĂNG: CHÍN")
                notes = [t for t in texts if t.startswith("Đếm theo AI tại vạch camera.")]
                self.assertEqual(len(notes), 1)
                # MỘT ghi chú ngắn: các nhóm là gì (lời chủ máy), quả chín đi đâu, và bảng đếm, file CSV giữ gì.
                self.assertIn("Chín = quả đỏ tươi đến đỏ sẫm; chưa chín = quả xanh đến vàng; không đạt = mọi quả còn "
                              "lại (nâu, đen/khô, hư) và quả AI chưa chắc; vật khác = vật không phải quả cà phê. Quả chín "
                              "không bị đánh, chạy tới cuối băng. Khối 2 đánh không đạt và vật khác vào chung một thùng; "
                              "bảng đếm tách riêng cột vật khác.", notes[0])
                self.assertIn("Cột “Vật khác” chỉ có số khi classifier có nhóm vật khác (classifier 4 nhóm).", notes[0])
                # Lời cảnh báo bàn tay nằm ngay trên tab Giám sát (dòng riêng), không chỉ ở cuối tab Cấu hình.
                self.assertIn("\nKHÔNG đưa tay vào băng khi phiên đang chạy: vật đi qua cảm biến khối 2 mà không có lệnh "
                              "của AI cũng bị đánh; ở khối 1 nó có thể lấy lệnh của một hạt chưa chín đang chờ.", notes[0])
                self.assertIs(window.plan_note.parentWidget(), window.plan_title.parentWidget())
                self.assertEqual(notes[0], window.plan_note.text())
                # Không màn hình nào còn chữ của kế hoạch 'T' (khối 2 đánh hết, "hạt chín" gộp mọi hạt không xanh)
                # hay chữ "hạt loại" cũ.
                shown = "\n".join(texts + self._headers(window.stats_table) + self._headers(window.history)
                                  + [window.hardware_box.title(), window.summary.text()])
                for old in ("Hạt chín¹", "Xanh/vàng", "XANH/VÀNG", "đánh hết", "MỌI thứ", "Hạt loại", "hạt loại",
                            "HẠT LOẠI", "¹", "KHÔ +", "LỖI →", "Khô:", "Lỗi:", "Lỗi\n"):
                    self.assertNotIn(old, shown)
                # Hộp cấu hình ESP32 chỉ có chân và thời gian: không nói kế hoạch.
                self.assertEqual(window.hardware_box.title(), "ESP32: 3 làn × 2 khối")
                tips = [t for t in texts if t.startswith("CHỜ tính từ lúc cảm biến")]
                self.assertEqual(len(tips), 1)
                self.assertIn("Khối 1 đánh quả chưa chín (xanh đến vàng). Khối 2 đánh quả không đạt (nâu, đen/khô, hư, "
                              "quả AI chưa chắc), vật khác (không phải quả cà phê) và mọi vật đi qua cảm biến của nó mà "
                              "không có lệnh, kể cả bàn tay", tips[0])
                self.assertIn("Quả chín (đỏ tươi đến đỏ sẫm) chạy tới cuối băng.", tips[0])
                # Phiên chưa có hạt nào: bảng và dòng tổng không lỗi chia cho 0.
                window.session_id = window.store.start_session("Trống", "PREVIEW", {})
                window._update_stats()
                self.assertEqual(window.summary.text(),
                                 "Tổng: 0\nChưa chín: 0 (0%)\nKhông đạt: 0 (0%)\nVật khác: 0 (0%)\nChín: 0 (0%)")
                self.assertEqual(self._row(window.stats_table, 0), ["0"] * 5)
                self.assertEqual(self._row(window.stats_table, 3), ["0"] * 5)
            finally:
                window.session_id = None
                window.store.close()

    def test_history_table_detail_and_note_use_the_same_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                sid = self._fill(window.store, "Lô A", "HARDWARE")
                window.store.end_session(sid, "STOPPED")
                window.refresh_history()
                self.assertEqual(self._headers(window.history),
                                 ["ID", "Tên phiên", "Bắt đầu", "Chế độ", "Chưa chín", "Không đạt", "Vật khác", "Chín",
                                  "Tổng", "Trạng thái"])
                row = self._row(window.history, 0)
                self.assertEqual(row[:2] + row[3:], [str(sid), "Lô A", "Chạy máy", "3", "7", "1", "4", "15", "Đã dừng"])
                window.history.selectRow(0)
                self.assertEqual(window.detail.text(), self.LANE_DETAIL)
                # Một ghi chú ngắn trên màn hình nói các nhóm là gì, ở thùng nào, và file CSV giữ gì.
                note = window.history_note.text()
                self.assertTrue(note.startswith("Chưa chín = quả xanh đến vàng (khối 1); không đạt = quả nâu, đen/khô, "
                                                "hư và quả AI chưa chắc, vật khác = vật không phải quả cà phê (cả hai ở "
                                                "khối 2); chín = quả đỏ tươi đến đỏ sẫm (cuối băng)."))
                self.assertIn("U = chưa chín, R = chín, D = không đạt, X = chưa chắc, V = vật khác", note)
                for old in ("Hạt loại", "hạt loại", "D = khô,", "X = lỗi", "khô 1", "lỗi 1"):
                    self.assertNotIn(old, note + window.detail.text())
                # Dữ liệu đã lưu: năm nhóm riêng; file CSV giữ các cột cũ đúng chỗ và thêm tên nhóm ở cuối.
                self.assertEqual({lane: row for lane, row in window.store.stats(sid).items()},
                                 {1: {"U": 2, "D": 1, "R": 1, "V": 1, "X": 1}, 2: {"U": 0, "D": 0, "R": 3, "V": 0, "X": 1},
                                  3: {"U": 1, "D": 2, "R": 0, "V": 0, "X": 2}})
                path = Path(folder) / "out.csv"
                self.assertEqual(window.store.export_csv(sid, path), 15)
                with path.open(encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    exported = list(reader)
                self.assertEqual(reader.fieldnames, ["name", "started", "session_id", "seq", "captured", "track_id", "lane",
                                                     "color", "route", "confidence", "delivery", "probabilities",
                                                     "route_label"])
                self.assertEqual("".join(r["route"] for r in exported), "UURDXVRRRXDDXXU")
                self.assertEqual([r["route_label"] for r in exported[:6]],
                                 ["Chưa chín", "Chưa chín", "Chín", "Không đạt", "Chưa chắc", "Vật khác"])
            finally:
                window.store.close()

    def test_sessions_stored_before_block2_hit_everything_still_open_with_sensible_numbers(self):
        import sqlite3

        # Cơ sở dữ liệu do các bản app trước tạo ra (cùng lược đồ). Phiên 7: kế hoạch 'D' - hạt nâu/đen và hạt chưa
        # chắc được khối 2 đánh (block2_ACT), hạt đỏ đi qua khối 2 (block2_PASS). Phiên 8: kế hoạch 'R' - khối 2 chỉ
        # đánh hạt đỏ, hạt nâu/đen và chưa chắc đi qua.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
            CREATE TABLE sessions(id INTEGER PRIMARY KEY,name TEXT NOT NULL,started TEXT NOT NULL,ended TEXT,mode TEXT NOT NULL,status TEXT NOT NULL,settings TEXT NOT NULL);
            CREATE TABLE items(session_id INTEGER NOT NULL REFERENCES sessions(id),seq INTEGER NOT NULL,captured TEXT NOT NULL,track_id INTEGER NOT NULL,lane INTEGER NOT NULL,color TEXT NOT NULL,route TEXT NOT NULL,confidence REAL NOT NULL,probabilities TEXT NOT NULL,delivery TEXT NOT NULL DEFAULT 'preview',UNIQUE(session_id,seq),UNIQUE(session_id,track_id));
            CREATE TABLE hardware_events(id INTEGER PRIMARY KEY,session_id INTEGER REFERENCES sessions(id),recorded TEXT NOT NULL,message TEXT NOT NULL);
            INSERT INTO sessions VALUES(7,'Lô cũ','2026-10-08T09:00:00.000+07:00','2026-10-08T09:05:00.000+07:00','HARDWARE','STOPPED','{}');
            INSERT INTO sessions VALUES(8,'Lô sáng nay','2026-10-09T09:00:00.000+07:00','2026-10-09T09:05:00.000+07:00','HARDWARE','STOPPED','{}');
            """)
            old = [(1, 1, "green", "U", "block1_ACT"), (2, 1, "brown", "D", "block2_ACT"), (3, 1, "red", "R", "block2_PASS"),
                   (4, 2, "red", "X", "block2_ACT"), (5, 2, "red", "R", "block2_PASS"), (6, 3, "black", "D", "unconfirmed")]
            ripe_only = [(1, 1, "green", "U", "block1_ACT"), (2, 1, "red", "R", "block2_ACT"), (3, 2, "brown", "D", "block2_PASS"),
                         (4, 2, "red", "X", "block2_PASS"), (5, 3, "red", "R", "block2_ACT")]
            for sid, items in ((7, old), (8, ripe_only)):
                db.executemany(
                    "INSERT INTO items VALUES(?,?,'2026-10-08T09:01:00.000+07:00',?,?,?,?,0.9,'[0, 0, 1, 0, 0]',?)",
                    [(sid, seq, seq, lane, color, route, delivery) for seq, lane, color, route, delivery in items])
            db.commit()
            db.close()
            window = self._open(folder, "old.sqlite3")
            try:
                self.assertEqual(window.history.rowCount(), 2)
                # Phiên 7, 6 hạt: 1 chưa chín, 3 không đạt (2 nâu/đen + 1 chưa chắc), 0 vật khác (phiên cũ chưa có
                # nhóm V), 2 chín. Phiên 8, 5 hạt: 1, 2, 0 và 2.
                self.assertEqual(self._row(window.history, 0),
                                 ["8", "Lô sáng nay", "2026-10-09T09:00:00.000+07:00", "Chạy máy", "1", "2", "0", "2", "5",
                                  "Đã dừng"])
                self.assertEqual(self._row(window.history, 1),
                                 ["7", "Lô cũ", "2026-10-08T09:00:00.000+07:00", "Chạy máy", "1", "3", "0", "2", "6",
                                  "Đã dừng"])
                # Chi tiết nói rõ khối 2 đã đánh gì: kế hoạch 'D' (hạt chín đi qua) hay 'R' (hạt khô, lỗi đi qua).
                window.history.selectRow(1)
                self.assertEqual(window.detail.text(),
                                 "Làn 1: chưa chín 1, không đạt 1, vật khác 0, chín 1 | Làn 2: chưa chín 0, không đạt 1, "
                                 "vật khác 0, chín 1 | Làn 3: chưa chín 0, không đạt 1, vật khác 0, chín 0\n"
                                 "Phiên này chạy kế hoạch D: khối 2 đã đánh 2 hạt (không đạt, vật khác, chưa chín sót ở "
                                 "khối 1); 2 hạt chín chạy tới cuối băng.")
                window.history.selectRow(0)
                self.assertEqual(window.detail.text(),
                                 "Làn 1: chưa chín 1, không đạt 0, vật khác 0, chín 1 | Làn 2: chưa chín 0, không đạt 2, "
                                 "vật khác 0, chín 0 | Làn 3: chưa chín 0, không đạt 0, vật khác 0, chín 1\n"
                                 "Phiên này chạy kế hoạch R: khối 2 CHỈ đánh hạt chín (2 hạt); "
                                 "2 hạt không đạt hoặc vật khác chạy tới cuối băng.")
                # Ghi chú trên màn hình nói rõ số đếm là theo nhóm AI, và phiên chạy kế hoạch khác thì khác ở đâu.
                self.assertIn("phiên chạy bằng firmware kế hoạch khác (T, R)", window.history_note.text())
                # Mở lại không sửa gì trong dữ liệu cũ: nhóm và trạng thái lệnh còn nguyên.
                stored = [tuple(r) for r in window.store.db.execute(
                    "SELECT seq,lane,color,route,delivery FROM items WHERE session_id=7 ORDER BY seq")]
                self.assertEqual(stored, old)
                self.assertEqual([s["status"] for s in window.store.sessions()], ["STOPPED", "STOPPED"])
                out = Path(folder) / "old.csv"
                self.assertEqual(window.store.export_csv(7, out), 6)
                with out.open(encoding="utf-8-sig", newline="") as f:
                    self.assertEqual([(r["route"], r["delivery"]) for r in csv.DictReader(f)],
                                     [(route, delivery) for _, _, _, route, delivery in old])
            finally:
                window.store.close()

    def test_ready_line_in_the_log_names_where_each_group_leaves_the_belt(self):
        import video_thread

        class Camera:
            backend = "giả"

            def __init__(self, source, cancel):
                self.cancel = cancel

            def start(self):
                pass

            def take(self, after, timeout):
                if after:
                    self.cancel.set()
                    return None
                return 1, np.zeros((100, 400, 3), np.uint8), 100.0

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
        logged = []
        worker.log_signal.connect(logged.append)
        with patch.object(video_thread, "LatestCamera", Camera), patch.object(video_thread, "CoffeeAI", FakeAI):
            worker.run()
        ready = [line for line in logged if line.startswith("AI sẵn sàng")]
        self.assertEqual(ready, ["AI sẵn sàng: chưa chín → khối 1; không đạt + vật khác → khối 2; chín → cuối băng."])


class BoardPlanCheckTests(unittest.TestCase):
    """Chữ trên màn hình viết theo kế hoạch 'D' (khối 2 đánh không đạt và vật khác, hạt chín chạy tới cuối băng). Bo
    ESP32 có thể vẫn chạy kế hoạch khác (chưa nạp lại firmware, SORT_PLAN = 'T' hoặc 'R'). App phải tự nhận ra và nói
    bằng chữ bo đó đang làm gì; chỉ báo, không dừng phiên."""

    _open = SortingPlanScreenTests._open
    _fill = SortingPlanScreenTests._fill
    LANES = SortingPlanScreenTests.LANES
    LANE_DETAIL = SortingPlanScreenTests.LANE_DETAIL
    T_BOOT = "<INFO:3LAN:A:KHOI2_DANH_TAT_CA:go H de xem lenh thu tay>"
    T_ARM = "<INFO:3LAN:A:KHOI2_DANH_TAT_CA>"
    R_BOOT = "<INFO:3LAN:A:KHOI2_DANH_CHIN:go H de xem lenh thu tay>"
    R_ARM = "<INFO:3LAN:A:KHOI2_DANH_CHIN>"
    D_BOOT = "<INFO:3LAN:A:KHOI2_DANH_LOAI:go H de xem lenh thu tay>"
    D_ARM = "<INFO:3LAN:A:KHOI2_DANH_LOAI>"
    NO_PLAN_BOOT = "<INFO:3LAN:A:go H de xem lenh thu tay>"       # firmware 3 làn trước 09/10/2026: không ghi kế hoạch
    TITLES = {
        "T": "ESP32 CHẠY KẾ HOẠCH T:  KHỐI 2 ĐÁNH HẾT  →  QUẢ CHÍN RƠI CHUNG THÙNG VỚI KHÔNG ĐẠT, VẬT KHÁC",
        "R": "ESP32 CHẠY KẾ HOẠCH R:  KHỐI 2 CHỈ ĐÁNH QUẢ CHÍN  →  KHÔNG ĐẠT VÀ VẬT KHÁC CHẠY TỚI CUỐI BĂNG",
    }
    WARNINGS = {"T": "CẢNH BÁO: ESP32 đang chạy KẾ HOẠCH T ", "R": "CẢNH BÁO: ESP32 đang chạy KẾ HOẠCH R "}
    NOTES = {
        "T": "ESP32 ĐANG CHẠY KẾ HOẠCH T: khối 2 đánh mọi hạt tới cảm biến của nó, kể cả hạt chín; cuối băng không có "
             "hạt nào.",
        "R": "ESP32 ĐANG CHẠY KẾ HOẠCH R: khối 2 chỉ đánh hạt chín; không đạt và vật khác chạy tới cuối băng.",
    }
    CONFIRMED = "ESP32 chạy kế hoạch D: KHỐI 2 ĐÁNH KHÔNG ĐẠT + VẬT KHÁC, khớp với màn hình ({why})."
    D_NOTE = "Khối 2 đánh không đạt và vật khác vào chung một thùng; bảng đếm tách riêng cột vật khác."
    # Dòng app ghi MỘT lần khi bo không in <INFO:3LAN:...> ngay sau <ARMED:...> (firmware cũ không reset, firmware 4 làn).
    UNNAMED = "CHÚ Ý: ESP32 không tự báo kế hoạch (không có dòng <INFO:3LAN:...> ngay sau <ARMED:...>)"

    @staticmethod
    def _log(window):
        return window.log_view.toPlainText().splitlines()

    def _session(self, window):
        window.session_id = self._fill(window.store, "Lô máy", "HARDWARE")
        return window.session_id

    def _seq(self, window, route):
        return window.store.db.execute(
            "SELECT MIN(seq) FROM items WHERE session_id=? AND route=?", (window.session_id, route)).fetchone()[0]

    def test_info_line_of_the_firmware_tells_the_plan(self):
        import gui

        self.assertEqual(gui.board_plan_from_info(self.T_BOOT), "T")
        self.assertEqual(gui.board_plan_from_info(self.T_ARM), "T")           # dòng in sau mỗi lần ARM
        self.assertEqual(gui.board_plan_from_info("<INFO:3LAN:B:KHOI2_DANH_TAT_CA>"), "T")
        self.assertEqual(gui.board_plan_from_info(self.R_BOOT), "R")          # SORT_PLAN = 'R'
        self.assertEqual(gui.board_plan_from_info(self.R_ARM), "R")
        self.assertEqual(gui.board_plan_from_info("<INFO:3LAN:B:KHOI2_DANH_CHIN>"), "R")
        self.assertEqual(gui.board_plan_from_info(self.D_BOOT), "D")          # SORT_PLAN = 'D'
        self.assertEqual(gui.board_plan_from_info("<INFO:3LAN:A:KHOI2_DANH_LOAI>"), "D")
        self.assertEqual(gui.board_plan_from_info(self.NO_PLAN_BOOT), "D")    # firmware không ghi kế hoạch = kế hoạch cũ
        for other in ("<INFO:HAT_DI:K1:min=2900:max=3100:n=4>", "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:KHOI2_DANH_TAT_CA>",
                      "<READY:COFFEE3>", "<ARMED:5>",
                      "KE HOACH T: khoi 1 danh hat XANH | khoi 2 danh TAT CA (KHOI2_DANH_TAT_CA) | cuoi bang TRONG", ""):
            self.assertIsNone(gui.board_plan_from_info(other), other)

    def test_only_a_block2_pass_report_tells_that_the_board_runs_another_plan(self):
        import gui

        # Kế hoạch 'T': khối 2 hẹn phát (WAIT / ACT / SKIP) cho mọi lệnh và không bao giờ PASS. Vậy chỉ dòng PASS của
        # khối 2 mới nói được bo chạy kế hoạch nào: hạt chín đi qua = 'D' (màn hình); khô, lỗi đi qua = 'R'. Vật khác
        # (V) được gửi xuống bo thành D, nên V đi qua cũng là 'R'.
        expected = {
            ("R", "PASS"): "D", ("D", "PASS"): "R", ("X", "PASS"): "R", ("V", "PASS"): "R", ("U", "PASS"): None,
            ("R", "WAIT"): None, ("R", "ACT"): None, ("R", "SKIP"): None,
            ("D", "WAIT"): None, ("D", "ACT"): None, ("D", "SKIP"): None,
            ("V", "WAIT"): None, ("V", "ACT"): None, ("V", "SKIP"): None,
            ("X", "WAIT"): None, ("X", "ACT"): None, ("X", "SKIP"): None,
            ("U", "WAIT"): None, ("U", "ACT"): None, ("U", "SKIP"): None,
        }
        for (route, action), plan in expected.items():
            self.assertEqual(gui.board_plan_from_event(route, "block2_" + action), plan, (route, action))
        for route in "URDVX":
            for silent in ("block1_PASS", "block1_WAIT", "block1_ACT", "block1_SKIP", "block1_EXPIRED",
                           "block2_EXPIRED", "accepted", "pending", "preview", "unconfirmed"):
                self.assertIsNone(gui.board_plan_from_event(route, silent), (route, silent))

    def test_board_on_another_plan_turns_title_and_footnote_into_a_warning_without_stopping(self):
        import gui

        # (dòng của bo, kế hoạch): SORT_PLAN = 'T', SORT_PLAN = 'R' (lúc khởi động / sau ARM)
        for line, plan in ((self.T_BOOT, "T"), (self.T_ARM, "T"), (self.R_BOOT, "R"), (self.R_ARM, "R")):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as folder:
                window = self._open(folder)
                try:
                    sid = self._session(window)
                    window.on_response("<READY:COFFEE3>")
                    self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
                    window.on_response(line)
                    self.assertEqual(window.board_plan, plan)
                    # Tiêu đề đỏ nói bằng chữ bo đó đang làm gì.
                    self.assertEqual(window.plan_title.text(), self.TITLES[plan])
                    self.assertEqual(gui.OTHER_PLAN_TITLE[plan], self.TITLES[plan])
                    self.assertIn("background:#bb3333", window.plan_title.styleSheet())
                    note = window.plan_note.text()
                    self.assertIn(self.NOTES[plan], note)
                    self.assertNotIn("Quả chín không bị đánh", note)   # câu của kế hoạch 'D' không đúng với bo này
                    self.assertTrue(note.startswith("Đếm theo AI tại vạch camera."))
                    self.assertIn("Làm trống băng trước khi chạy lại", note)
                    log = self._log(window)
                    # Dòng của ESP32 vẫn hiện nguyên văn, ngay sau đó là MỘT dòng cảnh báo bằng chữ.
                    self.assertEqual(log[1], line)
                    self.assertTrue(log[2].startswith(self.WARNINGS[plan] + "(ESP32 tự báo)"), log[2])
                    self.assertIn("chạy tới cuối băng", log[2])
                    self.assertIn("nạp firmware 3 làn mới (SORT_PLAN = 'D')", log[2])
                    if plan == "T":
                        # Điều quan trọng với bo kế hoạch 'T': hạt chín KHÔNG tới cuối băng mà rơi vào thùng khối 2.
                        self.assertIn("kể cả hạt chín", note)
                        self.assertIn("quả chín rơi chung thùng với không đạt và vật khác", log[2])
                    window.on_response(line)
                    window.on_delivery(self._seq(window, "D"), "block2_ACT")
                    window.on_delivery(self._seq(window, "R"), "block2_PASS")
                    self.assertEqual(sum(l.startswith("CẢNH BÁO") for l in self._log(window)), 1)
                    self.assertEqual(window.board_plan, plan)
                    # Chỉ báo: phiên không bị dừng, dòng của ESP32 vẫn được lưu, trạng thái lệnh vẫn được ghi.
                    self.assertFalse(window.stopping)
                    self.assertEqual(window.session_id, sid)
                    self.assertFalse(any(l.startswith("LỖI") for l in self._log(window)))
                    stored = [r[0] for r in window.store.db.execute(
                        "SELECT message FROM hardware_events WHERE session_id=? ORDER BY id", (sid,))]
                    self.assertEqual(stored, ["<READY:COFFEE3>", line, line])
                    self.assertEqual(window.store.db.execute(
                        "SELECT delivery FROM items WHERE session_id=? AND seq=?", (sid, self._seq(window, "D"))).fetchone()[0],
                        "block2_ACT")
                finally:
                    window.session_id = None
                    window.store.close()

    def test_board_on_plan_d_is_confirmed_once_and_the_screen_stays_as_it_is(self):
        import gui

        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                self._session(window)
                window.on_response(self.D_BOOT)
                window.on_response("<ARMED:77>")
                window.on_response(self.D_ARM)   # in lại sau ARM: không báo lần hai
                warning = "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:hat loai co the lot vao thung hat chin o cuoi bang>"
                window.on_response(warning)
                # Phản hồi của kế hoạch 'D': hạt chín đi qua khối 2, khô / vật khác / lỗi / xanh sót bị đánh. Không phản
                # hồi nào làm màn hình đổi ý.
                for route, status in (("R", "block2_PASS"), ("D", "block2_ACT"), ("V", "block2_ACT"), ("X", "block2_SKIP"),
                                      ("U", "block2_ACT")):
                    window.on_delivery(self._seq(window, route), status)
                log = self._log(window)
                self.assertEqual(log, [
                    self.D_BOOT, self.CONFIRMED.format(why="ESP32 tự báo"), "<ARMED:77>", self.D_ARM, warning])
                self.assertEqual(window.plan_title.text(), "KHỐI 1: CHƯA CHÍN → KHỐI 2: KHÔNG ĐẠT + VẬT KHÁC → CUỐI BĂNG: CHÍN")
                self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
                self.assertNotIn("background", window.plan_title.styleSheet())
                self.assertIn(self.D_NOTE, window.plan_note.text())
                self.assertEqual(window.board_plan, "D")
            finally:
                window.session_id = None
                window.store.close()

    def test_board_that_prints_no_info_line_is_recognised_from_its_first_block2_pass_report(self):
        import gui

        # Bo không reset khi mở cổng, hoặc firmware 4 làn: không có dòng INFO nào. (nhóm, phản hồi khối 2) -> kế hoạch;
        # None = phản hồi đó không nói được kế hoạch (khối 2 hẹn phát), màn hình giữ nguyên và không ghi gì. 'D' = khớp
        # màn hình: một dòng xác nhận, tiêu đề giữ nguyên.
        # Vật khác (V) đi xuống bo thành D: khối 2 cho nó đi qua cũng là kế hoạch 'R', và dòng nhật ký nói rõ điều đó.
        cases = [("R", "block2_PASS", "D"), ("D", "block2_PASS", "R"), ("X", "block2_PASS", "R"), ("V", "block2_PASS", "R"),
                 ("D", "block2_WAIT", None), ("X", "block2_ACT", None), ("U", "block2_SKIP", None),
                 ("V", "block2_ACT", None), ("R", "block2_WAIT", None), ("R", "block2_ACT", None)]
        for route, status, plan in cases:
            with self.subTest(route=route, status=status), tempfile.TemporaryDirectory() as folder:
                window = self._open(folder)
                try:
                    self._session(window)
                    seq = self._seq(window, route)
                    for early in ("accepted", "block1_PASS", "block2_EXPIRED"):   # chưa nói gì về kế hoạch
                        window.on_delivery(seq, early)
                    window.on_delivery(999, "block2_PASS")                      # seq không có trong phiên: bỏ qua
                    self.assertIsNone(window.board_plan)
                    self.assertEqual(self._log(window), [])
                    window.on_delivery(seq, status)
                    self.assertEqual(window.board_plan, plan)
                    log = self._log(window)
                    named = "V (gửi xuống ESP32 là D)" if route == "V" else route
                    why = f"khối 2 trả lời {status[7:]} cho lệnh nhóm {named}"
                    if plan in (None, "D"):
                        self.assertEqual(log, [] if plan is None else [self.CONFIRMED.format(why=why)])
                        self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
                        self.assertEqual(window.plan_title.styleSheet(), gui.PLAN_TITLE_STYLE)
                    else:
                        self.assertEqual(len(log), 1)
                        why = f"({why})"
                        self.assertTrue(log[0].startswith(self.WARNINGS[plan] + why), log[0])
                        self.assertEqual(window.plan_title.text(), self.TITLES[plan])
                        self.assertIn("background:#bb3333", window.plan_title.styleSheet())
                    self.assertEqual(window.store.db.execute(
                        "SELECT delivery FROM items WHERE session_id=? AND seq=?", (window.session_id, seq)).fetchone()[0],
                        status)
                    self.assertFalse(window.stopping)
                finally:
                    window.session_id = None
                    window.store.close()

    def test_board_that_names_no_plan_after_armed_gets_one_log_line(self):
        import gui

        # Firmware 3 làn từ 09/10/2026 in <INFO:3LAN:...> ngay sau <ARMED:...>. Bo mang firmware cũ hơn mà không reset
        # khi mở cổng (hoặc firmware 4 làn) không in gì: trước đây nhật ký im lặng và tiêu đề vẫn xanh cho tới khi
        # hạt đỏ đầu tiên đi qua khối 2. Nay có MỘT dòng nói rõ, ngay sau ARMED; phiên không bị dừng.
        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                sid = self._session(window)
                self.assertIsNone(window.plan_line)
                window.on_response("<READY:COFFEE3>")
                window.on_response("<PONG>")
                window.on_response("<ACK_CFG:8>")
                self.assertEqual(self._log(window), ["<READY:COFFEE3>"])       # chưa ARMED: chưa nói gì
                window.on_response("<ARMED:77>")
                self.assertEqual(self._log(window), ["<READY:COFFEE3>", "<ARMED:77>"])
                window.on_response("<PONG>")                                    # dòng kế tiếp không phải <INFO:3LAN:...>
                log = self._log(window)
                self.assertEqual(len(log), 3)
                self.assertEqual(log[2], gui.PLAN_UNNAMED_LOG)
                self.assertTrue(log[2].startswith(self.UNNAMED), log[2])
                self.assertIn("bo này mang firmware cũ hơn bản 09/10/2026", log[2])
                self.assertIn("nạp firmware 3 làn mới (SORT_PLAN = 'D')", log[2])
                # Một lần mỗi phiên, kể cả khi ARMED tới lần nữa (app gửi lại ARM) và các dòng khác theo sau.
                for line in ("<ACK_ITEM:77:1>", "<ARMED:77>", "<PONG>", "<EVENT:77:1:1:PASS>", "<NOTE:NOITEM:2:1:1>"):
                    window.on_response(line)
                self.assertEqual(sum(l.startswith("CHÚ Ý") for l in self._log(window)), 1)
                # Chưa biết kế hoạch: tiêu đề giữ nguyên, không dừng phiên, không báo lỗi.
                self.assertIsNone(window.board_plan)
                self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
                self.assertEqual(window.plan_title.styleSheet(), gui.PLAN_TITLE_STYLE)
                self.assertFalse(window.stopping)
                self.assertEqual(window.session_id, sid)
                self.assertFalse(any(l.startswith("LỖI") for l in self._log(window)))
                # Hạt đỏ đầu tiên đi qua khối 2 cho biết bo chạy kế hoạch 'D': khớp màn hình, tiêu đề giữ nguyên.
                window.on_delivery(self._seq(window, "R"), "block2_PASS")
                self.assertEqual(window.board_plan, "D")
                self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
            finally:
                window.session_id = None
                window.store.close()
        # Bo tự báo kế hoạch thì không có dòng đó: (các dòng trước ARMED, dòng ngay sau ARMED, kế hoạch).
        for before, after, plan in (((), self.T_ARM, "T"),                       # bản mới, bo không reset
                                    ((self.T_BOOT,), self.T_ARM, "T"),           # bản mới, bo reset khi mở cổng
                                    ((), self.R_ARM, "R"),                       # bản hôm 09/10
                                    ((self.NO_PLAN_BOOT,), "<PONG>", "D"),       # bản cũ hơn, bo reset: đã cảnh báo đỏ
                                    ((self.D_BOOT,), "<INFO:3LAN:A:KHOI2_DANH_LOAI>", "D")):
            with self.subTest(before=before, after=after), tempfile.TemporaryDirectory() as folder:
                window = self._open(folder)
                try:
                    self._session(window)
                    for line in ("<READY:COFFEE3>",) + before + ("<ARMED:77>", after, "<PONG>", "<ACK_ITEM:77:1>"):
                        window.on_response(line)
                    self.assertEqual(window.board_plan, plan)
                    self.assertFalse(any(l.startswith("CHÚ Ý") for l in self._log(window)), self._log(window))
                finally:
                    window.session_id = None
                    window.store.close()

    def test_next_start_puts_the_normal_title_back(self):
        import gui
        from PyQt6.QtCore import QObject, pyqtSignal

        class FakeVideo(QObject):
            frame_ready_signal = pyqtSignal(object)
            item_signal = pyqtSignal(dict)
            log_signal = pyqtSignal(str)
            fatal_signal = pyqtSignal(str)
            camera_status_signal = pyqtSignal(bool)
            finished = pyqtSignal()
            fps_signal = pyqtSignal(float)
            ready_signal = pyqtSignal()
            live = None

            def __init__(self, settings):
                super().__init__()

            def start(self):
                pass

            def stop(self):
                pass

            def isRunning(self):
                return False

            def preview_frame(self, after):
                return None

        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            window = self._open(folder)
            try:
                self._session(window)
                window.on_response("<ARMED:77>")
                window.on_response(self.R_ARM)
                self.assertEqual(window.plan_title.text(), self.TITLES["R"])
                self.assertEqual(window.plan_line, "done")
                # Cảnh báo ở nguyên sau khi phiên kết thúc, cho tới lần BẮT ĐẦU sau.
                window.stopping = True
                window._finish_stop()
                self.assertIsNone(window.session_id)
                self.assertEqual(window.plan_title.text(), self.TITLES["R"])
                model = data / "model.onnx"
                model.write_bytes(b"x")
                window.detector.setText(str(model))
                window.classifier.setText(str(model))
                window.camera.setText("0")
                window.preview.setChecked(True)
                with patch.object(config, "DATA_DIR", data), patch.object(config, "SETTINGS_PATH", data / "settings.json"), \
                        patch.object(gui, "VideoAIThread", FakeVideo):
                    window.start_system()
                self.assertIsNotNone(window.session_id)
                self.assertIsNone(window.board_plan)
                self.assertIsNone(window.plan_line)      # phiên mới lại chờ dòng <INFO:3LAN:...> sau ARMED
                self.assertEqual(window.plan_title.text(), gui.PLAN_TITLE)
                self.assertEqual(window.plan_title.styleSheet(), gui.PLAN_TITLE_STYLE)
                self.assertIn(self.D_NOTE, window.plan_note.text())
                window._stop("STOPPED")
                window._finish_stop()
                self.assertIsNone(window.session_id)
            finally:
                window.session_id = None
                window.view_timer.stop()
                window.store.close()

    def test_history_detail_says_what_block2_did_in_that_session(self):
        import gui

        self.assertEqual(gui.session_plan_text([]), "")
        self.assertEqual(gui.session_plan_text([("R", "preview", 5), ("D", "unconfirmed", 2), ("U", "block1_ACT", 3)]), "")
        # Khối 2 đánh hết (kế hoạch 'T'): mọi nhóm đều có phát ở khối 2, kể cả hạt chín; không nhóm nào đi qua.
        t_plan = "Phiên này chạy kế hoạch T: khối 2 đã đánh {} hạt, kể cả {} hạt chín; không hạt nào được cho đi qua khối 2."
        self.assertEqual(gui.session_plan_text([("R", "block2_ACT", 6), ("D", "block2_ACT", 7), ("X", "block2_ACT", 9),
                                                ("U", "block2_ACT", 1), ("U", "block1_ACT", 5)]),
                         t_plan.format(23, 6))
        # Khối 2 chỉ đánh khô / vật khác / lỗi và chưa có hạt chín nào tới đó: không nói được kế hoạch nào.
        self.assertEqual(gui.session_plan_text([("D", "block2_ACT", 3), ("X", "block2_ACT", 2), ("U", "block1_ACT", 5)]),
                         "Khối 2 đã đánh 5 hạt; không hạt nào được cho đi qua khối 2.")
        self.assertEqual(gui.session_plan_text([("D", "block2_ACT", 3), ("V", "block2_ACT", 4), ("X", "block2_ACT", 2)]),
                         "Khối 2 đã đánh 9 hạt; không hạt nào được cho đi qua khối 2.")
        # "Không hạt nào được cho đi qua" không có nghĩa là không hạt nào tới cuối băng: lệnh không có xác nhận đã
        # đánh (khối 2 bỏ phát vì solenoid bận, lệnh hết hạn, phiên dừng giữa chừng) được đếm riêng, mọi nhóm.
        self.assertEqual(gui.session_plan_text([("R", "block2_ACT", 6), ("D", "block2_ACT", 7), ("X", "block2_ACT", 9),
                                                ("U", "block2_ACT", 1), ("R", "unconfirmed", 2), ("U", "unconfirmed", 1),
                                                ("U", "block1_ACT", 5)]),
                         t_plan.format(23, 6) + " 3 " + UNCONFIRMED)
        # Trạng thái của phiên CÒN ĐANG CHẠY (chưa thành "unconfirmed") không được đếm là thiếu xác nhận.
        self.assertEqual(gui.session_plan_text([("R", "block2_ACT", 6), ("R", "block2_WAIT", 1), ("D", "pending", 1),
                                                ("X", "block2_SKIP", 1), ("R", "preview", 4)]),
                         t_plan.format(6, 6))
        # Kế hoạch 'R' (firmware sáng 09/10/2026): chỉ hạt đỏ bị đánh; vật khác (gửi xuống là D) cũng đi qua.
        self.assertEqual(gui.session_plan_text([("R", "block2_ACT", 6), ("R", "unconfirmed", 1), ("D", "block2_PASS", 7),
                                                ("X", "block2_PASS", 9), ("V", "block2_PASS", 2), ("U", "block1_ACT", 5)]),
                         "Phiên này chạy kế hoạch R: khối 2 CHỈ đánh hạt chín (6 hạt); "
                         "18 hạt không đạt hoặc vật khác chạy tới cuối băng.")
        # Kế hoạch 'D' (màn hình): khô, vật khác và lỗi bị đánh, hạt chín đi qua.
        self.assertEqual(gui.session_plan_text([("D", "block2_ACT", 7), ("X", "block2_ACT", 9), ("U", "block2_ACT", 1),
                                                ("V", "block2_ACT", 3), ("R", "block2_PASS", 7), ("U", "block1_ACT", 5)]),
                         "Phiên này chạy kế hoạch D: khối 2 đã đánh 20 hạt (không đạt, vật khác, chưa chín sót ở khối 1); "
                         "7 hạt chín chạy tới cuối băng.")
        # Dữ liệu mâu thuẫn (không thể có với một firmware): không khẳng định gì.
        self.assertEqual(gui.session_plan_text([("R", "block2_PASS", 1), ("D", "block2_PASS", 1)]), "")
        self.assertEqual(gui.session_plan_text([("R", "block2_PASS", 1), ("V", "block2_PASS", 1)]), "")
        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                store = window.store
                everything = self._fill(store, "Đánh hết", "HARDWARE")
                red = self._fill(store, "Chỉ hạt đỏ", "HARDWARE")
                old = self._fill(store, "Kế hoạch cũ", "HARDWARE")
                seen = self._fill(store, "Xem AI", "PREVIEW")
                missed = self._fill(store, "Đánh hết, sót 3", "HARDWARE")
                for sid, hit in ((everything, "RDVX"), (red, "R"), (old, "DVX"), (missed, "RDVX")):
                    for seq, route in store.db.execute("SELECT seq,route FROM items WHERE session_id=?", (sid,)).fetchall():
                        store.delivered(sid, seq, "block1_ACT" if route == "U" else
                                        "block2_ACT" if route in hit else "block2_PASS")
                # Phiên "Đánh hết, sót 3": khối 2 bỏ phát một hạt đỏ (solenoid bận), một lệnh nâu/đen hết hạn ở khối 2,
                # một hạt xanh bị khối 1 bỏ phát rồi phiên dừng. Khi phiên kết thúc cả ba thành "unconfirmed".
                for route, status in (("R", "block2_SKIP"), ("D", "block2_EXPIRED"), ("U", "block1_SKIP")):
                    seq = store.db.execute("SELECT MIN(seq) FROM items WHERE session_id=? AND route=?",
                                           (missed, route)).fetchone()[0]
                    store.delivered(missed, seq, status)
                for sid in (everything, red, old, seen, missed):
                    store.end_session(sid, "STOPPED")
                self.assertEqual(store.db.execute(
                    "SELECT COUNT(*) FROM items WHERE session_id=? AND delivery='unconfirmed'", (missed,)).fetchone()[0], 3)
                window.refresh_history()
                lanes = self.LANE_DETAIL
                expected = {
                    "Đánh hết": lanes + "\n" + t_plan.format(12, 4),
                    "Chỉ hạt đỏ": lanes + "\nPhiên này chạy kế hoạch R: khối 2 CHỈ đánh hạt chín (4 hạt); "
                                          "8 hạt không đạt hoặc vật khác chạy tới cuối băng.",
                    "Kế hoạch cũ": lanes + "\nPhiên này chạy kế hoạch D: khối 2 đã đánh 8 hạt (không đạt, vật khác, "
                                           "chưa chín sót ở khối 1); 4 hạt chín chạy tới cuối băng.",
                    "Xem AI": lanes,
                    "Đánh hết, sót 3": lanes + "\n" + t_plan.format(10, 3) + " 3 " + UNCONFIRMED,
                }
                self.assertEqual(window.history.rowCount(), 5)
                for r in range(window.history.rowCount()):
                    window.history.selectRow(r)
                    self.assertEqual(window.detail.text(), expected[window.history.item(r, 1).text()])
                    # Các phiên cùng hạt: cùng số trên bảng, dù khối 2 đã làm khác nhau.
                    self.assertEqual([window.history.item(r, c).text() for c in range(4, 9)],
                                     ["3", "7", "1", "4", "15"])
            finally:
                window.store.close()

    def test_ampersand_in_button_tab_and_box_is_shown_not_eaten_as_a_shortcut(self):
        with tempfile.TemporaryDirectory() as folder:
            window = self._open(folder)
            try:
                # Qt đọc một dấu & thành phím tắt và không vẽ nó; "&&" mới ra một dấu & trên màn hình.
                for text, shown in ((window.stop_btn.text(), "DỪNG & LƯU PHIÊN"),
                                    (window.tabs.tabText(2), "Lịch sử & xuất dữ liệu"),
                                    (window.config_box.title(), "Camera & AI coffee-v2")):
                    self.assertEqual(text.replace("&&", "\0").replace("&", "").replace("\0", "&"), shown)
            finally:
                window.store.close()


if __name__ == "__main__":
    unittest.main()
