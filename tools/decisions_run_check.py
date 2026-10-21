"""Kiểm nhanh lượt chạy shadow mới nhất trong một thư mục --decisions-out (dùng giữa lô preflight và phần còn lại của
pha 2). Mã thoát 0 nếu lượt đó lành: client http đã mở mạng, không bản ghi nào malformed hay lỗi vĩnh viễn,
bộ ngắt mạch không dừng. Không in nội dung câu trả lời hay header nào.

    python tools/decisions_run_check.py data/decisions/phase2/real
"""

import json
import sys
from pathlib import Path

BAD_KINDS = ("permanent", "malformed_response", "internal_error")


def newest_run(folder):
    runs = [p for p in Path(folder).iterdir() if (p / "summary.json").is_file()]
    return max(runs, key=lambda p: (p / "summary.json").stat().st_mtime) if runs else None


def check(folder):
    run = newest_run(folder)
    if run is None:
        return False, [f"không có lượt chạy nào có summary.json trong {folder}"]
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (run / "results.jsonl").read_text(encoding="utf-8").splitlines()[1:]
            if line.strip()]
    errors = {}
    for row in rows:
        kind = (row.get("error") or {}).get("kind")
        if kind:
            errors[kind] = errors.get(kind, 0) + 1
    gate, breaker, sink = summary.get("gate", {}), summary.get("breaker", {}), summary.get("sink", {})
    lines = [f"Lượt chạy: {run.name}",
             f"  client {gate.get('client')}, mạng mở: {gate.get('network')}, request đã gửi: "
             f"{summary.get('requests_sent')}, bản ghi: {sink.get('written')}",
             f"  trạng thái: {sink.get('states')}, lý do review: {sink.get('review_reasons')}",
             f"  lỗi theo loại: {errors or 'không có'}, ngắt mạch: {breaker.get('stopped') or 'không'}"]
    if gate.get("reasons"):
        lines.append(f"  cổng: {'; '.join(gate['reasons'])}")
    healthy = (gate.get("client") == "http" and gate.get("network") is True and not breaker.get("stopped")
               and not any(errors.get(kind) for kind in BAD_KINDS))
    if healthy and not summary.get("requests_sent"):
        lines.append("  (không có request nào: mọi hạt của clip này đã được gửi ở lượt trước, hoặc không có crop)")
    lines.append("  => LÀNH, chạy tiếp được." if healthy else "  => CÓ VẤN ĐỀ: dừng ở đây và gửi file log cho Claude.")
    return healthy, lines


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("Cách dùng: python tools/decisions_run_check.py <thư mục --decisions-out>")
        return 2
    healthy, lines = check(argv[0])
    print("\n".join(lines))
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
