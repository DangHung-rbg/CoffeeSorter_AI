"""Test của worker nền và máy trạng thái (kế hoạch mục 5.3-5.4, 6.1): mỗi hạt đúng một bản ghi, tối đa một lần thử
lại, ngắt mạch, hàng đợi đầy, dừng phiên, drain, ngân sách, hạn job. Chỉ dùng client giả trong bộ nhớ."""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, body, config, frame_with  # noqa: E402

from decisions_shadow.client import FakeDecisionsClient, PermanentError, RetryableError  # noqa: E402
from decisions_shadow.contract import RunInfo, safe_request_id  # noqa: E402
from decisions_shadow.gate import GateFlags, SourceInfo  # noqa: E402
from decisions_shadow.runtime import ShadowRuntime  # noqa: E402
from decisions_shadow.worker import Breaker, ShadowWorker  # noqa: E402

BOX = (100.0, 200.0, 190.0, 300.0)
SAFE_ID = r"\A[A-Za-z0-9._:-]{1,128}\Z"


class Harness:
    """Một lượt chạy shadow nhỏ: mỗi hạt được thấy `frames` lần ở một làn rồi có ITEM."""

    def __init__(self, case, client, block=False, run_id="t", **override):
        folder = tempfile.TemporaryDirectory()
        case.addCleanup(folder.cleanup)
        override.setdefault("retry", {"backoff_base_s": 0.0, "backoff_cap_s": 0.0})
        self.cfg = config(**override)
        self.runtime = ShadowRuntime(self.cfg, SCHEMA, RunInfo("replay", run_id), Path(folder.name) / "run",
                                     flags=GateFlags(), source=SourceInfo("clip", "t", ("a" * 64,)),
                                     block_submit=block, client=client)
        self.seq = 0
        self.when = 0.0
        self.frame = frame_with([BOX])

    def fruit(self, frames=3, lane=1, predicted=False):
        self.seq += 1
        track = 100 + self.seq
        # Mỗi hạt một ảnh khác: hai hạt có đúng cùng các byte crop sẽ bị coi là gửi lại (already_sent).
        self.frame = frame_with([BOX], seed=self.seq)
        for i in range(frames):
            self.when += 1 / 30
            self.runtime.observer.on_crops(self.frame, int(self.when * 30), self.when,
                                           [(track, track, False, lane, 0.9, BOX)], [BOX])
        event = {"seq": self.seq, "track_id": track, "lane": lane, "route": "R", "color": "red", "confidence": 0.95,
                 "probabilities": [0, 0, 1, 0, 0], "captured": "t", "observations": frames, "bbox": list(BOX),
                 "predicted": predicted}
        self.runtime.observer.on_events([event], {track: (track, False)}, int(self.when * 30), self.when)
        return self.seq

    def records(self):
        lines = (self.runtime.out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines]
        self.header = rows[0]
        return [row for row in rows[1:] if row["record_type"] == "decisions_shadow_result"]


class WorkerTests(ShadowTestCase):
    def test_one_stable_fruit_gives_one_succeeded_record_with_a_level_and_a_saved_crop(self):
        client = FakeDecisionsClient(lambda request, call: body())
        h = Harness(self, client)
        h.fruit()
        summary = h.runtime.drain()
        (record,) = h.records()
        self.assertEqual((record["request"]["state"], record["request"]["attempts"]), ("succeeded", 1))
        self.assertEqual((record["derived"]["quality_level"], record["derived"]["review_required"]), ("level1", False))
        self.assertTrue(Path(record["crop"]["saved_path"]).is_file())
        self.assertEqual(len(record["crop"]["sha256"]), 64)
        self.assertEqual(record["local"]["route"], "R")
        self.assertFalse(record["label_source_allowed"])
        self.assertEqual((h.header["record_type"], h.header["mode"]), ("run_header", "shadow"))
        self.assertEqual((summary["decisions_drain"]["abandoned"], summary["open_after_drain"]), (0, []))
        self.assertEqual(len(client.calls), 1)

    def test_a_transient_error_is_retried_once_and_only_once(self):
        def flaky(request, call):
            if call == 0:
                raise RetryableError("server_error_503", http_status=503, retry_after_s=0.0)
            return body()

        h = Harness(self, FakeDecisionsClient(flaky))
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual((record["request"]["state"], record["request"]["attempts"]), ("succeeded", 2))
        self.assertEqual(record["request"]["history"][0]["error"], "server_error_503")

        def always(request, call):
            raise RetryableError("timeout", possible_duplicate_billing=True)

        client = FakeDecisionsClient(always)
        h = Harness(self, client)
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual((record["request"]["state"], record["derived"]["review_reasons"]), ("review_required", ["timeout"]))
        self.assertTrue(record["request"]["possible_duplicate_billing"])
        self.assertEqual(len(client.calls), 2)

    def test_auth_error_stops_the_run_and_later_fruit_never_call_the_client(self):
        def denied(request, call):
            raise PermanentError("auth", http_status=401, stop_run=True)

        client = FakeDecisionsClient(denied)
        h = Harness(self, client, queue={"workers": 1})
        for _ in range(3):
            h.fruit()
        h.runtime.drain()
        reasons = [r["derived"]["review_reasons"] for r in sorted(h.records(), key=lambda r: r["seq"])]
        self.assertEqual(reasons, [["auth"], ["breaker_open"], ["breaker_open"]])
        self.assertEqual(len(client.calls), 1)

    def test_too_few_good_sightings_is_reviewed_without_a_request(self):
        client = FakeDecisionsClient(lambda request, call: body())
        h = Harness(self, client)
        h.fruit(frames=2)
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual(record["derived"]["review_reasons"], ["no_stable_crop"])
        self.assertEqual(record["crop"]["eligible_candidates"], 2)
        self.assertEqual(client.calls, [])

    def test_full_queue_never_blocks_the_ai_thread_and_every_fruit_still_has_one_record(self):
        release = threading.Event()

        def slow(request, call):
            release.wait(5)
            return body()

        h = Harness(self, FakeDecisionsClient(slow), queue={"max_size": 1, "workers": 1})
        started = time.perf_counter()
        for _ in range(4):
            h.fruit()
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        release.set()
        summary = h.runtime.drain()
        records = h.records()
        self.assertEqual(sorted(r["seq"] for r in records), [1, 2, 3, 4])
        full = [r for r in records if r["derived"]["review_reasons"] == ["queue_full"]]
        self.assertGreaterEqual(len(full), 1)
        self.assertEqual(summary["observer"]["queue_full"], len(full))

    def test_blocking_submit_waits_instead_of_dropping(self):
        h = Harness(self, FakeDecisionsClient(lambda request, call: (time.sleep(0.05), body())[1]), block=True,
                    queue={"max_size": 1, "workers": 1})
        for _ in range(4):
            h.fruit()
        h.runtime.drain()
        self.assertEqual([r["request"]["state"] for r in sorted(h.records(), key=lambda r: r["seq"])],
                         ["succeeded"] * 4)

    def test_a_crash_inside_one_job_does_not_kill_the_worker(self):
        def crash_first(request, call):
            if call == 0:
                raise ValueError("bug")
            return body()

        h = Harness(self, FakeDecisionsClient(crash_first), queue={"workers": 1})
        h.fruit()
        h.fruit()
        summary = h.runtime.drain()
        rows = sorted(h.records(), key=lambda r: r["seq"])
        self.assertEqual([r["derived"]["review_reasons"] for r in rows], [["internal_error"], []])
        self.assertEqual(summary["worker_errors"], 1)
        self.assertEqual(summary["open_after_drain"], [])

    def test_malformed_answers_are_not_retried(self):
        client = FakeDecisionsClient(lambda request, call: {"answers": []})
        h = Harness(self, client)
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual(record["derived"]["review_reasons"], ["malformed_response"])
        self.assertEqual(len(client.calls), 1)

    def test_closing_the_session_is_instant_and_queued_fruit_are_not_sent(self):
        release = threading.Event()

        def slow(request, call):
            release.wait(3)
            return body()

        client = FakeDecisionsClient(slow)
        h = Harness(self, client, queue={"max_size": 8, "workers": 1})
        for _ in range(4):
            h.fruit()
        time.sleep(0.2)  # worker đã lấy hạt đầu và đang "gửi"
        started = time.perf_counter()
        h.runtime.close()
        self.assertLess(time.perf_counter() - started, 0.5)
        release.set()
        h.runtime.sink.join(5)
        rows = sorted(h.records(), key=lambda r: r["seq"])
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["request"]["state"], "succeeded")
        self.assertEqual({tuple(r["derived"]["review_reasons"]) for r in rows[1:]}, {("stopped_before_send",)})
        self.assertEqual(len(client.calls), 1)

    def test_budget_and_job_deadline_are_enforced(self):
        client = FakeDecisionsClient(lambda request, call: body())
        h = Harness(self, client, budget={"max_requests_per_run": 1})
        h.fruit()
        h.fruit()
        h.runtime.drain()
        reasons = sorted(tuple(r["derived"]["review_reasons"]) for r in h.records())
        self.assertEqual(reasons, [(), ("budget_exhausted",)])

        def slow(request, call):
            time.sleep(1.3)
            return body()

        h = Harness(self, FakeDecisionsClient(slow), queue={"workers": 1}, timeouts={"job_deadline_s": 1.0})
        h.fruit()
        h.fruit()
        h.runtime.drain()
        rows = sorted(h.records(), key=lambda r: r["seq"])
        self.assertEqual([r["derived"]["review_reasons"] for r in rows][1], ["stale"])

    def test_drain_timeout_marks_the_rest_abandoned(self):
        def slow(request, call):
            time.sleep(0.6)
            return body()

        h = Harness(self, FakeDecisionsClient(slow), queue={"workers": 1})
        for _ in range(3):
            h.fruit()
        summary = h.runtime.drain(timeout_s=0.2)
        rows = h.records()
        self.assertEqual(len(rows), 3)
        self.assertGreaterEqual(summary["decisions_drain"]["abandoned"], 1)
        self.assertEqual(summary["open_after_drain"], [])

    def test_network_disabled_client_writes_reviews_and_sends_nothing(self):
        from decisions_shadow.client import NullDecisionsClient

        h = Harness(self, NullDecisionsClient(["thiếu file duyệt"]))
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual(record["derived"]["review_reasons"], ["network_disabled"])
        self.assertIn("thiếu file duyệt", record["error"]["message"])
        self.assertIsNone(record["crop"].get("sha256"))

    def test_same_seq_twice_never_makes_a_second_job(self):
        client = FakeDecisionsClient(lambda request, call: body())
        h = Harness(self, client)
        seq = h.fruit()
        event = {"seq": seq, "track_id": 100 + seq, "lane": 1, "route": "R", "predicted": False}
        h.runtime.observer.on_events([event], {}, 0, h.when)
        summary = h.runtime.drain()
        self.assertEqual(len(h.records()), 1)
        self.assertEqual(summary["observer"]["anomalies"], 1)

    def test_dry_run_upload_lists_the_crops_that_would_be_sent(self):
        h = Harness(self, FakeDecisionsClient(lambda request, call: body()))
        h.runtime.upload_manifest = h.runtime.worker.upload_manifest = []
        h.fruit()
        h.fruit(frames=1)
        summary = h.runtime.drain()
        manifest = json.loads(Path(summary["upload_manifest"]).read_text(encoding="utf-8"))
        self.assertEqual((manifest["count"], [row["seq"] for row in manifest["crops"]]), (1, [1]))

    def test_every_attempt_records_the_request_id_the_client_was_given(self):
        def flaky(request, call):
            if call == 0:
                raise RetryableError("server_error_503", http_status=503, retry_after_s=0.0)
            return body()

        client = FakeDecisionsClient(flaky)
        h = Harness(self, client, run_id="replay_buổi-2_chưa-chín_" + "x" * 130)  # chữ Việt, dài hơn 128 ký tự
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        given = [call["client_request_id"] for call in client.calls]
        self.assertEqual(len(given), 2)
        self.assertEqual([(step["attempt"], step["client_request_id"]) for step in record["request"]["history"]],
                         [(1, given[0])])
        self.assertEqual(record["request"]["client_request_id"], given[1])
        self.assertNotEqual(given[0], given[1])
        for value in given:
            self.assertRegex(value, SAFE_ID)
            self.assertEqual(safe_request_id(value), value)  # client gửi nguyên id này

    def test_a_failure_that_may_have_been_billed_is_retried_only_like_a_timeout(self):
        cases = [  # (lỗi, retry_on_timeout, số lần gọi client)
            (RetryableError("tls_error:SSLError", possible_duplicate_billing=True), False, 1),
            (RetryableError("connection_error:ConnectionResetError", possible_duplicate_billing=True), False, 1),
            (RetryableError("timeout", possible_duplicate_billing=False), False, 1),
            (RetryableError("connection_error:ConnectionRefusedError", possible_duplicate_billing=False), False, 2),
            (RetryableError("server_error_503", http_status=503, retry_after_s=0.0), False, 2),
            (RetryableError("tls_error:SSLError", possible_duplicate_billing=True), True, 2),
        ]
        for error, retry_on_timeout, calls in cases:
            with self.subTest(reason=error.reason, retry_on_timeout=retry_on_timeout):
                def failing(request, call, error=error):
                    raise error

                client = FakeDecisionsClient(failing)
                h = Harness(self, client, retry={"backoff_base_s": 0.0, "backoff_cap_s": 0.0,
                                                 "retry_on_timeout": retry_on_timeout})
                h.fruit()
                h.runtime.drain()
                (record,) = h.records()
                self.assertEqual(len(client.calls), calls)
                self.assertEqual((record["request"]["attempts"], record["derived"]["review_reasons"]),
                                 (calls, [error.reason]))
                self.assertEqual(record["request"]["possible_duplicate_billing"], error.possible_duplicate_billing)

    def test_only_a_plain_model_name_and_the_usage_counts_reach_the_record(self):
        usage = {"input_tokens": 1200, "output_tokens": 0, "total_tokens": 1200, "cached": True, "refund": -3,
                 "ratio": 0.5, "note": "Authorization: Bearer sk-FAKEzq81", "input_tokens_details": {"cached_tokens": 7},
                 "x" * 65: 1, "bad name": 2, "tên": 3}
        cases = [("gpt-6-luna", "gpt-6-luna", []), ("gpt-6-luna:2026-10-01", "gpt-6-luna:2026-10-01", []),
                 ("Authorization: Bearer sk-FAKEzq81", None, ["api_model_dropped:len=33"]),
                 ("gpt-6-luna\n", None, ["api_model_dropped:len=11"]), ("m" * 65, None, ["api_model_dropped:len=65"]),
                 ("gpt-6-lunа", None, ["api_model_dropped:len=10"]),  # chữ "а" cuối là chữ Kirin
                 (None, None, [])]
        for model, kept, warnings in cases:
            with self.subTest(model=model):
                answer = dict(body(), usage=usage)
                if model is None:
                    answer.pop("model")
                else:
                    answer["model"] = model
                h = Harness(self, FakeDecisionsClient(lambda request, call, answer=answer: answer))
                h.fruit()
                h.runtime.drain()
                (record,) = h.records()
                self.assertEqual((record["request"]["state"], record["derived"]["quality_level"]),
                                 ("succeeded", "level1"))
                self.assertEqual(record["api"]["model"], kept)
                self.assertEqual(record["api"]["usage"], {"input_tokens": 1200, "output_tokens": 0,
                                                          "total_tokens": 1200})
                self.assertEqual(record["request"].get("warnings", []), warnings)
                self.assertNotIn("zq81", json.dumps(record, ensure_ascii=False))
        many = {f"n{i}": i for i in range(100)}  # usage lớn: chỉ giữ tối đa 32 trường
        h = Harness(self, FakeDecisionsClient(lambda request, call: dict(body(), usage=many)))
        h.fruit()
        h.runtime.drain()
        (record,) = h.records()
        self.assertEqual(record["api"]["usage"], {f"n{i}": i for i in range(32)})


class BreakerTests(ShadowTestCase):
    """Breaker dùng chung cho mọi worker của mọi lượt chạy trong một lệnh (replay)."""

    def test_the_worker_uses_the_breaker_it_is_given_or_builds_its_own(self):
        h = Harness(self, FakeDecisionsClient(lambda request, call: body()), breaker={"consecutive_failures": 3,
                                                                                      "cooldown_s": 7.0})
        rt = h.runtime
        shared = Breaker(1, 1.0)
        args = (h.cfg, SCHEMA, rt.client, rt.sink, rt.ledger, rt.guard, rt.budget, rt.mapping_sha, None)
        self.assertIs(ShadowWorker(*args, breaker=shared).breaker, shared)
        own = ShadowWorker(*args).breaker
        self.assertIsInstance(own, Breaker)
        self.assertEqual((own.threshold, own.cooldown_s), (3, 7.0))
        self.assertIsNot(ShadowWorker(*args, breaker=None).breaker, own)  # mỗi worker một Breaker riêng
        h.runtime.drain()

    def test_a_run_stopping_failure_in_one_run_stops_the_runs_that_share_its_breaker(self):
        def denied(request, call):
            raise PermanentError("auth", http_status=401, stop_run=True)

        shared = Breaker(5, 60.0)
        first, later = FakeDecisionsClient(denied), FakeDecisionsClient(lambda request, call: body())
        runs = [Harness(self, first, queue={"workers": 2}), Harness(self, later, queue={"workers": 2})]
        for h in runs:
            h.runtime.worker.breaker = shared  # như runtime đưa breaker= của lệnh cho worker của từng clip
        for h in runs:
            for _ in range(3):
                h.fruit()
            summary = h.runtime.drain()
            self.assertEqual(summary["breaker"], {"stopped": "auth", "open": True})
        reasons = [sorted(r["derived"]["review_reasons"][0] for r in h.records()) for h in runs]
        self.assertIn("auth", reasons[0])
        self.assertEqual(reasons[1], ["breaker_open"] * 3)
        self.assertEqual(later.calls, [])  # clip sau không gửi gì

    def test_the_first_stop_reason_is_kept_and_counting_is_safe_across_threads(self):
        breaker = Breaker(10 ** 9, 60.0)
        start = threading.Barrier(8)

        def hammer(index):
            start.wait()
            for _ in range(2000):
                breaker.failure()
                breaker.blocked()
                breaker.state()

        threads = [threading.Thread(target=hammer, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(breaker.failures, 8 * 2000)  # không lần đếm nào bị mất
        self.assertIsNone(breaker.blocked())
        breaker.failure(stop_run_reason="auth")
        breaker.failure(stop_run_reason="quota")  # lỗi dừng tới sau (worker hay clip khác) không ghi đè
        breaker.success()
        self.assertEqual((breaker.stopped, breaker.blocked()), ("auth", "breaker_open"))
        self.assertEqual(breaker.state(), {"stopped": "auth", "open": True})
        tripped = Breaker(3, 60.0)
        for _ in range(3):
            tripped.failure()
        self.assertEqual((tripped.blocked(), tripped.state()["open"], tripped.stopped), ("breaker_open", True, None))


if __name__ == "__main__":
    unittest.main()
