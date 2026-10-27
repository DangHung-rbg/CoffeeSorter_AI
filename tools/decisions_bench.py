"""Benchmark nhánh shadow (kế hoạch mục 6.4): chạy các clip theo nhịp thật (replay --mode realtime) qua server giả
127.0.0.1 với nhiều kịch bản độ trễ/lỗi, so với lượt chạy không có shadow; thêm một lượt --mode all trễ 1 s để thử
put() chặn và drain(). Không có mạng ra ngoài, không có key.

    python tools/decisions_bench.py --settings D:/Project/CoffeeSorter_AI/data/settings.json --out data/decisions/bench ^
           --clip D:/Project/belt-videos/2026-10-09-buoi1/xanh_vang.mp4:chua-chin:57 ^
           --clip D:/Project/belt-videos/2026-10-09-buoi1/do.mp4:chin:33 ^
           --clip D:/Project/belt-videos/2026-10-09-buoi1/nau_den.mp4:kho:68

Số sau dấu hai chấm cuối là số lần hạt qua vạch đếm bằng mắt (mẫu số của "request trên mỗi quả thật").

Lưu ý khi đọc số: replay --mode realtime không ngủ chờ khung tới; khi xử lý nhanh hơn chu kỳ khung thì clip chạy nhanh
hơn thời gian thật, nên ITEM tới worker DÀY HƠN ngoài đời và số đo hàng đợi ở đây là bi quan. Ở --mode realtime không
đặt --process-ms, thời gian của hook làm đổi khung nào được xử lý, nên ITEM có thể khác chút ít giữa lượt bật và tắt
(kế hoạch 6.3, tiêu chí 1); ITEM giống hệt được kiểm ở --mode all và --process-ms cố định, không ở đây.
"""

import argparse
import contextlib
import io
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import decisions_mock_server  # noqa: E402
import replay  # noqa: E402
from decisions_eval import percentile  # noqa: E402

SCENARIOS = {
    "tre_0.3s": {"latency_s": 0.3},
    "tre_1s": {"latency_s": 1.0},
    "tre_3s": {"latency_s": 3.0},
    "loi_5pt": {"latency_s": 0.5, "error_rate": 0.05},
    "timeout_2pt": {"latency_s": 0.5, "timeout_rate": 0.02, "timeout_sleep_s": 15.0},
    # Như timeout_2pt nhưng ép đúng hai lần timeout (request thứ 20 và 45), vì với seed cố định kịch bản ngẫu nhiên có
    # thể không bốc trúng lần nào trên một clip vài chục quả.
    "timeout_ep": {"latency_s": 0.5, "timeout_sleep_s": 15.0,
                   "sequence": ["ok"] * 19 + ["timeout"] + ["ok"] * 24 + ["timeout"]},
}
ALL_MODE_SCENARIO = "tre_1s"


def parse_clip(text):
    path, group, count = text.rsplit(":", 2)
    return {"path": path, "group": group, "eye_count": int(count), "stem": Path(path).stem}


def run_replay(argv):
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        code = replay.main(argv)
    return code, printed.getvalue()


def newest_report(folder, before):
    new = sorted(set(Path(folder).glob("replay_*.json")) - before)
    return json.loads(new[-1].read_text(encoding="utf-8")) if new else None


def replay_once(clip, args, reports, mode, extra=()):
    argv = [clip["path"], "--group", clip["group"], "--count", str(clip["eye_count"]), "--settings", args.settings,
            "--mode", mode, "--out", str(reports), *extra]
    before = set(reports.glob("replay_*.json"))
    code, printed = run_replay(argv)
    report = newest_report(reports, before)
    if report is None:
        raise SystemExit(f"replay không ra báo cáo (mã {code}):\n{printed[-2000:]}")
    return report


def records_of(report):
    lines = Path(report["decisions"]["results"]).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:] if line.strip()]


def spread(values):
    values = [v for v in values if v is not None]
    return {"n": len(values), "p50": percentile(values, 50), "p95": percentile(values, 95),
            "p99": percentile(values, 99), "max": round(max(values), 1) if values else None}


def measure(report, baseline, clip, server):
    decisions = report["decisions"]
    rows = records_of(report)
    states, reasons = {}, {}
    for row in rows:
        states[row["request"]["state"]] = states.get(row["request"]["state"], 0) + 1
        for reason in row["derived"]["review_reasons"]:
            reasons[reason] = reasons.get(reason, 0) + 1
    lanes = {}
    for row in rows:
        lane = lanes.setdefault(str(row["lane"]), {"records": 0, "no_stable_crop": 0})
        lane["records"] += 1
        lane["no_stable_crop"] += "no_stable_crop" in row["derived"]["review_reasons"]
    history = [step for row in rows for step in row["request"].get("history", [])]
    attempt_errors = {}
    for step in history:
        attempt_errors[step["error"]] = attempt_errors.get(step["error"], 0) + 1
    hook = decisions["observer"].get("hook_ms")
    return {
        "clip": clip["stem"], "group": clip["group"], "eye_count": clip["eye_count"],
        "items": len(report["items"]), "items_off": len(baseline["items"]) if baseline else None,
        "frames_processed": report["frames"]["processed"],
        "frames_processed_off": baseline["frames"]["processed"] if baseline else None,
        "timing_on": report["timing"], "timing_off": baseline["timing"] if baseline else None,
        "frame_p50_diff_ms": round(report["timing"]["p50_ms"] - baseline["timing"]["p50_ms"], 3) if baseline else None,
        "frame_p95_diff_ms": round(report["timing"]["p95_ms"] - baseline["timing"]["p95_ms"], 3) if baseline else None,
        "hook_ms": hook,
        "records": len(rows),
        "records_match_items": sorted(r["seq"] for r in rows) == sorted(i["seq"] for i in report["items"]),
        "requests_sent": decisions["requests_sent"],
        "server_requests": len(server.state.received) if server is not None else None,
        "max_queue_depth": decisions["max_queue_depth"],
        "queue_full": decisions["observer"]["queue_full"],
        "states": states, "review_reasons": reasons,
        "retried": sum(r["request"]["attempts"] > 1 for r in rows),
        "attempt_errors": attempt_errors,
        "timeouts": attempt_errors.get("timeout", 0),
        "stale": reasons.get("stale", 0),
        "latency_http_ms": spread([r["request"].get("latency_ms") for r in rows]),
        "item_to_record_ms": spread([r["request"].get("item_to_record_ms") for r in rows]),
        "queued_ms": spread([r["request"].get("queued_ms") for r in rows]),
        "suspected_duplicates": sum(r["dedup"]["suspected_duplicate_of"] is not None for r in rows),
        "extra_items_vs_eye": len(report["items"]) - clip["eye_count"],
        "no_stable_crop_by_lane": lanes,
        "drain": decisions["decisions_drain"],
        "open_after_drain": decisions["open_after_drain"],
        "breaker": decisions["breaker"],
        "pipeline_observer_errors": decisions.get("pipeline_observer_errors"),
        "observer_errors": decisions["observer"]["errors"],
    }


def run_scenario(name, scenario, clip, args, out, reports, mode, baseline):
    server, thread, port = decisions_mock_server.serve(0, scenario)
    try:
        config = out / f"config_{name}_{clip['stem']}_{mode}.json"
        base = json.loads(Path(args.base_config).read_text(encoding="utf-8")) if args.base_config else {}
        base.update({"enabled": True, "client": "mock", "mock_endpoint": f"http://127.0.0.1:{port}/v1/decisions"})
        config.write_text(json.dumps(base), encoding="utf-8")
        report = replay_once(clip, args, reports, mode, ["--decisions-config", str(config), "--decisions-client", "mock",
                                                         "--decisions-out", str(out / "decisions" / name)])
    finally:
        server.shutdown()
        server.server_close()
    return measure(report, baseline, clip, server), report


def totals(rows):
    sent = sum(r["requests_sent"] for r in rows)
    eye = sum(r["eye_count"] for r in rows)
    hooks = [r["hook_ms"] for r in rows if r["hook_ms"]]
    return {
        "requests_sent": sent, "eye_count": eye, "requests_per_eye_fruit": round(sent / eye, 4) if eye else None,
        "items": sum(r["items"] for r in rows), "records": sum(r["records"] for r in rows),
        "queue_full": sum(r["queue_full"] for r in rows), "max_queue_depth": max(r["max_queue_depth"] for r in rows),
        "stale": sum(r["stale"] for r in rows), "abandoned": sum(r["drain"]["abandoned"] for r in rows),
        "suspected_duplicates": sum(r["suspected_duplicates"] for r in rows),
        "extra_items_vs_eye": sum(r["extra_items_vs_eye"] for r in rows),
        "hook_p95_ms_worst_clip": max((h["p95"] for h in hooks), default=None),
        "hook_max_ms_worst_clip": max((h["max"] for h in hooks), default=None),
        "all_records_match_items": all(r["records_match_items"] for r in rows),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Benchmark nhánh shadow Decisions qua server giả")
    parser.add_argument("--clip", action="append", required=True, type=parse_clip, help="đường_dẫn:nhóm:số_đếm_bằng_mắt")
    parser.add_argument("--settings", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--scenarios", nargs="*", default=list(SCENARIOS), choices=list(SCENARIOS))
    parser.add_argument("--skip-all-mode", action="store_true")
    parser.add_argument("--base-config", help="cấu hình shadow làm nền (client và mock_endpoint bị thay bằng server giả)")
    args = parser.parse_args(argv)
    out = Path(args.out) / f"bench_{datetime.now():%Y%m%d-%H%M%S}"
    reports = out / "reports"
    reports.mkdir(parents=True)
    results = {"mode": "realtime", "scenarios": {}, "baseline": {}, "all_mode": {}}
    for clip in args.clip:
        baseline = replay_once(clip, args, reports, "realtime")
        results["baseline"][clip["stem"]] = {"timing": baseline["timing"], "items": len(baseline["items"]),
                                             "frames_processed": baseline["frames"]["processed"]}
        for name in args.scenarios:
            row, _ = run_scenario(name, SCENARIOS[name], clip, args, out, reports, "realtime", baseline)
            results["scenarios"].setdefault(name, {"scenario": SCENARIOS[name], "clips": []})["clips"].append(row)
            print(f"{name} {clip['stem']}: ITEM {row['items']} (tắt {row['items_off']}), bản ghi {row['records']}, "
                  f"request {row['requests_sent']}, hàng đợi tối đa {row['max_queue_depth']}, đầy {row['queue_full']}, "
                  f"hook p95 {(row['hook_ms'] or {}).get('p95')} ms, ITEM->bản ghi p95 "
                  f"{row['item_to_record_ms']['p95']} ms, trạng thái {row['states']}", flush=True)
        if not args.skip_all_mode:
            off = replay_once(clip, args, reports, "all")
            row, on = run_scenario(f"all_{ALL_MODE_SCENARIO}", SCENARIOS[ALL_MODE_SCENARIO], clip, args, out,
                                   reports, "all", off)
            row["items_identical"] = item_keys(on) == item_keys(off)
            results["all_mode"][clip["stem"]] = row
            print(f"--mode all trễ 1 s {clip['stem']}: ITEM giống hệt {row['items_identical']}, đầy {row['queue_full']}, "
                  f"stale {row['stale']}, bỏ dở {row['drain']['abandoned']}, trạng thái {row['states']}", flush=True)
    for name, block in results["scenarios"].items():
        block["totals"] = totals(block["clips"])
    if results["all_mode"]:
        results["all_mode_totals"] = totals(list(results["all_mode"].values()))
    with open(out / "bench.json", "x", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)
    print(f"Kết quả: {out / 'bench.json'}")
    return 0


def item_keys(report):
    keys = ("seq", "frame", "lane", "route", "track_id", "bbox", "observations", "predicted", "probabilities")
    return [{key: item[key] for key in keys} for item in report["items"]]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
