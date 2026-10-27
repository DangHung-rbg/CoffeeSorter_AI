"""Tổng hợp lô gửi thật pha 2 (kế hoạch mục 8.1 hàng pha 2, mục 8.3): gộp các lượt chạy của cùng một clip thành một bản
ghi mỗi quả, chấm Bậc A bằng tools/decisions_eval.py, đếm request/token/độ trễ/refusal, quét key, và dựng trang HTML để
chủ dự án xem từng crop cạnh câu trả lời của API.

Chỉ đọc kết quả đã có trong data/decisions/phase2/real*; không mở mạng, không đọc key. Câu trả lời của API không bao giờ
là nhãn: nhãn là nhóm clip của chủ dự án (Bậc A), và cờ "clean/undecided/off-group" lấy từ fruit.csv của s1b.

    python tools/decisions_pha2_tonghop.py --out data/decisions/phase2/tonghop-<ngày> --html D:/Project/<trang>.html
"""

import argparse
import base64
import csv
import hashlib
import html
import json
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_eval import evaluate, percentile, rate  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PHASE2 = ROOT / "data" / "decisions" / "phase2"
FRUIT_CSV = Path("D:/Project/coffee-v3-work/s1b/classifier/fruit.csv")
STATE_DIR_NAME = "CoffeeSorterAI/decisions-state"
USD_PER_INPUT_TOKEN = 0.10 / 1_000_000  # gpt-6-luna, Decisions: chỉ tính input (tư liệu kiem-soat-api.txt:225)
GROUP_NAME = {"chin": "đỏ (chín)", "chua-chin": "xanh vàng (chưa chín)", "kho": "nâu đen (khô)"}
CLIP_ORDER = ("do", "xanh_vang", "nau_den")
MATCH_SLACK_FRAMES = 15
KEY_RE = re.compile(rb"sk-[A-Za-z0-9_\-]{20,}")


def read_jsonl(path):
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    header = rows[0] if rows and rows[0].get("record_type") == "run_header" else None
    return header, [r for r in rows if r.get("record_type") == "decisions_shadow_result"]


def attempts_made(record):
    """Số lần gọi API thật sự của bản ghi: mỗi lỗi trong history là một lần, cộng một nếu thành công."""
    return len(record["request"].get("history") or []) + (record["request"]["state"] == "succeeded")


def load_runs():
    runs = []
    for report_path in sorted((PHASE2 / "real-reports").glob("*.json")):
        report = json.loads(report_path.read_text(encoding="utf-8"))
        results = Path(report["decisions"]["results"])
        header, records = read_jsonl(results)
        summary = json.loads((results.parent / "summary.json").read_text(encoding="utf-8"))
        runs.append({"report_path": report_path, "report": report, "results": results, "header": header,
                     "records": records, "summary": summary, "clip": report["clip"]["name"],
                     "group": report["clip"]["group"], "run_id": header["run"]["run_id"]})
    return runs


def merge_clip(runs):
    """Một bản ghi mỗi seq: bản thành công, nếu không thì bản đã thật sự gọi API, nếu không thì bản của lượt cuối.
    Kiểm rằng mọi lượt cùng clip ra cùng ITEM (làn, khung ITEM, route local) cho cùng seq."""
    by_seq, mismatches = {}, []
    for run in runs:
        for record in run["records"]:
            record["_run_id"] = run["run_id"]
            by_seq.setdefault(record["seq"], []).append(record)
    merged = []
    for seq in sorted(by_seq):
        versions = by_seq[seq]
        keys = {(v["lane"], v["local"].get("item_frame_id"), v["local"]["route"]) for v in versions}
        if len(keys) > 1:
            mismatches.append({"seq": seq, "variants": sorted(map(str, keys))})
        ok = [v for v in versions if v["request"]["state"] == "succeeded"]
        tried = [v for v in versions if attempts_made(v)]
        pick = ok[-1] if ok else tried[-1] if tried else versions[-1]
        pick["_answer_count"] = len(ok)
        merged.append(pick)
    return merged, mismatches


def match_fruit(records, fruits):
    """Ghép bản ghi với quả của fruit.csv (cùng clip, cùng làn qua vạch, khung ITEM trong [first-15, last+15]),
    tham lam theo khoảng cách tới đoạn khung, mỗi quả tối đa một bản ghi."""
    pairs = []
    for i, record in enumerate(records):
        frame = record["local"].get("item_frame_id")
        if frame is None:
            continue
        for j, fruit in enumerate(fruits):
            if str(record["lane"]) != fruit["lane_at_gate"]:
                continue
            first, last = int(fruit["first_frame"]), int(fruit["last_frame"])
            if first - MATCH_SLACK_FRAMES <= frame <= last + MATCH_SLACK_FRAMES:
                pairs.append((max(0, first - frame, frame - last), i, j))
    used_r, used_f = set(), set()
    for _, i, j in sorted(pairs):
        if i in used_r or j in used_f:
            continue
        used_r.add(i)
        used_f.add(j)
        records[i]["_fruit"] = fruits[j]
    return [f for j, f in enumerate(fruits) if j not in used_f]


def write_eval_input(out_dir, name, by_clip_records, group_of):
    reports = []
    for clip, records in by_clip_records.items():
        if not records:
            continue
        path = out_dir / f"gop_{name}_{clip}.jsonl"
        header = {"record_type": "run_header", "schema_version": 1, "client": "http",
                  "note": "Gộp các lượt chạy thật pha 2 của clip này, một bản ghi mỗi quả (tools/decisions_pha2_tonghop.py)"}
        lines = [json.dumps(header, ensure_ascii=False)]
        lines += [json.dumps({k: v for k, v in r.items() if not k.startswith("_")}, ensure_ascii=False)
                  for r in records]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        reports.append({"clip": {"name": clip, "group": group_of[clip]}, "decisions": {"results": str(path)}})
    return reports


def spread(values):
    values = [float(v) for v in values if v is not None]
    if not values:
        return {"n": 0}
    return {"n": len(values), "min": round(min(values), 1), "p50": percentile(values, 50),
            "p95": percentile(values, 95), "p99": percentile(values, 99), "max": round(max(values), 1)}


def auc(pos, neg):
    """Xác suất một quả dương có điểm cao hơn một quả âm (hòa tính nửa)."""
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return round(wins / (len(pos) * len(neg)), 4)


def answer_value(answers, key):
    item = (answers or {}).get(key) or {}
    return item.get("probability") if item.get("type") == "predicate" else None


def top_class(answers):
    probs = ((answers or {}).get("appearance_class") or {}).get("probabilities") or {}
    named = {k: v for k, v in probs.items() if k != "uncertain" and isinstance(v, (int, float))}
    if not named:
        return None, None
    best = max(named, key=named.get)
    return best, named[best]


def scan_for_keys(paths):
    """Đếm file có chuỗi giống API key (sk-... dài ≥ 20 ký tự), đọc cả UTF-8 lẫn UTF-16 (log của PowerShell)."""
    scanned, hits = 0, []
    for root in paths:
        root = Path(root)
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()] if root.exists() else []
        for path in files:
            raw = path.read_bytes()
            scanned += 1
            texts = [raw]
            if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                texts.append(raw.decode("utf-16", "replace").encode("utf-8"))
            if any(KEY_RE.search(t) for t in texts):
                hits.append(str(path))
    return scanned, hits


def summarise(args):
    runs = load_runs()
    group_of = {r["clip"]: r["group"] for r in runs}
    fruits_all = list(csv.DictReader(FRUIT_CSV.open(encoding="utf-8")))
    clips, mismatches, unmatched = {}, {}, {}
    for clip in CLIP_ORDER:
        clip_runs = [r for r in runs if r["clip"] == clip]
        merged, bad = merge_clip(clip_runs)
        fruits = [f for f in fruits_all if f["clip"] == clip]
        unmatched[clip] = match_fruit(merged, fruits)
        clips[clip], mismatches[clip] = merged, bad

    # Request, crop đã gửi, token, độ trễ: đếm trên MỌI lượt (một crop có thể nằm ở lượt khác lượt có câu trả lời).
    manifest = json.loads((PHASE2 / "upload-manifest-lo1.json").read_text(encoding="utf-8"))
    manifest_sha = {c["sha256"] for c in manifest["crops"]}
    sent, outcomes, ok_records = [], {}, []
    for run in runs:
        for record in run["records"]:
            n = attempts_made(record)
            if not n:
                continue
            for attempt in record["request"].get("history") or []:
                key = f"{attempt.get('http_status')} {attempt.get('error')}"
                outcomes[key] = outcomes.get(key, 0) + 1
            if record["request"]["state"] == "succeeded":
                outcomes["200 succeeded"] = outcomes.get("200 succeeded", 0) + 1
                ok_records.append(record)
            crop = record["crop"]
            sent.append({"clip": run["clip"], "run_id": run["run_id"], "seq": record["seq"], "lane": record["lane"],
                         "sha256": crop["sha256"], "bytes": crop["bytes"], "width": crop["width"],
                         "height": crop["height"], "attempts": n, "state": record["request"]["state"],
                         "reasons": ";".join(record["derived"]["review_reasons"]),
                         "in_manifest": crop["sha256"] in manifest_sha})
    requests_summary = sum(r["summary"]["requests_sent"] for r in runs)
    sha_counts = {}
    for s in sent:
        sha_counts[s["sha256"]] = sha_counts.get(s["sha256"], 0) + 1
    tokens_in = sum(r["api"]["usage"]["input_tokens"] for r in ok_records)
    tokens_out = sum(r["api"]["usage"].get("output_tokens") or 0 for r in ok_records)
    refusals, malformed, parser_warn = {}, 0, 0
    for record in ok_records:
        for key, item in (record.get("answers") or {}).items():
            if (item or {}).get("type") == "refusal":
                refusals[key] = refusals.get(key, 0) + 1
        parser_warn += bool(record["derived"].get("parser_warnings"))
    for run in runs:
        for record in run["records"]:
            malformed += "malformed" in json.dumps(record.get("error") or {}) or \
                any("malformed" in x for x in record["derived"]["review_reasons"])
    rate_limited = [a for run in runs for r in run["records"] for a in r["request"].get("history") or []
                    if a.get("error") == "rate_limited"]

    # Chấm Bậc A: mọi bản ghi, và chỉ quả "clean" (47 quả nghi ngờ / lệch nhóm báo riêng, kế hoạch mục 8.2).
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=False)
    every = evaluate(write_eval_input(out_dir, "tatca", clips, group_of))
    clean_only = evaluate(write_eval_input(
        out_dir, "sach", {c: [r for r in rs if r.get("_fruit", {}).get("colour_flag") == "clean"]
                          for c, rs in clips.items()}, group_of))
    per_clip = {c: evaluate(write_eval_input(out_dir, f"clip_{c}", {c: rs}, group_of)) for c, rs in clips.items()}

    # Tín hiệu trong câu trả lời: is_coffee, is_dry theo nhóm, lớp có xác suất cao nhất (ngoài uncertain).
    signal = {}
    for clip, records in clips.items():
        answered = [r for r in records if r["request"]["state"] == "succeeded"]
        tops = [top_class(r["answers"]) for r in answered]
        signal[clip] = {
            "fruits_csv": sum(f["clip"] == clip for f in fruits_all),
            "item_records": len(records),
            "answered": len(answered),
            "states": count(r["request"]["state"] for r in records),
            "review_reasons": count(x for r in records for x in r["derived"]["review_reasons"]),
            "appearance_choice": count((r["answers"].get("appearance_class") or {}).get("choice") for r in answered),
            "is_coffee": spread_prob([answer_value(r["answers"], "is_coffee") for r in answered]),
            "is_dry": spread_prob([answer_value(r["answers"], "is_dry") for r in answered]),
            "is_dry_refusals": sum(((r["answers"].get("is_dry") or {}).get("type") == "refusal") for r in answered),
            "max_named_class_prob": spread_prob([p for _, p in tops]),
            "named_class_prob_ge_0_2": sum((p or 0) >= 0.2 for _, p in tops),
            "local_routes": count(r["local"]["route"] for r in records),
            "colour_flags": count(r.get("_fruit", {}).get("colour_flag", "khong_ghep") for r in records),
            "fruits_without_record": [f["fruit"] + (" (" + f["doubtful_reason"] + ")" if f["doubtful_reason"] else "")
                                      for f in unmatched[clip]],
            "crop_px": spread([min(r["crop"].get("width") or 0, r["crop"].get("height") or 0) for r in records
                               if r["crop"].get("width")]),
            "sharpness": spread([r["crop"].get("sharpness") for r in records]),
            "gray_mean": spread([r["crop"].get("gray_mean") for r in records]),
        }
    dry = [answer_value(r["answers"], "is_dry") for r in clips["nau_den"] if r["request"]["state"] == "succeeded"]
    wet = [answer_value(r["answers"], "is_dry") for c in ("do", "xanh_vang") for r in clips[c]
           if r["request"]["state"] == "succeeded"]
    coffee_dry = [answer_value(r["answers"], "is_coffee") for r in clips["nau_den"] if r["request"]["state"] == "succeeded"]
    coffee_wet = [answer_value(r["answers"], "is_coffee") for c in ("do", "xanh_vang") for r in clips[c]
                  if r["request"]["state"] == "succeeded"]
    home = Path.home()
    scanned, hits = scan_for_keys([PHASE2, ROOT / "reports", ROOT / "tools",
                                   home / "AppData" / "Local" / STATE_DIR_NAME,
                                   Path("D:/Project/coffee-sorter-ai/reports/approvals")])
    result = {
        "created_by": "tools/decisions_pha2_tonghop.py",
        "runs": [{"run_id": r["run_id"], "clip": r["clip"], "requests_sent": r["summary"]["requests_sent"],
                  "records": len(r["records"]), "states": r["summary"]["sink"]["states"]
                  if "sink" in r["summary"] else count(x["request"]["state"] for x in r["records"]),
                  "breaker": r["summary"].get("breaker"), "code_sha256": r["summary"].get("code_sha256"),
                  "config_sha256": r["summary"].get("config_sha256"),
                  "decision_schema_sha256": r["summary"].get("decision_schema_sha256"),
                  "mapping_sha256": r["summary"].get("mapping_sha256"),
                  "model": next((x["api"]["model"] for x in r["records"] if x.get("api")), None)} for r in runs],
        "item_mismatch_between_runs": mismatches,
        "requests": {"from_run_summaries": requests_summary, "from_records": sum(s["attempts"] for s in sent),
                     "outcomes": outcomes, "retried_records": sum(s["attempts"] > 1 for s in sent),
                     "rate_limited_latency_ms": spread([a.get("latency_ms") for a in rate_limited])},
        "crops_sent": {"count": len(sent), "unique": len(sha_counts),
                       "sent_more_than_once": sum(v > 1 for v in sha_counts.values()),
                       "not_in_manifest": sum(not s["in_manifest"] for s in sent),
                       "manifest_count": manifest["count"], "manifest_not_sent": len(manifest_sha - set(sha_counts))},
        "usage": {"answered_requests": len(ok_records), "input_tokens": tokens_in, "output_tokens": tokens_out,
                  "input_tokens_per_request": spread([r["api"]["usage"]["input_tokens"] for r in ok_records]),
                  "usd_by_usage": round(tokens_in * USD_PER_INPUT_TOKEN, 6),
                  "usd_budget_counter_note": "bộ đếm ngân sách tính MỌI request (kể cả 429/hết credit) theo ước tính"},
        "latency_ms_succeeded": spread([r["request"].get("latency_ms") for r in ok_records]),
        "openai_processing_ms_succeeded": spread([r["request"].get("openai_processing_ms") for r in ok_records]),
        "refusals_by_question": refusals,
        "malformed": malformed,
        "parser_warnings": parser_warn,
        "signal": signal,
        "auc_is_dry_kho_vs_rest": {"auc": auc([p for p in dry if p is not None], [p for p in wet if p is not None]),
                                   "n_kho": sum(p is not None for p in dry), "n_rest": sum(p is not None for p in wet)},
        "auc_is_coffee_rest_vs_kho": {"auc": auc([p for p in coffee_wet if p is not None],
                                                 [p for p in coffee_dry if p is not None])},
        "bac_a_all_records": every,
        "bac_a_clean_only": clean_only,
        "bac_a_per_clip": per_clip,
        "key_scan": {"files_scanned": scanned, "files_with_key_like_string": hits},
    }
    with open(out_dir / "crops_da_gui.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(sent[0]))
        writer.writeheader()
        writer.writerows(sent)
    result["crops_sent"]["csv"] = str(out_dir / "crops_da_gui.csv")
    result["crops_sent"]["csv_sha256"] = hashlib.sha256((out_dir / "crops_da_gui.csv").read_bytes()).hexdigest()
    (out_dir / "tonghop.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.html:
        build_html(Path(args.html), clips, group_of, result)
    return result


def count(values):
    out = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return out


def spread_prob(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0}
    q = statistics.quantiles(values, n=4, method="inclusive") if len(values) > 1 else [values[0]] * 3
    return {"n": len(values), "min": min(values), "q1": round(q[0], 3), "median": round(q[1], 3),
            "q3": round(q[2], 3), "max": max(values)}


# ---------------------------------------------------------------- trang HTML

def fmt_p(value):
    return "—" if value is None else f"{value:.2f}"


def answer_rows(answers):
    if not answers:
        return ""
    rows = []
    for key, label in (("is_coffee", "là quả cà phê"), ("is_husk_intact", "vỏ còn nguyên"), ("is_dry", "khô"),
                       ("is_damaged", "hư"), ("has_mold", "mốc")):
        item = answers.get(key) or {}
        value = "từ chối trả lời" if item.get("type") == "refusal" else fmt_p(item.get("probability"))
        rows.append(f"<tr><td>{label}</td><td>{value}</td></tr>")
    return "".join(rows)


def card(record, group):
    answers = record.get("answers") or {}
    crop = record["crop"]
    img = ""
    path = crop.get("saved_path")
    if path and Path(path).exists():
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        img = f'<img src="data:image/png;base64,{data}" alt="crop seq {record["seq"]}">'
    else:
        img = '<div class="noimg">không có crop gửi đi</div>'
    state = record["request"]["state"]
    choice = (answers.get("appearance_class") or {}).get("choice")
    best, best_p = top_class(answers)
    reasons = ", ".join(record["derived"]["review_reasons"]) or "—"
    fruit = record.get("_fruit") or {}
    flag = fruit.get("colour_flag", "")
    flag_text = {"clean": "quả rõ", "undecided": "nghi ngờ", "off-group": "lệch nhóm"}.get(flag, "không ghép được")
    local = record["local"]
    status = "answered" if state == "succeeded" else "noanswer"
    choice_text = "không chắc" if choice == "uncertain" else (choice or "không có câu trả lời")
    best_text = f"{best} {best_p:.2f}" if best else "—"
    size = f'{crop.get("width", "?")}×{crop.get("height", "?")}' if crop.get("width") else "—"
    return f"""
<article class="card" data-group="{group}" data-status="{status}" data-flag="{flag or 'none'}">
  <div class="pic">{img}</div>
  <div class="meta">
    <h3>{html.escape(GROUP_NAME[group])} · seq {record['seq']} · làn {record['lane']}</h3>
    <p class="choice {status}">AI: <b>{html.escape(choice_text)}</b></p>
    <table>
      <tr><td>lớp cao nhất (ngoài “không chắc”)</td><td>{html.escape(best_text)}</td></tr>
      {answer_rows(answers)}
      <tr><td>mức suy ra</td><td>{html.escape(str(record['derived']['quality_level']))}</td></tr>
      <tr><td>lý do review</td><td>{html.escape(reasons)}</td></tr>
      <tr><td>máy (local)</td><td>{local['route']} · {html.escape(str(local.get('color')))} · {local['confidence']:.2f}</td></tr>
      <tr><td>quả theo s1b</td><td>{html.escape(fruit.get('fruit', '—'))} · {flag_text}</td></tr>
      <tr><td>crop</td><td>{size} px · nét {fmt_p(crop.get('sharpness'))} · sáng {fmt_p(crop.get('gray_mean'))}</td></tr>
    </table>
  </div>
</article>"""


def build_html(path, clips, group_of, result):
    cards = "".join(card(r, group_of[c]) for c in CLIP_ORDER for r in clips[c])
    s = result["signal"]
    stats = "".join(
        f"<li><b>{html.escape(GROUP_NAME[group_of[c]])}</b>: {s[c]['answered']} quả có câu trả lời / "
        f"{s[c]['item_records']} lệnh ITEM; AI chọn “không chắc” {s[c]['appearance_choice'].get('uncertain', 0)} lần; "
        f"trung vị “là quả cà phê” {s[c]['is_coffee'].get('median', '—')}</li>" for c in CLIP_ORDER)
    page = f"""<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ảnh pha 2 Decisions</title>
<style>
:root {{ --bg:#f6f5f2; --card:#fff; --ink:#1d1d1b; --muted:#6b6a66; --line:#e2e0da; --ok:#1f6f43; --warn:#9a5b00; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#161614; --card:#20201e; --ink:#ecebe7; --muted:#a3a19b;
  --line:#33322f; --ok:#6fcf97; --warn:#f2b45a; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.45 system-ui, "Segoe UI", sans-serif; }}
header {{ padding:20px 16px 8px; max-width:1200px; margin:auto; }}
h1 {{ font-size:22px; margin:0 0 6px; }}
header p, header li {{ color:var(--muted); }}
.bar {{ position:sticky; top:0; background:var(--bg); border-bottom:1px solid var(--line); padding:10px 16px; z-index:2; }}
.bar div {{ max-width:1200px; margin:auto; display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
select {{ font:inherit; padding:4px 8px; background:var(--card); color:var(--ink); border:1px solid var(--line);
  border-radius:6px; }}
main {{ max-width:1200px; margin:auto; padding:16px; display:grid; gap:12px;
  grid-template-columns:repeat(auto-fill, minmax(340px, 1fr)); }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px; display:flex; gap:12px; }}
.pic {{ flex:0 0 140px; }}
.pic img {{ width:140px; height:140px; object-fit:contain; background:#000; border-radius:6px; }}
.noimg {{ width:140px; height:140px; display:grid; place-items:center; text-align:center; color:var(--muted);
  border:1px dashed var(--line); border-radius:6px; font-size:13px; }}
.meta {{ min-width:0; flex:1; }}
h3 {{ font-size:14px; margin:0 0 4px; }}
.choice {{ margin:0 0 6px; }}
.choice.noanswer {{ color:var(--warn); }}
table {{ border-collapse:collapse; width:100%; font-size:12.5px; }}
td {{ padding:1px 4px 1px 0; vertical-align:top; }}
td:first-child {{ color:var(--muted); width:52%; }}
.hidden {{ display:none; }}
@media (max-width:420px) {{ main {{ grid-template-columns:1fr; }} .pic, .pic img, .noimg {{ width:110px; height:110px;
  flex-basis:110px; }} }}
</style></head><body>
<header>
<h1>Pha 2 Decisions: từng ảnh cắt cạnh câu trả lời của AI</h1>
<p>Lô gửi thật 21/10/2026, phiên quay 2026-10-09 (3 clip). Câu trả lời của AI chỉ để so sánh: không phải nhãn, không
điều khiển máy. Nhóm là nhóm clip do chủ dự án phân; “quả theo s1b” là cờ của bước kiểm bằng mắt hôm 09/10.</p>
<ul>{stats}</ul>
</header>
<div class="bar"><div>
<label>Nhóm <select id="g"><option value="">tất cả</option><option value="chin">đỏ (chín)</option>
<option value="chua-chin">xanh vàng</option><option value="kho">nâu đen</option></select></label>
<label>Câu trả lời <select id="s"><option value="">tất cả</option><option value="answered">có câu trả lời</option>
<option value="noanswer">không có</option></select></label>
<label>Cờ s1b <select id="f"><option value="">tất cả</option><option value="clean">quả rõ</option>
<option value="undecided">nghi ngờ</option><option value="off-group">lệch nhóm</option></select></label>
<span id="n"></span>
</div></div>
<main>{cards}</main>
<script>
const sel = ["g","s","f"].map(id => document.getElementById(id));
function apply() {{
  let shown = 0;
  document.querySelectorAll(".card").forEach(c => {{
    const ok = (!sel[0].value || c.dataset.group === sel[0].value) && (!sel[1].value || c.dataset.status === sel[1].value)
      && (!sel[2].value || c.dataset.flag === sel[2].value);
    c.classList.toggle("hidden", !ok); shown += ok;
  }});
  document.getElementById("n").textContent = shown + " quả";
}}
sel.forEach(s => s.addEventListener("change", apply)); apply();
</script>
</body></html>
"""
    path.write_text(page, encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tổng hợp lô gửi thật pha 2")
    parser.add_argument("--out", required=True)
    parser.add_argument("--html")
    args = parser.parse_args(argv)
    result = summarise(args)
    print(json.dumps({k: v for k, v in result.items() if not k.startswith("bac_a_per_clip")}, ensure_ascii=False,
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
