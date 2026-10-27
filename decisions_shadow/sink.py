"""Luồng ghi duy nhất của nhánh shadow: mỗi bản ghi một dòng JSONL (kế hoạch mục 3.4, 5.3).

Nhận dict nhỏ (không có ảnh) qua một SimpleQueue không giới hạn, nên luồng AI và worker không bao giờ chờ ổ đĩa.
File mở chế độ "x": không bao giờ ghi đè kết quả cũ. Một bản ghi hỏng (không chuyển được thành JSON, thiếu khóa) chỉ
làm hỏng chính nó: nó được thay bằng một bản ghi lỗi tối thiểu cùng fruit_key, luồng ghi chạy tiếp, và file luôn được
đóng khi luồng kết thúc.
"""

import json
import queue
import threading

from .contract import redact_message

RECORD_TYPE = "decisions_shadow_result"


def _plain(value):
    """Giá trị chắc chắn chuyển được thành JSON (str nếu không)."""
    try:
        json.dumps(value, ensure_ascii=False)
        return value
    except Exception:  # noqa: BLE001
        return str(value)[:300]


def fallback_record(record, exc):
    """Bản ghi lỗi tối thiểu thay cho một bản ghi không ghi được: cùng fruit_key, seq và làn, review_required."""
    get = record.get if isinstance(record, dict) else (lambda key, default=None: default)
    request = get("request")
    return {
        "record_type": RECORD_TYPE,
        "schema_version": 1,
        "run": _plain(get("run")),
        "fruit_key": _plain(get("fruit_key")),
        "seq": _plain(get("seq")),
        "track_id": _plain(get("track_id")),
        "lane": _plain(get("lane")),
        "request": {"state": "review_required",
                    "attempts": _plain(request.get("attempts", 0)) if isinstance(request, dict) else 0},
        "derived": {"quality_level": "review_required", "review_required": True, "review_reasons": ["internal_error"],
                    "warnings": []},
        "error": {"kind": "record_not_serialisable", "message": redact_message(f"{type(exc).__name__}: {exc}")},
        "label_source_allowed": False,
    }


class SinkThread(threading.Thread):
    def __init__(self, path, header, workers, on_record=None):
        """on_record: hàm gọi trong luồng ghi với mỗi bản ghi kết quả đã nằm trong file (app dùng để đưa một dòng lên
        khung log). Lỗi của nó chỉ được đếm, không bao giờ làm dừng luồng ghi."""
        super().__init__(daemon=True, name="decisions-sink")
        self.path = path
        self.workers = int(workers)
        self.on_record = on_record
        self.callback_errors = 0
        self.queue = queue.SimpleQueue()
        self.handle = open(path, "x", encoding="utf-8", newline="\n")
        self.written = 0
        self.error = None
        self.write_errors = 0  # dòng không ghi được xuống file (ổ đĩa)
        self.replaced = 0  # bản ghi hỏng đã được thay bằng bản ghi lỗi tối thiểu
        self.lost_after_close = 0  # bản ghi tới sau khi file đã đóng (không bao giờ xảy ra ở replay)
        self.states = {}
        self.reasons = {}
        self.levels = {}
        self.no_stable_by_lane = {}
        self.records_by_lane = {}
        self._header = header
        self._closed = False
        self._lock = threading.Lock()  # chỉ bao quanh việc đóng hàng, không bao giờ giữ trong lúc ghi file

    def put(self, record):
        with self._lock:
            if self._closed:
                self.lost_after_close += 1
                return
            self.queue.put(("record", record))

    def worker_done(self, index):
        self.queue.put(("done", index))

    def _line(self, record):
        try:
            return json.dumps(record, ensure_ascii=False, default=str), record
        except Exception as exc:  # noqa: BLE001 - khóa không phải chuỗi, vòng tham chiếu...
            self.replaced += 1
            self.error = redact_message(f"bản ghi không chuyển được thành JSON: {type(exc).__name__}: {exc}")
            record = fallback_record(record, exc)
            return json.dumps(record, ensure_ascii=False, default=str), record

    def _write(self, record):
        """Ghi một bản ghi. Không bao giờ ném lỗi ra ngoài: một bản ghi hỏng không được giết luồng ghi."""
        try:
            line, record = self._line(record)
        except Exception as exc:  # noqa: BLE001
            self.write_errors += 1
            self.error = redact_message(f"{type(exc).__name__}: {exc}")
            return
        try:
            self.handle.write(line + "\n")
            self.handle.flush()
        except Exception as exc:  # noqa: BLE001
            self.write_errors += 1
            self.error = redact_message(f"{type(exc).__name__}: {exc}")
            return
        try:
            self._count(record)
        except Exception as exc:  # noqa: BLE001 - dòng đã nằm trong file; chỉ phần đếm bị sai
            self.error = redact_message(f"đếm bản ghi: {type(exc).__name__}: {exc}")
        if self.on_record is not None and isinstance(record, dict) and record.get("record_type") == RECORD_TYPE:
            try:
                self.on_record(record)
            except Exception:  # noqa: BLE001 - phần hiển thị hỏng không được làm mất bản ghi sau
                self.callback_errors += 1

    def _count(self, record):
        if not isinstance(record, dict) or record.get("record_type") != RECORD_TYPE:
            return
        self.written += 1
        request = record.get("request") if isinstance(record.get("request"), dict) else {}
        derived = record.get("derived") if isinstance(record.get("derived"), dict) else {}
        state = str(request.get("state"))
        self.states[state] = self.states.get(state, 0) + 1
        reasons = [str(r) for r in derived.get("review_reasons") or ()]
        for reason in reasons:
            self.reasons[reason] = self.reasons.get(reason, 0) + 1
        level = str(derived.get("quality_level"))
        self.levels[level] = self.levels.get(level, 0) + 1
        lane = str(record.get("lane"))
        self.records_by_lane[lane] = self.records_by_lane.get(lane, 0) + 1
        if "no_stable_crop" in reasons:
            self.no_stable_by_lane[lane] = self.no_stable_by_lane.get(lane, 0) + 1

    def run(self):
        try:
            self._write(self._header)
            done = 0
            while done < self.workers:
                kind, payload = self.queue.get()
                if kind == "record":
                    self._write(payload)
                else:
                    done += 1
            # Bản ghi tới sau dấu "xong" của worker cuối (luồng AI ghi queue_full lúc dừng) vẫn được ghi nếu đã nằm
            # trong hàng. Đóng hàng dưới khóa (chỉ chuyển phần tử, không ghi file) để không bản ghi nào lặng lẽ mất.
            with self._lock:
                self._closed = True
                rest = []
                while True:
                    try:
                        rest.append(self.queue.get_nowait())
                    except queue.Empty:
                        break
            for kind, payload in rest:
                if kind == "record":
                    self._write(payload)
        finally:
            self._closed = True
            try:
                self.handle.close()
            except Exception as exc:  # noqa: BLE001
                self.error = redact_message(f"{type(exc).__name__}: {exc}")

    def stats(self):
        return {"written": self.written, "states": dict(self.states), "review_reasons": dict(self.reasons),
                "quality_levels": dict(self.levels), "records_by_lane": dict(self.records_by_lane),
                "no_stable_crop_by_lane": dict(self.no_stable_by_lane), "error": self.error,
                "write_errors": self.write_errors, "replaced_records": self.replaced,
                "lost_after_close": self.lost_after_close, "callback_errors": self.callback_errors}
