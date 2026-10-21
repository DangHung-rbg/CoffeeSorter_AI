"""Test độ bền của nhánh shadow (kế hoạch mục 5.1-5.5, 6.4): put() chặn không làm kẹt luồng AI, hạn job tính từ lúc
hàng nhận job, vết mang lệnh là vết behind, đúng một bản ghi cho mỗi ITEM dù có ngoại lệ ở bất kỳ đâu, luồng ghi
không chết vì một bản ghi hỏng, lượt gửi và ngân sách, manifest, số đo thời gian (hook_ms, queued_ms,
item_to_record_ms) và khung chỉ đọc đưa cho observer. Chỉ dùng client giả trong bộ nhớ; không mạng, không key."""

import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, body, frame_with  # noqa: E402
from test_decisions_worker import BOX, Harness  # noqa: E402

import config as app_config  # noqa: E402
from decisions_shadow import worker as worker_module  # noqa: E402
from decisions_shadow.client import FakeDecisionsClient, NetworkDisabled, PermanentError, RetryableError  # noqa: E402
from decisions_shadow.contract import RequestState, redact_message  # noqa: E402
from decisions_shadow.observer import HookTimer, observe_events  # noqa: E402
from decisions_shadow.sink import SinkThread  # noqa: E402
from decisions_shadow.worker import ShadowWorker  # noqa: E402
from pipeline import FramePipeline  # noqa: E402

BOXES = [(100.0, 200.0, 190.0, 300.0), (300.0, 200.0, 390.0, 300.0), (500.0, 200.0, 590.0, 300.0)]


def ok(request, call):
    return body()


class RecordingBudget:
    """Ngân sách giả chỉ có hợp đồng reserve()/settle(): ghi lại mọi lần gọi."""

    def __init__(self, refuse=None, settle_error=None):
        self.reserved, self.settled = 0, []
        self.refuse, self.settle_error = refuse, settle_error

    def reserve(self):
        if self.refuse:
            return self.refuse
        self.reserved += 1
        return None

    def settle(self, input_tokens):
        self.settled.append(input_tokens)
        if self.settle_error:
            raise self.settle_error


def same_crop_fruit(h, frame, track, lane=1):
    """Như Harness.fruit nhưng với một khung cho trước: hai hạt cùng khung có đúng cùng các byte crop."""
    h.seq += 1
    for _ in range(3):
        h.when += 1 / 30
        h.runtime.observer.on_crops(frame, int(h.when * 30), h.when, [(track, track, False, lane, 0.9, BOX)], [BOX])
    event = {"seq": h.seq, "track_id": track, "lane": lane, "route": "R", "predicted": False}
    h.runtime.observer.on_events([event], {track: (track, False)}, int(h.when * 30), h.when)
    return h.seq


def by_seq(h):
    return sorted(h.records(), key=lambda r: (r["seq"] is None, r["seq"] or 0))


class BlockingSubmitTests(ShadowTestCase):
    def test_a_predicted_job_never_stalls_the_ai_thread_that_waits_for_queue_space(self):
        # Hàng 1 chỗ, 1 worker, job đầu là lệnh dự đoán: trước đây worker chờ đồng hồ `when` mà chỉ luồng AI làm nó
        # chạy, trong khi luồng AI đang chờ chỗ trong hàng: kẹt tới hạn job (4 s) và cả ba hạt đầu ra stale.
        h = Harness(self, FakeDecisionsClient(ok), block=True, queue={"max_size": 1, "workers": 1},
                    timeouts={"job_deadline_s": 4.0})
        spent = []
        for n in range(4):
            started = time.monotonic()
            h.fruit(predicted=n == 0)
            spent.append(time.monotonic() - started)
        h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([r["request"]["state"] for r in rows], ["succeeded"] * 4)
        self.assertLess(max(spent), 1.0, spent)
        # Chống trùng quyết bằng những gì đã biết lúc luồng AI bị chặn, và bản ghi nói rõ điều đó.
        self.assertEqual(rows[0]["dedup"]["wait"], "ai_thread_blocked")
        self.assertLess(rows[0]["dedup"]["seen_until_when_s"], rows[0]["local"]["item_when_s"] + 1.0)

    def test_with_skip_a_predicted_job_whose_twin_check_was_cut_short_is_never_sent_or_listed(self):
        # Lô thật và dry-run ép dedup.action = skip. Hàng 1 chỗ, luồng AI bị chặn: job dự đoán thôi chờ trước khi ITEM
        # thật tới sau nó kịp đăng ký, nên guard có thể bỏ sót cặp trùng. Trước đây hạt dự đoán vẫn được gửi (và nằm
        # trong upload manifest của dry-run) cùng với ITEM thật của chính hạt đó. mark_only (pha 1) giữ như cũ.
        for action, sent in (("skip", [2, 3, 4]), ("mark_only", [1, 2, 3, 4])):
            with self.subTest(action=action):
                client = FakeDecisionsClient(ok)
                h = Harness(self, client, block=True, queue={"max_size": 1, "workers": 1},
                            timeouts={"job_deadline_s": 4.0}, dedup={"action": action})
                budget = h.runtime.worker.budget = RecordingBudget()
                h.runtime.upload_manifest = h.runtime.worker.upload_manifest = []  # bộ gom của dry-run
                for n in range(4):
                    h.fruit(predicted=n == 0)
                summary = h.runtime.drain()
                rows = by_seq(h)
                self.assertEqual(rows[0]["dedup"]["wait"], "ai_thread_blocked")
                self.assertEqual([r["seq"] for r in rows if r["request"]["state"] == "succeeded"], sent)
                self.assertEqual(sorted(entry["seq"] for entry in h.runtime.upload_manifest), sent)
                self.assertEqual(sorted(int(c["client_request_id"].split("-")[-2]) for c in client.calls), sent)
                self.assertEqual((budget.reserved, len(h.runtime.worker.sent_counts)), (len(sent), len(sent)))
                self.assertEqual(summary["open_after_drain"], [])
                if action == "skip":
                    self.assertEqual((rows[0]["request"]["state"], rows[0]["derived"]["review_reasons"]),
                                     ("review_required", ["duplicate_check_incomplete"]))
                    self.assertEqual((rows[0]["request"]["attempts"], rows[0]["dedup"]["guard_action"]), (0, "none"))
                    self.assertNotIn("sha256", rows[0]["crop"])  # crop chưa bao giờ được mã hóa để gửi

    def test_with_skip_a_predicted_job_whose_twin_check_completed_is_still_sent(self):
        client = FakeDecisionsClient(ok)
        h = Harness(self, client, dedup={"action": "skip"})
        h.runtime.upload_manifest = h.runtime.worker.upload_manifest = []
        observer = h.runtime.observer
        h.fruit(predicted=True)
        for _ in range(40):  # khung trống: đồng hồ `when` đi quá item_when + ttl_s (1,0 s) khi hàng còn chỗ
            h.when += 1 / 30
            observer.on_crops(h.frame, int(h.when * 30), h.when, [], [])
        h.fruit(predicted=True)  # hạt dự đoán cuối clip: replay kết thúc trước khi đồng hồ đi đủ
        h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["request"]["state"], r["dedup"]["wait"]) for r in rows],
                         [(1, "succeeded", "complete"), (2, "succeeded", "replay_ended")])
        self.assertEqual(sorted(entry["seq"] for entry in h.runtime.upload_manifest), [1, 2])
        self.assertEqual(len(client.calls), 2)

    def test_with_skip_a_predicted_job_cut_by_a_session_stop_is_counted_as_abandoned(self):
        release = threading.Event()

        def slow(request, call):
            release.wait(5)
            return ok(request, call)

        client = FakeDecisionsClient(slow)
        h = Harness(self, client, queue={"workers": 2}, dedup={"action": "skip"})
        h.fruit()  # một worker bận "gửi"
        h.fruit(predicted=True)  # worker kia chờ đồng hồ cho job dự đoán
        time.sleep(0.3)
        h.runtime.close()  # app dừng phiên: stop_event, không join
        release.set()
        h.runtime.sink.join(5)
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["request"]["state"], r["derived"]["review_reasons"]) for r in rows],
                         [(1, "succeeded", []), (2, "review_required", ["stopped_before_send"])])
        self.assertEqual(rows[1]["dedup"]["wait"], "stopped")
        self.assertEqual((len(client.calls), h.runtime.worker.abandoned), (1, 1))

    def test_the_job_deadline_starts_when_the_queue_takes_the_job(self):
        # Hạt 3 chờ chỗ trong hàng ~0,7 s rồi chờ trong hàng ~0,7 s: tổng 1,4 s > hạn 1,2 s, nhưng hạn chỉ tính từ lúc
        # hàng nhận job nên nó không stale.
        def slow(request, call):
            time.sleep(0.7)
            return body()

        h = Harness(self, FakeDecisionsClient(slow), block=True, queue={"max_size": 1, "workers": 1},
                    timeouts={"job_deadline_s": 1.2})
        for _ in range(3):
            h.fruit()
        h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([r["request"]["state"] for r in rows], ["succeeded"] * 3)
        third = rows[2]["request"]
        self.assertGreater(third["submit_wait_ms"], 300)
        self.assertGreater(third["queued_ms"], 300)
        self.assertGreaterEqual(third["item_to_record_ms"], third["submit_wait_ms"] + third["queued_ms"])


class CarrierTests(ShadowTestCase):
    def test_an_item_carried_by_a_behind_track_gets_that_tracks_crops(self):
        h = Harness(self, FakeDecisionsClient(ok))
        observer, frame = h.runtime.observer, frame_with([BOX])
        observer.on_crops(frame, 1, 0.0, [(3, 3, False, 1, 0.9, BOX)], [BOX])  # vết gốc của nhóm 3, sau đó mất
        for i in range(2, 8):
            observer.on_crops(frame, i, i / 30, [(5, 3, True, 1, 0.9, BOX)], [BOX])  # vết 5: behind, mang lệnh
        event = {"seq": 1, "track_id": 5, "lane": 1, "route": "R", "predicted": False}
        observer.on_events([event], {5: (3, True)}, 7, 7 / 30)
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual((row["request"]["state"], row["crop"]["candidates"]), ("succeeded", 7))
        self.assertEqual((row["member_track_ids"], row["excluded_behind_track_ids"]), ([3, 5], []))
        self.assertEqual(len(h.runtime.buffer), 0)


class OneRecordPerItemTests(ShadowTestCase):
    def test_an_error_after_the_succeeded_transition_still_gives_exactly_one_record(self):
        real = worker_module.make_record

        def broken(job, *, state, **kwargs):
            if state is RequestState.SUCCEEDED:
                raise TypeError("lỗi sau khi đã succeeded")
            return real(job, state=state, **kwargs)

        h = Harness(self, FakeDecisionsClient(ok), queue={"workers": 1})
        with mock.patch("decisions_shadow.worker.make_record", side_effect=broken):
            h.fruit()
            h.fruit()
            summary = h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([r["derived"]["review_reasons"] for r in rows], [["internal_error"], ["internal_error"]])
        self.assertIn("TypeError", rows[0]["error"]["message"])
        self.assertIn("ledger_note", rows[0]["request"])  # ledger đã ở succeeded: không đổi được, vẫn có bản ghi
        self.assertEqual((summary["worker_errors"], summary["open_after_drain"]), (2, []))
        self.assertEqual(summary["decisions_drain"]["duplicate_records_blocked"], 0)

    def test_the_worker_survives_a_failure_while_recording_the_error(self):
        h = Harness(self, FakeDecisionsClient(ok), queue={"workers": 1})
        real_put, calls = h.runtime.sink.put, []

        def flaky(record):
            calls.append(record.get("seq"))
            if len(calls) <= 2:  # bản ghi succeeded rồi cả bản ghi internal_error của hạt 1 đều hỏng
                raise OSError("ổ đĩa trục trặc")
            real_put(record)

        h.runtime.sink.put = flaky
        h.fruit()
        h.fruit()
        summary = h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["request"]["state"], r["derived"]["review_reasons"]) for r in rows],
                         [(1, "review_required", ["internal_error"]), (2, "succeeded", [])])
        self.assertIn("while_recording", rows[0]["error"])
        self.assertEqual(summary["worker_errors"], 1)

    def test_make_record_failing_still_leaves_a_minimal_record(self):
        real = worker_module.make_record

        def broken(job, **kwargs):
            if job.seq == 1:
                raise ValueError("không dựng được bản ghi")
            return real(job, **kwargs)

        h = Harness(self, FakeDecisionsClient(ok), queue={"workers": 1})
        with mock.patch("decisions_shadow.worker.make_record", side_effect=broken):
            h.fruit()
            h.fruit()
            h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["fruit_key"], r["derived"]["review_reasons"]) for r in rows],
                         [("t:1", ["internal_error"]), ("t:2", [])])
        self.assertIn("ValueError", rows[0]["error"]["while_recording"])
        self.assertEqual(rows[0]["local"]["route"], "R")

    def test_one_bad_event_is_recorded_and_the_rest_of_the_frame_and_the_prune_go_on(self):
        h = Harness(self, FakeDecisionsClient(ok))
        observer, buffer = h.runtime.observer, h.runtime.buffer
        observer.on_crops(frame_with([BOX]), 0, 0.0, [(900, 900, False, 2, 0.9, BOX)], [BOX])  # hạt mất, không ITEM
        frame = frame_with(BOXES)
        tracks = (201, 202, 203)
        for i in range(3):
            observer.on_crops(frame, i, 5.0 + i / 30, [(t, t, False, 1 + k, 0.9, BOXES[k]) for k, t in enumerate(tracks)],
                              BOXES)
        events = [{"seq": 1, "track_id": 201, "lane": 1, "route": "R"},
                  {"seq": 2, "track_id": 202, "lane": "x", "route": "U"},  # lỗi ở luồng AI
                  {"seq": 3, "track_id": 203, "lane": 3, "route": "D"},
                  {"track_id": 9, "lane": 1, "route": "R"}]  # không có seq
        observer.on_events(events, {t: (t, False) for t in tracks}, 3, 5.1)
        h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["request"]["state"], r["derived"]["review_reasons"]) for r in rows],
                         [(1, "succeeded", []), (2, "review_required", ["internal_error"]),
                          (3, "succeeded", []), (None, "review_required", ["internal_error"])])
        self.assertIn("ValueError", rows[1]["error"]["message"])
        self.assertEqual(rows[1]["local"]["route"], "U")
        self.assertEqual(rows[3]["fruit_key"], "t:bad-event-1")
        self.assertEqual(buffer.expired_groups, 1)  # việc dọn bộ đệm vẫn chạy sau event lỗi
        stats = observer.stats()
        self.assertEqual((stats["event_errors"], stats["errors"], stats["enabled"]), (2, 2, True))
        self.assertEqual(h.runtime.ledger.open_keys(), [])

    def test_a_bad_track_or_an_event_that_cannot_be_copied_still_gives_every_item_one_record(self):
        # Trước đây một vết có nhóm không phải số nguyên, hay một event không chép sâu được, làm cả khung không gọi
        # on_events: mọi ITEM của khung đó mất bản ghi.
        h = Harness(self, FakeDecisionsClient(ok))
        observer = h.runtime.observer
        frame = frame_with(BOXES)
        tracks = (301, 302, 303)
        for i in range(3):
            observer.on_crops(frame, i, 5.0 + i / 30, [(t, t, False, 1 + k, 0.9, BOXES[k]) for k, t in enumerate(tracks)],
                              BOXES)
        tracker = SimpleNamespace(tracks={301: SimpleNamespace(group="grp-301", behind=False),  # nhóm không phải số
                                          302: SimpleNamespace(group=302, behind=False),
                                          303: SimpleNamespace(group=303, behind=False)})
        events = [{"seq": 1, "track_id": 301, "lane": 1, "route": "R"},
                  {"seq": 2, "track_id": 302, "lane": 2, "route": "U", "handle": threading.Lock()},  # không chép được
                  {"seq": 3, "track_id": 303, "lane": 3, "route": "D"}]
        observe_events(observer, events, tracker, 3, 5.1)
        observe_events(observer, [{"seq": 4, "track_id": 9, "lane": 1, "route": "R"}], None, 4, 5.2)  # tracker hỏng
        summary = h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["request"]["state"], r["derived"]["review_reasons"]) for r in rows],
                         [(1, "succeeded", []), (2, "review_required", ["internal_error"]), (3, "succeeded", []),
                          (4, "review_required", ["no_stable_crop"])])
        self.assertEqual((rows[0]["group_id"], rows[0]["member_track_ids"]), (301, [301]))  # nhóm của chính vết
        self.assertIn("EventCopyError: TypeError", rows[1]["error"]["message"])
        self.assertEqual((rows[1]["fruit_key"], rows[1]["local"]["route"], rows[1]["lane"]), ("t:2", "U", 2))
        stats = observer.stats()
        self.assertEqual((stats["errors"], stats["event_errors"], stats["enabled"]), (3, 1, True))
        self.assertEqual((summary["sink"]["written"], summary["open_after_drain"]), (4, []))
        self.assertEqual(events[0], {"seq": 1, "track_id": 301, "lane": 1, "route": "R"})  # event gốc không bị đổi

    def test_a_disabled_observer_still_writes_one_record_per_item(self):
        h = Harness(self, FakeDecisionsClient(ok), observer={"max_errors": 1})
        observer = h.runtime.observer
        observer.on_crops(None, 0, 0.0, [(1, 1, False, 1, 0.9, BOX)], [BOX])  # lỗi đầu tiên: observer tự tắt
        self.assertFalse(observer.enabled)
        h.fruit()
        h.fruit()
        summary = h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([(r["seq"], r["derived"]["review_reasons"]) for r in rows],
                         [(1, ["observer_disabled"]), (2, ["observer_disabled"])])
        self.assertEqual((summary["observer"]["disabled_items"], summary["requests_sent"]), (2, 0))
        self.assertEqual(summary["open_after_drain"], [])

    def test_a_record_the_ai_thread_could_not_hand_over_is_retried_as_internal_error(self):
        h = Harness(self, FakeDecisionsClient(ok), observer={"max_errors": 1})
        observer = h.runtime.observer
        observer.on_crops(None, 0, 0.0, [(1, 1, False, 1, 0.9, BOX)], [BOX])  # observer tự tắt
        real_put, calls = h.runtime.sink.put, []

        def flaky(record):
            calls.append(record["fruit_key"])
            if len(calls) == 1:
                raise OSError("trục trặc một lần")
            real_put(record)

        h.runtime.sink.put = flaky
        h.fruit()
        summary = h.runtime.drain()
        (row,) = h.records()
        self.assertEqual((row["fruit_key"], row["derived"]["review_reasons"]), ("t:1", ["internal_error"]))
        self.assertEqual((calls, summary["observer"]["anomalies"]), (["t:1", "t:1"], 0))

    def test_queue_full_records_are_timed_too(self):
        release = threading.Event()

        def slow(request, call):
            release.wait(5)
            return body()

        h = Harness(self, FakeDecisionsClient(slow), queue={"max_size": 1, "workers": 1})
        for _ in range(4):
            h.fruit()
        release.set()
        h.runtime.drain()
        rows = by_seq(h)
        full = [r for r in rows if r["derived"]["review_reasons"] == ["queue_full"]]
        self.assertTrue(full)
        for row in full:
            self.assertIsNone(row["request"]["queued_ms"])
            self.assertGreaterEqual(row["request"]["item_to_record_ms"], 0.0)
        for row in rows:
            if row["request"]["state"] == "succeeded":
                self.assertGreaterEqual(row["request"]["queued_ms"], 0.0)
                self.assertGreaterEqual(row["request"]["item_to_record_ms"], row["request"]["queued_ms"])


class SinkTests(ShadowTestCase):
    def test_a_broken_record_never_kills_the_sink_and_the_file_is_always_closed(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "results.jsonl"
        sink = SinkThread(path, {"record_type": "run_header"}, workers=1)
        sink.start()
        base = {"record_type": "decisions_shadow_result", "lane": 1, "request": {"state": "succeeded", "attempts": 1},
                "derived": {"review_reasons": [], "quality_level": "level1"}}
        sink.put({**base, "fruit_key": "r:1", "seq": 1, "answers": {(1, 2): "khóa không phải chuỗi"}})
        sink.put({**base, "fruit_key": "r:2", "seq": 2, "derived": {"review_reasons": 5}})  # phần đếm lỗi
        sink.put({**base, "fruit_key": "r:3", "seq": 3, "extra": {1, 2}, "when": object()})  # default=str
        sink.worker_done(0)
        sink.join(5)
        self.assertFalse(sink.is_alive())
        self.assertTrue(sink.handle.closed)
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r.get("fruit_key") for r in rows], [None, "r:1", "r:2", "r:3"])
        self.assertEqual((rows[1]["derived"]["review_reasons"], rows[1]["error"]["kind"]),
                         (["internal_error"], "record_not_serialisable"))
        self.assertEqual(rows[3]["extra"], "{1, 2}")
        sink.put({**base, "fruit_key": "r:4", "seq": 4})
        stats = sink.stats()
        self.assertEqual((stats["written"], stats["replaced_records"], stats["lost_after_close"]), (3, 1, 1))


class SendAccountingTests(ShadowTestCase):
    def test_the_dry_run_manifest_lists_only_crops_that_got_past_the_budget(self):
        h = Harness(self, FakeDecisionsClient(ok), budget={"max_requests_per_run": 1}, queue={"workers": 1})
        h.runtime.upload_manifest = h.runtime.worker.upload_manifest = []
        h.fruit()
        h.fruit()
        summary = h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual([r["derived"]["review_reasons"] for r in rows], [[], ["budget_exhausted"]])
        manifest = json.loads(Path(summary["upload_manifest"]).read_text(encoding="utf-8"))
        self.assertEqual((manifest["count"], [c["sha256"] for c in manifest["crops"]]), (1, [rows[0]["crop"]["sha256"]]))
        # Ngân sách từ chối thì lượt gửi được trả lại: crop đó chưa bao giờ được gửi.
        self.assertEqual(h.runtime.worker.sent_counts[rows[1]["crop"]["source_crop_sha256"]], 0)

    def test_a_timed_out_send_that_may_be_billed_still_saves_the_bytes_it_sent(self):
        def timeout(request, call):
            raise RetryableError("timeout", possible_duplicate_billing=True)

        h = Harness(self, FakeDecisionsClient(timeout), retry={"max_attempts": 1, "backoff_base_s": 0.0,
                                                               "backoff_cap_s": 0.0})
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(row["derived"]["review_reasons"], ["timeout"])
        saved = Path(row["crop"]["saved_path"]).read_bytes()
        self.assertEqual((len(saved), hashlib.sha256(saved).hexdigest()), (row["crop"]["bytes"], row["crop"]["sha256"]))

    def test_invalid_usage_never_breaks_a_good_answer_and_keeps_the_reserved_estimate(self):
        cases = [("1200", None, True), (-5, None, True), (True, None, True), (12.5, None, True), (None, None, False),
                 (1200, 1200, False), (0, 0, False)]
        for value, settled, warned in cases:
            answer = body()
            answer["usage"]["input_tokens"] = value
            h = Harness(self, FakeDecisionsClient(lambda request, call, answer=answer: answer))
            budget = h.runtime.worker.budget = RecordingBudget()
            h.fruit()
            h.runtime.drain()
            (row,) = h.records()
            self.assertEqual((row["request"]["state"], row["derived"]["quality_level"]), ("succeeded", "level1"), value)
            self.assertEqual(budget.settled, [settled], value)  # None: giữ nguyên ước tính đã giữ chỗ
            self.assertEqual("warnings" in row["request"], warned, value)
        # settle tự lỗi (ví dụ file ngân sách): câu trả lời vẫn succeeded, chỉ thêm cảnh báo.
        h = Harness(self, FakeDecisionsClient(ok))
        h.runtime.worker.budget = RecordingBudget(settle_error=OSError("budget file"))
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(row["request"]["state"], "succeeded")
        self.assertTrue(row["request"]["warnings"][0].startswith("budget_settle_failed"))

    def test_two_workers_never_send_the_same_crop_twice(self):
        release = threading.Event()

        def slow(request, call):
            release.wait(5)
            return body()

        client = FakeDecisionsClient(slow)
        h = Harness(self, client, queue={"workers": 2})
        frame = frame_with([BOX], seed=42)
        same_crop_fruit(h, frame, 101)
        same_crop_fruit(h, frame, 102)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and h.runtime.worker.completed < 1:
            time.sleep(0.01)  # một job đã ra already_sent trong khi job kia đang "gửi"
        release.set()
        h.runtime.drain()
        rows = by_seq(h)
        self.assertEqual(sorted(tuple(r["derived"]["review_reasons"]) for r in rows), [(), ("already_sent",)])
        self.assertEqual(len(client.calls), 1)
        source = rows[0]["crop"]["source_crop_sha256"]
        self.assertEqual(h.runtime.worker.sent_counts, {source: 1})

    def test_a_failed_send_still_counts_and_a_send_that_never_started_does_not(self):
        def refused(request, call):
            raise PermanentError("bad_request", http_status=400, stop_run=True)

        h = Harness(self, FakeDecisionsClient(refused))
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(h.runtime.worker.sent_counts, {row["crop"]["source_crop_sha256"]: 1})

        def disabled(request, call):
            raise NetworkDisabled("host không được phép; Authorization: Bearer sk-test-abcdef123456")

        h = Harness(self, FakeDecisionsClient(disabled))
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(row["derived"]["review_reasons"], ["network_disabled"])
        self.assertEqual(h.runtime.worker.sent_counts, {row["crop"]["source_crop_sha256"]: 0})
        self.assertNotIn("sk-test", json.dumps(row))
        self.assertIn("Bearer ***", row["error"]["message"])

    def test_a_crop_outside_the_approved_manifest_is_never_sent(self):
        client = FakeDecisionsClient(ok)
        h = Harness(self, client)
        h.runtime.worker.allowed_crop_sha256 = frozenset()
        budget = h.runtime.worker.budget = RecordingBudget()
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(row["derived"]["review_reasons"], ["crop_not_in_manifest"])
        self.assertEqual((client.calls, budget.reserved, h.runtime.worker.sent_counts), ([], 0, {}))
        approved = row["crop"]["sha256"]
        client = FakeDecisionsClient(ok)
        h = Harness(self, client)  # cùng seq, cùng khung: cùng crop
        h.runtime.worker.allowed_crop_sha256 = frozenset({approved})
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual((row["request"]["state"], len(client.calls)), ("succeeded", 1))
        rt = h.runtime
        worker = ShadowWorker(h.cfg, SCHEMA, client, rt.sink, rt.ledger, rt.guard, rt.budget, rt.mapping_sha, None,
                              allowed_crop_sha256=["AB" * 32])
        self.assertEqual(worker.allowed_crop_sha256, frozenset({"ab" * 32}))

    def test_unexpected_exception_messages_are_redacted(self):
        def leaky(request, call):
            raise RuntimeError("proxy said: Authorization: Bearer sk-live-abcdef123456")

        h = Harness(self, FakeDecisionsClient(leaky))
        h.fruit()
        h.runtime.drain()
        (row,) = h.records()
        self.assertEqual(row["derived"]["review_reasons"], ["internal_error"])
        self.assertNotIn("abcdef123456", json.dumps(row) + json.dumps(h.runtime.summary))
        self.assertEqual(redact_message("key sk-abcdef1234 và Bearer abc.def"), "key sk-*** và Bearer ***")


class MeasurementTests(ShadowTestCase):
    def test_hook_time_covers_on_crops_and_observe_events_per_frame(self):
        h = Harness(self, FakeDecisionsClient(ok))
        observer, tracker = h.runtime.observer, SimpleNamespace(tracks={})
        real_add = h.runtime.buffer.add

        def slow_add(*args, **kwargs):  # on_crops chậm 5 ms: phải nằm trong mẫu của khung
            time.sleep(0.005)
            return real_add(*args, **kwargs)

        h.runtime.buffer.add = slow_add
        for i in range(20):
            observer.on_crops(h.frame, i, i / 30, [(7, 7, False, 1, 0.9, BOX)] if i % 2 else [], [BOX])
            observe_events(observer, [], tracker, i, i / 30)
        hook = observer.stats()["hook_ms"]
        self.assertEqual(set(hook), {"n", "p50", "p95", "p99", "max", "mean"})
        self.assertEqual(hook["n"], 20)
        self.assertTrue(0 <= hook["p50"] <= hook["p95"] <= hook["p99"] <= hook["max"])
        self.assertGreaterEqual(hook["max"], 5.0)
        self.assertGreater(hook["mean"], 2.0)
        h.runtime.drain()

    def test_hook_samples_are_memory_bounded(self):
        timer = HookTimer(cap=10)
        for value in range(1000):
            timer.add(float(value))
        summary = timer.summary()
        self.assertEqual((len(timer.samples), summary["n"], summary["max"], summary["mean"]), (10, 1000, 999.0, 499.5))
        self.assertEqual(HookTimer().summary(), {"n": 0, "p50": None, "p95": None, "p99": None, "max": None,
                                                 "mean": None})


class PatchAI:
    """AI giả: một hạt đỏ đi xuống; classifier đọc màu của mảnh ảnh mà đường xử lý cắt ra từ khung."""

    def __init__(self):
        self.box = None

    def detect(self, frame):
        return [(self.box, 0.9)] if self.box else []

    def classify(self, crops):
        red, dark = np.array([0, 0, 1, 0, 0], float), np.array([0, 0, 0, 1, 0], float)
        return [red if crop[..., 2].mean() > 100 else dark for crop in crops]


class ScribbleObserver:
    """Observer lỗi: ghi đè khung nó nhận được."""

    def __init__(self):
        self.calls = 0

    def on_crops(self, frame, *args):
        self.calls += 1
        frame[:] = 0


class ReadOnlyFrameTests(ShadowTestCase):
    def run_pipeline(self, observer):
        ai = PatchAI()
        pipeline = FramePipeline(dict(app_config.DEFAULTS, trigger_fraction=0.5), ai, observer=observer)
        events, intact = [], True
        for k in range(20):
            frame = np.zeros((480, 320, 3), np.uint8)
            y = 30 + 20 * k
            ai.box = (30.0, float(y - 10), 50.0, float(y + 10))
            frame[y - 10:y + 10, 30:50] = (0, 0, 230)
            before = frame.copy()
            _, found = pipeline.process(frame, draw=False, when=k / 30)
            intact &= bool(np.array_equal(frame, before))
            events += [(e["seq"], e["lane"], e["route"], e["observations"]) for e in found]
        return events, intact, pipeline

    def test_the_observer_gets_a_read_only_frame_and_cannot_change_what_the_classifier_sees(self):
        plain, _, _ = self.run_pipeline(None)
        observer = ScribbleObserver()
        shadowed, intact, pipeline = self.run_pipeline(observer)
        self.assertTrue(plain)
        self.assertEqual(shadowed, plain)
        self.assertTrue(intact)
        self.assertGreater(observer.calls, 0)
        self.assertEqual(pipeline.observer_errors, observer.calls)


if __name__ == "__main__":
    unittest.main()
