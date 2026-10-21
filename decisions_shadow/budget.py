"""Trần số request và chi phí (kế hoạch mục 5.3, 7.5). Giữ chỗ TRƯỚC mỗi lần gửi, kể cả lần thử lại.

Trong bộ nhớ (mọi client): trần của lượt chạy là giá trị nhỏ nhất giữa cấu hình, cờ --decisions-max-requests và
max_requests của file duyệt. Replay dùng MỘT Budget cho cả lệnh, nên "lượt chạy" là cả lệnh, kể cả buổi quay nhiều clip.

Chỉ khi cổng đã mở client http (`bind_approval`), các bộ đếm mới được ghi ra thư mục trạng thái CỐ ĐỊNH của MÁY,
STATE_DIR = %LOCALAPPDATA%\\CoffeeSorterAI\\decisions-state. Thư mục này không thuộc thư mục code và không phụ thuộc
--decisions-out: chạy từ một worktree khác, từ app chính sau khi gộp code, sau khi dọn data/decisions hay với thư mục
kết quả khác vẫn là cùng các bộ đếm và cùng sổ gửi.
- budget-YYYY-MM-DD.json: request và USD ước tính của cả ngày, qua mọi lượt chạy (trần trong cấu hình);
- approval-<sha>.json: tổng request và USD của MỘT file duyệt qua mọi lượt chạy và mọi ngày (max_requests, max_usd);
- sent-<sha>.json: số lần đã gửi mỗi crop gốc theo file duyệt đó (SentLedger), để chạy lại cùng lệnh không gửi lại.
KHÔNG xóa thư mục này khi một file duyệt còn dùng: xóa là tổng của file duyệt và sổ gửi về 0, nên cùng file duyệt gửi
lại được các hạt đã gửi. Mọi lần đọc hay ghi các file này đều giữ MỘT khóa liên tiến trình (budget.lock tạo bằng
O_EXCL) và ghi nguyên tử (.tmp + os.replace). Khóa còn sót do tiến trình bị giết phải được chủ dự án xóa tay. Client
fake và mock không bao giờ chạm thư mục này.
"""

import json
import math
import os
import threading
import time
from datetime import date
from pathlib import Path

from .config import ConfigError


def default_state_dir(environ=None):
    """Thư mục trạng thái của cả máy: %LOCALAPPDATA%\\CoffeeSorterAI\\decisions-state, hay dưới thư mục người dùng nếu
    không có LOCALAPPDATA. Không bao giờ nằm trong thư mục code (worktree, bản gộp vào app chính)."""
    environ = os.environ if environ is None else environ
    return Path(environ.get("LOCALAPPDATA") or Path.home()) / "CoffeeSorterAI" / "decisions-state"


STATE_DIR = default_state_dir()  # test trỏ biến này sang thư mục tạm; StateStore đọc nó lúc dựng, không lúc nạp module
LOCK_NAME = "budget.lock"
EPS = 1e-12


class StateLockTimeout(RuntimeError):
    """Không lấy được budget.lock trong lock_wait_s: không gửi."""

    reason = "budget_lock_timeout"


class StateError(RuntimeError):
    """File trạng thái đọc không được hoặc sai hình dạng: không đoán, không ghi đè, không gửi; chủ dự án xem tay."""

    reason = "budget_state_error"


class SentRefused(RuntimeError):
    """Sổ gửi không cho bắt đầu lần gửi này (worker không được gửi). `reason` là lý do cho bản ghi."""

    def __init__(self, reason, message):
        super().__init__(f"{reason}: {message}")
        self.reason = reason


class StateStore:
    """Thư mục trạng thái liên tiến trình của client http. `folder` None là thư mục cố định của máy, STATE_DIR."""

    def __init__(self, folder=None, lock_wait_s=5.0):
        self.folder = Path(folder) if folder is not None else STATE_DIR
        self.lock_wait_s = float(lock_wait_s)

    @property
    def lock_path(self):
        return self.folder / LOCK_NAME

    def _read(self, name):
        path = self.folder / name
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError(f"không đọc được {path}: {exc}")

    def update(self, names, change):
        """Giữ khóa, đọc các file `names` (file chưa có là None) rồi gọi `change(states)`. Hàm đó trả về
        (kết quả, các trạng thái mới theo cùng thứ tự hoặc None); trạng thái None thì không ghi file đó."""
        self.folder.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.lock_wait_s
        while True:
            try:
                handle = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() > deadline:
                    raise StateLockTimeout(
                        f"không lấy được khóa {self.lock_path} trong {self.lock_wait_s:g} s; nếu không có lượt chạy "
                        "shadow nào khác đang chạy thì đó là khóa sót của tiến trình bị giết: chủ dự án xóa tay file này")
                time.sleep(0.05)
        try:
            os.write(handle, f"pid {os.getpid()}\n".encode("ascii"))  # để chủ dự án biết tiến trình nào giữ khóa
            result, states = change([self._read(name) for name in names])
            for name, state in zip(names, states or ()):
                if state is not None:
                    path = self.folder / name
                    tmp = path.with_name(path.name + ".tmp")
                    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
                    os.replace(tmp, path)
            return result
        finally:
            os.close(handle)
            self.lock_path.unlink(missing_ok=True)

    def read(self, names):
        """Đọc khi giữ khóa, không ghi gì. Thư mục chưa có thì mọi file là None và không tạo gì."""
        if not self.folder.is_dir():
            return [None for _ in names]
        return self.update(names, lambda states: (states, None))


def _counter(state, name, approval_sha=None):
    """{"requests": int >= 0, "usd": số >= 0} của một file đếm; file chưa có là 0."""
    if state is None:
        return {"requests": 0, "usd": 0.0, **({"approval_sha256": approval_sha} if approval_sha else {})}
    requests, usd = (state.get("requests"), state.get("usd")) if isinstance(state, dict) else (None, None)
    if (not isinstance(requests, int) or isinstance(requests, bool) or requests < 0 or isinstance(usd, bool)
            or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0
            or (approval_sha and state.get("approval_sha256") != approval_sha)):
        raise StateError(f"file đếm {name} sai hình dạng")
    return dict(state)


def _sent_map(state, name, approval_sha):
    """{crop gốc: số lần đã gửi} của sổ gửi; file chưa có là rỗng."""
    if state is None:
        return {}
    sent = state.get("sent") if isinstance(state, dict) else None
    if (not isinstance(sent, dict) or state.get("approval_sha256") != approval_sha
            or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in sent.values())):
        raise StateError(f"sổ gửi {name} sai hình dạng")
    return dict(sent)


class Budget:
    def __init__(self, config, *, cap_requests=None, today=None):
        b = config["budget"]
        self.config_per_run = int(b["max_requests_per_run"])
        self.cap_requests = None if cap_requests is None else int(cap_requests)  # --decisions-max-requests
        self.max_per_day = int(b["max_requests_per_day"])
        self.max_usd_day = float(b["max_estimated_usd_per_day"])
        self.usd_per_token = float(b["usd_per_million_input_tokens"]) / 1_000_000
        self.estimate_tokens = int(b["max_tokens_per_request_estimate"])
        self.lock_wait_s = float(b["lock_wait_s"])
        self.today = today  # None: ngày của từng lần giữ chỗ
        self.approval_sha = None
        self.approval_max_requests = None
        self.approval_max_usd = None
        self.store = None  # chỉ có sau bind_approval (client http)
        self.run_requests = 0
        self.run_usd = 0.0
        self._lock = threading.Lock()

    @property
    def estimate_usd(self):
        return self.estimate_tokens * self.usd_per_token

    @property
    def persist(self):
        return self.store is not None

    @property
    def max_per_run(self):
        """Trần request của lượt chạy: nhỏ nhất giữa cấu hình, cờ và file duyệt."""
        caps = [self.config_per_run, self.cap_requests, self.approval_max_requests]
        return min(cap for cap in caps if cap is not None)

    @property
    def max_usd(self):
        """Trần USD ước tính của lượt chạy, trong bộ nhớ: một lượt chạy không vượt được trần ngày hay trần file duyệt."""
        caps = [self.max_usd_day, self.approval_max_usd]
        return min(cap for cap in caps if cap is not None)

    def bind_approval(self, approval_sha, *, max_requests, max_usd, state_dir=None):
        """Cổng đã mở client http: từ đây mỗi lần giữ chỗ được ghi vào thư mục trạng thái cố định của máy, đếm theo ngày
        và theo file duyệt. Clip sau của cùng lệnh gọi lại với cùng file duyệt thì không đổi gì."""
        store = StateStore(state_dir, self.lock_wait_s)
        with self._lock:
            if self.store is not None:
                if self.approval_sha != approval_sha or self.store.folder != store.folder:
                    raise ConfigError("Một lệnh chỉ dùng được một file duyệt và một thư mục trạng thái.")
                return
            self.approval_sha = approval_sha
            self.approval_max_requests = int(max_requests)
            self.approval_max_usd = float(max_usd)
            self.store = store

    def _names(self):
        today = self.today or date.today().isoformat()
        # File của file duyệt đứng trước: tiến trình bị giết giữa hai lần ghi chỉ có thể làm bộ đếm ngày thiếu một.
        return [f"approval-{self.approval_sha}.json", f"budget-{today}.json"]

    def reserve(self):
        """None nếu được gửi; nếu không thì lý do (budget_exhausted, budget_lock_timeout, budget_state_error)."""
        est = self.estimate_usd
        with self._lock:
            if self.run_requests >= self.max_per_run or self.run_usd + est > self.max_usd + EPS:
                return "budget_exhausted"
            if self.store is not None:
                names = self._names()

                def change(states):
                    total = _counter(states[0], names[0], self.approval_sha)
                    day = _counter(states[1], names[1])
                    if (day["requests"] >= self.max_per_day or day["usd"] + est > self.max_usd_day + EPS
                            or total["requests"] >= self.approval_max_requests
                            or total["usd"] + est > self.approval_max_usd + EPS):
                        return "budget_exhausted", None
                    return None, [dict(row, requests=row["requests"] + 1, usd=row["usd"] + est) for row in (total, day)]

                try:
                    result = self.store.update(names, change)
                except (StateLockTimeout, StateError) as exc:
                    return exc.reason
                if result is not None:
                    return result
            self.run_requests += 1
            self.run_usd += est
            return None

    def settle(self, input_tokens):
        """Lần gửi có `usage` thì chỉnh chi phí đã giữ chỗ theo số token thật."""
        if input_tokens is None:
            return
        delta = int(input_tokens) * self.usd_per_token - self.estimate_usd
        with self._lock:
            self.run_usd += delta
            if self.store is None:
                return
            names = self._names()

            def change(states):
                rows = (_counter(states[0], names[0], self.approval_sha), _counter(states[1], names[1]))
                return None, [dict(row, usd=max(0.0, row["usd"] + delta)) for row in rows]

            try:
                self.store.update(names, change)
            except (StateLockTimeout, StateError):
                pass  # giữ mức ước tính đã giữ chỗ: đếm thừa, không bao giờ đếm thiếu

    def state(self):
        with self._lock:
            return {"run_requests": self.run_requests, "run_estimated_usd": round(self.run_usd, 6),
                    "max_requests_per_run": self.max_per_run, "max_estimated_usd_per_run": self.max_usd,
                    "persistent": self.store is not None, "approval_sha256": self.approval_sha,
                    "state_dir": None if self.store is None else str(self.store.folder)}


class SentLedger(dict):
    """crop gốc (crop["source_crop_sha256"]) -> số lần đã BẮT ĐẦU gửi theo MỘT file duyệt, qua mọi lượt chạy
    (kế hoạch mục 5.3: chạy lại cùng lệnh không được gửi lại cùng các quả với run_id mới).

    Lúc dựng: nạp từ sent-<sha>.json. Mỗi `ledger[key] = n` lớn hơn số đang có (worker giữ lượt gửi ngay trước lần thử
    đầu) được ghi ra file khi giữ khóa, TRƯỚC khi trả về. Nếu n vượt max_sends, file cho thấy một tiến trình khác đã
    gửi crop này, hay không ghi được, thì ném SentRefused và không đổi gì: worker không gửi.
    `ledger[key] = n` nhỏ hơn số đang có là worker trả lại lượt vừa giữ (ngân sách từ chối, chưa gửi gì): chỉ trừ đúng
    lượt của chính nó trong file. Không ghi được thì giữ nguyên lượt đã giữ: đếm thừa, hạt đó không được gửi nữa.
    """

    def __init__(self, approval_sha, max_sends, *, state_dir=None, lock_wait_s=5.0):
        super().__init__()
        self.approval_sha = approval_sha
        self.max_sends = int(max_sends)
        self.store = StateStore(state_dir, lock_wait_s)
        self.name = f"sent-{approval_sha}.json"
        self._lock = threading.Lock()
        (state,) = self.store.read([self.name])  # StateLockTimeout / StateError: người dựng runtime từ chối chạy
        super().update(_sent_map(state, self.name, approval_sha))

    def __setitem__(self, key, value):
        value = int(value)
        with self._lock:
            mine = super().get(key, 0)
            if value <= mine:
                if value < mine:
                    self._give_back(key, mine - value)
                return
            if value > self.max_sends:
                raise SentRefused("already_sent", f"crop {str(key)[:12]}… đã đủ {self.max_sends} lần gửi")
            seen = {}

            def change(states):
                sent = _sent_map(states[0], self.name, self.approval_sha)
                seen["count"] = sent.get(key, 0)
                if seen["count"] >= value:
                    return "already_sent", None
                sent[key] = value
                return None, [{"approval_sha256": self.approval_sha, "sent": sent}]

            try:
                result = self.store.update([self.name], change)
            except (StateLockTimeout, StateError) as exc:
                raise SentRefused(exc.reason, str(exc))
            if result is not None:
                super().__setitem__(key, seen["count"])
                raise SentRefused(result, f"crop {str(key)[:12]}… đã được gửi ở một lượt chạy khác")
            super().__setitem__(key, value)

    def _give_back(self, key, count):
        """Trả lại `count` lượt mà chính lượt chạy này vừa giữ (gọi khi đang giữ self._lock)."""

        def change(states):
            sent = _sent_map(states[0], self.name, self.approval_sha)
            sent[key] = max(0, sent.get(key, 0) - count)
            return None, [{"approval_sha256": self.approval_sha, "sent": sent}]

        try:
            self.store.update([self.name], change)
        except (StateLockTimeout, StateError):
            return  # giữ nguyên lượt đã giữ, cả trong file lẫn ở đây
        super().__setitem__(key, super().get(key, 0) - count)
