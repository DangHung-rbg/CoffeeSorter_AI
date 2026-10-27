"""Test của tools/decisions_eval.py (kế hoạch mục 8.3) trên kết quả dựng tay."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import ShadowTestCase  # noqa: E402

import decisions_eval  # noqa: E402


def record(seq, level, review=False, state="succeeded", route="R", reasons=(), lane=1, attempts=1, latency=500.0):
    return {"record_type": "decisions_shadow_result", "seq": seq, "lane": lane, "local": {"route": route},
            "request": {"state": state, "attempts": attempts, "latency_ms": latency},
            "derived": {"quality_level": level, "review_required": review, "review_reasons": list(reasons)}}


class EvalTests(ShadowTestCase):
    def write(self, folder, name, group, client, rows):
        results = Path(folder) / f"{name}.jsonl"
        lines = [{"record_type": "run_header", "client": client}] + rows
        results.write_text("\n".join(json.dumps(r) for r in lines), encoding="utf-8")
        return {"kind": "clip", "clip": {"group": group}, "decisions": {"results": str(results)}}

    def test_three_level_matrix_leak_rate_and_the_fake_client_warning(self):
        with tempfile.TemporaryDirectory() as folder:
            kho = [record(1, "level3", route="D"), record(2, "level1", route="R"),
                   record(3, "review_required", review=True, reasons=["low_confidence"], route="D"),
                   record(4, "review_required", review=True, state="review_required", reasons=["queue_full"],
                          route="U"),
                   record(5, "level3", review=True, reasons=["husk_not_intact"], route="D")]
            chin = [record(6, "level1"), record(7, "level2", route="U")]
            reports = [self.write(folder, "kho", "kho", "http", kho), self.write(folder, "chin", "chin", "http", chin)]
            result = decisions_eval.evaluate(reports)
            self.assertTrue(result["meaningful"])
            self.assertEqual(result["confusion_three_levels"]["level3"],
                             {"level1": 1, "level2": 0, "level3": 2, "review_required": 2})
            # Hạt khô lọt vào U/R: #2 (API nói level1) và #4 (không có câu trả lời -> route local U). #3 -> X, #5 -> D.
            self.assertEqual(result["level3_end_to_end_leak_into_U_or_R"]["k"], 2)
            self.assertEqual(result["level3_end_to_end_leak_into_U_or_R"]["n"], 5)
            self.assertEqual(result["review_reasons"]["queue_full"], 1)
            low, high = result["level3_end_to_end_leak_into_U_or_R"]["wilson95"]
            self.assertLess(low, 0.4)
            self.assertGreater(high, 0.4)
            fake = decisions_eval.evaluate([self.write(folder, "f", "chin", "fake", chin)])
            self.assertFalse(fake["meaningful"])
            self.assertIn("KHÔNG", fake["warning"])

    def test_wilson_interval_matches_known_values(self):
        low, high = decisions_eval.wilson(0, 189)
        self.assertLess(high, 0.02)
        self.assertGreater(decisions_eval.wilson(0, 188)[1], 0.0199)
        self.assertEqual(decisions_eval.wilson(0, 0), None)


if __name__ == "__main__":
    unittest.main()
