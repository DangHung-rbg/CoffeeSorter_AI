"""Test của tools/decisions_manifest_merge.py: gộp manifest dry-run của nhiều lệnh thành một, và cổng chấp nhận manifest
gộp cho đúng các clip của nó (kế hoạch mục 7.2)."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from decisions_helpers import ShadowTestCase  # noqa: E402

import decisions_manifest_merge as merge_tool  # noqa: E402
from decisions_shadow.gate import SourceInfo, check_upload_manifest  # noqa: E402

SCHEMA, MAPPING = "a" * 64, "b" * 64


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def manifest(clip, crops, **override):
    data = {"record_type": "decisions_upload_manifest", "schema_version": 1, "created": "2026-10-21T00:00:00",
            "dry_run_upload": True, "decision_schema_sha256": SCHEMA, "mapping_sha256": MAPPING,
            "config_sha256": "c" * 64, "upscale_factor": 1, "crop_variant": "x1",
            "estimate_tokens_per_request": 2000, "estimated_usd_per_request": 0.0002,
            "count": len(crops), "estimated_usd": round(len(crops) * 0.0002, 6),
            "runs": [{"run_id": f"run-{clip}", "clip_name": clip, "source_name": clip, "clip_sha256": [sha(clip)],
                      "files": [f"{clip}.mp4"], "crops": len(crops)}],
            "crops": [{"run_id": f"run-{clip}", "clip_name": clip, "seq": n + 1, "lane": 1, "sha256": sha(f"{clip}{c}"),
                       "bytes": 1000} for n, c in enumerate(crops)]}
    data.update(override)
    return data


class MergeTests(ShadowTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def write(self, name, data, raw=None):
        path = self.folder / name
        path.write_text(raw if raw is not None else json.dumps(data), encoding="utf-8")
        return str(path)

    def test_merged_manifest_lists_every_crop_once_and_the_gate_accepts_it_for_its_clips_only(self):
        first = self.write("do.json", manifest("do", "abc"))
        second = self.write("xanh.json", manifest("xanh", "de"))
        out = self.folder / "merged.json"
        merged = merge_tool.merge([first, second])
        digest = merge_tool.write(merged, out)
        self.assertEqual(digest, hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual((merged["count"], len(merged["runs"])), (5, 2))
        self.assertEqual(merged["estimated_usd"], 0.001)
        self.assertEqual([row["count"] for row in merged["merged_from"]], [3, 2])
        approval = {"upload_manifest_sha256": digest, "max_requests": 200}
        for clip in ("do", "xanh"):
            approved, problems = check_upload_manifest(out, approval, SCHEMA, MAPPING,
                                                       SourceInfo("clip", clip, (sha(clip),), (f"{clip}.mp4",)))
            self.assertEqual(problems, [], clip)
            self.assertEqual(approved.count, 5)
            self.assertIn(sha("doa"), approved.crop_sha256)
        _, problems = check_upload_manifest(out, approval, SCHEMA, MAPPING,
                                            SourceInfo("clip", "nau", (sha("nau"),), ("nau.mp4",)))
        self.assertTrue(any("không có trong upload manifest" in p for p in problems))
        _, problems = check_upload_manifest(out, {"upload_manifest_sha256": "0" * 64, "max_requests": 200}, SCHEMA,
                                            MAPPING, SourceInfo("clip", "do", (sha("do"),), ("do.mp4",)))
        self.assertTrue(problems)
        with self.assertRaises(FileExistsError):
            merge_tool.write(merged, out)

    def test_manifests_that_do_not_belong_together_are_refused(self):
        base = self.write("do.json", manifest("do", "ab"))
        cases = {
            "schema": manifest("xanh", "c", decision_schema_sha256="f" * 64),
            "config": manifest("xanh", "c", config_sha256="e" * 64),
            "price": manifest("xanh", "c", estimated_usd_per_request=0.001),
            "not dry run": manifest("xanh", "c", dry_run_upload=False),
            "count": manifest("xanh", "cd", count=1),
        }
        for name, data in cases.items():
            with self.assertRaises(merge_tool.MergeError, msg=name):
                merge_tool.merge([base, self.write(f"{name}.json", data)])
        with self.assertRaises(merge_tool.MergeError):
            merge_tool.merge([base, base])  # cùng lượt chạy hai lần
        with self.assertRaises(merge_tool.MergeError):
            merge_tool.merge([base])
        twice = self.write("twice.json", None, raw='{"record_type": "decisions_upload_manifest", "count": 1, "count": 2}')
        with self.assertRaises(merge_tool.MergeError):
            merge_tool.merge([base, twice])


if __name__ == "__main__":
    unittest.main()
