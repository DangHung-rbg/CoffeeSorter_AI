"""Gom và chọn crop (kế hoạch mục 5.1): chép crop có lề ở mỗi khung, gom theo NHÓM của tracker lúc ITEM, chọn crop rõ
nhất trong các lần thấy hợp lệ.

Luồng AI chỉ chép crop nhỏ (khoảng 100x120 px) và tính phần chồng với khung khác (vài phép so số). Lọc, đo độ nét và
pHash chạy ở worker.
"""

import math
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from .contract import Candidate


def wall_time():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def overlap_fraction(box, area_box):
    """Phần diện tích của `box` nằm trong `area_box` (0-1)."""
    x1, y1 = max(box[0], area_box[0]), max(box[1], area_box[1])
    x2, y2 = min(box[2], area_box[2]), min(box[3], area_box[3])
    inside = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    size = max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])
    return inside / size if size > 0 else 0.0


def _same_box(a, b, tolerance=0.5):
    return all(abs(float(u) - float(v)) <= tolerance for u, v in zip(a, b))


class CandidateBuffer:
    """Các lần thấy chưa có ITEM, theo vết. Chỉ luồng AI dùng, nên không cần khóa."""

    def __init__(self, margin_fraction=0.15, border_px=2, max_per_track=8, keep_s=2.0):
        self.margin = float(margin_fraction)
        self.border = float(border_px)
        self.max_per_track = int(max_per_track)
        self.keep_s = float(keep_s)
        self._tracks = {}  # track_id -> deque[Candidate]
        self.expired_groups = 0  # số nhóm bị bỏ vì hết hạn mà không có ITEM

    def __len__(self):
        return sum(len(q) for q in self._tracks.values())

    def add(self, frame, frame_id, when, sightings, raw_boxes, stamp=None):
        """sightings: (track_id, group_id, behind, lane, conf, bbox) của các vết chưa processed có crop ở khung này."""
        h, w = frame.shape[:2]
        stamp = stamp or wall_time()
        others = [tuple(float(v) for v in box) for box in raw_boxes or ()]
        for track_id, group_id, behind, lane, conf, bbox in sightings:
            x1, y1, x2, y2 = (float(v) for v in bbox)
            mx, my = self.margin * (x2 - x1), self.margin * (y2 - y1)
            cx1, cy1 = max(0, int(math.floor(x1 - mx))), max(0, int(math.floor(y1 - my)))
            cx2, cy2 = min(w, int(math.ceil(x2 + mx))), min(h, int(math.ceil(y2 + my)))
            if cx2 <= cx1 or cy2 <= cy1:
                continue
            crop_box = (cx1, cy1, cx2, cy2)
            own_skipped = False
            overlap = 0.0
            for box in others:
                if not own_skipped and _same_box(box, (x1, y1, x2, y2)):
                    own_skipped = True  # chính khung của lần thấy này
                    continue
                overlap = max(overlap, overlap_fraction(box, crop_box))
            touches = x1 < self.border or y1 < self.border or x2 > w - self.border or y2 > h - self.border
            candidate = Candidate(
                frame_id=frame_id, frame_time_s=when, wall_time=stamp, track_id=int(track_id), group_id=int(group_id),
                behind=bool(behind), lane=int(lane), bbox=(x1, y1, x2, y2), crop_box=crop_box,
                detector_conf=float(conf), image=frame[cy1:cy2, cx1:cx2].copy(), touches_border=bool(touches),
                max_overlap_other=float(overlap),
            )
            queue = self._tracks.get(candidate.track_id)
            if queue is None:
                queue = self._tracks[candidate.track_id] = deque(maxlen=self.max_per_track)
            queue.append(candidate)

    def take_group(self, group_id, groups, carrier=None):
        """Lấy (và xóa) mọi lần thấy của hạt mang nhóm `group_id`.

        groups: {track_id: (group, behind)} của các vết đang sống ngay sau khung ITEM. Một lần thấy thuộc hạt khi nhóm
        LÚC THẤY bằng group_id, hoặc vết của nó hiện thuộc nhóm đó. Lần thấy có behind (lúc thấy hoặc hiện tại) không
        bị lấy và không bị xóa: vết bám đuôi có thể là một hạt thật, tách nhóm và có ITEM riêng sau này.
        carrier: track_id của vết mang lệnh ITEM. Lần thấy của chính nó LUÔN được lấy, kể cả khi nó là vết behind:
        GateTracker chọn vết mang lệnh là vết thấy hạt nhiều nhất trong nhóm, và đó có thể là một vết bám đuôi
        (domain.py, chỗ chọn carrier); phiếu của lệnh là phiếu của chính vết đó.
        Trả về (candidates theo thứ tự khung, track_id đã dùng, track_id bị loại vì behind).
        """
        taken, used, excluded = [], set(), set()
        for track_id in list(self._tracks):
            current_group, current_behind = groups.get(track_id, (None, False))
            kept = deque(maxlen=self.max_per_track)
            if carrier is not None and track_id == carrier:
                taken.extend(self._tracks.pop(track_id))
                used.add(track_id)
                continue
            for candidate in self._tracks[track_id]:
                in_seen, in_current = candidate.group_id == group_id, current_group == group_id
                if not in_seen and not in_current:
                    kept.append(candidate)
                elif in_current and not current_behind:
                    # Vết hiện thuộc hạt này và không còn bám đuôi (kể cả vết bám đuôi đã tách thành hạt riêng).
                    taken.append(candidate)
                    used.add(track_id)
                elif candidate.behind or current_behind:
                    kept.append(candidate)
                    excluded.add(track_id)
                else:
                    taken.append(candidate)
                    used.add(track_id)
            if kept:
                self._tracks[track_id] = kept
            else:
                del self._tracks[track_id]
        taken.sort(key=lambda c: (c.frame_time_s if c.frame_time_s is not None else 0.0,
                                  c.frame_id if c.frame_id is not None else 0))
        return taken, tuple(sorted(used)), tuple(sorted(excluded - used))

    def prune(self, groups, now_s):
        """Bỏ lần thấy của hạt không bao giờ có ITEM: vết đã mất, nhóm lúc thấy không còn vết sống nào, và đã cũ hơn
        keep_s (bằng track_park_keep_seconds). Trả về số nhóm vừa bị bỏ."""
        if now_s is None:
            return 0
        live_groups = {group for group, _ in groups.values()}
        dropped = set()
        for track_id in list(self._tracks):
            if track_id in groups:
                continue
            kept = deque(maxlen=self.max_per_track)
            for candidate in self._tracks[track_id]:
                old = candidate.frame_time_s is not None and now_s - candidate.frame_time_s > self.keep_s
                if old and candidate.group_id not in live_groups:
                    dropped.add(candidate.group_id)
                else:
                    kept.append(candidate)
            if kept:
                self._tracks[track_id] = kept
            else:
                del self._tracks[track_id]
        self.expired_groups += len(dropped)
        return len(dropped)


def gray96(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA)


def sharpness(image):
    """Phương sai Laplacian trên ảnh xám đã đưa về 96x96, để crop to và nhỏ so được với nhau."""
    return float(cv2.Laplacian(gray96(image), cv2.CV_64F).var())


def gray_mean(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return float(gray.mean())


def phash64(image):
    """pHash 64 bit: DCT của ảnh xám 32x32, giữ góc 8x8, so với trung vị (bỏ hệ số DC)."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(small)[:8, :8].flatten()
    median = float(np.median(low[1:]))
    value = 0
    for bit, coefficient in enumerate(low):
        if coefficient > median:
            value |= 1 << bit
    return value


def hamming(a, b):
    return bin(int(a) ^ int(b)).count("1")


def eligible(candidate, rules):
    """Lý do một lần thấy KHÔNG dùng được, hoặc None nếu dùng được."""
    if candidate.min_side < rules["min_side_px"]:
        return "too_small"
    if candidate.touches_border:
        return "touches_border"
    if candidate.detector_conf < rules["min_detector_conf"]:
        return "low_detector_conf"
    if candidate.max_overlap_other > rules["max_neighbour_overlap"]:
        return "neighbour_overlap"
    low, high = rules["gray_mean_range"]
    mean = gray_mean(candidate.image)
    if not low <= mean <= high:
        return "exposure"
    if rules["min_sharpness"] and sharpness(candidate.image) < rules["min_sharpness"]:
        return "blurred"
    return None


def select_stable_crop(candidates, rules, min_frames):
    """(candidate rõ nhất hoặc None, lý do nếu None, thống kê). Cần ít nhất `min_frames` lần thấy hợp lệ."""
    rejected = {}
    good = []
    for candidate in candidates:
        why = eligible(candidate, rules)
        if why is None:
            good.append(candidate)
        else:
            rejected[why] = rejected.get(why, 0) + 1
    stats = {"candidates": len(candidates), "eligible_candidates": len(good), "rejected": rejected}
    if len(good) < min_frames:
        return None, "no_stable_crop", stats
    scored = [(sharpness(c.image), c.area, c.detector_conf, c.frame_id if c.frame_id is not None else 0, c)
              for c in good]
    best = max(scored, key=lambda row: row[:4])
    stats["sharpness"] = round(best[0], 3)
    stats["gray_mean"] = round(gray_mean(best[4].image), 2)
    return best[4], None, stats
