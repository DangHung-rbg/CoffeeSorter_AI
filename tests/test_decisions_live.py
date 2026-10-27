"""Test nhánh shadow trong app với camera thật (pha 3a): khi nào live_runtime bật hay tắt, dòng log, luồng camera của
app (lệnh ITEM giống hệt khi bật và khi tắt shadow; bấm Dừng thì không gửi thêm), hộp kiểm "Gửi crop" trên giao diện,
chi tiết lỗi 429 trong history (đã che key và mã tài khoản), và hàm báo bản ghi của luồng ghi.

Không có kết nối nào ra ngoài máy: socket.connect bị chặn trong các test của live_runtime, luồng camera và giao diện;
client http là client giả của test_decisions_gate; key chỉ là test-key-not-secret; thư mục trạng thái là thư mục tạm.
Riêng một test 429 nói chuyện với server giả tools/decisions_mock_server.py, chỉ ở 127.0.0.1.
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, body, config  # noqa: E402

import config as app_config  # noqa: E402
import decisions_mock_server  # noqa: E402
from decisions_shadow.client import ClientResult, RetryableError  # noqa: E402
from decisions_shadow.client_http import HttpDecisionsClient, mask_error_text  # noqa: E402
from decisions_shadow.gate import sha256_file  # noqa: E402
from decisions_shadow.live import describe_record, describe_summary, live_runtime  # noqa: E402
from decisions_shadow.mapping import mapping_sha256  # noqa: E402
from decisions_shadow.request import build_request, encode_png  # noqa: E402
from decisions_shadow.sink import SinkThread  # noqa: E402
from decisions_shadow.worker import _error_detail  # noqa: E402
from test_decisions_gate import KEY, FakeHttpClient  # noqa: E402
from test_decisions_replay import FRUITS, FakeAI, belt_frame  # noqa: E402

MAPPING = mapping_sha256(SCHEMA, config())
PREVIEW = {"camera": "1", "preview": True}
FAKE_CONFIG = {"enabled": True, "client": "fake", "crop": {"min_side_px": 10, "min_detector_conf": 0.5},
               "retry": {"backoff_base_s": 0.0}}
EVENT_KEYS = ("seq", "lane", "route", "track_id", "bbox", "observations", "predicted", "probabilities")


def qt_app():
    """Luôn là QApplication (có widget): một QCoreApplication tạo trước sẽ làm QMainWindow của test sau hỏng."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def wait_finished(runtime, timeout=60):
    runtime.finish_in_background()
    runtime._finisher.join(timeout)
    if runtime._finisher.is_alive():
        raise AssertionError("luồng nền của shadow chưa xong")


def records(runtime):
    return [json.loads(line) for line in
            (runtime.out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()[1:]]


class SlowClient:
    """Client tiêm vào: mỗi lần gửi mất `delay` giây, ghi lại lúc bắt đầu từng lần gửi."""

    name = "slow"

    def __init__(self, delay):
        self.delay = delay
        self.started = []
        self.lock = threading.Lock()

    def create(self, request, *, client_request_id, timeout_s=None):
        with self.lock:
            self.started.append(time.monotonic())
        time.sleep(self.delay)
        return ClientResult(body=body(), http_status=200, latency_ms=self.delay * 1000, headers={})


class LiveCase(ShadowTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.out = self.folder / "live"
        self.state = self.folder / "state"
        self.connects = []

        def refuse(sock, address):
            self.connects.append(address)
            raise AssertionError(f"test mở kết nối tới {address}")

        for patcher in (mock.patch("decisions_shadow.budget.STATE_DIR", self.folder / "default-state"),
                        mock.patch.object(socket.socket, "connect", refuse),
                        mock.patch("decisions_shadow.client_http.HttpDecisionsClient", FakeHttpClient)):
            patcher.start()
            self.addCleanup(patcher.stop)
        FakeHttpClient.made = []

    def tearDown(self):
        self.assertEqual(self.connects, [])
        self.assertFalse((self.folder / "default-state").exists())
        super().tearDown()

    def write_config(self, data, name="decisions_shadow.json"):
        path = self.folder / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def approval(self, **changes):
        data = {"schema_version": 2, "status": "approved", "scope": "decisions_api_shadow_crop_upload",
                "provider": "OpenAI", "endpoint": "/v1/decisions", "model": "gpt-6-luna",
                "decision_schema_sha256": SCHEMA.sha256, "mapping_sha256": MAPPING, "derived_crops_only": True,
                "crop_variants": ["x1"], "max_sends_per_fruit": 1, "max_requests": 50, "max_usd": 1.0,
                "live_camera_allowed": True, "hardware_sessions_allowed": False, "test_media_allowed": False,
                "label_source_allowed": False, "actuator_control_granted": False, "api_key_env": "OPENAI_API_KEY"}
        data.update(changes)
        path = self.folder / "approval.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def http_config(self, approval):
        return self.write_config({"enabled": True, "client": "http",
                                  "network": {"allow_network": True, "approval_file": str(approval),
                                              "approval_sha256": sha256_file(approval)}})

    def build(self, settings=PREVIEW, checked=True, path=None, **kwargs):
        kwargs.setdefault("state_dir", self.state)
        return live_runtime(7, settings, checked, path or self.write_config(FAKE_CONFIG), self.out, **kwargs)


class WhenItTurnsOn(LiveCase):
    def test_every_refusal_is_one_log_line_and_no_runtime(self):
        clip = self.folder / "clip.mp4"
        clip.write_bytes(b"x")
        broken = self.folder / "broken.json"
        broken.write_text("{", encoding="utf-8")
        cases = [
            ({"checked": False}, "không được chọn"),
            ({"settings": {"camera": str(clip), "preview": True}}, "file video"),
            ({"settings": {"camera": "file:///D:/clips/x.mp4", "preview": True}}, "không phải số camera"),
            ({"settings": {"camera": "D:/frames/%04d.png", "preview": True}}, "không phải số camera"),
            ({"settings": {"camera": "", "preview": True}}, "không phải số camera"),
            ({"settings": {"camera": "1", "preview": False}}, "điều khiển ESP32"),
            ({"path": self.folder / "missing.json"}, "không có"),
            ({"path": self.write_config({"enabled": False}, "off.json")}, "enabled = false"),
            ({"path": broken}, "dùng không được"),
            ({"path": self.write_config({"enabled": True, "nonsense": 1}, "odd.json")}, "dùng không được"),
        ]
        for kwargs, words in cases:
            runtime, message = self.build(**kwargs)
            self.assertIsNone(runtime, kwargs)
            self.assertTrue(message.startswith("Shadow Decisions: TẮT"), message)
            self.assertIn(words, message, kwargs)
        self.assertFalse(self.out.exists(), "từ chối trước cổng thì không được tạo thư mục kết quả")

    def test_fake_client_turns_on_writes_a_header_and_a_summary_after_the_session(self):
        finished = []
        model = self.folder / "detector.onnx"
        model.write_bytes(b"model")
        runtime, message = self.build(settings=dict(PREVIEW, detector=str(model)), on_finished=finished.append)
        self.assertIsNotNone(runtime)
        self.assertIn("BẬT (client fake, không gửi gì)", message)
        self.assertEqual(runtime.gate.client, "fake")
        self.assertEqual(runtime.run.kind, "app_live")
        self.assertEqual(runtime.run.session_id, 7)
        self.assertEqual(runtime.out_dir.parent, self.out)
        wait_finished(runtime)
        self.assertEqual(len(finished), 1)
        self.assertTrue((runtime.out_dir / "summary.json").is_file())
        header = json.loads((runtime.out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((header["run"]["kind"], header["run"]["session_id"]), ("app_live", 7))
        self.assertEqual(header["models"], [{"role": "detector", "path": str(model), "sha256": sha256_file(model)}])
        self.assertIn("0 hạt có ITEM", describe_summary(finished[0]))
        runtime.finish_in_background()  # lần hai không làm gì
        self.assertEqual(len(finished), 1)
        again, _ = self.build()  # cùng phiên, cùng giây: thư mục riêng, không ghi đè
        self.assertNotEqual(again.out_dir, runtime.out_dir)
        wait_finished(again)

    def test_http_without_a_valid_approval_or_key_stays_off_says_why_and_leaves_no_thread(self):
        before = threading.active_count()
        approval = self.approval(live_camera_allowed=False)
        runtime, message = self.build(path=self.http_config(approval), environ={"OPENAI_API_KEY": KEY})
        self.assertIsNone(runtime)
        self.assertIn("cổng mạng đóng", message)
        self.assertIn("live_camera_allowed", message)
        approval = self.approval()
        runtime, message = self.build(path=self.http_config(approval), environ={})
        self.assertIsNone(runtime)
        self.assertIn("thiếu biến môi trường OPENAI_API_KEY", message)
        self.assertLessEqual(threading.active_count(), before)  # cổng đóng: đóng ngay tại chỗ
        folders = sorted(self.out.iterdir())
        self.assertEqual(len(folders), 2)
        self.assertTrue(all((folder / "summary.json").is_file() for folder in folders))

    def test_http_with_a_live_approval_and_a_key_turns_on_without_sending_anything(self):
        approval = self.approval()
        runtime, message = self.build(path=self.http_config(approval), environ={"OPENAI_API_KEY": KEY})
        self.assertIsNotNone(runtime, message)
        self.assertIn("BẬT (gửi thật tới OpenAI)", message)
        self.assertEqual(runtime.gate.client, "http")
        self.assertIsNone(runtime.gate.allowed_crop_sha256)  # camera thật: không có manifest, chỉ có trần
        self.assertEqual(runtime.gate.caps["max_requests"], 50)
        wait_finished(runtime)
        self.assertEqual(runtime.summary["requests_sent"], 0)


class CameraThreadTests(LiveCase):
    def feed(self, shadow):
        from video_thread import VideoAIThread

        self.app = qt_app()
        worker = VideoAIThread(dict(app_config.DEFAULTS)) if shadow is None else \
            VideoAIThread(dict(app_config.DEFAULTS), shadow=shadow)
        events = []
        worker.item_signal.connect(events.append)
        worker.ai = FakeAI()
        for index in range(90):
            worker.process_frame(belt_frame(index, FRUITS), when=index / 30, index=index)
        return [{key: event[key] for key in EVENT_KEYS} for event in events]

    def test_items_are_identical_with_and_without_shadow_and_each_item_gets_one_record(self):
        lines = []
        off = self.feed(None)
        runtime, message = self.build(on_record=lambda record: lines.append(describe_record(record)))
        on = self.feed(runtime)
        wait_finished(runtime)
        self.assertEqual(off, on)
        self.assertEqual(len(on), len(FRUITS))
        self.assertEqual(sorted(r["seq"] for r in records(runtime)), [e["seq"] for e in on])
        self.assertEqual(len(lines), len(on))
        self.assertTrue(all(line.startswith("OpenAI · hạt ") for line in lines), lines)
        self.assertEqual(runtime.summary["observer"]["errors"], 0)

    def test_stop_returns_at_once_and_nothing_queued_is_sent_after_it(self):
        client = SlowClient(delay=2.0)
        runtime, message = self.build(client=client)
        self.assertIsNotNone(runtime, message)
        items = self.feed(runtime)
        started = time.monotonic()
        runtime.finish_in_background()
        stopped = time.monotonic()
        self.assertLess(stopped - started, 0.3)
        runtime._finisher.join(30)
        self.assertFalse(runtime._finisher.is_alive())
        rows = records(runtime)
        states = [r["request"]["state"] for r in rows]
        self.assertEqual(len(rows), len(items))
        self.assertTrue(all(moment < stopped for moment in client.started), "một job được gửi sau khi bấm Dừng")
        self.assertEqual(states.count("succeeded"), len(client.started))
        stopped_rows = [r for r in rows if "stopped_before_send" in r["derived"]["review_reasons"]]
        self.assertGreater(len(stopped_rows), 0)
        self.assertEqual(len(stopped_rows) + len(client.started), len(items))
        self.assertTrue((runtime.out_dir / "summary.json").is_file())

    def test_the_end_of_run_hands_the_shadow_over_without_a_fatal_error(self):
        from video_thread import VideoAIThread
        import video_thread

        class Capture:
            def __init__(self, *args):
                self.count = 0

            def isOpened(self):
                return True

            def read(self):
                self.count += 1
                return self.count <= 2, np.zeros((40, 40, 3), np.uint8)

            def get(self, prop):
                return 0.0

            def release(self):
                pass

        class TinyAI(FakeAI):
            def __init__(self, *args):
                pass

        calls, fatal, frames = [], [], []

        class Shadow:
            observer = None

            def finish_in_background(self):
                calls.append("finish")

        self.app = qt_app()
        clip = self.folder / "clip.avi"
        clip.write_bytes(b"x")
        worker = VideoAIThread(dict(app_config.DEFAULTS, camera=str(clip)), shadow=Shadow())
        worker.fatal_signal.connect(fatal.append)
        worker.frame_ready_signal.connect(frames.append)
        with mock.patch.object(video_thread.cv2, "VideoCapture", Capture), \
                mock.patch.object(video_thread, "CoffeeAI", TinyAI), \
                mock.patch("decisions_shadow.observer.observe_events") as observed:
            worker.run()
        self.assertEqual(fatal, [])
        self.assertEqual(len(frames), 2)
        self.assertEqual(observed.call_count, 2)
        self.assertEqual(calls, ["finish"])


class WindowTests(LiveCase):
    def open_window(self):
        import gui

        self.app = qt_app()
        with mock.patch.object(app_config, "DATA_DIR", self.folder), \
                mock.patch.object(app_config, "SETTINGS_PATH", self.folder / "settings.json"):
            window = gui.MainWindow(db_path=self.folder / "t.sqlite3")
        self.addCleanup(window.store.close)
        self.addCleanup(window.view_timer.stop)
        model = self.folder / "model.onnx"
        model.write_bytes(b"x")
        window.detector.setText(str(model))
        window.classifier.setText(str(model))
        window.camera.setText("1")
        window.preview.setChecked(True)
        return gui, window

    def fake_video(self, made):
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

            def __init__(self, settings, **kwargs):
                super().__init__()
                made.append(kwargs)

            def start(self):
                pass

            def stop(self):
                pass

            def isRunning(self):
                return False

            def preview_frame(self, after):
                return None

        return FakeVideo

    def start(self, gui, window, made):
        with mock.patch.object(app_config, "DATA_DIR", self.folder), \
                mock.patch.object(app_config, "SETTINGS_PATH", self.folder / "settings.json"), \
                mock.patch.object(gui, "VideoAIThread", self.fake_video(made)):
            window.start_system()
        self.addCleanup(self.stop, window)

    @staticmethod
    def stop(window):
        if window.session_id is not None:
            window._stop("STOPPED")
            window._finish_stop()

    def log(self, window):
        return window.log_view.toPlainText().splitlines()

    def test_the_box_starts_unticked_is_never_saved_and_is_locked_while_running(self):
        gui, window = self.open_window()
        self.assertFalse(window.send_crops.isChecked())
        window.send_crops.setChecked(True)
        made = []
        self.write_config({"enabled": False})
        self.start(gui, window, made)
        self.assertNotIn("send_crops", window.settings)
        self.assertNotIn("send_crops", json.loads((self.folder / "settings.json").read_text(encoding="utf-8")))
        settings_row = window.store.db.execute("SELECT settings FROM sessions WHERE id=?",
                                               (window.session_id,)).fetchone()[0]
        self.assertNotIn("send_crops", settings_row)
        self.assertFalse(window.send_crops.isEnabled())
        self.assertEqual(made, [{}])  # shadow tắt: VideoAIThread dựng y như trước
        self.assertTrue(any("Shadow Decisions: TẮT" in line for line in self.log(window)), self.log(window))
        self.stop(window)
        self.assertTrue(window.send_crops.isEnabled())

    def test_unticked_box_builds_nothing_and_logs_nothing(self):
        gui, window = self.open_window()
        made = []
        self.write_config(FAKE_CONFIG)
        self.start(gui, window, made)
        self.assertEqual(made, [{}])
        self.assertFalse(any("Shadow Decisions" in line for line in self.log(window)))

    def test_ticked_box_with_a_working_config_hands_a_runtime_to_the_camera_thread(self):
        gui, window = self.open_window()
        window.send_crops.setChecked(True)
        made = []
        self.write_config(FAKE_CONFIG)
        self.start(gui, window, made)
        self.assertEqual(len(made), 1)
        runtime = made[0].get("shadow")
        self.assertIsNotNone(runtime, self.log(window))
        self.assertEqual(runtime.run.session_id, window.session_id)
        self.assertEqual(runtime.out_dir.parent, self.folder / "decisions" / "live")
        self.assertEqual([m["role"] for m in runtime.header["models"]], ["detector", "classifier"])
        self.assertTrue(any("Shadow Decisions: BẬT" in line for line in self.log(window)))
        wait_finished(runtime)
        tag = f"#{window.session_id} Shadow Decisions xong phiên"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(line.startswith(tag) for line in self.log(window)):
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(any(line.startswith(tag) for line in self.log(window)), self.log(window))


class RecordLinesAndErrorDetail(ShadowTestCase):
    def test_describe_record_for_an_answer_and_for_a_rate_limited_fruit(self):
        answered = {"seq": 3, "lane": 2, "local": {"route": "R"},
                    "request": {"state": "succeeded", "latency_ms": 562.0},
                    "answers": {"appearance_class": {"choice": "uncertain"}, "is_coffee": {"probability": 0.41}},
                    "derived": {"quality_level": "review_required", "review_reasons": ["is_coffee_uncertain"]}}
        self.assertEqual(describe_record(answered),
                         "OpenAI · hạt 3 · làn 2 · máy R: AI chưa xếp được loại (chọn “không chắc”) · khả năng là quả "
                         "cà phê 41% · 0,6 s")
        decided = dict(answered, answers={"appearance_class": {"choice": "level1_fresh_red"},
                                          "is_coffee": {"probability": 0.97}},
                       derived={"quality_level": "level1", "review_reasons": []})
        self.assertIn("AI xếp loại level1_fresh_red → chín · khả năng là quả cà phê 97%", describe_record(decided))
        limited = {"seq": 9, "lane": 1, "local": {"route": "D"},
                   "request": {"state": "review_required",
                               "history": [{"http_status": 429, "error": "rate_limited", "retry_after_s": 60.0}]},
                   "derived": {"review_reasons": ["stale"]}}
        self.assertEqual(describe_record(limited),
                         "OpenAI · hạt 9 · làn 1 · máy D: không có câu trả lời (stale) · OpenAI báo 429, bảo chờ 60 s")
        self.assertIn("không ghi được tổng kết", describe_summary(None))

    def test_a_429_keeps_retry_after_and_the_error_code(self):
        server, thread, port = decisions_mock_server.serve(0, {"sequence": ["429"]})
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = HttpDecisionsClient("mock", f"http://127.0.0.1:{port}/v1/decisions", connect_s=2.0, read_s=2.0)
        request = build_request(encode_png(np.full((40, 40, 3), 80, np.uint8)), SCHEMA, config())
        with self.assertRaises(RetryableError) as caught:
            client.create(request, client_request_id="cs-test-0001-a1", timeout_s=5)
        detail = _error_detail(caught.exception.headers, caught.exception.retry_after_s)
        self.assertEqual(detail["retry_after"], "0")
        self.assertEqual(detail["retry_after_s"], 0.0)
        self.assertEqual((detail["error_code"], detail["error_type"]), ("slow_down", "rate_limit_error"))
        self.assertEqual(_error_detail(None), {})
        self.assertEqual(_error_detail({"x_ratelimit_remaining_requests": "0", "other": "x"}),
                         {"x_ratelimit_remaining_requests": "0"})

    def test_error_text_hides_partly_masked_keys_and_account_ids(self):
        text = ("Incorrect API key provided: sk-proj-****************abcd. Rate limit reached for gpt-6-luna in "
                "organization org-AbC123xyz on requests per min (RPM): Limit 3, Used 3. Project proj_9ZZ, user-77Q.")
        masked = mask_error_text(text)
        for secret in ("abcd", "AbC123xyz", "9ZZ", "77Q"):
            self.assertNotIn(secret, masked)
        self.assertIn("requests per min (RPM): Limit 3, Used 3", masked)
        self.assertIn("sk-***", masked)
        self.assertIn("org-***", masked)

    def test_the_sink_reports_each_result_once_and_survives_a_broken_callback(self):
        with tempfile.TemporaryDirectory() as folder:
            seen = []

            def callback(record):
                seen.append(record["seq"])
                if record["seq"] == 2:
                    raise ValueError("hỏng")

            sink = SinkThread(Path(folder) / "results.jsonl", {"record_type": "run_header"}, 1, on_record=callback)
            sink.start()
            for seq in (1, 2, 3):
                sink.put({"record_type": "decisions_shadow_result", "seq": seq, "request": {}, "derived": {}})
            sink.worker_done(0)
            sink.join(5)
            self.assertEqual(seen, [1, 2, 3])
            self.assertEqual(sink.stats()["callback_errors"], 1)
            self.assertEqual(len((Path(folder) / "results.jsonl").read_text(encoding="utf-8").splitlines()), 4)


class YellowSchemaVariant(ShadowTestCase):
    """Biến thể coffee_decisions_v1_vang: đúng một lớp mới (level2_yellow, Mức 2); mọi thứ khác như lược đồ mặc định."""

    def test_only_the_yellow_class_is_added_and_it_maps_to_level2(self):
        from decisions_shadow.mapping import derive_quality
        from decisions_shadow.parser import parse_response
        from decisions_shadow.schema import SCHEMA_DIR, load_decision_schema

        variant = load_decision_schema(SCHEMA_DIR / "coffee_decisions_v1_vang.json")
        base = SCHEMA.choices()
        at = base.index("level2_red_yellow") + 1
        self.assertEqual(variant.choices(), base[:at] + ["level2_yellow"] + base[at:])
        self.assertEqual(variant.level_of_class, dict(SCHEMA.level_of_class, level2_yellow="level2"))
        self.assertEqual(variant.intro_text, SCHEMA.intro_text)
        for question in SCHEMA.questions:
            other = variant.question(question["name"])
            if question["name"] == SCHEMA.appearance:
                self.assertEqual(other["instructions"], question["instructions"])
            else:
                self.assertEqual(other, question)
        self.assertNotEqual(variant.sha256, SCHEMA.sha256)
        rest = 0.1 / (len(variant.choices()) - 1)
        answer = {"answers": [], "model": "gpt-6-luna", "usage": {"input_tokens": 1200}}
        for q in variant.questions:
            if q["type"] == "predicate":
                value = {"is_coffee": 0.97, "is_husk_intact": 0.95}.get(q["name"], 0.05)
                answer["answers"].append({"type": "predicate", "name": q["name"], "probability": value})
            else:
                probabilities = [{"value": v, "probability": 0.9 if v == "level2_yellow" else rest}
                                 for v in variant.choices()]
                answer["answers"].append({"type": "choice", "name": q["name"], "choice": "level2_yellow",
                                          "confidence": 0.9, "probabilities": probabilities})
        result = derive_quality(parse_response(answer, variant), variant, config())
        self.assertEqual((result.quality_level, result.review_required), ("level2", False))


if __name__ == "__main__":
    unittest.main()
