"""Nhánh shadow trong app với camera thật (kế hoạch mục 2.1 dòng gui.py, mục 7.2, pha 3a).

Một phiên app chỉ có shadow khi:
- hộp kiểm "Gửi crop tới OpenAI (shadow)" được chọn (khóa 2 của mục 7.2 trong app: bỏ chọn mỗi lần mở app, không lưu);
- nguồn là camera thật, không phải file video (app không có phép chặn clip niêm phong; file chỉ chạy qua replay);
- phiên là "Chỉ xem AI" (PREVIEW). Pha 3a không bao giờ bật shadow trong phiên điều khiển ESP32;
- data/decisions_shadow.json có và bật. Với client http, cổng (gate.open_client) còn đòi file duyệt có
  live_camera_allowed và OPENAI_API_KEY trong môi trường của tiến trình app.

Câu trả lời của API chỉ được ghi lại và hiện lên khung log: không bao giờ đổi ITEM hay điều khiển máy.
Module này không import gì của app (gui, serial_manager) và không nạp module mạng: cổng tự nạp muộn client_http.
"""

import time
from pathlib import Path

from .config import load_shadow_config
from .contract import RunInfo, redact_message
from .gate import CONFIRMATION, GateFlags, SourceInfo, sha256_file
from .runtime import ShadowRuntime
from .schema import load_decision_schema

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PREFIX = "Shadow Decisions"
LEVEL_TEXT = {"level1": "chín", "level2": "chưa chín", "level3": "khô/hỏng", "review_required": "cần xem lại"}


def model_hashes(settings):
    """Mã kiểm tra của hai model đang dùng (như tools/replay.py), để bản ghi nối được với model; file thiếu thì bỏ qua."""
    files = []
    for role in ("detector", "classifier"):
        path = Path(str(settings.get(role) or ""))
        for name, candidate in ((role, path), (f"{role}.data", Path(f"{path}.data"))):
            if str(path) and candidate.is_file():
                files.append({"role": name, "path": str(candidate), "sha256": sha256_file(candidate)})
    return files


def live_runtime(session_id, settings, send_checked, config_path, out_root, *, log=None, on_record=None,
                 on_finished=None, environ=None, client=None, state_dir=None):
    """(ShadowRuntime hoặc None, một dòng log). Không bao giờ ném lỗi: mọi lý do không bật được thành dòng log.

    client, state_dir, environ: chỉ để test (client tiêm vào; thư mục trạng thái tạm; môi trường thay cho os.environ)."""
    if not send_checked:
        return None, f"{PREFIX}: TẮT (ô “Gửi crop tới OpenAI” không được chọn)."
    camera = str(settings.get("camera", "")).strip()
    if camera and Path(camera).is_file():
        return None, f"{PREFIX}: TẮT (nguồn là file video; file chỉ chạy qua tools/replay.py)."
    if not camera.isdigit():
        # Chỉ số camera: chuỗi khác (URL, mẫu tên ảnh...) có thể là file mà Path.is_file không nhận ra.
        return None, f"{PREFIX}: TẮT (nguồn {camera!r} không phải số camera; chỉ camera thật mới được gửi crop)."
    if not settings.get("preview"):
        return None, (f"{PREFIX}: TẮT (phiên điều khiển ESP32; giai đoạn này chỉ bật shadow trong phiên "
                      "“Chỉ xem AI”).")
    config_path = Path(config_path)
    if not config_path.is_file():
        return None, f"{PREFIX}: TẮT (không có {config_path})."
    try:
        cfg = load_shadow_config(config_path)
        schema_path = Path(cfg["decision_schema_file"])
        if not schema_path.is_absolute():
            schema_path = PACKAGE_ROOT / schema_path
        schema = load_decision_schema(schema_path)
    except Exception as exc:  # noqa: BLE001 - ConfigError, JSON hỏng, lược đồ hỏng: chỉ thành một dòng log
        return None, f"{PREFIX}: TẮT (cấu hình {config_path.name} dùng không được: {redact_message(exc)})."
    if not cfg["enabled"]:
        return None, f"{PREFIX}: TẮT ({config_path.name}: enabled = false)."
    # Trong app, hộp kiểm là cờ lúc chạy (khóa 2): nó đứng thay cho --allow-network --allow-upload --confirmation.
    approval = cfg["network"]["approval_file"] or None
    flags = GateFlags(client=cfg["client"], allow_network=True, allow_upload=True, confirmation=CONFIRMATION,
                      approval_path=approval)
    source = SourceInfo("live_camera", f"camera-{camera or '?'}")
    base = f"app_live_s{session_id}_{time.strftime('%Y%m%d-%H%M%S')}"
    run_id, number = base, 1
    while (Path(out_root) / run_id).exists() and number < 100:  # không bao giờ ghi vào thư mục của lượt khác
        number += 1
        run_id = f"{base}-{number}"
    out = Path(out_root) / run_id
    try:
        runtime = ShadowRuntime(cfg, schema, RunInfo("app_live", run_id, session_id), out, flags=flags,
                                source=source, block_submit=False, client=client, log=log,
                                models=model_hashes(settings), environ=environ, state_dir=state_dir,
                                on_record=on_record, on_finished=on_finished)
    except Exception as exc:  # noqa: BLE001 - lỗi khi dựng chỉ làm phiên này không có shadow
        return None, f"{PREFIX}: TẮT (không dựng được: {type(exc).__name__}: {redact_message(exc)})."
    if runtime.gate.client == "null":
        # Cổng đóng: không có lần gửi nào để chờ, nên đóng ngay tại chỗ; thư mục kết quả còn header và summary ghi rõ
        # vì sao cổng đóng.
        runtime.on_finished = None
        runtime.finish_now()
        return None, f"{PREFIX}: TẮT (cổng mạng đóng: {redact_message('; '.join(runtime.gate.reasons), 600)})."
    note = "gửi thật tới OpenAI" if runtime.gate.client == "http" else f"client {runtime.gate.client}, không gửi gì"
    return runtime, (f"{PREFIX}: BẬT ({note}). Câu trả lời chỉ được ghi lại để so, không điều khiển máy. "
                     f"Kết quả: {out}. Không cho quả của túi kiểm tra lên băng trong phiên này.")


def _percent(value):
    return f"{round(value * 100)}%" if isinstance(value, (int, float)) and not isinstance(value, bool) else "—"


def describe_record(record):
    """Một dòng tiếng Việt cho khung log của app từ một bản ghi kết quả."""
    seq, lane = record.get("seq"), record.get("lane")
    local = record.get("local") if isinstance(record.get("local"), dict) else {}
    head = f"OpenAI · hạt {seq} · làn {lane} · máy {local.get('route', '?')}"
    request = record.get("request") if isinstance(record.get("request"), dict) else {}
    derived = record.get("derived") if isinstance(record.get("derived"), dict) else {}
    answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
    if request.get("state") == "succeeded" and answers:
        choice = (answers.get("appearance_class") or {}).get("choice")
        coffee = (answers.get("is_coffee") or {}).get("probability")
        level = derived.get("quality_level")
        # Hai câu hỏi khác nhau: loại (16 lớp, hoặc "không chắc" khi AI không xếp được) và khả năng đây là quả cà phê.
        if choice == "uncertain":
            kind = "AI chưa xếp được loại (chọn “không chắc”)"
        else:
            kind = f"AI xếp loại {choice or '?'}"
            if level and level != "review_required":
                kind += f" → {LEVEL_TEXT.get(level, level)}"
        latency = request.get("latency_ms")
        took = f" · {latency / 1000:.1f} s".replace(".", ",") if isinstance(latency, (int, float)) else ""
        return f"{head}: {kind} · khả năng là quả cà phê {_percent(coffee)}{took}"
    reasons = ", ".join(str(r) for r in derived.get("review_reasons") or ()) or str(request.get("state"))
    history = request.get("history") or []
    last = history[-1] if history and isinstance(history[-1], dict) else {}
    extra = ""
    if last.get("http_status") == 429:
        wait = last.get("retry_after_s")
        extra = " · OpenAI báo 429" + (f", bảo chờ {wait:g} s" if isinstance(wait, (int, float)) else "")
    return f"{head}: không có câu trả lời ({reasons}){extra}"


def describe_summary(summary):
    """Dòng tổng kết khi nhánh shadow của phiên xong (luồng nền)."""
    if not isinstance(summary, dict):
        return f"{PREFIX}: không ghi được tổng kết của phiên (xem results.jsonl)."
    sink = summary.get("sink") or {}
    states = sink.get("states") or {}
    reasons = sink.get("review_reasons") or {}
    rate_limited = reasons.get("rate_limited", 0) + reasons.get("stale", 0)
    budget = summary.get("budget") or {}
    return (f"{PREFIX} xong phiên: {sink.get('written', 0)} hạt có ITEM, {states.get('succeeded', 0)} câu trả lời, "
            f"{summary.get('requests_sent', 0)} request (ước tính {budget.get('run_estimated_usd', 0)} USD); "
            f"429/quá hạn {rate_limited}, hàng đầy {reasons.get('queue_full', 0)}. File: {summary.get('results')}")
