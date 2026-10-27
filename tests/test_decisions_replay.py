"""Integration dry-run của nhánh shadow qua đúng công cụ replay của app (kế hoạch mục 6.3), trên clip tổng hợp với
AI giả và client Decisions giả: danh sách lệnh ITEM phải GIỐNG HỆT khi bật và khi tắt shadow; mỗi ITEM đúng một bản
ghi; clip niêm phong bị từ chối; lỗi của shadow không bao giờ đổi lệnh."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import ShadowTestCase  # noqa: E402

import replay  # noqa: E402

SIZE = (320, 480)
BELT = (50, 120, 40)
PAINT = {"U": (0, 230, 230), "R": (0, 0, 230), "D": (230, 0, 0)}
VOTES = {"U": [0, 1, 0, 0, 0], "R": [0, 0, 1, 0, 0], "D": [0, 0, 0, 1, 0], "X": [0.2] * 5}
LAST_AGE = 36


def belt_frame(index, fruits):
    """Như tests/test_replay.py: băng tải xanh, mã số khung ở mép trên, mỗi hạt là ô 24 px đi xuống 12 px/khung.
    Mỗi hạt có hoa văn riêng (pHash và crop khác nhau)."""
    frame = np.full((SIZE[1], SIZE[0], 3), BELT, np.uint8)
    for bit in range(10):
        frame[0:12, bit * 16: bit * 16 + 16] = 100 if index >> bit & 1 else 0
    for number, (lane, start, route) in enumerate(fruits):
        age = index - start
        if 0 <= age <= LAST_AGE:
            x, y = 80 * lane - 40, 32 + 12 * age
            frame[y - 12: y + 12, x - 12: x + 12] = PAINT[route]
            # Vạch trắng ở một hàng riêng cho mỗi hạt: hai hạt khác nhau không bao giờ có cùng các byte crop
            # (nếu trùng byte thì shadow coi là gửi lại cùng một hạt: already_sent).
            frame[y - 10 + 3 * number: y - 8 + 3 * number, x - 8: x + 8] = (250, 250, 250)
    return frame


def frame_number(frame):
    return sum(1 << bit for bit in range(10) if frame[2:10, bit * 16 + 4: bit * 16 + 12].mean() > 50)


class FakeAI:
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
            votes.append(np.array(VOTES[route], float))
        return votes


def write_video(path, frames, fruits, fps=30.0):
    writer = cv2.VideoWriter(str(path), cv2.CAP_OPENCV_MJPEG, cv2.VideoWriter_fourcc(*"MJPG"), fps, SIZE)
    for index in range(frames):
        writer.write(belt_frame(index, fruits))
    writer.release()


FRUITS = [(1, 0, "R"), (2, 6, "U"), (3, 14, "D"), (1, 22, "R"), (4, 30, "U"), (2, 41, "R")]


class ReplayShadowTests(ShadowTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.models = [self.folder / "detector.onnx", self.folder / "classifier.onnx"]
        for path in self.models:
            path.write_bytes(path.name.encode())
        self.video = self.folder / "plain.avi"
        write_video(self.video, 90, FRUITS)
        self.config = self.folder / "decisions_shadow.json"
        self.config.write_text(json.dumps({"enabled": True, "client": "fake",
                                           "crop": {"min_side_px": 10, "min_detector_conf": 0.5},
                                           "retry": {"backoff_base_s": 0.0}}), encoding="utf-8")

    def run_tool(self, *extra, video=None, shadow=True, out="reports"):
        argv = [str(video or self.video), "--group", "chin", "--count", str(len(FRUITS)),
                "--set", f"detector={self.models[0]}", "--set", f"classifier={self.models[1]}",
                "--out", str(self.folder / out), *[str(a) for a in extra]]
        if shadow:
            argv += ["--decisions-config", str(self.config), "--decisions-out", str(self.folder / "decisions")]
        before = set((self.folder / out).glob("replay_*.json")) if (self.folder / out).exists() else set()
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main(argv, ai=FakeAI())
        new = sorted(set((self.folder / out).glob("replay_*.json")) - before)
        report = json.loads(new[0].read_text(encoding="utf-8")) if new else None
        return code, printed.getvalue(), report

    @staticmethod
    def items(report):
        keys = ("seq", "frame", "lane", "route", "track_id", "bbox", "observations", "predicted", "probabilities")
        return [{k: item[k] for k in keys} for item in report["items"]]

    def records(self, report):
        rows = [json.loads(line) for line in
                Path(report["decisions"]["results"]).read_text(encoding="utf-8").splitlines()]
        return rows[0], rows[1:]

    def test_items_are_identical_with_and_without_shadow_in_every_mode(self):
        for extra in ((), ("--mode", "realtime", "--process-ms", "50"), ("--mode", "every", "--step", "2")):
            code_off, _, off = self.run_tool(*extra, shadow=False)
            code_on, printed, on = self.run_tool(*extra)
            self.assertEqual(code_off, code_on, extra)
            self.assertEqual(self.items(off), self.items(on), extra)
            self.assertEqual(off["frames"], on["frames"], extra)
            self.assertNotIn("decisions", off)
            header, rows = self.records(on)
            self.assertEqual(header["record_type"], "run_header")
            self.assertEqual(sorted(r["seq"] for r in rows), [i["seq"] for i in on["items"]], extra)
            self.assertEqual(on["decisions"]["open_after_drain"], [], extra)
            self.assertEqual(on["decisions"]["decisions_drain"]["abandoned"], 0, extra)
        self.assertEqual(len(on["items"]), 6)

    def test_records_carry_the_local_route_a_crop_and_the_fake_answers(self):
        code, printed, report = self.run_tool()
        header, rows = self.records(report)
        by_seq = {item["seq"]: item for item in report["items"]}
        for row in rows:
            item = by_seq[row["seq"]]
            self.assertEqual((row["lane"], row["local"]["route"], row["track_id"]),
                             (item["lane"], item["route"], item["track_id"]))
            self.assertIn(row["request"]["state"], ("succeeded", "review_required"))
            self.assertEqual(row["request"]["client"] if row["request"]["state"] == "succeeded" else "fake",
                             "fake")
            self.assertFalse(row["label_source_allowed"])
        succeeded = [r for r in rows if r["request"]["state"] == "succeeded"]
        self.assertGreaterEqual(len(succeeded), 5)
        for row in succeeded:
            self.assertTrue(Path(row["crop"]["saved_path"]).is_file())
            self.assertGreaterEqual(row["crop"]["eligible_candidates"], 3)
        self.assertEqual(header["client"], "fake")
        self.assertEqual(report["decisions"]["requests_sent"], len(succeeded))

    def test_sealed_material_is_refused_before_anything_runs(self):
        code, printed, report = self.run_tool("--sealed-test")
        self.assertEqual(code, 2)
        self.assertFalse((self.folder / "decisions").exists())
        sealed = self.folder / "kiem-tra-chin_20261021-101500.avi"
        write_video(sealed, 20, FRUITS[:1])
        code, printed, report = self.run_tool(video=sealed)
        self.assertEqual(code, 2)
        self.assertIn("niêm phong", printed)
        self.assertFalse((self.folder / "decisions").exists())

    def test_shadow_flags_without_a_config_are_an_error(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            replay.parse_args([str(self.video), "--allow-network"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            replay.parse_args([str(self.video), "--decisions-config", str(self.config)])

    def test_a_disabled_config_refuses_to_run(self):
        self.config.write_text(json.dumps({"enabled": False}), encoding="utf-8")
        code, printed, report = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("enabled = false", printed)

    def test_errors_inside_the_shadow_never_change_the_items(self):
        _, _, off = self.run_tool(shadow=False)
        with mock.patch("decisions_shadow.observer.ShadowObserver.on_crops", side_effect=RuntimeError("bug")), \
                mock.patch("decisions_shadow.observer.ShadowObserver.on_events", side_effect=RuntimeError("bug")):
            code, printed, on = self.run_tool()
        self.assertEqual(self.items(off), self.items(on))
        self.assertGreater(on["decisions"]["pipeline_observer_errors"], 0)
        self.assertGreater(on["decisions"]["observer"]["errors"], 0)

    def test_dry_run_upload_writes_a_manifest_of_what_would_be_sent(self):
        code, printed, report = self.run_tool("--dry-run-upload")
        manifest = json.loads(Path(report["decisions"]["upload_manifest"]).read_text(encoding="utf-8"))
        header, rows = self.records(report)
        self.assertEqual(manifest["count"], sum(r["request"]["state"] == "succeeded" for r in rows))
        self.assertEqual(len(report["decisions"]["upload_manifest_sha256"]), 64)

    def test_http_client_without_approval_sends_nothing_and_says_why(self):
        code, printed, report = self.run_tool("--decisions-client", "http")
        header, rows = self.records(report)
        self.assertEqual(header["client"], "null")
        self.assertTrue(all(r["derived"]["review_reasons"] in (["network_disabled"], ["no_stable_crop"]) for r in rows))
        self.assertEqual(report["decisions"]["requests_sent"], 0)
        self.assertIn("thiếu cờ --allow-network", " ".join(header["gate"]["reasons"]))


if __name__ == "__main__":
    unittest.main()
