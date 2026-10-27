"""Lắp các phần của nhánh shadow cho một lượt chạy (một clip replay, hoặc một phiên app ở pha sau)."""

import copy
import dataclasses
import hashlib
import json
import threading
from pathlib import Path

from .budget import Budget, SentLedger
from .config import MAX_SENDS_PER_FRUIT, ConfigError
from .crops import CandidateBuffer, wall_time
from .dedup import DuplicateGuard, FruitLedger
from .gate import CROP_VARIANT, GateReport, SourceRefused, open_client, sealed_problem
from .mapping import mapping_sha256
from .observer import ShadowObserver
from .sink import SinkThread
from .worker import ShadowWorker

PACKAGE = Path(__file__).resolve().parent


def code_sha256():
    """sha256 của mọi file .py và .json trong package, để mỗi bản ghi biết code nào đã tạo ra nó."""
    digest = hashlib.sha256()
    for path in sorted(PACKAGE.rglob("*")):
        if path.suffix in (".py", ".json") and "__pycache__" not in path.parts:
            digest.update(path.relative_to(PACKAGE).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def effective_config(config, gate):
    """(cấu hình dùng cho lượt chạy này, các giá trị đã bị ép). Khi cổng đã mở client http, và ở --dry-run-upload (để
    upload manifest chỉ có đúng các crop mà lô thật sẽ gửi): hạt nghi trùng bị bỏ, không gửi (dedup.action = skip), và
    số lần gửi mỗi hạt là giá trị nhỏ nhất giữa cấu hình, MAX_SENDS_PER_FRUIT (= 1, chỉ có biến thể x1) và file duyệt
    (chỉ lô thật: dry-run không đọc file duyệt). sha256 của cấu hình vẫn là sha của file đã đọc; các giá trị bị ép
    được ghi riêng vào header và summary."""
    if gate.client != "http" and not gate.dry_run:
        return config, {}
    data = copy.deepcopy(config.data)
    forced = {}
    if data["dedup"]["action"] != "skip":
        data["dedup"]["action"] = forced["dedup.action"] = "skip"
    caps = [int(data["budget"]["max_sends_per_fruit"]), MAX_SENDS_PER_FRUIT]
    if gate.client == "http":
        caps.append(int(gate.caps["max_sends_per_fruit"]))
    sends = min(caps)
    if sends != data["budget"]["max_sends_per_fruit"]:
        data["budget"]["max_sends_per_fruit"] = forced["budget.max_sends_per_fruit"] = sends
    return dataclasses.replace(config, data=data), forced


class DryRunManifest:
    """Các crop SẼ gửi của một lệnh --dry-run-upload, qua mọi lượt chạy của lệnh (mọi clip của một buổi quay).

    File duyệt chỉ gắn với MỘT upload_manifest_sha256, nên một lệnh replay ghi đúng một manifest. Một ShadowRuntime
    dựng không có manifest chung thì tự ghi manifest của riêng nó (upload-manifest.json trong thư mục kết quả)."""

    def __init__(self):
        self.runs = []
        self.crops = []
        self.facts = None  # lược đồ, mapping, biến thể và giá ước tính: phải như nhau ở mọi lượt chạy

    def add_run(self, runtime, entries):
        facts = {"decision_schema_sha256": runtime.schema.sha256, "mapping_sha256": runtime.mapping_sha,
                 "config_sha256": runtime.config.sha256, "upscale_factor": int(runtime.config["crop"]["upscale_factor"]),
                 "crop_variant": f"x{int(runtime.config['crop']['upscale_factor'])}",
                 "estimate_tokens_per_request": runtime.budget.estimate_tokens,
                 "estimated_usd_per_request": runtime.budget.estimate_usd}
        if self.facts is not None and facts != self.facts:
            raise ConfigError("Các clip của một lệnh dry-run phải cùng cấu hình, lược đồ và mapping.")
        self.facts = facts
        rows = sorted(entries, key=lambda row: row["seq"])
        source = runtime.source
        self.runs.append({"run_id": runtime.run.run_id, "clip_name": runtime.run.clip_name, "source_name": source.name,
                          "clip_sha256": list(source.sha256), "files": list(source.files), "crops": len(rows)})
        self.crops.extend({"run_id": runtime.run.run_id, "clip_name": runtime.run.clip_name, **row} for row in rows)

    @property
    def count(self):
        return len(self.crops)

    @property
    def estimated_usd(self):
        return round(self.count * (self.facts or {}).get("estimated_usd_per_request", 0.0), 6)

    def to_json(self):
        return {"record_type": "decisions_upload_manifest", "schema_version": 1, "created": wall_time(),
                "dry_run_upload": True,
                "note": "Các crop SẼ gửi; CHƯA gửi gì. Chủ dự án duyệt đúng các con số này và ghi sha256 của file "
                        "vào upload_manifest_sha256 của file duyệt.",
                **(self.facts or {"crop_variant": CROP_VARIANT}), "count": self.count,
                "estimated_usd": self.estimated_usd, "runs": list(self.runs), "crops": list(self.crops)}

    def write(self, path):
        """Ghi file MỚI (không ghi đè); trả về (đường dẫn, sha256 của đúng các byte đã ghi)."""
        data = json.dumps(self.to_json(), ensure_ascii=False, indent=2).encode("utf-8")
        with open(path, "xb") as handle:
            handle.write(data)
        return Path(path), hashlib.sha256(data).hexdigest()


class ShadowRuntime:
    def __init__(self, config, schema, run, out_dir, *, flags, source, block_submit=False, client=None, log=None,
                 models=None, environ=None, dry_run_upload=False, budget=None, manifest=None, state_dir=None,
                 breaker=None, on_record=None, on_finished=None):
        """budget: Budget dùng chung cho mọi lượt chạy của một lệnh (None: Budget riêng). breaker: worker.Breaker dùng
        chung cho mọi lượt chạy của một lệnh, để lỗi dừng lượt chạy (401, 403, 400, 3xx, hết hạn mức, key bị trả lại) ở
        một clip dừng cả các clip sau (None: worker tự dựng Breaker riêng). manifest: DryRunManifest chung của lệnh
        dry-run (None: lượt chạy tự ghi upload-manifest.json). state_dir: thư mục trạng thái của client http (None: thư
        mục cố định của máy, budget.STATE_DIR; test đưa thư mục tạm). on_record: hàm gọi trong luồng ghi với mỗi bản ghi
        đã ghi xuống file (app: một dòng trên khung log). on_finished: hàm gọi với summary (hoặc None nếu lỗi) khi
        finish_in_background xong."""
        if config["decision_schema_sha256"] and config["decision_schema_sha256"] != schema.sha256:
            raise ConfigError("sha256 của lược đồ khác decision_schema_sha256 trong cấu hình.")
        # Clip kiểm tra niêm phong ("kiem-tra-*", cố định, cộng tiền tố thêm của cấu hình): từ chối với MỌI client,
        # trước khi dựng hay ghi bất cứ gì (cổng còn kiểm lại).
        refused = sealed_problem(source, config["sources"]["refuse_sealed_prefix"])
        if refused:
            raise SourceRefused(refused)
        self.out_dir = Path(out_dir)
        if self.out_dir.exists():
            raise ConfigError(f"Thư mục kết quả shadow {self.out_dir} đã có; không ghi đè.")
        dry_run = bool(dry_run_upload or flags.dry_run_upload)
        if dry_run and not flags.dry_run_upload:
            flags = dataclasses.replace(flags, dry_run_upload=True)
        self.schema = schema
        self.run = run
        self.source = source
        self.mapping_sha = mapping_sha256(schema, config)
        if client is None:
            client, gate = open_client(config, flags, source, schema.sha256, self.mapping_sha, environ)
        else:
            gate = GateReport(getattr(client, "name", "injected"), False, ["client tiêm từ test"], dry_run=dry_run)
        self.client = client
        self.gate = gate
        config, self.forced = effective_config(config, gate)
        self.config = config
        self.budget = budget if budget is not None else Budget(config)
        extra = {}
        if gate.client == "http":
            # Chỉ client http ghi trạng thái: trần theo ngày và theo file duyệt, sổ gửi qua mọi lượt chạy, và chỉ các
            # crop có trong upload manifest đã duyệt.
            self.budget.bind_approval(gate.approval_sha256, max_requests=gate.caps["max_requests"],
                                      max_usd=gate.caps["max_usd"], state_dir=state_dir)
            extra["sent_counts"] = SentLedger(gate.approval_sha256, config["budget"]["max_sends_per_fruit"],
                                              state_dir=state_dir, lock_wait_s=config["budget"]["lock_wait_s"])
            extra["allowed_crop_sha256"] = gate.allowed_crop_sha256
        self.ledger = FruitLedger(config["retry"]["max_attempts"])
        d = config["dedup"]
        self.guard = DuplicateGuard(d["ttl_s"], d["adjacent_lanes"], d["require_predicted"], d["phash_max_hamming"])
        s, c = config["stability"], config["crop"]
        self.buffer = CandidateBuffer(c["margin_fraction"], c["border_px"], s["max_candidates_per_track"],
                                      s["keep_s"])
        self.upload_manifest = [] if dry_run else None
        self.manifest = manifest
        self.code_sha = code_sha256()
        self.header = {
            "record_type": "run_header", "schema_version": 1, "run": run.to_json(), "created": wall_time(),
            "mode": "shadow", "client": gate.client, "gate": gate.to_json(), "config_sha256": config.sha256,
            "config_path": config.path, "decision_schema": schema.name, "decision_schema_sha256": schema.sha256,
            "mapping_sha256": self.mapping_sha, "code_sha256": self.code_sha, "models": models,
            "dry_run_upload": dry_run, "forced_config": dict(self.forced), "label_source_allowed": False,
        }
        # Thư mục kết quả chỉ được tạo khi cổng và client đã dựng xong: lỗi ở trên không để lại thư mục rỗng.
        self.out_dir.mkdir(parents=True, exist_ok=False)
        self.sink = None
        crops_dir = self.out_dir / "crops"
        try:
            crops_dir.mkdir()
            workers = int(config["queue"]["workers"])
            self.sink = SinkThread(self.out_dir / "results.jsonl", self.header, workers, on_record=on_record)
            self.observer = ShadowObserver(self, block_submit=block_submit,
                                           max_errors=config["observer"]["max_errors"], log=log)
            self.worker = ShadowWorker(config, schema, client, self.sink, self.ledger, self.guard, self.budget,
                                       self.mapping_sha, crops_dir, clock=lambda: self.observer.last_when,
                                       approval_sha=gate.approval_sha256, config_sha=config.sha256,
                                       upload_manifest=self.upload_manifest, breaker=breaker, **extra)
        except BaseException:
            self._discard(crops_dir)
            raise
        self.sink.start()
        self.worker.start()
        self.closed = False
        self.summary = None
        self.on_finished = on_finished
        self._finisher = None

    def _discard(self, crops_dir):
        """Dựng hỏng giữa chừng: xóa đúng những gì vừa tạo (thư mục mới, rỗng), để không để lại thư mục kết quả."""
        if self.sink is not None:
            self.sink.handle.close()  # luồng ghi chưa chạy: file chỉ vừa được mở, còn rỗng
        (self.out_dir / "results.jsonl").unlink(missing_ok=True)
        for folder in (crops_dir, self.out_dir):
            try:
                folder.rmdir()
            except OSError:
                pass

    def close(self):
        """App dừng phiên: không join (kế hoạch mục 5.3)."""
        if not self.closed:
            self.closed = True
            self.worker.close()

    def finish_in_background(self):
        """App dừng phiên (kế hoạch mục 5.3): close() ngay, nên sau khi bấm Dừng không job nào trong hàng được gửi nữa
        (chúng ra stopped_before_send); chỉ lần gửi đang chạy được chạy nốt. Một luồng nền chờ worker thoát, đóng file
        kết quả, ghi summary.json rồi gọi on_finished; luồng GUI và luồng AI không chờ. App tắt trước khi xong thì luồng
        nền mất theo; results.jsonl vẫn đủ các dòng đã ghi (mỗi dòng được flush)."""
        if self._finisher is not None or self.summary is not None:
            return
        self.close()
        self._finisher = threading.Thread(target=self._finish, daemon=True, name="decisions-finish")
        self._finisher.start()

    def finish_now(self):
        """Như finish_in_background nhưng chờ ngay tại chỗ (cổng đóng: không có lần gửi nào để chờ)."""
        if self._finisher is not None or self.summary is not None:
            return self.summary
        self.close()
        return self._finish()

    def _finish(self):
        try:
            timeouts = self.config["timeouts"]
            drained = self.worker.wait_closed(timeouts["connect_s"] + timeouts["read_s"] + 5)
            self.sink.join(timeout=10)
            summary = self._write_summary(drained)
        except Exception:  # noqa: BLE001 - luồng nền không có ai để báo lỗi ngoài on_finished(None)
            summary = None
        if self.on_finished is not None:
            try:
                self.on_finished(summary)
            except Exception:  # noqa: BLE001
                pass
        return summary

    def drain(self, timeout_s=None):
        """Replay: chờ mọi job xong rồi đóng file; trả về và ghi summary.json."""
        if self.summary is not None:
            return self.summary
        timeout_s = self.config["timeouts"]["job_deadline_s"] + 5 if timeout_s is None else timeout_s
        self.closed = True
        drained = self.worker.drain(timeout_s)
        self.sink.join(timeout=10)
        return self._write_summary(drained)

    def _write_summary(self, drained):
        self.summary = {
            "results": str(self.out_dir / "results.jsonl"),
            "client": self.gate.client,
            "gate": self.gate.to_json(),
            "dry_run_upload": self.upload_manifest is not None,
            "forced_config": dict(self.forced),
            "decisions_drain": drained,
            "observer": self.observer.stats(),
            "worker_errors": self.worker.errors,
            "requests_sent": self.worker.requests_sent,
            "max_queue_depth": self.worker.max_depth,
            "expired_without_item": self.buffer.expired_groups,
            "same_lane_close_pairs": self.guard.same_lane_close_pairs,
            "ledger": self.ledger.counts(),
            "open_after_drain": self.ledger.open_keys(),
            "breaker": self.worker.breaker.state(),
            "budget": self.budget.state(),
            "sink": self.sink.stats(),
            "decision_schema_sha256": self.schema.sha256,
            "mapping_sha256": self.mapping_sha,
            "config_sha256": self.config.sha256,
            "code_sha256": self.code_sha,
        }
        if self.upload_manifest is not None:
            # Dry-run: các crop SẼ gửi. Với manifest chung của lệnh, replay ghi một file cho cả lệnh sau clip cuối.
            self.summary["upload_manifest_crops"] = len(self.upload_manifest)
            target = self.manifest if self.manifest is not None else DryRunManifest()
            target.add_run(self, self.upload_manifest)
            if self.manifest is None:
                path, digest = target.write(self.out_dir / "upload-manifest.json")
                self.summary["upload_manifest"] = str(path)
                self.summary["upload_manifest_sha256"] = digest
        with open(self.out_dir / "summary.json", "x", encoding="utf-8") as handle:
            json.dump(self.summary, handle, ensure_ascii=False, indent=2)
        return self.summary
