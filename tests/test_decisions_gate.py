"""Test cổng mở mạng, upload manifest, ngân sách qua nhiều lượt chạy và sổ gửi của nhánh shadow (kế hoạch mục 5.3,
7.2, 7.5, 7.6), cả qua dòng lệnh của tools/replay.py.

Không có kết nối nào: socket.connect bị chặn trong mọi test (trừ một test với server giả trên 127.0.0.1, chỉ nhận
127.0.0.1); client http được thay bằng một client giả trong bộ nhớ (cùng tham số, cũng đòi key trong môi trường như
client thật); key chỉ là test-key-not-secret; thư mục trạng thái luôn là thư mục tạm, còn thư mục mặc định bị trỏ sang
một chỗ tạm phải luôn trống, và thư mục trạng thái thật của máy (%LOCALAPPDATA%\\CoffeeSorterAI\\decisions-state)
không được xuất hiện. Tên clip niêm phong chỉ là chuỗi: không test nào mở, liệt kê hay băm một file kiem-tra-* nào.
"""

import contextlib
import copy
import dataclasses
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, body, config, frame_with  # noqa: E402

import decisions_mock_server  # noqa: E402
import decisions_shadow  # noqa: E402
import replay  # noqa: E402
from decisions_shadow.budget import (Budget, SentLedger, SentRefused, StateError, StateLockTimeout,  # noqa: E402
                                     StateStore, default_state_dir)
from decisions_shadow.client import (ClientResult, FakeDecisionsClient, NetworkDisabled,  # noqa: E402
                                     NullDecisionsClient, PermanentError)
from decisions_shadow.config import ConfigError, build_config, load_shadow_config  # noqa: E402
from decisions_shadow.contract import RunInfo  # noqa: E402
from decisions_shadow.gate import (CONFIRMATION, GateFlags, SourceInfo, SourceRefused,  # noqa: E402
                                   check_upload_manifest, open_client, sha256_file)
from decisions_shadow.mapping import mapping_sha256  # noqa: E402
from decisions_shadow.runtime import DryRunManifest, ShadowRuntime  # noqa: E402
from decisions_shadow.worker import Breaker  # noqa: E402
from test_decisions_replay import FRUITS, FakeAI, write_video  # noqa: E402

# Thư mục trạng thái thật của máy (tính lại theo công thức, không lấy biến STATE_DIR có thể đã bị trỏ đi) và chỗ cũ
# trong thư mục code: không test nào được tạo ra chúng. Chỉ so có hay không, không in đường dẫn.
REAL_STATE_DIRS = [default_state_dir(), Path(__file__).resolve().parents[1] / "data" / "decisions" / "state"]
REAL_STATE_EXISTED = [path.exists() for path in REAL_STATE_DIRS]

KEY = "test-key-not-secret"
CLIP_SHA = "a" * 64
SOURCE = SourceInfo("clip", "do", (CLIP_SHA,), files=("do.mp4",))
BOX = (100.0, 200.0, 190.0, 300.0)
MAPPING = mapping_sha256(SCHEMA, config())
HTTP = ("--decisions-client", "http", "--allow-network", "--allow-upload", "--confirmation", CONFIRMATION)
# Hạt của clip thứ hai: hạt thứ i có nhóm khác hạt thứ i của FRUITS, nên không crop nào trùng byte với clip đầu.
OTHER_FRUITS = [(2, 0, "U"), (3, 6, "D"), (1, 14, "R"), (4, 22, "U"), (2, 30, "R"), (1, 41, "D")]


class FakeHttpClient:
    """Đứng thay HttpDecisionsClient: cùng tham số, đòi key trong môi trường như client thật (khóa 4), nhưng không bao
    giờ mở kết nối. Ghi lại mọi lần gọi (chỉ mã request, không ảnh, không key)."""

    made = []

    def __init__(self, mode, endpoint, *, connect_s, read_s, api_key_env="OPENAI_API_KEY", environ=None):
        if mode == "http" and not (os.environ if environ is None else environ).get(api_key_env):
            raise NetworkDisabled(f"thiếu biến môi trường {api_key_env}")
        self.mode = mode
        self.api_key_env = api_key_env  # TÊN biến mà cổng đưa cho client (không bao giờ là giá trị)
        self.name = f"{mode}-client"
        self.is_null = False
        self.calls = []
        FakeHttpClient.made.append(self)

    def create(self, request, *, client_request_id, timeout_s=None):
        self.calls.append(client_request_id)
        return ClientResult(body=body(), http_status=200, latency_ms=1.0, headers={})


class Feeder:
    """Đưa hạt vào observer như luồng AI: mỗi hạt `frames` lần thấy rồi một ITEM. Cùng seed là cùng các byte crop."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.seq = 0
        self.when = 0.0

    def __call__(self, *seeds, frames=3, lane=1):
        for seed in seeds:
            self.seq += 1
            track = 100 + self.seq
            frame = frame_with([BOX], seed=seed)
            for _ in range(frames):
                self.when += 1 / 30
                self.runtime.observer.on_crops(frame, int(self.when * 30), self.when,
                                               [(track, track, False, lane, 0.9, BOX)], [BOX])
            event = {"seq": self.seq, "track_id": track, "lane": lane, "route": "R", "color": "red",
                     "confidence": 0.95, "probabilities": [0, 0, 1, 0, 0], "captured": "t", "observations": frames,
                     "bbox": list(BOX), "predicted": False}
            self.runtime.observer.on_events([event], {track: (track, False)}, int(self.when * 30), self.when)
        return self


TWIN_BOX = (400.0, 200.0, 490.0, 300.0)  # làn kề: ITEM thật của cùng hạt với ITEM dự đoán ở BOX


def feed_twin(runtime):
    """Một hạt ra hai ITEM: dự đoán ở làn 1 (seq 1), rồi ITEM thật ở làn 2 (seq 2) sau 0,1 s; hai crop khác byte nhưng
    cùng pHash, nên ITEM dự đoán là ITEM thừa. Sau đó các khung trống đưa đồng hồ qua ttl_s, như clip chạy tiếp."""
    observer = runtime.observer
    clock = {"frame": 0, "when": 0.0}

    def tick(picture, sightings, boxes):
        clock["frame"] += 1
        clock["when"] = round(clock["when"] + 1 / 30, 4)
        observer.on_crops(picture, clock["frame"], clock["when"], sightings, boxes)

    predicted = frame_with([BOX], seed=5)
    real = frame_with([TWIN_BOX], seed=5)
    real[230, 430] = (0, 0, 0)  # cùng hạt ở khung khác: byte của crop khác, pHash không đổi
    for seq, picture, lane, box, flag in ((1, predicted, 1, BOX, True), (2, real, 2, TWIN_BOX, False)):
        track = 200 + seq
        for _ in range(3):
            tick(picture, [(track, track, False, lane, 0.9, box)], [box])
        event = {"seq": seq, "track_id": track, "lane": lane, "route": "R", "color": "red", "confidence": 0.95,
                 "probabilities": [0, 0, 1, 0, 0], "captured": "t", "observations": 3, "bbox": list(box),
                 "predicted": flag}
        observer.on_events([event], {track: (track, False)}, clock["frame"], clock["when"])
    empty = frame_with([], seed=1)
    while clock["when"] < 1.6:
        tick(empty, [], [])
        observer.on_events([], {}, clock["frame"], clock["when"])


def results(runtime):
    rows = [json.loads(line) for line in (runtime.out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    return rows[0], sorted((r for r in rows[1:] if r["record_type"] == "decisions_shadow_result"),
                           key=lambda r: r["seq"])


def reasons(rows):
    return [r["derived"]["review_reasons"] for r in rows]


class GateCase(ShadowTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.state = self.folder / "state"
        # Lưới an toàn: thư mục trạng thái mặc định trỏ sang một chỗ tạm phải luôn trống (test cần trạng thái thì tự
        # đưa state_dir), mọi kết nối socket bị chặn, và client http là client giả.
        self.default_state = self.folder / "default-state-must-stay-empty"
        self.connects = []

        def refuse(sock, address):
            self.connects.append(address)
            raise AssertionError(f"test mở kết nối tới {address}")

        for patcher in (mock.patch("decisions_shadow.budget.STATE_DIR", self.default_state),
                        mock.patch.object(socket.socket, "connect", refuse),
                        mock.patch("decisions_shadow.client_http.HttpDecisionsClient", FakeHttpClient)):
            patcher.start()
            self.addCleanup(patcher.stop)
        FakeHttpClient.made = []

    def tearDown(self):
        self.assertEqual(self.connects, [])
        self.assertFalse(self.default_state.exists(), "thư mục trạng thái mặc định đã bị ghi")
        for path, existed in zip(REAL_STATE_DIRS, REAL_STATE_EXISTED):
            if not existed:
                self.assertFalse(path.exists(), "một test đã tạo thư mục trạng thái thật")
        super().tearDown()

    # ------------------------------------------------------------- dựng file duyệt, manifest, cấu hình, cờ
    def manifest(self, shas=("c" * 64,), clips=(CLIP_SHA,), name="manifest.json", **changes):
        data = {"record_type": "decisions_upload_manifest", "crop_variant": "x1",
                "decision_schema_sha256": SCHEMA.sha256, "mapping_sha256": MAPPING, "count": len(shas),
                "runs": [{"clip_sha256": list(clips)}],
                "crops": [{"seq": i + 1, "sha256": sha} for i, sha in enumerate(shas)]}
        data.update(changes)
        path = self.folder / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def approval(self, manifest_path, name="approval.json", drop=(), **changes):
        data = {"schema_version": 2, "status": "approved", "scope": "decisions_api_shadow_crop_upload",
                "provider": "OpenAI", "endpoint": "/v1/decisions", "model": "gpt-6-luna",
                "decision_schema_sha256": SCHEMA.sha256, "mapping_sha256": MAPPING, "derived_crops_only": True,
                "allowed_sources": [{"name": "do.mp4", "sha256": CLIP_SHA}],
                "upload_manifest_sha256": sha256_file(manifest_path) if manifest_path else "",
                "crop_variants": ["x1"], "max_sends_per_fruit": 1, "max_requests": 20, "max_usd": 1.0,
                "live_camera_allowed": False, "test_media_allowed": False, "label_source_allowed": False,
                "actuator_control_granted": False, "api_key_env": "OPENAI_API_KEY"}
        data.update(changes)
        for key in drop:
            data.pop(key)
        path = self.folder / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def http_config(self, approval_path, **override):
        override.setdefault("retry", {"backoff_base_s": 0.0, "backoff_cap_s": 0.0})
        network = {"allow_network": True, "approval_sha256": sha256_file(approval_path)}
        network.update(override.pop("network", {}))
        override.setdefault("client", "http")
        return config(network=network, **override)

    def flags(self, approval_path, manifest_path, **changes):
        values = {"client": "http", "allow_network": True, "allow_upload": True, "confirmation": CONFIRMATION,
                  "approval_path": None if approval_path is None else str(approval_path),
                  "upload_manifest_path": None if manifest_path is None else str(manifest_path)}
        values.update(changes)
        return GateFlags(**values)

    def gate(self, cfg, flags, source=SOURCE, key=KEY):
        return open_client(cfg, flags, source, SCHEMA.sha256, MAPPING,
                           environ={} if key is None else {"OPENAI_API_KEY": key})

    def runtime(self, name, cfg, flags, **kwargs):
        kwargs.setdefault("source", SOURCE)
        return ShadowRuntime(cfg, SCHEMA, RunInfo("replay", name.replace("/", "-"), None, "do", CLIP_SHA),
                             self.folder / name, flags=flags, **kwargs)

    def http(self, name, approval, manifest, cfg=None, **kwargs):
        return self.runtime(name, cfg or self.http_config(approval), self.flags(approval, manifest),
                            environ={"OPENAI_API_KEY": KEY}, state_dir=self.state, **kwargs)

    def dry_run(self, *seeds, name="dry"):
        """Lần dry-run của lệnh trên các hạt `seeds`: trả về đường dẫn upload manifest (một file cho cả lệnh)."""
        collector = DryRunManifest()
        rt = self.runtime(name, config(retry={"backoff_base_s": 0.0, "backoff_cap_s": 0.0}),
                          GateFlags(dry_run_upload=True), manifest=collector)
        Feeder(rt)(*seeds)
        rt.drain()
        path, _ = collector.write(self.folder / f"{name}-upload-manifest.json")
        return path

    @staticmethod
    def finish_sink(runtime):
        """Worker giả (MagicMock) không bao giờ báo xong: báo thay để luồng ghi đóng file."""
        for index in range(runtime.sink.workers):
            runtime.sink.worker_done(index)
        runtime.sink.join(5)


class ConfigEndpointTests(ShadowTestCase):
    def test_the_mock_endpoint_must_be_exactly_loopback_with_a_real_port(self):
        for bad in ("http://127.0.0.1:/v1/decisions", "http://127.0.0.1:99999/v1/decisions",
                    "http://127.0.0.1:0/v1/decisions", "http://127.0.0.1:65536/v1/decisions",
                    "http://127.0.0.1:08765/v1/decisions", "http://127.0.0.1:8765/v1/other",
                    "http://127.0.0.1:8765/v1/decisions/", "http://127.0.0.1:8765/v1/decisions?x=1",
                    "http://127.0.0.1:8765/v1/decisions\n", "http://127.0.0.1/v1/decisions",
                    "https://127.0.0.1:8765/v1/decisions", "http://localhost:8765/v1/decisions",
                    "http://127.0.0.1.evil:8765/v1/decisions", "http://user@127.0.0.1:8765/v1/decisions", 8765, None):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                build_config({"mock_endpoint": bad})
        for good in ("http://127.0.0.1:1/v1/decisions", "http://127.0.0.1:8765/v1/decisions",
                     "http://127.0.0.1:65535/v1/decisions"):
            self.assertEqual(build_config({"mock_endpoint": good})["mock_endpoint"], good)

    def test_the_openai_endpoint_and_the_schema_version_must_be_exact(self):
        for bad in ("https://api.openai.com/v1/decisions/", "https://api.openai.com:443/v1/decisions",
                    "http://api.openai.com/v1/decisions", "https://API.openai.com/v1/decisions",
                    "https://api.openai.com/v1/decisions?x=1", "https://api.openai.com.evil/v1/decisions"):
            with self.assertRaises(ConfigError, msg=bad):
                build_config({"endpoint": bad})
        with self.assertRaises(ConfigError):
            build_config({"schema_version": True})


class LockTests(GateCase):
    def test_every_lock_is_needed_and_the_reasons_name_the_missing_one(self):
        manifest = self.manifest()
        approval = self.approval(manifest)
        good_cfg, good_flags = self.http_config(approval), self.flags(approval, manifest)
        client, report = self.gate(good_cfg, good_flags)
        self.assertIsInstance(client, FakeHttpClient)
        self.assertEqual(client.api_key_env, "OPENAI_API_KEY")
        self.assertEqual((report.client, report.network, report.reasons), ("http", True, []))
        self.assertEqual(report.approval_sha256, sha256_file(approval))
        self.assertEqual(report.upload_manifest, {"path": str(manifest), "sha256": sha256_file(manifest), "count": 1})
        self.assertEqual(report.caps, {"max_requests": 20, "max_usd": 1.0, "max_sends_per_fruit": 1})
        flag = lambda **changes: dataclasses.replace(good_flags, **changes)  # noqa: E731
        cases = [
            ("enabled = false", self.http_config(approval, enabled=False), good_flags, KEY),
            ("client khác", self.http_config(approval, client="fake"), good_flags, KEY),
            ("network.allow_network", self.http_config(approval, network={"allow_network": False}), good_flags, KEY),
            ("upscale_factor", self.http_config(approval, crop={"upscale_factor": 2}), good_flags, KEY),
            # client "http" trong cấu hình chưa đủ: phải có --decisions-client http trên dòng lệnh.
            ("--decisions-client http", good_cfg, flag(client=None), KEY),
            ("--allow-network", good_cfg, flag(allow_network=False), KEY),
            ("--allow-upload", good_cfg, flag(allow_upload=False), KEY),
            ("--confirmation", good_cfg, flag(confirmation="yes"), KEY),
            ("thiếu file duyệt", good_cfg, flag(approval_path=None), KEY),
            ("network.approval_sha256", self.http_config(approval, network={"approval_sha256": "0" * 64}),
             good_flags, KEY),
            ("--decisions-upload-manifest", good_cfg, flag(upload_manifest_path=None), KEY),
            ("OPENAI_API_KEY", good_cfg, good_flags, None),
        ]
        for words, cfg, flags, key in cases:
            client, report = self.gate(cfg, flags, key=key)
            self.assertIsInstance(client, NullDecisionsClient, words)
            self.assertEqual((report.client, report.network), ("null", False), words)
            self.assertIn(words, " | ".join(report.reasons), words)
        # --decisions-client fake thắng client "http" của cấu hình: client giả, không khóa nào.
        client, report = self.gate(good_cfg, flag(client="fake"))
        self.assertIsInstance(client, FakeDecisionsClient)
        self.assertEqual(len(FakeHttpClient.made), 1)  # chỉ lần đủ khóa ở đầu test

    def test_the_network_client_module_is_loaded_only_after_the_gate_passes(self):
        name = "decisions_shadow.client_http"
        saved = sys.modules.pop(name)
        saved_attr = decisions_shadow.__dict__.pop("client_http", None)

        def restore():
            sys.modules[name] = saved
            if saved_attr is not None:
                decisions_shadow.client_http = saved_attr

        self.addCleanup(restore)
        manifest = self.manifest()
        approval = self.approval(manifest)
        cfg = self.http_config(approval)
        for flags in (GateFlags(client="fake"), GateFlags(client="http"), self.flags(approval, manifest, confirmation="x"),
                      self.flags(approval, None), self.flags(approval, manifest, dry_run_upload=True)):
            open_client(cfg, flags, SOURCE, SCHEMA.sha256, MAPPING, environ={"OPENAI_API_KEY": KEY})
            self.assertNotIn(name, sys.modules, flags)


class KeyEnvTests(GateCase):
    """Khóa 4 chỉ là OPENAI_API_KEY: cấu hình hay file duyệt sửa tay không trỏ được client http sang biến giữ key của
    dịch vụ khác (giá trị ở đây đều là chuỗi giả)."""

    OTHERS = {"HF_TOKEN": "hf-fake-not-secret", "ROBOFLOW_API_KEY": "rf-fake-not-secret",
              "WANDB_API_KEY": "wb-fake-not-secret"}

    def test_the_config_names_only_OPENAI_API_KEY(self):
        for name in ("HF_TOKEN", "ROBOFLOW_API_KEY", "WANDB_API_KEY", "openai_api_key", "OPENAI_API_KEY ",
                     "OPENAI_API_KEY_2", "", None, 5):
            with self.assertRaises(ConfigError, msg=repr(name)) as caught:
                build_config({"api_key_env": name})
            self.assertIn("chỉ được là \"OPENAI_API_KEY\"", str(caught.exception), name)
        with self.assertRaises(ConfigError) as caught:
            build_config({"api_key_env": "sk-fake-not-a-key"})
        self.assertNotIn("fake-not-a-key", str(caught.exception))  # câu báo không bao giờ chép giá trị
        path = self.folder / "hf.json"
        path.write_text(json.dumps({"enabled": True, "client": "http", "api_key_env": "HF_TOKEN"}), encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_shadow_config(path)
        self.assertEqual(build_config({"api_key_env": "OPENAI_API_KEY"})["api_key_env"], "OPENAI_API_KEY")

    def test_the_approval_must_name_OPENAI_API_KEY(self):
        manifest = self.manifest()
        for index, value in enumerate(("HF_TOKEN", "openai_api_key", "", 5)):
            approval = self.approval(manifest, name=f"approval-{index}.json", api_key_env=value)
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, value)
            self.assertIn("api_key_env", " | ".join(report.reasons), value)
        approval = self.approval(manifest, name="approval-none.json", drop=("api_key_env",))
        client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertIn("api_key_env phải là 'OPENAI_API_KEY'", " | ".join(report.reasons))
        self.assertEqual(FakeHttpClient.made, [])

    def test_without_OPENAI_API_KEY_nothing_opens_whatever_else_is_set(self):
        manifest = self.manifest()
        approval = self.approval(manifest)
        cfg, flags = self.http_config(approval), self.flags(approval, manifest)
        client, report = open_client(cfg, flags, SOURCE, SCHEMA.sha256, MAPPING, environ=dict(self.OTHERS))
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertEqual((report.client, report.network), ("null", False))
        self.assertIn("thiếu biến môi trường OPENAI_API_KEY", " | ".join(report.reasons))
        self.assertEqual(FakeHttpClient.made, [])
        # Cấu hình bị sửa sau khi đã kiểm (không qua build_config) cũng không đổi được tên biến: cổng đưa cho client
        # hằng OPENAI_API_KEY, không đưa giá trị nào của cấu hình.
        data = copy.deepcopy(cfg.data)
        data["api_key_env"] = "HF_TOKEN"
        edited = dataclasses.replace(cfg, data=data)
        client, report = open_client(edited, flags, SOURCE, SCHEMA.sha256, MAPPING, environ=dict(self.OTHERS))
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertEqual(FakeHttpClient.made, [])
        client, report = open_client(edited, flags, SOURCE, SCHEMA.sha256, MAPPING,
                                     environ={**self.OTHERS, "OPENAI_API_KEY": KEY})
        self.assertEqual((report.client, client.api_key_env), ("http", "OPENAI_API_KEY"))
        self.assertNotIn("fake-not-secret", json.dumps(report.to_json()))


class ApprovalTests(GateCase):
    def test_an_approval_that_is_not_an_object_closes_the_gate_without_an_exception(self):
        manifest = self.manifest()
        path = self.folder / "approval.json"
        for content in (["not", "an", "object"], "approved", 7, None):
            path.write_text(json.dumps(content), encoding="utf-8")
            client, report = self.gate(self.http_config(path), self.flags(path, manifest))
            self.assertIsInstance(client, NullDecisionsClient, content)
            self.assertIn("object JSON", " | ".join(report.reasons), content)
            self.assertEqual(report.caps, {})
        deep = self.folder / "deep.json"
        deep.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
        client, report = self.gate(self.http_config(deep), self.flags(deep, manifest))
        self.assertIn("không phải JSON", " | ".join(report.reasons))
        rt = self.http("as-list", path, manifest)  # bản đọc của người duyệt (g_runtime_errors): không còn lỗi lọt ra
        summary = rt.drain()
        self.assertEqual((summary["client"], summary["budget"]["persistent"]), ("null", False))
        self.assertFalse(self.state.exists())

    def test_a_key_written_twice_closes_the_gate(self):
        manifest = self.manifest()
        approval = self.approval(manifest, max_requests=5)
        text = approval.read_text(encoding="utf-8")
        # Người duyệt đọc từ trên xuống thấy 5; json.loads thường giữ giá trị sau, 900.
        approval.write_text(text.replace('"max_requests": 5', '"max_requests": 5, "note": "5", "max_requests": 900'),
                            encoding="utf-8")
        client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertIn("file duyệt có khóa 'max_requests' ghi hai lần", " | ".join(report.reasons))
        self.assertEqual(report.caps, {})
        # Khóa lặp lại ở một mức trong (dòng allowed_sources), kể cả cùng giá trị, cũng đóng cổng.
        nested = self.approval(manifest, name="nested.json")
        text = nested.read_text(encoding="utf-8")
        row = f'"sha256": "{CLIP_SHA}"'
        nested.write_text(text.replace(row, f"{row}, {row}"), encoding="utf-8")
        client, report = self.gate(self.http_config(nested), self.flags(nested, manifest))
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertIn("'sha256' ghi hai lần", " | ".join(report.reasons))
        self.assertEqual(FakeHttpClient.made, [])

    def test_wrong_types_close_the_gate_and_give_no_caps(self):
        manifest = self.manifest()
        cases = [("max_requests", "500"), ("max_requests", True), ("max_requests", 2.5), ("max_requests", -1),
                 ("max_usd", "1.0"), ("max_usd", False), ("max_usd", -0.5), ("max_usd", float("nan")),
                 ("max_sends_per_fruit", "1"), ("max_sends_per_fruit", 1.0), ("label_source_allowed", 0),
                 ("derived_crops_only", 1), ("test_media_allowed", None), ("live_camera_allowed", "false"),
                 ("allowed_sources", {"name": "do.mp4", "sha256": CLIP_SHA}), ("crop_variants", "x1"),
                 ("status", ["approved"]), ("upload_manifest_sha256", 5), ("schema_version", "2")]
        for key, value in cases:
            approval = self.approval(manifest, **{key: value})
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, (key, value))
            self.assertIn(key, " | ".join(report.reasons), (key, value))
            self.assertEqual(report.caps, {}, (key, value))
        # Trường hợp của bản duyệt: max_requests "500" từng làm Budget ném TypeError khi dựng runtime.
        approval = self.approval(manifest, max_requests="500")
        summary = self.http("typed", approval, manifest).drain()
        self.assertEqual(summary["client"], "null")
        self.assertIn("max_requests phải là một số nguyên", " | ".join(summary["gate"]["reasons"]))

    def test_missing_caps_or_send_policy_close_the_gate(self):
        manifest = self.manifest()
        for key in ("max_requests", "max_usd", "max_sends_per_fruit", "crop_variants", "upload_manifest_sha256",
                    "allowed_sources"):
            approval = self.approval(manifest, drop=(key,))
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, key)
            self.assertTrue(any("thiếu" in r and key in r for r in report.reasons), (key, report.reasons))

    def test_only_the_x1_variant_is_implemented(self):
        manifest = self.manifest()
        for variants in (["x1", "x2"], ["x2"], [], ["X1"], ["x1", "x1"]):
            approval = self.approval(manifest, crop_variants=variants)
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, variants)
            self.assertIn("crop_variants", " | ".join(report.reasons), variants)
        approval = self.approval(manifest)
        client, report = self.gate(self.http_config(approval, crop={"upscale_factor": 2}),
                                   self.flags(approval, manifest))
        self.assertIn("upscale_factor", " | ".join(report.reasons))
        other = self.manifest(name="x2.json", crop_variant="x2")
        approval = self.approval(other, name="approval-x2.json")
        client, report = self.gate(self.http_config(approval), self.flags(approval, other))
        self.assertIn("crop_variant", " | ".join(report.reasons))

    def test_one_send_per_fruit_while_only_the_x1_variant_exists(self):
        # Chỉ có biến thể x1: lần gửi thứ hai là gửi lại đúng crop đó dưới cùng file duyệt.
        manifest = self.manifest()
        for sends in (0, 2, 3):
            approval = self.approval(manifest, name=f"approval-{sends}.json", max_sends_per_fruit=sends)
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, sends)
            self.assertIn("max_sends_per_fruit chỉ được là 1", " | ".join(report.reasons), sends)
        self.assertEqual(FakeHttpClient.made, [])
        # Cấu hình của client http cũng chỉ nhận 1; client giả và mock không gửi gì ra ngoài nên nhận số khác.
        for sends in (0, 2):
            with self.assertRaises(ConfigError, msg=sends) as caught:
                build_config({"client": "http", "budget": {"max_sends_per_fruit": sends}})
            self.assertIn("max_sends_per_fruit chỉ được là 1", str(caught.exception))
        self.assertEqual(build_config({"budget": {"max_sends_per_fruit": 2}})["budget"]["max_sends_per_fruit"], 2)

    def test_the_existing_approval_checks_still_hold(self):
        manifest = self.manifest()
        cases = [("status", "draft"), ("scope", "other"), ("provider", "Other"), ("endpoint", "/v1/responses"),
                 ("model", "gpt-5"), ("decision_schema_sha256", "0" * 64), ("mapping_sha256", "0" * 64),
                 ("label_source_allowed", True), ("actuator_control_granted", True), ("test_media_allowed", True),
                 ("derived_crops_only", False), ("allowed_sources", [{"name": "x.mp4", "sha256": "b" * 64}]),
                 ("allowed_sources", ["do.mp4"]), ("allowed_sources", [{"name": "do.mp4", "sha256": [CLIP_SHA]}])]
        for key, value in cases:
            approval = self.approval(manifest, **{key: value})
            client, report = self.gate(self.http_config(approval), self.flags(approval, manifest))
            self.assertIsInstance(client, NullDecisionsClient, key)
            self.assertIn(key, " | ".join(report.reasons), key)

    def test_a_live_camera_needs_live_camera_allowed_but_no_manifest(self):
        live = SourceInfo("live_camera", "camera 1")
        approval = self.approval(None, drop=("upload_manifest_sha256", "allowed_sources"))
        client, report = self.gate(self.http_config(approval), self.flags(approval, None), source=live)
        self.assertIsInstance(client, NullDecisionsClient)
        self.assertIn("live_camera_allowed", " | ".join(report.reasons))
        approval = self.approval(None, name="live.json", drop=("upload_manifest_sha256", "allowed_sources"),
                                 live_camera_allowed=True)
        client, report = self.gate(self.http_config(approval), self.flags(approval, None), source=live)
        self.assertEqual((report.client, report.allowed_crop_sha256, report.upload_manifest), ("http", None, None))


class ManifestTests(GateCase):
    def test_the_manifest_must_be_the_approved_one_and_fit_the_caps(self):
        good = self.manifest(shas=("c" * 64, "d" * 64))
        approval = self.approval(good, max_requests=2)
        client, report = self.gate(self.http_config(approval), self.flags(approval, good))
        self.assertEqual(report.client, "http")
        self.assertEqual(report.allowed_crop_sha256, frozenset({"c" * 64, "d" * 64}))
        self.assertEqual(report.upload_manifest["count"], 2)

        def refused(words, manifest_path, approval_path=approval):
            client, report = self.gate(self.http_config(approval_path), self.flags(approval_path, manifest_path))
            self.assertIsInstance(client, NullDecisionsClient, words)
            self.assertIn(words, " | ".join(report.reasons), words)
            self.assertIsNone(report.allowed_crop_sha256)

        refused("--decisions-upload-manifest", None)
        refused("không có upload manifest", self.folder / "missing.json")
        # Manifest bị đổi (thêm crop) sau khi đã duyệt: sha256 không còn khớp.
        refused("upload_manifest_sha256", self.manifest(shas=("c" * 64, "d" * 64, "e" * 64), name="changed.json"))
        # Manifest đúng là bản đã duyệt nhưng nhiều crop hơn max_requests của file duyệt.
        big = self.manifest(shas=("c" * 64, "d" * 64, "e" * 64), name="big.json")
        refused("vượt max_requests", big, self.approval(big, name="approval-big.json", max_requests=2))
        garbage = self.folder / "garbage.json"
        garbage.write_text("{not json", encoding="utf-8")
        refused("không phải JSON", garbage, self.approval(garbage, name="approval-garbage.json"))
        for index, (words, changes) in enumerate((
                ("danh sách crops", {"crops": "c" * 64}),
                ("64 ký tự hex", {"crops": [{"seq": 1, "sha256": "C" * 64}]}),
                ("64 ký tự hex", {"crops": [{"seq": 1}]}),
                ("count", {"count": 5}),
                ("decision_schema_sha256", {"decision_schema_sha256": "0" * 64}),
                ("mapping_sha256", {"mapping_sha256": "0" * 64}),
                ("crop_variant", {"crop_variant": None}),
                ("không có trong upload manifest", {"runs": [{"clip_sha256": ["b" * 64]}]}),
                ("không có trong upload manifest", {"runs": "all"}))):
            path = self.manifest(name=f"case{index}.json", **changes)
            refused(words, path, self.approval(path, name=f"approval-case{index}.json"))
        # Khóa ghi hai lần, ở cấp ngoài hay trong một dòng crop: người duyệt và cổng có thể đọc ra hai thứ khác nhau.
        crop = f'"sha256": "{"c" * 64}"'
        for index, (old, new) in enumerate((('"count": 1', '"count": 2, "count": 1'),
                                            (crop, f'"sha256": "{"d" * 64}", {crop}'))):
            path = self.manifest(name=f"twice{index}.json")
            path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
            refused("upload manifest có khóa", path, self.approval(path, name=f"approval-twice{index}.json"))


class DryRunTests(GateCase):
    def test_dry_run_never_opens_the_network_even_with_every_lock(self):
        manifest = self.manifest()
        approval = self.approval(manifest)
        cfg = self.http_config(approval)
        for client_name in ("http", "mock", "fake", None):
            client, report = self.gate(cfg, self.flags(approval, manifest, client=client_name, dry_run_upload=True))
            self.assertIsInstance(client, FakeDecisionsClient, client_name)
            self.assertEqual((report.client, report.network, report.dry_run), ("fake", False, True))
            self.assertIn("dry-run", report.reasons[0])
            self.assertTrue(report.to_json()["dry_run"])
        self.assertEqual(FakeHttpClient.made, [])

    def test_a_dry_run_records_every_crop_it_would_send_and_says_so(self):
        manifest = self.manifest()
        approval = self.approval(manifest)
        rt = self.http("dry", approval, manifest, dry_run_upload=True)
        Feeder(rt)(1, 2)
        summary = rt.drain()
        header, rows = results(rt)
        self.assertEqual((header["client"], header["dry_run_upload"], header["gate"]["dry_run"]), ("fake", True, True))
        self.assertEqual((summary["client"], summary["dry_run_upload"], summary["gate"]["dry_run"]),
                         ("fake", True, True))
        written = json.loads(Path(summary["upload_manifest"]).read_text(encoding="utf-8"))
        self.assertEqual(written["count"], 2)
        self.assertEqual(sorted(c["sha256"] for c in written["crops"]), sorted(r["crop"]["sha256"] for r in rows))
        self.assertEqual((written["crop_variant"], written["upscale_factor"]), ("x1", 1))
        self.assertEqual(written["runs"][0]["clip_sha256"], [CLIP_SHA])
        # Dry-run dùng đúng các giá trị bị ép của lô thật (ở đây: hạt nghi trùng bị bỏ) và ghi lại như lô thật.
        self.assertEqual((rt.forced, header["forced_config"]), ({"dedup.action": "skip"}, {"dedup.action": "skip"}))
        self.assertEqual(FakeHttpClient.made, [])
        self.assertFalse(self.state.exists())

    def test_a_dry_run_lists_only_what_the_real_run_would_send(self):
        # Cấu hình của người chạy để mark_only và 3 lần gửi mỗi hạt: dry-run vẫn chọn crop như lô thật (skip, 1 lần).
        loose = {"dedup": {"action": "mark_only"}, "budget": {"max_sends_per_fruit": 3},
                 "retry": {"backoff_base_s": 0.0, "backoff_cap_s": 0.0}}
        collector = DryRunManifest()
        dry = self.runtime("dry-twin", config(**loose), GateFlags(dry_run_upload=True), manifest=collector)
        forced = {"dedup.action": "skip", "budget.max_sends_per_fruit": 1}
        self.assertEqual((dry.forced, dry.header["forced_config"]), (forced, forced))
        self.assertEqual((dry.config["dedup"]["action"], dry.config["budget"]["max_sends_per_fruit"]), ("skip", 1))
        feed_twin(dry)
        summary = dry.drain()
        self.assertEqual(summary["forced_config"], forced)
        rows = results(dry)[1]
        self.assertEqual([(r["seq"], r["request"]["state"], r["dedup"]["guard_action"]) for r in rows],
                         [(1, "review_required", "skip"), (2, "succeeded", "none")])
        self.assertEqual((rows[0]["derived"]["review_reasons"], rows[0]["dedup"]["suspected_duplicate_of"]),
                         (["suspected_duplicate"], 2))
        manifest, _ = collector.write(self.folder / "twin-upload-manifest.json")
        listed = json.loads(manifest.read_text(encoding="utf-8"))["crops"]
        self.assertEqual([(c["seq"], c["sha256"]) for c in listed], [(2, rows[1]["crop"]["sha256"])])  # chỉ ITEM gốc
        # Lô thật từ đúng manifest đó gửi đúng các crop trong manifest, không hơn không kém.
        approval = self.approval(manifest, name="approval-twin.json")
        real = self.http("real-twin", approval, manifest)
        feed_twin(real)
        real.drain()
        sent = [r["crop"]["sha256"] for r in results(real)[1] if r["request"]["state"] == "succeeded"]
        self.assertEqual(sent, [c["sha256"] for c in listed])
        self.assertEqual(len(FakeHttpClient.made[0].calls), collector.count)


class SealedSourceTests(GateCase):
    def test_sealed_names_are_refused_for_every_client_and_every_file(self):
        manifest = self.manifest()
        approval = self.approval(manifest)
        cfg = self.http_config(approval)
        sources = [SourceInfo("clip", "kiem-tra-chin_20261021-101500", (CLIP_SHA,)),
                   SourceInfo("clip", "do", (CLIP_SHA,), files=("do.mp4", "KIEM-TRA-kho_20261021-101500_p02.avi")),
                   SourceInfo("clip", "do", (CLIP_SHA,), files=("D:\\clips\\kiem-tra-dq-chin_1.avi",)),
                   SourceInfo("live_camera", "kiem-tra-camera")]
        all_flags = (GateFlags(), GateFlags(client="mock"), self.flags(approval, manifest),
                     self.flags(approval, manifest, dry_run_upload=True))
        for source in sources:
            for flags in all_flags:
                with self.assertRaises(SourceRefused, msg=(source, flags)):
                    open_client(cfg, flags, source, SCHEMA.sha256, MAPPING, environ={"OPENAI_API_KEY": KEY})
        self.assertEqual(FakeHttpClient.made, [])

    def test_the_runtime_refuses_before_writing_anything_even_with_an_injected_client(self):
        sealed = SourceInfo("clip", "plain", (CLIP_SHA,), files=("plain.avi", "kiem-tra-chin_1.avi"))
        for client in (None, FakeDecisionsClient()):
            with self.assertRaises(SourceRefused):
                self.runtime("sealed", config(), GateFlags(), source=sealed, client=client)
            self.assertFalse((self.folder / "sealed").exists())

    def test_kiem_tra_is_always_refused_and_the_config_can_only_add_a_prefix(self):
        # Chỉ là chuỗi tên: không có file nào. Cấu hình đặt tiền tố khác không bỏ được "kiem-tra-".
        for prefix in ("zzz-", "niem-phong-", "kiem-tra-"):
            cfg = config(sources={"refuse_sealed_prefix": prefix})
            sources = [SourceInfo("clip", "kiem-tra-chin_20261021-101500", (CLIP_SHA,)),
                       SourceInfo("clip", "do", (CLIP_SHA,), files=("do.mp4", "Kiem-Tra-kho_20261021-101500.avi")),
                       SourceInfo("clip", f"{prefix.upper()}1", (CLIP_SHA,))]  # tiền tố thêm vào cũng bị từ chối
            for source in sources:
                with self.assertRaises(SourceRefused, msg=(prefix, source)):
                    open_client(cfg, GateFlags(), source, SCHEMA.sha256, MAPPING)
                for client in (None, FakeDecisionsClient()):
                    with self.assertRaises(SourceRefused, msg=(prefix, source)):
                        self.runtime("sealed", cfg, GateFlags(), source=source, client=client)
                self.assertFalse((self.folder / "sealed").exists())
            client, report = open_client(cfg, GateFlags(), SourceInfo("clip", "do", (), files=("do.mp4",)),
                                         SCHEMA.sha256, MAPPING)
            self.assertIsInstance(client, FakeDecisionsClient)


class RuntimeHttpTests(GateCase):
    def test_http_forces_skip_on_suspected_duplicates_and_one_send_per_fruit(self):
        manifest = self.dry_run(1)
        approval = self.approval(manifest)
        cfg = self.http_config(approval, dedup={"action": "mark_only"})
        rt = self.http("forced", approval, manifest, cfg=cfg)
        self.assertEqual((rt.config["dedup"]["action"], rt.config["budget"]["max_sends_per_fruit"]), ("skip", 1))
        self.assertEqual(cfg["dedup"]["action"], "mark_only")  # bản của người gọi không đổi
        self.assertEqual(rt.config.sha256, cfg.sha256)
        self.assertEqual(rt.header["forced_config"], {"dedup.action": "skip"})
        self.assertEqual(rt.drain()["forced_config"], rt.header["forced_config"])
        # Cấu hình không qua build_config (3 lần gửi mỗi hạt): runtime vẫn ép về 1, vì chỉ có biến thể x1.
        data = copy.deepcopy(cfg.data)
        data["dedup"]["action"] = "skip"
        data["budget"]["max_sends_per_fruit"] = 3
        rt = self.http("forced-2", approval, manifest, cfg=dataclasses.replace(cfg, data=data))
        self.assertEqual((rt.config["budget"]["max_sends_per_fruit"], rt.forced),
                         (1, {"budget.max_sends_per_fruit": 1}))
        rt.drain()

    def test_the_worker_gets_the_manifest_set_and_a_persistent_sent_ledger(self):
        manifest = self.dry_run(1, 2)
        approval = self.approval(manifest)
        seen = {}

        def spy(*args, **kwargs):
            seen.clear()
            seen.update(kwargs)
            return mock.MagicMock()

        with mock.patch("decisions_shadow.runtime.ShadowWorker", side_effect=spy):
            rt = self.http("spy", approval, manifest)
        self.finish_sink(rt)
        crops = json.loads(manifest.read_text(encoding="utf-8"))["crops"]
        self.assertEqual(seen["allowed_crop_sha256"], frozenset(c["sha256"] for c in crops))
        self.assertIsInstance(seen["sent_counts"], SentLedger)
        self.assertEqual((seen["sent_counts"].max_sends, seen["approval_sha"]), (1, sha256_file(approval)))
        self.assertTrue(rt.budget.persist)
        with mock.patch("decisions_shadow.runtime.ShadowWorker", side_effect=spy):
            fake = self.runtime("spy-fake", config(), GateFlags())
        self.finish_sink(fake)
        self.assertNotIn("allowed_crop_sha256", seen)
        self.assertNotIn("sent_counts", seen)
        self.assertFalse(fake.budget.persist)

    def test_rerunning_the_same_batch_never_sends_the_same_fruit_again(self):
        manifest = self.dry_run(1, 2)
        approval = self.approval(manifest)
        first = self.http("run1", approval, manifest)
        self.assertEqual(first.gate.client, "http")
        Feeder(first)(1, 2)
        first.drain()
        header, rows = results(first)
        self.assertEqual([r["request"]["state"] for r in rows], ["succeeded", "succeeded"])
        self.assertEqual(len(FakeHttpClient.made[0].calls), 2)
        ledger = json.loads((self.state / f"sent-{sha256_file(approval)}.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(ledger["sent"]), sorted(r["crop"]["source_crop_sha256"] for r in rows))
        # Cùng lệnh, run_id mới, thư mục kết quả mới: không hạt nào được gửi lại.
        second = self.http("run2", approval, manifest)
        Feeder(second)(1, 2)
        second.drain()
        self.assertEqual(reasons(results(second)[1]), [["already_sent"], ["already_sent"]])
        self.assertEqual(FakeHttpClient.made[1].calls, [])

    def test_two_runs_that_loaded_the_ledger_together_never_both_send_a_fruit(self):
        manifest = self.dry_run(1)
        approval = self.approval(manifest)
        first = self.http("race1", approval, manifest)
        second = self.http("race2", approval, manifest)  # nạp sổ gửi khi sổ còn trống, như một tiến trình song song
        Feeder(first)(1)
        first.drain()
        Feeder(second)(1)
        second.drain()
        self.assertEqual(results(first)[1][0]["request"]["state"], "succeeded")
        row = results(second)[1][0]
        self.assertEqual(row["request"]["state"], "review_required")
        # Sổ gửi từ chối lần giữ lượt thứ hai (SentRefused) và worker ghi đúng lý do của nó; không gửi.
        self.assertEqual(row["derived"]["review_reasons"], ["already_sent"])
        self.assertEqual([len(client.calls) for client in FakeHttpClient.made], [1, 0])

    def test_a_crop_outside_the_approved_manifest_is_never_sent(self):
        manifest = self.dry_run(1)
        approval = self.approval(manifest)
        rt = self.http("outside", approval, manifest)
        Feeder(rt)(1, 2)
        rt.drain()
        rows = results(rt)[1]
        self.assertEqual([r["request"]["state"] for r in rows], ["succeeded", "review_required"])
        self.assertEqual(rows[1]["derived"]["review_reasons"], ["crop_not_in_manifest"])
        self.assertEqual(len(FakeHttpClient.made[0].calls), 1)

    def test_the_daily_limit_holds_across_runs_and_output_folders(self):
        manifest = self.dry_run(1, 2, 3)
        approval = self.approval(manifest)
        cfg = self.http_config(approval, budget={"max_requests_per_day": 2}, queue={"workers": 1})
        first = self.http("a/run", approval, manifest, cfg=cfg)
        Feeder(first)(1, 2)
        first.drain()
        second = self.http("b/run", approval, manifest, cfg=cfg)  # --decisions-out khác
        Feeder(second)(3)
        second.drain()
        self.assertEqual(reasons(results(first)[1]), [[], []])
        self.assertEqual(reasons(results(second)[1]), [["budget_exhausted"]])
        (day,) = self.state.glob("budget-*.json")
        self.assertEqual(json.loads(day.read_text(encoding="utf-8"))["requests"], 2)
        total = json.loads((self.state / f"approval-{sha256_file(approval)}.json").read_text(encoding="utf-8"))
        self.assertEqual(total["requests"], 2)
        # Hạt bị từ chối vì ngân sách chưa được gửi: lượt gửi đã giữ được trả lại, ngày sau vẫn gửi được.
        sent = json.loads((self.state / f"sent-{sha256_file(approval)}.json").read_text(encoding="utf-8"))["sent"]
        refused = results(second)[1][0]["crop"]["source_crop_sha256"]
        self.assertEqual((sorted(sent.values()), sent[refused]), ([0, 1, 1], 0))
        self.assertEqual(list((self.folder / "a").rglob("budget-*.json")) + list((self.folder / "b").rglob("*.lock")),
                         [])

    def test_one_budget_is_shared_by_every_clip_of_a_command(self):
        cfg = config(retry={"backoff_base_s": 0.0, "backoff_cap_s": 0.0}, queue={"workers": 1})
        shared = Budget(cfg, cap_requests=2)
        first = self.runtime("clip1", cfg, GateFlags(), budget=shared)
        Feeder(first)(1, 2)
        first.drain()
        second = self.runtime("clip2", cfg, GateFlags(), budget=shared)
        Feeder(second)(3)
        second.drain()
        self.assertEqual(reasons(results(first)[1]), [[], []])
        self.assertEqual(reasons(results(second)[1]), [["budget_exhausted"]])
        self.assertEqual((shared.run_requests, shared.persist), (2, False))
        self.assertFalse(self.state.exists())

    def test_a_failed_build_leaves_no_output_folder(self):
        with mock.patch("decisions_shadow.runtime.open_client", side_effect=RuntimeError("cổng hỏng")):
            with self.assertRaises(RuntimeError):
                self.runtime("gate-broke", config(), GateFlags())
        self.assertFalse((self.folder / "gate-broke").exists())
        with mock.patch("decisions_shadow.runtime.ShadowWorker", side_effect=TypeError("worker hỏng")):
            with self.assertRaises(TypeError):
                self.runtime("worker-broke", config(), GateFlags())
        self.assertFalse((self.folder / "worker-broke").exists())
        manifest = self.dry_run(1)
        approval = self.approval(manifest)
        self.state.mkdir(parents=True)
        (self.state / f"sent-{sha256_file(approval)}.json").write_text("{bad", encoding="utf-8")
        with self.assertRaises(StateError):
            self.http("ledger-broke", approval, manifest)
        self.assertFalse((self.folder / "ledger-broke").exists())


class BudgetStateTests(GateCase):
    def bound(self, cfg=None, sha="a" * 64, max_requests=100, max_usd=1.0, today="2026-10-21", **kwargs):
        budget = Budget(cfg or config(budget={"lock_wait_s": 0.2}), today=today, **kwargs)
        budget.bind_approval(sha, max_requests=max_requests, max_usd=max_usd, state_dir=self.state)
        return budget

    def test_the_run_cap_is_the_smallest_of_config_flag_and_approval(self):
        cfg = config(budget={"max_requests_per_run": 5})
        self.assertEqual((Budget(cfg).max_per_run, Budget(cfg, cap_requests=3).max_per_run), (5, 3))
        budget = self.bound(cfg, max_requests=2, cap_requests=4)
        self.assertEqual(budget.max_per_run, 2)
        self.assertEqual([budget.reserve() for _ in range(3)], [None, None, "budget_exhausted"])
        self.assertEqual(Budget(cfg, cap_requests=0).reserve(), "budget_exhausted")

    def test_the_approval_totals_hold_across_runs_and_days(self):
        first = self.bound(max_requests=3)
        self.assertEqual([first.reserve(), first.reserve()], [None, None])
        later = self.bound(max_requests=3, today="2026-10-22")  # lượt chạy khác, ngày khác
        self.assertEqual([later.reserve(), later.reserve()], [None, "budget_exhausted"])
        total = json.loads((self.state / f"approval-{'a' * 64}.json").read_text(encoding="utf-8"))
        self.assertEqual((total["requests"], total["approval_sha256"]), (3, "a" * 64))
        # max_usd là tổng của file duyệt: 2.000 token x 0,1 $/1M = 0,0002 $ mỗi lần giữ chỗ.
        cheap = self.bound(sha="b" * 64, max_usd=0.0005)
        self.assertEqual([cheap.reserve(), cheap.reserve(), cheap.reserve()], [None, None, "budget_exhausted"])
        self.assertEqual(self.bound(sha="b" * 64, max_usd=0.0005, today="2026-10-23").reserve(), "budget_exhausted")

    def test_the_daily_limit_holds_across_approvals_and_runs(self):
        cfg = config(budget={"max_requests_per_day": 3, "lock_wait_s": 0.2})
        a, b = self.bound(cfg, sha="a" * 64), self.bound(cfg, sha="b" * 64)
        self.assertEqual([a.reserve(), a.reserve(), b.reserve(), b.reserve()], [None, None, None, "budget_exhausted"])
        self.assertEqual(json.loads((self.state / "budget-2026-10-21.json").read_text(encoding="utf-8"))["requests"], 3)
        self.assertIsNone(self.bound(cfg, sha="b" * 64, today="2026-10-22").reserve())

    def test_settle_corrects_both_counters_with_the_real_tokens(self):
        budget = self.bound()
        self.assertIsNone(budget.reserve())
        budget.settle(None)  # không có usage: giữ mức ước tính
        budget.settle(1200)
        for name in (f"approval-{'a' * 64}.json", "budget-2026-10-21.json"):
            self.assertAlmostEqual(json.loads((self.state / name).read_text(encoding="utf-8"))["usd"], 1200 * 0.1 / 1e6)

    def test_a_damaged_counter_or_a_stale_lock_refuses_to_send(self):
        budget = self.bound()
        path = self.state / f"approval-{'a' * 64}.json"
        self.state.mkdir(parents=True, exist_ok=True)
        path.write_text("{bad", encoding="utf-8")
        self.assertEqual(budget.reserve(), "budget_state_error")
        self.assertEqual(path.read_text(encoding="utf-8"), "{bad")  # không đoán, không ghi đè
        path.write_text(json.dumps({"approval_sha256": "a" * 64, "requests": -1, "usd": 0.0}), encoding="utf-8")
        self.assertEqual(budget.reserve(), "budget_state_error")
        path.write_text(json.dumps({"approval_sha256": "b" * 64, "requests": 0, "usd": 0.0}), encoding="utf-8")
        self.assertEqual(budget.reserve(), "budget_state_error")
        path.unlink()
        (self.state / "budget.lock").write_text("pid 1\n", encoding="utf-8")
        self.assertEqual(budget.reserve(), "budget_lock_timeout")
        self.assertEqual(budget.run_requests, 0)

    def test_an_unbound_budget_never_touches_a_state_folder(self):
        budget = Budget(config(budget={"max_requests_per_run": 3}))
        self.assertEqual([budget.reserve() for _ in range(4)], [None, None, None, "budget_exhausted"])
        budget.settle(1000)
        self.assertFalse(budget.persist)
        self.assertFalse(self.state.exists())

    def test_the_state_folder_belongs_to_the_machine_not_to_a_code_folder(self):
        # Chạy từ worktree khác, từ app chính sau khi gộp hay sau khi dọn data/decisions: cùng một thư mục trạng thái.
        fake = Path("X:/fake-local-app-data")
        self.assertEqual(default_state_dir({"LOCALAPPDATA": str(fake)}), fake / "CoffeeSorterAI" / "decisions-state")
        self.assertEqual(default_state_dir({}), Path.home() / "CoffeeSorterAI" / "decisions-state")
        code = Path(__file__).resolve().parents[1]
        for folder in (default_state_dir(), default_state_dir({})):
            self.assertNotIn(code, folder.parents)
        # Không đưa state_dir là thư mục cố định (trong test đã bị trỏ sang chỗ tạm); dựng và đọc không tạo gì.
        self.assertEqual(StateStore().folder, self.default_state)
        self.assertEqual(SentLedger("a" * 64, 1).store.folder, self.default_state)
        budget = Budget(config())
        budget.bind_approval("a" * 64, max_requests=1, max_usd=1.0)
        self.assertEqual(budget.state()["state_dir"], str(self.default_state))
        self.assertFalse(self.default_state.exists())

    def test_one_budget_cannot_be_bound_to_two_approvals(self):
        budget = self.bound()
        budget.bind_approval("a" * 64, max_requests=100, max_usd=1.0, state_dir=self.state)  # clip sau: không đổi
        with self.assertRaises(ConfigError):
            budget.bind_approval("b" * 64, max_requests=100, max_usd=1.0, state_dir=self.state)


class SentLedgerTests(GateCase):
    def ledger(self, sha="a" * 64, max_sends=1):
        return SentLedger(sha, max_sends, state_dir=self.state, lock_wait_s=0.2)

    def test_a_send_is_written_before_it_happens_and_reloads_in_the_next_run(self):
        ledger = self.ledger()
        self.assertEqual(ledger.get("k", 0), 0)
        self.assertFalse(self.state.exists())  # chỉ đọc: không tạo gì
        ledger["k"] = 1
        saved = json.loads((self.state / f"sent-{'a' * 64}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"approval_sha256": "a" * 64, "sent": {"k": 1}})
        self.assertEqual(self.ledger().get("k", 0), 1)
        self.assertEqual(self.ledger(sha="b" * 64).get("k", 0), 0)  # file duyệt khác: sổ riêng

    def test_a_second_send_is_refused_even_from_a_stale_copy(self):
        first, second = self.ledger(), self.ledger()  # cả hai nạp khi sổ còn trống
        first["k"] = 1
        with self.assertRaises(SentRefused) as caught:
            second["k"] = 1
        self.assertEqual(caught.exception.reason, "already_sent")
        self.assertEqual(second.get("k", 0), 1)
        with self.assertRaises(SentRefused):
            first["k"] = 2  # vượt max_sends = 1
        saved = json.loads((self.state / f"sent-{'a' * 64}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["sent"], {"k": 1})

    def test_a_claim_given_back_before_any_send_removes_only_that_claim(self):
        mine = self.ledger(max_sends=2)
        mine["k"] = 1
        theirs = self.ledger(max_sends=2)  # một lượt chạy khác, nạp sau khi lượt này đã giữ
        theirs["k"] = 2
        mine["k"] = 0  # ngân sách từ chối lượt chạy này trước khi gửi: worker trả lại lượt đã giữ
        path = self.state / f"sent-{'a' * 64}.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["sent"], {"k": 1})
        self.assertEqual(mine.get("k", 0), 0)
        # Không ghi được thì giữ nguyên lượt đã giữ: đếm thừa, không bao giờ đếm thiếu.
        mine["j"] = 1
        (self.state / "budget.lock").write_text("pid 1\n", encoding="utf-8")
        mine["j"] = 0
        (self.state / "budget.lock").unlink()
        self.assertEqual((mine.get("j", 0), json.loads(path.read_text(encoding="utf-8"))["sent"]["j"]), (1, 1))

    def test_a_stale_lock_or_a_damaged_ledger_refuses(self):
        ledger = self.ledger(max_sends=2)
        self.state.mkdir(parents=True)
        (self.state / "budget.lock").write_text("pid 1\n", encoding="utf-8")
        with self.assertRaises(SentRefused) as caught:
            ledger["k"] = 1
        self.assertEqual(caught.exception.reason, "budget_lock_timeout")
        self.assertNotIn("k", ledger)
        with self.assertRaises(StateLockTimeout):
            self.ledger()
        (self.state / "budget.lock").unlink()
        (self.state / f"sent-{'a' * 64}.json").write_text("[]", encoding="utf-8")
        with self.assertRaises(StateError):
            self.ledger()


class ReplayCommandTests(GateCase):
    def setUp(self):
        super().setUp()
        self.models = [self.folder / "detector.onnx", self.folder / "classifier.onnx"]
        for path in self.models:
            path.write_bytes(path.name.encode())
        self.video = self.folder / "plain.avi"
        write_video(self.video, 90, FRUITS)
        self.clip_sha = replay.sha256_file(self.video)
        self.cfg_path = self.folder / "decisions_shadow.json"
        self.write_cfg()

    def write_cfg(self, **network):
        data = {"enabled": True, "client": "http", "crop": {"min_side_px": 10, "min_detector_conf": 0.5},
                "retry": {"backoff_base_s": 0.0}, "network": {"allow_network": True, **network}}
        self.cfg_path.write_text(json.dumps(data), encoding="utf-8")

    def tool(self, out, *extra):
        argv = [str(self.video), "--group", "chin", "--count", str(len(FRUITS)),
                "--set", f"detector={self.models[0]}", "--set", f"classifier={self.models[1]}",
                "--out", str(self.folder / "reports" / out), "--decisions-config", str(self.cfg_path),
                "--decisions-out", str(self.folder / out), *[str(a) for a in extra]]
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main(argv, ai=FakeAI(), decisions_state_dir=self.state)
        found = sorted((self.folder / "reports" / out).glob("replay_*.json"))
        return code, printed.getvalue(), json.loads(found[0].read_text(encoding="utf-8")) if found else None

    @staticmethod
    def records(report):
        lines = Path(report["decisions"]["results"]).read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines]
        return rows[0], rows[1:]

    def test_dry_run_then_the_approved_batch_then_a_rerun_that_sends_nothing(self):
        # 1. Dry-run đúng lệnh của lô, kể cả các cờ http: không mạng, MỘT manifest cho cả lệnh.
        code, printed, report = self.tool("dry", *HTTP, "--dry-run-upload")
        self.assertEqual(code, 0, printed)
        info = report["decisions_command"]["upload_manifest"]
        manifest = Path(info["path"])
        self.assertEqual((manifest.parent, info["sha256"]), (self.folder / "dry", sha256_file(manifest)))
        self.assertEqual(report["decisions"]["upload_manifest"], str(manifest))
        self.assertEqual((report["decisions"]["client"], report["decisions"]["gate"]["dry_run"]), ("fake", True))
        self.assertEqual(report["decisions"]["forced_config"], {"dedup.action": "skip"})  # như lô thật bên dưới
        self.assertIn("CHƯA gửi gì", printed)
        self.assertEqual(FakeHttpClient.made, [])
        self.assertFalse(self.state.exists())
        rows = json.loads(manifest.read_text(encoding="utf-8"))["crops"]
        crops = {c["sha256"] for c in rows}
        self.assertEqual(len(crops), len(rows))
        self.assertGreaterEqual(len(crops), 5)
        # 2. Chủ dự án duyệt đúng manifest đó; lô thật chỉ gửi các crop trong đó.
        approval = self.approval(manifest, allowed_sources=[{"name": "plain.avi", "sha256": self.clip_sha}],
                                 max_requests=len(rows))
        self.write_cfg(approval_sha256=sha256_file(approval))
        os.environ["OPENAI_API_KEY"] = KEY  # key giả; ShadowTestCase trả môi trường về như cũ
        real = (*HTTP, "--decisions-approval", approval, "--decisions-upload-manifest", manifest)
        code, printed, report = self.tool("real", *real)
        self.assertEqual(code, 0, printed)
        header, rows = self.records(report)
        self.assertEqual((header["client"], header["forced_config"]), ("http", {"dedup.action": "skip"}))
        sent = [r for r in rows if r["request"]["state"] == "succeeded"]
        self.assertEqual({r["crop"]["sha256"] for r in sent}, crops)
        self.assertEqual(len(FakeHttpClient.made[0].calls), len(crops))
        self.assertEqual(report["decisions_command"]["budget"]["run_requests"], len(crops))
        # 3. Chạy lại đúng lệnh đó, thư mục kết quả mới: không hạt nào được gửi lại.
        code, printed, report = self.tool("again", *real)
        self.assertEqual(code, 0, printed)
        rows = self.records(report)[1]
        self.assertEqual(FakeHttpClient.made[1].calls, [])
        self.assertEqual(sum(r["derived"]["review_reasons"] == ["already_sent"] for r in rows), len(crops))
        # Bộ đếm và sổ gửi nằm ở thư mục trạng thái, không ở --decisions-out.
        self.assertEqual(len(list(self.state.glob("budget-*.json"))), 1)
        self.assertTrue((self.state / f"sent-{sha256_file(approval)}.json").is_file())
        self.assertEqual(list((self.folder / "real").rglob("budget-*.json")), [])

    def test_setup_errors_are_refusals_not_tracebacks_and_leave_no_folder(self):
        # Cổng mock không có số: cấu hình bị từ chối ngay khi đọc, trước clip nào.
        self.cfg_path.write_text(json.dumps({"enabled": True, "client": "mock",
                                             "mock_endpoint": "http://127.0.0.1:/v1/decisions"}), encoding="utf-8")
        code, printed, report = self.tool("bad-port")
        self.assertEqual(code, 2)
        self.assertIn("KHÔNG CHẠY", printed)
        self.assertIn("mock_endpoint", printed)
        self.assertFalse((self.folder / "bad-port").exists())
        # Lỗi bất kỳ khi dựng nhánh shadow: clip bị từ chối bằng một câu báo, không traceback, không thư mục.
        self.write_cfg()
        with mock.patch.object(ShadowRuntime, "__init__", side_effect=RuntimeError("hỏng giữa chừng")):
            code, printed, report = self.tool("boom", "--decisions-client", "fake")
        self.assertEqual(code, 2)
        self.assertIn("Không dựng được nhánh shadow: hỏng giữa chừng", printed)
        self.assertFalse((self.folder / "boom").exists())
        # File duyệt là một danh sách: cổng đóng, lượt chạy vẫn xong, không request nào.
        approval = self.folder / "list.json"
        approval.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
        self.write_cfg(approval_sha256=sha256_file(approval))
        os.environ["OPENAI_API_KEY"] = KEY
        code, printed, report = self.tool("as-list", *HTTP, "--decisions-approval", approval)
        self.assertEqual(code, 0, printed)
        header = self.records(report)[0]
        self.assertEqual(header["client"], "null")
        self.assertIn("object JSON", " | ".join(header["gate"]["reasons"]))
        self.assertEqual(FakeHttpClient.made, [])

    def test_the_new_flags_are_checked_on_the_command_line(self):
        for argv in ([str(self.video), "--decisions-upload-manifest", "m.json"],
                     [str(self.video), "--decisions-config", str(self.cfg_path), "--decisions-out", "o",
                      "--decisions-max-requests", "-1"]):
            with self.assertRaises(SystemExit, msg=argv), contextlib.redirect_stderr(io.StringIO()):
                replay.parse_args(argv)

    def test_one_upload_manifest_and_one_budget_for_every_clip_of_a_command(self):
        second = self.folder / "plain2.avi"
        write_video(second, 90, OTHER_FRUITS)
        out = self.folder / "out"
        args = replay.parse_args([str(self.folder), "--decisions-config", str(self.cfg_path), "--decisions-out",
                                  str(out), "--decisions-client", "fake", "--dry-run-upload",
                                  "--decisions-max-requests", "3", "--set", f"detector={self.models[0]}",
                                  "--set", f"classifier={self.models[1]}"])
        run_name = "replay_buoi_all_20261021-101500"
        command = replay.decisions_command(args, run_name, state_dir=self.state)
        mode = replay.replay_mode(args)
        clip_reports, digests = [], []
        for video in (self.video, second):
            clip = replay.open_clip(video, False, "chin", len(FRUITS))
            digests.append(clip.files[0]["sha256"])
            settings, sources = replay.build_settings(None, False, None, args.set)
            shadow = replay.decisions_runtime(args, clip, settings, run_name, command=command)
            clip_reports.append(replay.run_clip(clip, settings, sources, FakeAI(), mode,
                                                replay.frame_range(None, clip, mode), None, 0.5, None, shadow))
        report = {}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(replay.finish_decisions(command, report, clip_reports))
        info = report["decisions_command"]["upload_manifest"]
        self.assertEqual(sorted(out.rglob("*manifest*.json")), [Path(info["path"])])  # một file cho cả lệnh
        manifest = json.loads(Path(info["path"]).read_text(encoding="utf-8"))
        self.assertEqual([(run["clip_name"], run["files"]) for run in manifest["runs"]],
                         [("plain", ["plain.avi"]), ("plain2", ["plain2.avi"])])
        # Một ngân sách cho cả lệnh: trần 3 tính chung cho hai clip.
        self.assertEqual((manifest["count"], info["count"]), (3, 3))
        self.assertEqual([r["decisions"]["upload_manifest_crops"] for r in clip_reports], [3, 0])
        self.assertIn(["budget_exhausted"], reasons(self.records(clip_reports[1])[1]))
        self.assertEqual({(r["decisions"]["upload_manifest"], r["decisions"]["upload_manifest_sha256"])
                          for r in clip_reports}, {(info["path"], info["sha256"])})
        # Lô thật dùng đúng manifest đó cho mọi clip của lệnh.
        approval = json.loads(self.approval(Path(info["path"]), max_requests=3).read_text(encoding="utf-8"))
        for digest in digests:
            source = SourceInfo("clip", "x", (digest,))
            self.assertEqual(check_upload_manifest(info["path"], approval, SCHEMA.sha256, MAPPING, source)[1], [])
        self.assertFalse(self.state.exists())

    def test_a_run_stopping_error_in_one_clip_stops_every_later_clip_of_the_command(self):
        class StopClient:
            """Như 401 của OpenAI: lỗi vĩnh viễn dừng cả lượt chạy. Chỉ đếm số lần được gọi."""

            name, is_null = "stop-client", False

            def __init__(self):
                self.calls = []

            def create(self, request, *, client_request_id, timeout_s=None):
                self.calls.append(client_request_id)
                raise PermanentError("auth", http_status=401, stop_run=True)

        self.cfg_path.write_text(json.dumps({"enabled": True, "crop": {"min_side_px": 10, "min_detector_conf": 0.5},
                                             "queue": {"workers": 1}}), encoding="utf-8")
        videos = [self.video, self.folder / "plain2.avi", self.folder / "plain3.avi"]
        write_video(videos[1], 90, OTHER_FRUITS)
        write_video(videos[2], 90, FRUITS)
        args = replay.parse_args([str(self.folder), "--decisions-config", str(self.cfg_path), "--decisions-out",
                                  str(self.folder / "out"), "--set", f"detector={self.models[0]}",
                                  "--set", f"classifier={self.models[1]}"])
        client = StopClient()
        run_name = "replay_buoi_all_20261021-101500"
        command = replay.decisions_command(args, run_name, client=client, state_dir=self.state)
        self.assertIsInstance(command["breaker"], Breaker)
        mode = replay.replay_mode(args)
        clip_reports = []
        for video in videos:
            clip = replay.open_clip(video, False, "chin", len(FRUITS))
            settings, sources = replay.build_settings(None, False, None, args.set)
            shadow = replay.decisions_runtime(args, clip, settings, run_name, command=command)
            self.assertIs(shadow.worker.breaker, command["breaker"])  # một bộ ngắt mạch cho cả lệnh
            clip_reports.append(replay.run_clip(clip, settings, sources, FakeAI(), mode,
                                                replay.frame_range(None, clip, mode), None, 0.5, None, shadow))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual([r["decisions"]["requests_sent"] for r in clip_reports], [1, 0, 0])
        found = [[reason for row in self.records(r)[1] if row["record_type"] == "decisions_shadow_result"
                  for reason in row["derived"]["review_reasons"]] for r in clip_reports]
        self.assertEqual(found[0].count("auth"), 1)
        for later in found[1:]:
            self.assertIn("breaker_open", later)
            self.assertNotIn("auth", later)
        report, printed = {}, io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertTrue(replay.finish_decisions(command, report, clip_reports))
        self.assertEqual(report["decisions_command"]["breaker"], {"stopped": "auth", "open": True})
        self.assertIn("ngắt mạch đã dừng cả lệnh (auth)", printed.getvalue())
        self.assertFalse(self.state.exists())


class BreakerScopeMockServerTests(ShadowTestCase):
    """Server giả trên 127.0.0.1 trả 401 cho mọi request (client mock, key giả cố định): ba clip của MỘT lệnh replay chỉ
    gửi đúng một request, vì mọi clip dùng chung bộ ngắt mạch của lệnh. Mọi kết nối khác 127.0.0.1 bị chặn."""

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.default_state = self.folder / "default-state-must-stay-empty"
        self.others = []
        connect = socket.socket.connect

        def loopback_only(sock, address):
            if not (isinstance(address, tuple) and address[0] == "127.0.0.1"):
                self.others.append(address)
                raise AssertionError(f"test mở kết nối tới {address}")
            return connect(sock, address)

        for patcher in (mock.patch("decisions_shadow.budget.STATE_DIR", self.default_state),
                        mock.patch.object(socket.socket, "connect", loopback_only)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server, _, self.port = decisions_mock_server.serve(0, {"sequence": ["401"] * 50})
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def tearDown(self):
        self.assertEqual(self.others, [])
        self.assertFalse(self.default_state.exists(), "thư mục trạng thái mặc định đã bị ghi")
        super().tearDown()

    def test_a_401_in_the_first_clip_means_no_later_clip_sends(self):
        cfg_path = self.folder / "decisions_shadow.json"
        cfg_path.write_text(json.dumps({"enabled": True, "client": "mock", "queue": {"workers": 1},
                                        "mock_endpoint": f"http://127.0.0.1:{self.port}/v1/decisions"}),
                            encoding="utf-8")
        args = replay.parse_args([str(self.folder), "--decisions-config", str(cfg_path), "--decisions-out",
                                  str(self.folder / "out")])
        command = replay.decisions_command(args, "replay_buoi_all_20261021-101500")
        summaries = []
        for name in ("clip1", "clip2", "clip3"):
            rt = ShadowRuntime(command["config"], command["schema"], RunInfo("replay", name, None, "do", CLIP_SHA),
                               self.folder / name, flags=command["flags"], source=SOURCE, budget=command["budget"],
                               breaker=command["breaker"])
            Feeder(rt)(1, 2, 3)
            summaries.append(rt.drain())
        self.assertEqual(len(self.server.state.received), 1)
        self.assertEqual([s["requests_sent"] for s in summaries], [1, 0, 0])
        self.assertEqual([s["breaker"]["stopped"] for s in summaries], ["auth"] * 3)
        self.assertEqual(command["budget"].state()["run_requests"], 1)


if __name__ == "__main__":
    unittest.main()
