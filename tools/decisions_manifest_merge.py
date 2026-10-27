"""Gộp các upload manifest của nhiều lệnh dry-run (mỗi clip một lệnh) thành MỘT manifest cho file duyệt.

File duyệt chỉ gắn với một `upload_manifest_sha256`, nên khi các clip của một lô phải chạy bằng nhiều lệnh replay (clip
không do công cụ ghi hình của app quay, nên không chạy được cả thư mục buổi quay một lần), các manifest của từng lệnh
được gộp lại ở đây. Không thêm, bớt hay sửa crop nào: chỉ nối `runs` và `crops`, đếm lại `count` và chi phí ước tính,
và ghi sha256 của từng manifest gốc vào `merged_from`. Các manifest phải cùng lược đồ, mapping, cấu hình, biến thể crop
và giá ước tính, nếu không thì từ chối.

    python tools/decisions_manifest_merge.py data/decisions/phase2/dryrun/<lệnh 1>-upload-manifest.json ^
           data/decisions/phase2/dryrun/<lệnh 2>-upload-manifest.json --out data/decisions/phase2/upload-manifest-lo1.json
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from decisions_shadow.config import DuplicateKeyError, unique_keys  # noqa: E402
from decisions_shadow.crops import wall_time  # noqa: E402

FACTS = ("decision_schema_sha256", "mapping_sha256", "config_sha256", "upscale_factor", "crop_variant",
         "estimate_tokens_per_request", "estimated_usd_per_request")


class MergeError(ValueError):
    pass


def load(path):
    data = Path(path).read_bytes()
    try:
        manifest = json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys)
    except (UnicodeDecodeError, ValueError, DuplicateKeyError) as exc:
        raise MergeError(f"{path}: không đọc được ({type(exc).__name__})")
    if not isinstance(manifest, dict) or manifest.get("record_type") != "decisions_upload_manifest" \
            or manifest.get("dry_run_upload") is not True:
        raise MergeError(f"{path}: không phải upload manifest của một lệnh dry-run")
    if not isinstance(manifest.get("crops"), list) or not isinstance(manifest.get("runs"), list) \
            or manifest.get("count") != len(manifest["crops"]):
        raise MergeError(f"{path}: thiếu runs/crops hoặc count khác số crop")
    return manifest, hashlib.sha256(data).hexdigest()


def merge(paths):
    if len(paths) < 2:
        raise MergeError("cần ít nhất hai manifest để gộp")
    loaded = [(Path(p), *load(p)) for p in paths]
    facts = {key: loaded[0][1].get(key) for key in FACTS}
    runs, crops, sources, run_ids, crop_shas = [], [], [], set(), set()
    for path, manifest, digest in loaded:
        other = {key: manifest.get(key) for key in FACTS}
        if other != facts:
            different = [key for key in FACTS if other[key] != facts[key]]
            raise MergeError(f"{path}: khác manifest đầu ở {', '.join(different)}")
        for run in manifest["runs"]:
            if run.get("run_id") in run_ids:
                raise MergeError(f"{path}: lượt chạy {run.get('run_id')} đã có trong một manifest khác")
            run_ids.add(run.get("run_id"))
        for crop in manifest["crops"]:
            if crop.get("sha256") in crop_shas:
                raise MergeError(f"{path}: crop {str(crop.get('sha256'))[:12]}… có trong hai manifest")
            crop_shas.add(crop.get("sha256"))
        runs.extend(manifest["runs"])
        crops.extend(manifest["crops"])
        sources.append({"path": str(path), "sha256": digest, "count": manifest["count"]})
    return {"record_type": "decisions_upload_manifest", "schema_version": 1, "created": wall_time(),
            "dry_run_upload": True,
            "note": "Gộp các manifest dry-run dưới đây; CHƯA gửi gì. Chủ dự án duyệt đúng các con số này và ghi sha256 "
                    "của file vào upload_manifest_sha256 của file duyệt.",
            "merged_from": sources, **facts, "count": len(crops),
            "estimated_usd": round(len(crops) * (facts["estimated_usd_per_request"] or 0.0), 6),
            "runs": runs, "crops": crops}


def write(manifest, out):
    data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    with open(out, "xb") as handle:  # không bao giờ ghi đè một manifest đã có
        handle.write(data)
    return hashlib.sha256(data).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Gộp upload manifest của nhiều lệnh dry-run")
    parser.add_argument("manifests", nargs="+")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        manifest = merge(args.manifests)
        digest = write(manifest, args.out)
    except (MergeError, OSError) as exc:
        print(f"KHÔNG GỘP: {exc}")
        return 2
    print(f"Manifest gộp: {args.out}")
    print(f"  {manifest['count']} crop từ {len(manifest['runs'])} clip, ước tính {manifest['estimated_usd']} USD; "
          f"sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
