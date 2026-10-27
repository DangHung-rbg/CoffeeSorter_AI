"""Chống gửi trùng: máy trạng thái theo hạt (FruitLedger, mục 5.4) và lớp chặn ITEM thừa của tracker
(DuplicateGuard, mục 5.5)."""

import threading
import time
from collections import deque

from .contract import ALLOWED, TERMINAL, RequestState
from .crops import hamming, phash64


class LedgerError(RuntimeError):
    """Một cạnh không được phép: lỗi lập trình, không phải lỗi mạng."""


class FruitLedger:
    """fruit_key -> trạng thái. Lock chỉ bao quanh việc đổi dict, không bao giờ giữ trong lúc I/O."""

    def __init__(self, max_attempts):
        self.max_attempts = int(max_attempts)
        self._state = {}
        self._attempts = {}
        self._reasons = {}
        self._lock = threading.Lock()

    def begin(self, fruit_key):
        """unseen -> waiting_for_stable_crop. False nếu hạt này đã có trạng thái (không bao giờ gửi lần hai)."""
        with self._lock:
            if fruit_key in self._state:
                return False
            self._state[fruit_key] = RequestState.WAITING
            self._attempts[fruit_key] = 0
            return True

    def transition(self, fruit_key, new_state, reason=None):
        new_state = RequestState(new_state)
        with self._lock:
            old = self._state.get(fruit_key, RequestState.UNSEEN)
            if new_state not in ALLOWED[old]:
                raise LedgerError(f"{fruit_key}: không được đi {old.value} -> {new_state.value}")
            if new_state is RequestState.PENDING:
                if self._attempts[fruit_key] >= self.max_attempts:
                    raise LedgerError(f"{fruit_key}: đã hết {self.max_attempts} lần gửi")
                self._attempts[fruit_key] += 1
            self._state[fruit_key] = new_state
            if reason is not None:
                self._reasons[fruit_key] = reason

    def state(self, fruit_key):
        with self._lock:
            return self._state.get(fruit_key, RequestState.UNSEEN)

    def attempts(self, fruit_key):
        with self._lock:
            return self._attempts.get(fruit_key, 0)

    def open_keys(self):
        """Hạt chưa tới trạng thái cuối (sau drain phải rỗng)."""
        with self._lock:
            return sorted(k for k, s in self._state.items() if s not in TERMINAL)

    def counts(self):
        with self._lock:
            result = {}
            for state in self._state.values():
                result[state.value] = result.get(state.value, 0) + 1
            return result


# Lề (giây theo đồng hồ `when`) giữ thêm sau ttl_s trước khi DuplicateGuard quên một ITEM. Không nằm trong cấu hình:
# chỉ là biên an toàn ở mép cửa sổ ttl_s, vì `when` của các ITEM không bao giờ đi lùi.
EVICT_MARGIN_S = 1.0
# Job đã đăng ký mà quá hạn job thêm ngần này giây (time.monotonic) vẫn chưa release (lỗi lập trình, worker chết) thì
# không còn giữ các ITEM cũ lại vì nó nữa: bộ nhớ không bao giờ lớn mãi.
OPEN_GRACE_S = 120.0
_MISSING = object()


class DuplicateGuard:
    """ITEM B nghi trùng ITEM A khi: cách nhau <= ttl_s theo đồng hồ `when`, cùng làn hoặc làn kề, ít nhất một trong
    hai là lệnh dự đoán, và pHash của lần thấy hợp lệ cuối cùng gần nhau. ITEM bị coi là thừa luôn là ITEM dự đoán
    (cả hai dự đoán thì ITEM có seq lớn hơn); ITEM kia không bao giờ bị bỏ.

    Bộ nhớ có giới hạn: một ITEM chỉ được nhớ khi nó còn khớp được với một ITEM nào đó, tức còn nằm trong ttl_s +
    EVICT_MARGIN_S của ITEM mới nhất HOẶC của một job chưa check xong (job còn trong hàng, job dự đoán đang chờ). Crop
    của một ITEM được thả ngay khi pHash của nó đã tính, vì chỉ pHash được đem so.
    """

    def __init__(self, ttl_s, adjacent_lanes=True, require_predicted=True, max_hamming=6, margin_s=EVICT_MARGIN_S):
        self.ttl_s = float(ttl_s)
        self.adjacent_lanes = adjacent_lanes
        self.require_predicted = require_predicted
        self.max_hamming = int(max_hamming)
        self.margin_s = float(margin_s)
        self._jobs = {}  # seq -> [lane, when, predicted, candidates; None khi đã có pHash]
        self._order = deque()  # (when, seq) theo thứ tự đăng ký, tức `when` không giảm
        self._open = {}  # seq -> (when, hạn monotonic): job đã đăng ký mà chưa check xong
        self._phash = {}
        self._latest = None
        self._lock = threading.Lock()
        self.same_lane_close_pairs = 0
        self.evicted = 0

    def __len__(self):
        with self._lock:
            return len(self._jobs)

    def register(self, job):
        """Luồng AI, lúc ITEM: chỉ ghi lại, không xử lý ảnh. Chỉ duyệt các ITEM trong ttl_s + lề (O(cửa sổ))."""
        when = job.item_when_s
        if when is None:
            return  # không có `when` thì không so được với ITEM nào (check trả None)
        with self._lock:
            if self._latest is not None and when < self._latest - self.ttl_s - self.margin_s:
                self._reset_locked()  # đồng hồ lùi (nguồn hình mới): ITEM cũ không còn so được với ITEM mới
            for other_when, seq in reversed(self._order):
                if other_when < when - self.ttl_s - self.margin_s:
                    break
                row = self._jobs.get(seq)
                if row is None or abs(when - other_when) > self.ttl_s:
                    continue
                if row[0] == job.lane and not row[2] and not job.predicted:
                    self.same_lane_close_pairs += 1
            self._jobs[job.seq] = [job.lane, when, job.predicted, job.candidates]
            self._order.append((when, job.seq))
            self._open[job.seq] = (when, job.deadline_s + OPEN_GRACE_S)
            self._latest = when if self._latest is None else max(self._latest, when)
            self._evict_locked()

    def release(self, seq, pick_last=None):
        """Job `seq` đã check xong, hoặc sẽ không bao giờ check (kết thúc sớm, hàng đầy): không phải giữ ITEM cũ vì nó
        nữa. Worker đưa `pick_last` để tính luôn pHash của chính ITEM này và thả crop của nó; luồng AI gọi không có
        `pick_last` (không xử lý ảnh), crop đó được thả khi ITEM bị quên hoặc khi một job khác tính pHash của nó."""
        with self._lock:
            self._open.pop(seq, None)
            row = self._jobs.get(seq)
            candidates = row[3] if row is not None and seq not in self._phash else None
            if candidates is None or pick_last is None:
                self._evict_locked()
                return
        self._hash_of(seq, pick_last(candidates))
        with self._lock:
            self._evict_locked()

    def _reset_locked(self):
        self._jobs.clear()
        self._order.clear()
        self._open.clear()
        self._phash.clear()
        self._latest = None

    def _evict_locked(self):
        """Quên các ITEM cũ hơn ttl_s + lề so với ITEM mới nhất VÀ với mọi job chưa check xong: không còn gì khớp được."""
        if self._latest is None:
            return
        now = time.monotonic()
        horizon = self._latest
        for seq, (when, expires) in list(self._open.items()):
            if expires < now:
                del self._open[seq]
            elif when < horizon:
                horizon = when
        limit = horizon - self.ttl_s - self.margin_s
        while self._order and self._order[0][0] < limit:
            _, seq = self._order.popleft()
            self._jobs.pop(seq, None)
            self._phash.pop(seq, None)
            self.evicted += 1

    def _hash_of(self, seq, last_candidate):
        """pHash của lần thấy hợp lệ cuối của ITEM `seq`, tính một lần ở worker; sau đó crop của ITEM được thả."""
        with self._lock:
            if seq in self._phash:
                return self._phash[seq]
        value = phash64(last_candidate.image) if last_candidate is not None else None
        with self._lock:
            row = self._jobs.get(seq)
            if row is not None:
                self._phash[seq] = value
                row[3] = None
        return value

    def check(self, job, last_candidate, pick_last):
        """seq của ITEM gốc nếu `job` là ITEM thừa, hoặc None. `pick_last(candidates)` chọn lần thấy hợp lệ cuối."""
        if self.require_predicted and not job.predicted:
            return None
        mine = self._hash_of(job.seq, last_candidate)
        if mine is None or job.item_when_s is None:
            return None
        with self._lock:
            others = [(seq, row[0], row[1], row[2], row[3], self._phash.get(seq, _MISSING))
                      for seq, row in self._jobs.items() if seq != job.seq]
        for seq, lane, when, predicted, candidates, cached in sorted(others, key=lambda row: row[0]):
            if when is None or abs(job.item_when_s - when) > self.ttl_s:
                continue
            if lane != job.lane and not (self.adjacent_lanes and abs(lane - job.lane) == 1):
                continue
            if self.require_predicted and not (predicted or job.predicted):
                continue
            drop_me = job.predicted and (not predicted or job.seq > seq)
            if not drop_me:
                continue
            if cached is not _MISSING:
                theirs = cached
            elif candidates is None:
                continue  # ITEM vừa bị quên giữa chừng
            else:
                theirs = self._hash_of(seq, pick_last(candidates))
            if theirs is not None and hamming(mine, theirs) <= self.max_hamming:
                return seq
        return None

    def latest_when(self):
        with self._lock:
            return self._latest
