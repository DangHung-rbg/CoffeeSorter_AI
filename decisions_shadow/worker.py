"""Worker nền của nhánh shadow (kế hoạch mục 5.3, 5.4): chọn crop, chống trùng, giữ chỗ ngân sách, gửi, thử lại có
giới hạn, đọc câu trả lời, ra mức, ghi bản ghi. Luồng AI chỉ `submit`; mọi việc chậm nằm ở đây.

Mỗi job ra đúng MỘT bản ghi: worker nhớ các fruit_key đã có bản ghi (không dựa vào trạng thái ledger), và vòng của
worker sống qua mọi ngoại lệ, kể cả ngoại lệ trong lúc ghi chính bản ghi lỗi.
"""

import dataclasses
import queue
import random
import re
import threading
import time
from pathlib import Path

from .budget import SentRefused
from .client import NetworkDisabled, PermanentError, RetryableError
from .contract import REVIEW, RequestState, ShadowJob, redact_message, safe_request_id
from .crops import eligible, select_stable_crop
from .mapping import QualityResult, derive_quality
from .parser import MalformedResponse, parse_response
from .request import build_request, encode_png, sha256_bytes

MODEL_NAME = re.compile(r"[A-Za-z0-9._:-]{1,64}")  # api.model chỉ được ghi khi đúng dạng này
USAGE_FIELD = re.compile(r"[A-Za-z0-9_]{1,64}")
USAGE_FIELDS_MAX = 32
# Job dự đoán chỉ check trùng đầy đủ khi đã chờ tới lúc mọi ITEM tới sau nó kịp đăng ký (_wait_for_later_items).
TWIN_CHECK_DONE = frozenset({"complete", "replay_ended"})


class Breaker:
    """N lỗi liên tiếp thì tạm dừng `cooldown_s`; lỗi key, lược đồ, hết hạn mức thì dừng cả lượt chạy.

    Một Breaker có thể dùng chung cho mọi worker của mọi lượt chạy trong một lệnh (replay đưa một Breaker cho cả lệnh,
    để lỗi dừng lượt chạy ở clip 1 cũng dừng các clip sau): mọi lần đọc và đổi trạng thái đều dưới một khóa, và lý do
    dừng ĐẦU TIÊN được giữ (lỗi dừng tới sau, từ worker hay clip khác, không ghi đè)."""

    def __init__(self, threshold, cooldown_s):
        self.threshold = int(threshold)
        self.cooldown_s = float(cooldown_s)
        self.failures = 0
        self.open_until = 0.0
        self.stopped = None
        self._lock = threading.Lock()

    def blocked(self):
        with self._lock:
            if self.stopped:
                return "breaker_open"
            if time.monotonic() < self.open_until:
                return "breaker_open"
            return None

    def success(self):
        with self._lock:
            self.failures = 0

    def failure(self, stop_run_reason=None):
        with self._lock:
            if stop_run_reason:
                if not self.stopped:
                    self.stopped = stop_run_reason
                return
            self.failures += 1
            if self.failures >= self.threshold:
                self.open_until = time.monotonic() + self.cooldown_s
                self.failures = 0

    def state(self):
        with self._lock:
            return {"stopped": self.stopped, "open": self.stopped is not None or time.monotonic() < self.open_until}


def empty_derived(reason):
    return QualityResult(REVIEW, True, [reason]).to_json()


def make_record(job, *, state, attempts=0, reason=None, crop=None, request=None, api=None, answers=None,
                derived=None, dedup=None, error=None, place=None):
    local = job.local_event
    record = {
        "record_type": "decisions_shadow_result",
        "schema_version": 1,
        "run": job.run.to_json(),
        "fruit_key": job.fruit_key,
        "seq": job.seq,
        "track_id": job.track_id,
        "group_id": job.group_id,
        "member_track_ids": list(job.member_track_ids),
        "excluded_behind_track_ids": list(job.excluded_behind_track_ids),
        "lane": job.lane,
        "local": {"route": local.get("route"), "color": local.get("color"), "confidence": local.get("confidence"),
                  "probabilities": local.get("probabilities"), "observations": local.get("observations"),
                  "predicted": local.get("predicted"), "item_bbox": local.get("bbox"),
                  "item_captured": local.get("captured"), "item_frame_id": job.item_frame_id,
                  "item_when_s": job.item_when_s},
        "frame_id": None,
        "frame_time_s": None,
        "timestamp": None,
        "bbox": None,
        "crop": crop,
        "request": {"state": state.value if isinstance(state, RequestState) else state, "attempts": attempts,
                    **(request or {})},
        "api": api,
        "answers": answers,
        "derived": derived if derived is not None else empty_derived(reason or "no_answer"),
        "dedup": dedup or {"phash": None, "suspected_duplicate_of": None, "guard_action": "none"},
        "error": error,
        "label_source_allowed": False,
    }
    if place:
        record.update(place)
    return record


def bare_record(run, fruit_key, reason, *, seq=None, track_id=None, lane=None, event=None, frame_id=None, when=None,
                error=None):
    """Bản ghi review_required tối thiểu, cùng hình dạng với make_record, cho khi không có job dùng được: event lỗi ở
    luồng AI, observer đã tắt, hoặc chính make_record lỗi. Không bao giờ ném lỗi."""
    event = event if isinstance(event, dict) else {}
    try:
        run_json = run.to_json()
    except Exception:  # noqa: BLE001
        run_json = None
    return {
        "record_type": "decisions_shadow_result",
        "schema_version": 1,
        "run": run_json,
        "fruit_key": fruit_key,
        "seq": seq,
        "track_id": track_id if track_id is not None else event.get("track_id"),
        "group_id": None,
        "member_track_ids": [],
        "excluded_behind_track_ids": [],
        "lane": lane if lane is not None else event.get("lane"),
        "local": {"route": event.get("route"), "color": event.get("color"), "confidence": event.get("confidence"),
                  "probabilities": event.get("probabilities"), "observations": event.get("observations"),
                  "predicted": event.get("predicted"), "item_bbox": event.get("bbox"),
                  "item_captured": event.get("captured"), "item_frame_id": frame_id, "item_when_s": when},
        "frame_id": None,
        "frame_time_s": None,
        "timestamp": None,
        "bbox": None,
        "crop": None,
        "request": {"state": RequestState.REVIEW.value, "attempts": 0},
        "api": None,
        "answers": None,
        "derived": empty_derived(reason),
        "dedup": {"phash": None, "suspected_duplicate_of": None, "guard_action": "none"},
        "error": error,
        "label_source_allowed": False,
    }


class _Arrival:
    """Một job đang được submit, kèm lúc luồng AI bắt đầu submit (time.monotonic)."""

    __slots__ = ("job", "submitted_s")

    def __init__(self, job, submitted_s):
        self.job = job
        self.submitted_s = submitted_s


class JobQueue(queue.Queue):
    """Hàng đợi job. Lúc NHẬN một job (dưới khóa của hàng, trước khi worker nào thấy nó), hàng ghi `enqueued_s` và dời
    `deadline_s` đúng bằng thời gian luồng AI đã chờ chỗ trong hàng: hạn job bắt đầu khi put thành công, không tính
    lúc chờ hàng có chỗ (kế hoạch 5.3)."""

    def _put(self, item):
        if isinstance(item, _Arrival):
            job = item.job
            if isinstance(job, ShadowJob):
                now = time.monotonic()
                job = dataclasses.replace(job, enqueued_s=now,
                                          deadline_s=job.deadline_s + max(0.0, now - item.submitted_s))
            item = job
        super()._put(item)


class ShadowWorker:
    def __init__(self, config, schema, client, sink, ledger, guard, budget, mapping_sha, crops_dir, *,
                 clock=None, approval_sha=None, config_sha=None, sent_counts=None, client_version="decisions_shadow/1",
                 upload_manifest=None, allowed_crop_sha256=None, breaker=None):
        self.config = config
        self.schema = schema
        self.client = client
        self.sink = sink
        self.ledger = ledger
        self.guard = guard
        self.budget = budget
        self.mapping_sha = mapping_sha
        self.crops_dir = Path(crops_dir) if crops_dir else None
        self.clock = clock or (lambda: None)  # `when` của khung mới nhất mà observer đã thấy
        self.approval_sha = approval_sha
        self.config_sha = config_sha
        # source_crop_sha256 -> số lần gửi. Chỉ dùng .get(key, 0) và [key] = value (runtime có thể đưa dict tự lưu).
        self.sent_counts = sent_counts if sent_counts is not None else {}
        self.client_version = client_version
        self.upload_manifest = upload_manifest  # list: chế độ --dry-run-upload ghi các crop sẽ gửi
        # Lô thật: chỉ gửi crop có sha256 PNG nằm trong upload-manifest đã duyệt. None: không giới hạn.
        self.allowed_crop_sha256 = (None if allowed_crop_sha256 is None
                                    else frozenset(str(value).lower() for value in allowed_crop_sha256))
        q = config["queue"]
        self.queue = JobQueue(maxsize=int(q["max_size"]))
        self.stop_event = threading.Event()
        # Luồng AI đang chờ chỗ trong hàng (replay --mode all/every): đồng hồ `when` của observer đứng yên, nên job dự
        # đoán đừng chờ ITEM tới sau nữa (không ITEM nào tới được cho tới khi hàng có chỗ).
        self.ai_blocked = threading.Event()
        self._blocked = 0
        self._blocked_lock = threading.Lock()
        self.accepting = True
        self.frames_done = False  # replay: không còn khung nào (job dự đoán không phải chờ ITEM tới sau)
        # Breaker chung của cả lệnh (cùng lớp Breaker), hoặc None: worker tự dựng Breaker của riêng nó.
        self.breaker = breaker if breaker is not None else Breaker(config["breaker"]["consecutive_failures"],
                                                                   config["breaker"]["cooldown_s"])
        self.completed = 0
        self.abandoned = 0
        self.errors = 0
        self.max_depth = 0
        self.requests_sent = 0
        self.duplicate_records = 0  # bản ghi thứ hai cho một fruit_key bị chặn (phải luôn là 0)
        self._count_lock = threading.Lock()
        self._sent_lock = threading.Lock()  # kiểm và tăng sent_counts nguyên tử
        self._written = set()  # fruit_key đã có bản ghi kết quả
        self._written_lock = threading.Lock()
        self._tls = threading.local()  # lúc worker này lấy job đang xử lý (queued_ms)
        rules = config["crop"]
        self._pick_last = lambda candidates: next(
            (c for c in reversed(tuple(candidates or ())) if eligible(c, rules) is None), None)
        self.threads = [threading.Thread(target=self._loop, args=(i,), daemon=True, name=f"decisions-worker-{i}")
                        for i in range(int(q["workers"]))]

    def start(self):
        for thread in self.threads:
            thread.start()

    # ------------------------------------------------------------- phía luồng AI
    def submit(self, job, block=False):
        """False nếu hàng đầy (put_nowait) hoặc worker đã ngừng nhận. block=True chỉ dùng ở replay --mode all/every."""
        if not self.accepting:
            return False
        arrival = _Arrival(job, time.monotonic())
        try:
            self.queue.put_nowait(arrival)
        except queue.Full:
            if not block or not self._put_waiting(arrival):
                return False
        depth = self.queue.qsize()
        if depth > self.max_depth:
            self.max_depth = depth
        return True

    def _put_waiting(self, arrival):
        """Chờ tới khi hàng có chỗ (backpressure của replay). `ai_blocked` bật suốt lúc chờ."""
        self._blocked_change(+1)
        try:
            while True:
                try:
                    self.queue.put(arrival, timeout=0.5)
                    return True
                except queue.Full:
                    if self.stop_event.is_set() or not any(t.is_alive() for t in self.threads):
                        return False
        finally:
            self._blocked_change(-1)

    def _blocked_change(self, delta):
        with self._blocked_lock:
            self._blocked += delta
            if self._blocked > 0:
                self.ai_blocked.set()
            else:
                self.ai_blocked.clear()

    def claim_record(self, fruit_key):
        """True (và nhớ lại) nếu fruit_key chưa có bản ghi kết quả; False nếu đã có. Mọi nơi ghi bản ghi đi qua đây."""
        with self._written_lock:
            if fruit_key in self._written:
                self.duplicate_records += 1
                return False
            self._written.add(fruit_key)
            return True

    def unclaim_record(self, fruit_key):
        """Trả lại fruit_key khi bản ghi đã nhận chỗ mà không tới được luồng ghi (để lần thử sau vẫn ghi được)."""
        with self._written_lock:
            self._written.discard(fruit_key)

    def close(self):
        """App dừng phiên: không nhận thêm, báo worker dừng, KHÔNG join. Job còn trong hàng ra stopped_before_send."""
        self.accepting = False
        self.stop_event.set()
        for _ in self.threads:
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass

    def wait_closed(self, timeout_s):
        """App, sau close(): chờ các worker thoát. Không job nào trong hàng được gửi nữa (chúng ra stopped_before_send);
        chỉ lần gửi đang chạy được chạy nốt, tới hạn của chính nó."""
        end = time.monotonic() + float(timeout_s)
        for thread in self.threads:
            thread.join(timeout=max(0.0, end - time.monotonic()))
        return {"completed": self.completed, "abandoned": self.abandoned,
                "workers_alive": sum(t.is_alive() for t in self.threads),
                "duplicate_records_blocked": self.duplicate_records}

    def drain(self, timeout_s):
        """Replay: chờ hàng rỗng và worker rảnh; quá hạn thì job còn lại ra stopped_before_send."""
        self.accepting = False
        self.frames_done = True
        deadline = time.monotonic() + float(timeout_s)
        while self.queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.02)
        if self.queue.unfinished_tasks:
            self.stop_event.set()
            end = time.monotonic() + 10
            while self.queue.unfinished_tasks and time.monotonic() < end:
                time.sleep(0.02)
        self.stop_event.set()
        for _ in self.threads:
            try:
                self.queue.put(None, timeout=2)
            except queue.Full:
                pass
        join = self.config["timeouts"]["connect_s"] + self.config["timeouts"]["read_s"] + 5
        for thread in self.threads:
            thread.join(timeout=join)
        return {"completed": self.completed, "abandoned": self.abandoned,
                "workers_alive": sum(t.is_alive() for t in self.threads),
                "duplicate_records_blocked": self.duplicate_records}

    # ------------------------------------------------------------- phía worker
    def _loop(self, index):
        try:
            while True:
                try:
                    job = self.queue.get(timeout=0.2)
                except queue.Empty:
                    if self.stop_event.is_set() and not self.accepting and self.queue.empty():
                        break
                    continue
                if job is None:
                    self.queue.task_done()
                    break
                self._tls.taken_s = time.monotonic()
                try:
                    self._process(job)
                except Exception as exc:  # noqa: BLE001 - lỗi một job không được giết worker
                    with self._count_lock:
                        self.errors += 1
                    self._internal_error(job, exc)
                finally:
                    self._tls.taken_s = None
                    self.queue.task_done()
        finally:
            self.sink.worker_done(index)

    def _internal_error(self, job, exc):
        """Ngoại lệ bất kỳ trong một job: job đó ra review_required(internal_error), đúng một bản ghi. Không bao giờ
        ném lỗi: nếu chính việc dựng bản ghi lỗi cũng lỗi thì còn bản ghi tối thiểu."""
        try:
            error = {"kind": "internal_error", "message": redact_message(f"{type(exc).__name__}: {exc}")}
        except Exception:  # noqa: BLE001 - ngay cả str(exc) cũng lỗi
            error = {"kind": "internal_error", "message": type(exc).__name__}
        try:
            self._final(job, None, "internal_error", error=error)
            return
        except Exception as again:  # noqa: BLE001
            error["while_recording"] = redact_message(f"{type(again).__name__}: {again}")
        try:
            record = bare_record(getattr(job, "run", None), getattr(job, "fruit_key", None), "internal_error",
                                 seq=getattr(job, "seq", None), track_id=getattr(job, "track_id", None),
                                 lane=getattr(job, "lane", None), event=getattr(job, "local_event", None),
                                 frame_id=getattr(job, "item_frame_id", None), when=getattr(job, "item_when_s", None),
                                 error=error)
            self._emit(job, record, "internal_error")
        except Exception:  # noqa: BLE001 - đã đếm ở worker_errors; không còn gì làm được
            pass

    def _final(self, job, record, reason=None, **fields):
        """Ghi bản ghi cuối của job (succeeded hoặc review_required) đúng một lần cho mỗi fruit_key.

        Không dựa vào trạng thái ledger: một ngoại lệ xảy ra SAU cạnh -> succeeded mà trước khi bản ghi tới luồng ghi
        vẫn phải ra một bản ghi (internal_error), dù ledger không còn đổi được.
        """
        with self._written_lock:
            if job.fruit_key in self._written:
                self.duplicate_records += 1
                return
        if record is None:
            note = None
            try:
                self.ledger.transition(job.fruit_key, RequestState.REVIEW, reason)
            except Exception as exc:  # noqa: BLE001 - ledger đã ở trạng thái cuối: vẫn ghi bản ghi
                note = redact_message(f"{type(exc).__name__}: {exc}")
            try:
                record = make_record(job, state=RequestState.REVIEW, attempts=self.ledger.attempts(job.fruit_key),
                                     reason=reason, **fields)
            except Exception as exc:  # noqa: BLE001
                error = dict(fields.get("error") or {"kind": "internal_error"})
                error["while_recording"] = redact_message(f"{type(exc).__name__}: {exc}")
                record = bare_record(job.run, job.fruit_key, reason, seq=job.seq, track_id=job.track_id,
                                     lane=job.lane, event=job.local_event, frame_id=job.item_frame_id,
                                     when=job.item_when_s, error=error)
            if note:
                record["request"]["ledger_note"] = note
        self._emit(job, record, reason)

    def _emit(self, job, record, reason=None):
        """Nhận fruit_key, đóng dấu thời gian và đưa bản ghi cho luồng ghi. Bản ghi thứ hai cho một hạt bị bỏ."""
        key = getattr(job, "fruit_key", None)
        if not self.claim_record(key):
            return
        try:
            self._stamp(job, record)
            self.sink.put(record)
        except BaseException:
            self.unclaim_record(key)
            raise
        with self._count_lock:
            self.completed += 1
            if reason == "stopped_before_send":
                self.abandoned += 1
        self._release(job)

    def _release(self, job):
        """Job xong: DuplicateGuard không phải giữ ITEM cũ vì nó nữa (tính luôn pHash của nó để thả crop)."""
        try:
            self.guard.release(job.seq, self._pick_last)
        except Exception:  # noqa: BLE001 - chỉ ảnh hưởng bộ nhớ của guard, không ảnh hưởng bản ghi
            pass

    def _stamp(self, job, record):
        """Thời gian đầu-cuối (time.monotonic): submit_wait_ms (luồng AI chờ chỗ trong hàng), queued_ms (hàng nhận job
        -> worker lấy job) và item_to_record_ms (ITEM -> bản ghi tới tay luồng ghi)."""
        request = record.get("request")
        if not isinstance(request, dict):
            return
        created = getattr(job, "created_s", None)
        enqueued = getattr(job, "enqueued_s", None)
        request["submit_wait_ms"] = _ms(enqueued, created)
        request["queued_ms"] = _ms(getattr(self._tls, "taken_s", None), enqueued)
        request["item_to_record_ms"] = _ms(time.monotonic(), created)

    def _backoff(self, job, attempt):
        r = self.config["retry"]
        delay = min(r["backoff_cap_s"], r["backoff_base_s"] * 2 ** (attempt - 1))
        jitter = random.Random(f"{job.fruit_key}:{attempt}").uniform(-r["jitter_fraction"], r["jitter_fraction"])
        return max(0.0, delay * (1 + jitter))

    def _wait_for_later_items(self, job):
        """Job dự đoán: chờ tới khi khung đã đi quá item_when + ttl, để ITEM thật tới sau nó kịp đăng ký.

        Trả về vì sao thôi chờ (ghi ở dedup.wait): "complete" (đồng hồ đã qua item_when + ttl), "replay_ended" (hết
        khung: mọi ITEM đã đăng ký), "ai_thread_blocked" (luồng AI đang chờ chỗ trong hàng nên đồng hồ đứng yên và
        không ITEM nào tới được cho tới khi worker nhả job), "deadline", "stopped" hoặc "no_item_when". Chỉ hai lý do
        đầu (TWIN_CHECK_DONE) là check trùng đầy đủ; với dedup.action = skip, các lý do khác làm job không được gửi
        (duplicate_check_incomplete), còn mark_only thì quyết bằng những gì đã biết lúc đó.
        """
        ttl = self.config["dedup"]["ttl_s"]
        if job.item_when_s is None:
            return "no_item_when"
        while True:
            latest = self.clock()
            if latest is not None and latest >= job.item_when_s + ttl:
                return "complete"
            if self.frames_done:
                return "replay_ended"
            if self.stop_event.is_set():
                return "stopped"
            if time.monotonic() >= job.deadline_s:
                return "deadline"
            if self.ai_blocked.is_set():
                return "ai_thread_blocked"
            self.ai_blocked.wait(0.05)

    def _reserve(self, source, max_sends, first):
        """Giữ lượt gửi của crop (chỉ trước lần gửi đầu) rồi giữ chỗ ngân sách. None nếu được gửi, nếu không thì lý do.

        sent_counts được kiểm và tăng NGUYÊN TỬ ngay khi lần gửi đầu bắt đầu, không phải lúc thành công: hai worker
        không bao giờ cùng gửi một crop, và một lần gửi lỗi mà có thể đã bị tính tiền vẫn được đếm. Ngân sách từ chối
        thì trả lại lượt gửi, vì chưa có gì được gửi.
        """
        if first:
            with self._sent_lock:
                count = self.sent_counts.get(source, 0)
                if count >= max_sends:
                    return "already_sent"
                try:
                    self.sent_counts[source] = count + 1
                except SentRefused as exc:
                    # Sổ gửi bền (http) không cho: crop đã gửi ở một lượt khác, hay không khóa/đọc được sổ. Sổ không
                    # đổi và chưa có gì được gửi.
                    return exc.reason
        try:
            refused = self.budget.reserve()
        except BaseException:
            if first:
                self._unclaim_send(source)
            raise
        if refused and first:
            self._unclaim_send(source)
        return refused

    def _unclaim_send(self, source):
        with self._sent_lock:
            self.sent_counts[source] = max(0, self.sent_counts.get(source, 0) - 1)

    def _send_begins(self, job, crop, png):
        """Lần gửi đầu sắp bắt đầu (đã giữ lượt gửi và ngân sách): lưu đúng các byte sẽ gửi, để một lần gửi timeout mà
        có thể đã bị tính tiền vẫn để lại crop; và ghi crop vào manifest của --dry-run-upload."""
        if self.crops_dir is not None and self.config["output"]["save_sent_crops"]:
            path = self.crops_dir / f"seq{job.seq:04d}.png"
            try:
                with open(path, "xb") as handle:
                    handle.write(png)
                crop["saved_path"] = str(path)
            except OSError as exc:
                crop["save_error"] = redact_message(f"{type(exc).__name__}: {exc}")
        if self.upload_manifest is not None:
            self.upload_manifest.append({"seq": job.seq, "lane": job.lane, "sha256": crop["sha256"],
                                         "bytes": len(png)})

    def _process(self, job):
        cfg = self.config
        if self.stop_event.is_set():
            return self._final(job, None, "stopped_before_send")
        if time.monotonic() > job.deadline_s:
            return self._final(job, None, "stale")
        rules = cfg["crop"]
        best, why, stats = select_stable_crop(job.candidates, rules, cfg["stability"]["min_frames"])
        crop = {"candidates": stats["candidates"], "eligible_candidates": stats["eligible_candidates"],
                "rejected": stats["rejected"]}
        if best is None:
            return self._final(job, None, why, crop=crop)
        crop.update({"crop_box": list(best.crop_box), "width": best.crop_box[2] - best.crop_box[0],
                     "height": best.crop_box[3] - best.crop_box[1], "detector_confidence": best.detector_conf,
                     "sharpness": stats.get("sharpness"), "gray_mean": stats.get("gray_mean"),
                     "max_overlap_other": best.max_overlap_other, "frame_id": best.frame_id,
                     "frame_time_s": best.frame_time_s, "timestamp": best.wall_time, "bbox": list(best.bbox)})
        place = {"frame_id": best.frame_id, "frame_time_s": best.frame_time_s, "timestamp": best.wall_time,
                 "bbox": list(best.bbox)}
        # Chống trùng: so pHash của lần thấy hợp lệ cuối cùng.
        dedup = {"phash": None, "suspected_duplicate_of": None, "guard_action": "none"}
        last = self._pick_last(job.candidates)
        if job.predicted:
            dedup["wait"] = self._wait_for_later_items(job)
            dedup["seen_until_when_s"] = self.clock()
        original = self.guard.check(job, last, self._pick_last)
        phash = self.guard._hash_of(job.seq, last)
        self._release(job)  # check xong: guard không phải giữ ITEM cũ vì job này nữa
        dedup["phash"] = None if phash is None else f"{phash:016x}"
        if original is not None:
            skip = cfg["dedup"]["action"] == "skip"
            dedup.update(suspected_duplicate_of=original, guard_action="skip" if skip else "marked")
            if skip:
                return self._final(job, None, "suspected_duplicate", crop=crop, dedup=dedup, **_spread(place))
        if job.predicted and cfg["dedup"]["action"] == "skip" and dedup["wait"] not in TWIN_CHECK_DONE:
            # Lô thật và dry-run (skip): job dự đoán thôi chờ trước khi ITEM thật tới sau nó kịp đăng ký (luồng AI bị
            # chặn vì hàng đầy, hết hạn job...), nên guard có thể đã bỏ sót cặp trùng. Không gửi: không giữ chỗ ngân
            # sách, không giữ lượt gửi, không gọi client, không vào upload manifest. Worker đang dừng thì vẫn là
            # stopped_before_send (đếm vào abandoned của drain). mark_only (pha 1) giữ như cũ: vẫn gửi.
            reason = "stopped_before_send" if dedup["wait"] == "stopped" else "duplicate_check_incomplete"
            return self._final(job, None, reason, crop=crop, dedup=dedup, **_spread(place))
        blocked = self.breaker.blocked()
        if blocked:
            return self._final(job, None, blocked, crop=crop, dedup=dedup, **_spread(place))
        if getattr(self.client, "is_null", False):
            return self._final(job, None, "network_disabled", crop=crop, dedup=dedup,
                               error={"kind": "network_disabled",
                                      "message": redact_message("; ".join(self.client.reasons), 500)},
                               **_spread(place))
        upscale = int(rules["upscale_factor"])
        png = encode_png(best.image, upscale)
        source_png = png if upscale == 1 else encode_png(best.image, 1)
        crop.update({"encoding": "png", "upscale": upscale, "bytes": len(png), "sha256": sha256_bytes(png),
                     "source_crop_sha256": sha256_bytes(source_png)})
        if self.allowed_crop_sha256 is not None and crop["sha256"] not in self.allowed_crop_sha256:
            # Lô thật chỉ gửi crop đã nằm trong upload-manifest đã duyệt: không giữ chỗ ngân sách, không gọi client.
            return self._final(job, None, "crop_not_in_manifest", crop=crop, dedup=dedup, **_spread(place))
        max_sends = int(cfg["budget"]["max_sends_per_fruit"])
        request = build_request(png, self.schema, cfg)
        info = {"client": self.client.name, "client_version": self.client_version,
                "decision_schema_sha256": self.schema.sha256, "config_sha256": self.config_sha,
                "approval_sha256": self.approval_sha, "possible_duplicate_billing": False, "history": []}
        attempts_allowed = int(cfg["retry"]["max_attempts"])
        timeout_s = cfg["timeouts"]["connect_s"] + cfg["timeouts"]["read_s"] + 2
        attempt = 0
        while True:
            attempt += 1
            first = attempt == 1
            if self.stop_event.is_set():
                return self._final(job, None, "stopped_before_send", crop=crop, dedup=dedup, request=info,
                                   **_spread(place))
            if time.monotonic() > job.deadline_s:
                return self._final(job, None, "stale", crop=crop, dedup=dedup, request=info, **_spread(place))
            blocked = self.breaker.blocked()
            if blocked:
                return self._final(job, None, blocked, crop=crop, dedup=dedup, request=info, **_spread(place))
            refused = self._reserve(crop["source_crop_sha256"], max_sends, first)
            if refused:
                return self._final(job, None, refused, crop=crop, dedup=dedup, request=info, **_spread(place))
            if first:
                self._send_begins(job, crop, png)
            self.ledger.transition(job.fruit_key, RequestState.PENDING)
            # Đúng giá trị của header X-Client-Request-Id: client gửi nguyên id đã an toàn, nên bản ghi tra được request.
            client_request_id = safe_request_id(f"cs-{job.run.run_id}-{job.seq:04d}-a{attempt}")
            info["client_request_id"] = client_request_id
            info["sent_at"] = _wall()
            with self._count_lock:
                self.requests_sent += 1
            try:
                result = self.client.create(request, client_request_id=client_request_id, timeout_s=timeout_s)
            except RetryableError as exc:
                reason = _reason(exc)
                info["possible_duplicate_billing"] |= bool(exc.possible_duplicate_billing)
                info["history"].append({"attempt": attempt, "client_request_id": client_request_id, "error": reason,
                                        "http_status": exc.http_status, "latency_ms": _round(exc.latency_ms),
                                        **_error_detail(exc.headers, exc.retry_after_s)})
                info.update(_headers(exc.headers))
                self.ledger.transition(job.fruit_key, RequestState.RETRYABLE, reason)
                self.breaker.failure()
                # Lần thử có thể đã bị tính tiền (timeout, lỗi TLS hay mất kết nối sau khi đã gửi xong request) được xử
                # như timeout: chỉ thử lại khi retry_on_timeout, vì không có khóa idempotency.
                like_timeout = reason == "timeout" or bool(exc.possible_duplicate_billing)
                retry = attempt < attempts_allowed and (not like_timeout or cfg["retry"]["retry_on_timeout"])
                if not retry:
                    return self._final(job, None, reason, crop=crop, dedup=dedup, request=info,
                                       error={"kind": "retryable", "reason": reason,
                                              "http_status": exc.http_status}, **_spread(place))
                delay = self._backoff(job, attempt)
                if cfg["retry"]["honor_retry_after"] and exc.retry_after_s is not None:
                    delay = max(delay, exc.retry_after_s)
                if time.monotonic() + delay > job.deadline_s:
                    return self._final(job, None, "stale", crop=crop, dedup=dedup, request=info, **_spread(place))
                if self.stop_event.wait(delay):
                    return self._final(job, None, "stopped_before_send", crop=crop, dedup=dedup, request=info,
                                       **_spread(place))
                continue
            except PermanentError as exc:
                reason = _reason(exc)
                info["history"].append({"attempt": attempt, "client_request_id": client_request_id, "error": reason,
                                        "http_status": exc.http_status, "latency_ms": _round(exc.latency_ms),
                                        **_error_detail(exc.headers)})
                info.update(_headers(exc.headers))
                self.breaker.failure(stop_run_reason=reason if exc.stop_run else None)
                return self._final(job, None, reason, crop=crop, dedup=dedup, request=info,
                                   error={"kind": "permanent", "reason": reason, "http_status": exc.http_status},
                                   **_spread(place))
            except NetworkDisabled as exc:
                if first:
                    self._unclaim_send(crop["source_crop_sha256"])  # không có kết nối nào: chưa gửi gì
                return self._final(job, None, "network_disabled", crop=crop, dedup=dedup, request=info,
                                   error={"kind": "network_disabled", "message": redact_message(exc)},
                                   **_spread(place))
            info.update(_headers(result.headers))
            info.update({"http_status": result.http_status, "latency_ms": _round(result.latency_ms)})
            try:
                parsed = parse_response(result.body, self.schema)
            except MalformedResponse as exc:
                self.breaker.failure()
                return self._final(job, None, "malformed_response", crop=crop, dedup=dedup, request=info,
                                   error={"kind": "malformed_response", "message": redact_message(exc)},
                                   **_spread(place))
            self.breaker.success()
            tokens, warnings = _input_tokens(parsed.usage)
            try:
                self.budget.settle(tokens)
            except Exception as exc:  # noqa: BLE001 - câu trả lời vẫn dùng được; chỉ phần chỉnh chi phí bị lỗi
                warnings.append(redact_message(f"budget_settle_failed:{type(exc).__name__}: {exc}", 200))
            # Chuỗi tự do của server không vào bản ghi: model chỉ khi đúng dạng tên model, usage chỉ các trường đếm.
            model, dropped = _api_model(parsed.model)
            warnings += dropped
            if warnings:
                info["warnings"] = warnings
            quality = derive_quality(parsed, self.schema, cfg)
            derived = quality.to_json()
            derived["mapping_sha256"] = self.mapping_sha
            derived["parser_warnings"] = list(parsed.warnings)
            self.ledger.transition(job.fruit_key, RequestState.SUCCEEDED)
            record = make_record(job, state=RequestState.SUCCEEDED, attempts=self.ledger.attempts(job.fruit_key),
                                 crop=crop, request=info, api={"model": model, "usage": _api_usage(parsed.usage),
                                                               "openai_version": info.get("openai_version")},
                                 answers=parsed.answers, derived=derived, dedup=dedup)
            record.update(place)
            return self._final(job, record)


def _input_tokens(usage):
    """(usage.input_tokens đã kiểm, cảnh báo). None (giữ ước tính đã giữ chỗ) khi thiếu, không phải số nguyên, là
    bool hay âm: một usage lạ không bao giờ làm hỏng một câu trả lời dùng được."""
    if not isinstance(usage, dict) or usage.get("input_tokens") is None:
        return None, []
    value = usage["input_tokens"]
    if not _count(value):
        return None, [f"usage_input_tokens_invalid:{type(value).__name__}"]
    return value, []


def _count(value):
    """Số đếm của usage: số nguyên không âm, không phải bool."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _api_usage(usage):
    """usage để ghi vào bản ghi: chỉ các trường đếm (tên [A-Za-z0-9_] tối đa 64 ký tự, giá trị theo _count), tối đa
    USAGE_FIELDS_MAX trường. Mọi thứ khác bị bỏ: chuỗi (có thể là key hay header server chép lại), dict lồng như
    input_tokens_details, số thực. None nếu response không có usage."""
    if not isinstance(usage, dict):
        return None
    kept = {}
    for name, value in usage.items():
        if len(kept) >= USAGE_FIELDS_MAX:
            break
        if isinstance(name, str) and USAGE_FIELD.fullmatch(name) and _count(value):
            kept[name] = value
    return kept


def _api_model(model):
    """(api.model để ghi, cảnh báo). Chỉ giữ model khớp MODEL_NAME; không thì None và một cảnh báo chỉ nêu độ dài (không
    chép chuỗi lạ, vì nó có thể là key hay header mà server chép lại)."""
    if model is None or (isinstance(model, str) and MODEL_NAME.fullmatch(model)):
        return model, []
    return None, [f"api_model_dropped:len={len(model) if isinstance(model, str) else 0}"]


def _reason(exc):
    """Lý do của RetryableError/PermanentError để ghi vào bản ghi (đã che, ngắn)."""
    return redact_message(getattr(exc, "reason", None) or type(exc).__name__, 120)


def _ms(later, earlier):
    if later is None or earlier is None:
        return None
    return round((later - earlier) * 1000.0, 3)


def _spread(place):
    """Các trường vị trí của crop đã chọn, để bản ghi review vẫn cho biết khung nào được chọn."""
    return {"place": place}


def _headers(headers):
    headers = headers if isinstance(headers, dict) else {}
    return {key: redact_message(headers[key], 200) if isinstance(headers[key], str) else headers[key]
            for key in ("x_request_id", "openai_processing_ms", "openai_version") if headers.get(key) is not None}


ERROR_DETAIL_KEYS = ("retry_after", "x_ratelimit_limit_requests", "x_ratelimit_remaining_requests",
                     "x_ratelimit_reset_requests", "x_ratelimit_limit_tokens", "x_ratelimit_remaining_tokens",
                     "x_ratelimit_reset_tokens", "error_code", "error_type", "error_message")


def _error_detail(headers, retry_after_s=None):
    """Chi tiết của MỘT lần thử lỗi, cho history: header giới hạn tốc độ, mã lỗi (client đã che key và cắt ngắn) và số
    giây Retry-After đã đọc được. Chỉ các giá trị có mặt."""
    headers = headers if isinstance(headers, dict) else {}
    detail = {key: redact_message(headers[key], 300) if isinstance(headers[key], str) else headers[key]
              for key in ERROR_DETAIL_KEYS if headers.get(key) is not None}
    if isinstance(retry_after_s, (int, float)) and not isinstance(retry_after_s, bool):
        detail["retry_after_s"] = round(float(retry_after_s), 3)
    return detail


def _round(value):
    return None if value is None else round(float(value), 1)


def _wall():
    from .crops import wall_time

    return wall_time()
