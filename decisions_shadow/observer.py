"""Phần chạy trong luồng AI (kế hoạch mục 2.1, 5.1-5.4): chép crop mỗi khung, và lúc ITEM thì gom crop của hạt,
đăng ký job, `put_nowait` vào hàng đợi. Không bao giờ ném lỗi ra ngoài, không ghi file, không gọi mạng.

Mỗi event ITEM đưa cho observer có đúng một bản ghi: job vào hàng thì worker ghi; hàng đầy, event lỗi, hay observer đã
tự tắt thì observer đưa một bản ghi review_required cho luồng ghi (chỉ SimpleQueue.put). Một event lỗi chỉ hỏng chính
nó: các event khác của khung và việc dọn bộ đệm vẫn chạy.

Observer tự đo thời gian của nó trên luồng AI, mỗi khung một mẫu: on_crops + observe_events (stats()["hook_ms"]).
"""

import copy
import math
import random
import time
from array import array

from .contract import RequestState, ShadowJob, redact_message
from .worker import bare_record, make_record

HOOK_SAMPLES = 200_000  # số mẫu tối đa giữ để tính phân vị (1,6 MB); vượt thì lấy mẫu đại diện (reservoir)


class HookTimer:
    """Thời gian của nhánh shadow trên luồng AI, mỗi khung một mẫu (ms). Bộ nhớ có giới hạn: tối đa `cap` mẫu cho
    phân vị (lấy mẫu reservoir khi vượt, hạt giống cố định), cộng số khung, max và trung bình của MỌI khung.
    Chỉ luồng AI gọi add()."""

    def __init__(self, cap=HOOK_SAMPLES, seed=0):
        self.cap = int(cap)
        self.samples = array("d")
        self.n = 0
        self.total = 0.0
        self.max = 0.0
        self._random = random.Random(seed)

    def add(self, ms):
        self.n += 1
        self.total += ms
        if ms > self.max:
            self.max = ms
        if len(self.samples) < self.cap:
            self.samples.append(ms)
        else:
            slot = self._random.randrange(self.n)
            if slot < self.cap:
                self.samples[slot] = ms

    def summary(self):
        if not self.n:
            return {"n": 0, "p50": None, "p95": None, "p99": None, "max": None, "mean": None}
        ordered = sorted(self.samples)

        def pick(q):  # phân vị kiểu nearest-rank
            return round(ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))], 4)

        return {"n": self.n, "p50": pick(0.50), "p95": pick(0.95), "p99": pick(0.99), "max": round(self.max, 4),
                "mean": round(self.total / self.n, 4)}


class ShadowObserver:
    def __init__(self, runtime, block_submit=False, max_errors=10, log=None):
        self.runtime = runtime
        self.block = block_submit
        self.max_errors = int(max_errors)
        self.log = log
        self.enabled = True
        self.errors = 0
        self.last_error = None
        self.last_when = None
        self.frames = 0
        self.jobs = 0
        self.queue_full = 0
        self.anomalies = 0
        self.event_errors = 0  # event ITEM lỗi trong luồng AI (mỗi event đó vẫn có một bản ghi internal_error)
        self.disabled_items = 0  # ITEM tới sau khi observer đã tự tắt (bản ghi observer_disabled)
        self.hook = HookTimer()
        self._crops_s = 0.0  # thời gian on_crops của khung đang xử lý, cộng vào mẫu ở observe_events
        self._bad_events = 0

    def _failed(self, exc):
        self.errors += 1
        self.last_error = redact_message(f"{type(exc).__name__}: {exc}")
        if self.errors >= self.max_errors and self.enabled:
            self.enabled = False
            if self.log:
                try:
                    self.log(f"Shadow Decisions: TẮT cho lượt chạy này sau {self.errors} lỗi ({self.last_error}).")
                except Exception:  # noqa: BLE001
                    pass

    def on_crops(self, frame, frame_id, when, sightings, raw_boxes):
        started = time.perf_counter()
        try:
            if when is not None:
                self.last_when = when  # đồng hồ của job dự đoán: vẫn chạy khi observer đã tắt
            if not self.enabled:
                return
            self.frames += 1
            if sightings:
                self.runtime.buffer.add(frame, frame_id, when, sightings, raw_boxes)
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)
        finally:
            self._crops_s += time.perf_counter() - started

    def on_events(self, events, groups, frame_id, when):
        try:
            for event in events or ():
                progress = {}
                try:
                    if isinstance(event, UncopiedEvent):
                        raise EventCopyError(event.error)  # không có bản sao để dựng job: bản ghi internal_error
                    if self.enabled:
                        self._job(event, groups, frame_id, when, progress)
                    else:
                        self._unhandled(event, frame_id, when, progress, "observer_disabled")
                except Exception as exc:  # noqa: BLE001 - chỉ event này hỏng; vẫn phải có bản ghi của nó
                    self.event_errors += 1
                    self._failed(exc)
                    try:
                        self._unhandled(event, frame_id, when, progress, "internal_error",
                                        error={"kind": "internal_error",
                                               "message": redact_message(f"{type(exc).__name__}: {exc}")})
                    except Exception as again:  # noqa: BLE001
                        self._failed(again)
            if self.enabled:
                self.runtime.buffer.prune(groups, when if when is not None else self.last_when)
        except Exception as exc:  # noqa: BLE001
            self._failed(exc)

    def _job(self, event, groups, frame_id, when, progress):
        rt = self.runtime
        created = time.monotonic()
        progress["started_s"] = created
        seq = int(event["seq"])
        key = f"{rt.run.run_id}:{seq}"
        if not rt.ledger.begin(key):
            self.anomalies += 1  # cùng seq hai lần: không bao giờ gửi lần hai
            return
        progress.update(key=key, seq=seq)
        carrier = int(event["track_id"])
        group = groups.get(carrier, (carrier, False))[0]
        candidates, used, excluded = rt.buffer.take_group(group, groups, carrier=carrier)
        job = ShadowJob(
            fruit_key=key, run=rt.run, seq=seq, track_id=carrier, group_id=int(group), member_track_ids=used,
            excluded_behind_track_ids=excluded, lane=int(event["lane"]), predicted=bool(event.get("predicted")),
            local_event=event, candidates=tuple(candidates), item_frame_id=frame_id, item_when_s=when,
            created_s=created, deadline_s=created + rt.config["timeouts"]["job_deadline_s"],
        )
        rt.guard.register(job)
        self.jobs += 1
        if rt.worker.submit(job, block=self.block):
            progress["handed"] = True  # từ đây worker ghi bản ghi của hạt này
            return
        self.queue_full += 1
        rt.ledger.transition(key, RequestState.REVIEW, "queue_full")
        record = make_record(job, state=RequestState.REVIEW, reason="queue_full")
        self._put(key, record, created, progress)
        rt.guard.release(seq)  # job này không bao giờ check: guard không giữ ITEM cũ vì nó

    def _unhandled(self, event, frame_id, when, progress, reason, error=None):
        """Bản ghi review_required cho một event không thành job trong hàng (observer đã tắt, hoặc lỗi ở luồng AI).
        Không ghi gì nếu job đã vào hàng (worker ghi) hay event đã có bản ghi."""
        if progress.get("handed") or progress.get("recorded"):
            return
        rt = self.runtime
        started = progress.get("started_s") or time.monotonic()
        key, seq = progress.get("key"), progress.get("seq")
        if key is None:
            seq = _seq_of(event)
            if seq is None:
                self._bad_events += 1
                key = f"{rt.run.run_id}:bad-event-{self._bad_events}"
            else:
                key = f"{rt.run.run_id}:{seq}"
            if not rt.ledger.begin(key):
                self.anomalies += 1  # seq này đã có trạng thái: bản ghi của nó đã có hoặc sẽ có ở nơi khác
                return
            progress.update(key=key, seq=seq)  # lần thử lại (nếu lần này lỗi) dùng đúng khóa này
        try:
            rt.ledger.transition(key, RequestState.REVIEW, reason)
        except Exception:  # noqa: BLE001 - đã ở trạng thái cuối (lỗi giữa lúc ghi queue_full): vẫn phải có bản ghi
            pass
        if seq is not None:
            try:
                rt.guard.release(seq)
            except Exception:  # noqa: BLE001
                pass
        record = bare_record(rt.run, key, reason, seq=seq, event=event, frame_id=frame_id, when=when, error=error)
        self._put(key, record, started, progress)
        if reason == "observer_disabled":
            self.disabled_items += 1

    def _put(self, key, record, started, progress):
        """Đưa một bản ghi do luồng AI quyết cho luồng ghi (chỉ SimpleQueue.put), đúng một lần cho mỗi fruit_key."""
        rt = self.runtime
        claim = getattr(rt.worker, "claim_record", None)
        if claim is not None and not claim(key):
            progress["recorded"] = True
            return
        record["request"].update(submit_wait_ms=None, queued_ms=None,
                                 item_to_record_ms=round((time.monotonic() - started) * 1000.0, 3))
        try:
            rt.sink.put(record)
        except BaseException:
            if claim is not None:
                rt.worker.unclaim_record(key)
            raise
        progress["recorded"] = True

    def _frame_done(self, own_s):
        """Một mẫu hook_ms cho khung vừa xong: on_crops của khung + observe_events (gọi ở cuối observe_events)."""
        total = self._crops_s + own_s
        self._crops_s = 0.0
        self.hook.add(total * 1000.0)

    def stats(self):
        return {"enabled": self.enabled, "errors": self.errors, "last_error": self.last_error, "frames": self.frames,
                "jobs": self.jobs, "queue_full": self.queue_full, "anomalies": self.anomalies,
                "event_errors": self.event_errors, "disabled_items": self.disabled_items,
                "hook_ms": self.hook.summary()}


def _seq_of(event):
    try:
        return int(event["seq"])
    except Exception:  # noqa: BLE001
        return None


class EventCopyError(Exception):
    """Một event ITEM không chép sâu được (observe_events): chỉ event đó ra review_required(internal_error)."""


class UncopiedEvent(dict):
    """Đứng thay một event ITEM không chép sâu được: chỉ các trường kiểu đơn giản (seq, track_id, lane, route...) của
    nó, và lỗi lúc chép. on_events không dựng job từ nó mà ghi cho nó đúng một bản ghi internal_error."""

    def __init__(self, event, exc):
        super().__init__()
        try:
            self.error = redact_message(f"{type(exc).__name__}: {exc}")
        except Exception:  # noqa: BLE001 - ngay cả str(exc) cũng lỗi
            self.error = type(exc).__name__
        try:
            for key, value in event.items():
                if type(key) is str and type(value) in (str, int, float, bool, type(None)):
                    self[key] = value
        except Exception:  # noqa: BLE001 - event không đọc được: bản ghi chỉ thiếu các trường của nó
            pass


def _report(observer, exc):
    """Đếm một lỗi cho observer (nếu nó có _failed); không bao giờ ném lỗi."""
    failed = getattr(observer, "_failed", None)
    if failed is not None:
        try:
            failed(exc)
        except Exception:  # noqa: BLE001
            pass


def _groups(observer, tracker):
    """{track_id: (group_id, behind)} của mọi vết đang sống. Vết đọc không được (vd. nhóm không phải số nguyên) thành
    (track_id, False) và được đếm là một lỗi; các vết khác vẫn như thường."""
    groups = {}
    try:
        tracks = list(tracker.tracks.items())
    except Exception as exc:  # noqa: BLE001 - không đọc được tracker: event vẫn đi tiếp, nhóm là chính vết mang lệnh
        _report(observer, exc)
        return groups
    for tid, track in tracks:
        try:
            group = getattr(track, "group", None) or tid
            groups[int(tid)] = (int(group), bool(getattr(track, "behind", False)))
        except Exception as exc:  # noqa: BLE001
            _report(observer, exc)
            try:
                groups[int(tid)] = (int(tid), False)
            except Exception:  # noqa: BLE001 - mã vết không phải số: event của vết này lỗi riêng ở on_events
                pass
    return groups


def _copies(events):
    """Bản sao sâu của từng event. Event không chép được thì thay bằng UncopiedEvent, để nó vẫn có bản ghi riêng và
    các event khác của khung không bị kéo theo."""
    copies = []
    for event in list(events) if events else ():
        try:
            copies.append(copy.deepcopy(event))
        except Exception as exc:  # noqa: BLE001
            copies.append(UncopiedEvent(event, exc))
    return copies


def observe_events(observer, events, tracker, frame_id, when):
    """Gọi ở NƠI GỌI FramePipeline.process, sau khi có events (mọi khung, kể cả khi events rỗng, để dọn bộ đệm).

    Tự chép sâu events, từng event một; đọc nhóm và cờ behind của mọi vết đang sống, từng vết một. Một vết hay một
    event hỏng không làm mất bản ghi của ITEM nào: mỗi ITEM vẫn có đúng một bản ghi (internal_error nếu cần). Không bao
    giờ ném lỗi ra ngoài. Thời gian của cả hàm (chép sâu, dựng nhóm, on_events) cộng với on_crops của khung là một mẫu
    của stats()["hook_ms"].
    """
    if observer is None:
        return
    started = time.perf_counter()
    try:
        groups = _groups(observer, tracker) if getattr(observer, "enabled", True) else {}
        observer.on_events(_copies(events), groups, frame_id, when)
    except Exception as exc:  # noqa: BLE001
        _report(observer, exc)
    finally:
        done = getattr(observer, "_frame_done", None)
        if done is not None:
            try:
                done(time.perf_counter() - started)
            except Exception:  # noqa: BLE001
                pass
