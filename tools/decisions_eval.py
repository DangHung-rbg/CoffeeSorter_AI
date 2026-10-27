"""Chỉ số của nhánh shadow Decisions (kế hoạch mục 8.3), từ báo cáo replay và results.jsonl của nó.

Bậc A: nhãn = nhóm clip của chủ dự án (chua-chin -> level2, chin -> level1, kho -> level3). Mỗi tỉ lệ kèm khoảng
Wilson 95%. Kết quả của client "fake" hay "mock" KHÔNG có nghĩa về chất lượng: công cụ in cảnh báo to và ghi
"meaningful": false. Câu trả lời của API không bao giờ là nhãn.

    python tools/decisions_eval.py reports/replay_do_all_....json [báo cáo khác ...] --out decisions_eval.json
"""

import argparse
import json
import math
import sys
from pathlib import Path

GROUP_LEVEL = {"chua-chin": "level2", "chin": "level1", "kho": "level3"}
LEVEL_ROUTE = {"level1": "R", "level2": "U", "level3": "D"}
COLUMNS = ("level1", "level2", "level3", "review_required")


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def rate(k, n):
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "wilson95": wilson(k, n)}


def percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return round(values[low] + (values[high] - values[low]) * (position - low), 1)


def clip_runs(report):
    """(nhóm, phần báo cáo của clip có 'decisions') cho báo cáo một clip hoặc cả buổi."""
    parts = report.get("clips") if report.get("kind") == "session" else [report]
    for part in parts or []:
        if part.get("decisions"):
            yield part["clip"].get("group"), part


def read_results(path):
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    header = rows[0] if rows and rows[0].get("record_type") == "run_header" else {}
    return header, [row for row in rows if row.get("record_type") == "decisions_shadow_result"]


def final_route(record):
    """Route cuối theo chính sách duy nhất của mục 5.6: API kịp và không review -> route của mức; API ra
    review_required -> X; không có câu trả lời -> route local."""
    derived = record["derived"]
    if record["request"]["state"] == "succeeded":
        if derived["quality_level"] in LEVEL_ROUTE and not derived["review_required"]:
            return LEVEL_ROUTE[derived["quality_level"]]
        if derived["quality_level"] == "review_required":
            return "X"
        return LEVEL_ROUTE.get(derived["quality_level"], "X")  # level3 kèm review vẫn là D
    return record["local"]["route"]


def evaluate(reports):
    clients, matrix, records_all = set(), {}, []
    for report in reports:
        for group, part in clip_runs(report):
            header, rows = read_results(part["decisions"]["results"])
            clients.add(header.get("client"))
            for row in rows:
                row["_group"] = group
                records_all.append(row)
    labelled = [r for r in records_all if r["_group"] in GROUP_LEVEL]
    for row in labelled:
        truth = GROUP_LEVEL[row["_group"]]
        level = row["derived"]["quality_level"] if row["request"]["state"] == "succeeded" else "review_required"
        matrix.setdefault(truth, {c: 0 for c in COLUMNS})[level] += 1
    levels = ("level1", "level2", "level3")
    decided = [(GROUP_LEVEL[r["_group"]], r["derived"]["quality_level"]) for r in labelled
               if r["request"]["state"] == "succeeded" and r["derived"]["quality_level"] in levels]
    every = [(GROUP_LEVEL[r["_group"]], r["derived"]["quality_level"] if r["request"]["state"] == "succeeded"
              else "review_required") for r in labelled]

    def f1(pairs):
        scores = []
        for level in levels:
            tp = sum(t == level and p == level for t, p in pairs)
            fp = sum(t != level and p == level for t, p in pairs)
            fn = sum(t == level and p != level for t, p in pairs)
            precision = tp / (tp + fp) if tp + fp else 0.0
            recall = tp / (tp + fn) if tp + fn else 0.0
            scores.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
        return round(sum(scores) / len(scores), 4) if pairs else None

    level3 = [r for r in labelled if GROUP_LEVEL[r["_group"]] == "level3"]
    leaked = sum(final_route(r) in ("U", "R") for r in level3)
    level3_pred = [(t, p) for t, p in every if p == "level3"]
    reasons, by_lane = {}, {}
    for row in records_all:
        for reason in row["derived"]["review_reasons"]:
            reasons[reason] = reasons.get(reason, 0) + 1
        lane = str(row["lane"])
        slot = by_lane.setdefault(lane, {"records": 0, "no_stable_crop": 0})
        slot["records"] += 1
        slot["no_stable_crop"] += "no_stable_crop" in row["derived"]["review_reasons"]
    latencies = [r["request"].get("latency_ms") for r in records_all if r["request"].get("latency_ms") is not None]
    requests = sum(r["request"]["attempts"] for r in records_all)
    agree = [r for r in labelled if r["request"]["state"] == "succeeded"
             and r["derived"]["quality_level"] in LEVEL_ROUTE]
    meaningful = clients <= {"http"} and bool(clients)
    return {
        "meaningful": meaningful,
        "clients": sorted(c for c in clients if c),
        "warning": None if meaningful else "Client giả (fake/mock/null): số liệu chỉ thử đường xử lý, KHÔNG nói gì về "
                                           "chất lượng phân loại.",
        "records": len(records_all),
        "labelled_records": len(labelled),
        "confusion_three_levels": matrix,
        "accuracy_decided": rate(sum(t == p for t, p in decided), len(decided)),
        "coverage_decided": rate(len(decided), len(labelled)),
        "accuracy_review_as_wrong": rate(sum(t == p for t, p in every), len(every)),
        "macro_f1_decided": f1(decided),
        "macro_f1_review_as_wrong": f1(every),
        "level3_recall": rate(sum(p == "level3" for t, p in every if t == "level3"), len(level3)),
        "level3_precision": rate(sum(t == "level3" for t, p in level3_pred), len(level3_pred)),
        "level3_end_to_end_leak_into_U_or_R": rate(leaked, len(level3)),
        "review_rate": rate(sum(r["derived"]["review_required"] for r in records_all), len(records_all)),
        "review_reasons": reasons,
        "no_stable_crop_by_lane": by_lane,
        "requests_per_record": round(requests / len(records_all), 4) if records_all else None,
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                       "p99": percentile(latencies, 99), "n": len(latencies)},
        "agreement_with_local_route": rate(sum(LEVEL_ROUTE[r["derived"]["quality_level"]] == r["local"]["route"]
                                               for r in agree), len(agree)),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Chỉ số nhánh shadow Decisions từ báo cáo replay")
    parser.add_argument("reports", nargs="+")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.reports]
    result = evaluate(reports)
    if result["warning"]:
        print("!!! " + result["warning"])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.out:
        with open(args.out, "x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
