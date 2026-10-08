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
