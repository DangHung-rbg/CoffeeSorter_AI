"""Tracking, biểu quyết và giao thức; không phụ thuộc giao diện hay phần cứng."""

from dataclasses import dataclass
import math
import numpy as np
import config


def route_from_probabilities(
    probabilities, observations=3, minimum=3, threshold=0.70, margin=0.15
):
    p = np.asarray(probabilities, dtype=float)
    if p.shape != (5,) or not np.isfinite(p).all() or (p < 0).any() or p.sum() <= 0:
        raise ValueError("Xác suất phải có đúng 5 màu hợp lệ")
    p = p / p.sum()
    scores = {"U": float(p[0] + p[1]), "R": float(p[2]), "D": float(p[3] + p[4])}
    ranked = sorted(scores, key=scores.get, reverse=True)
    best = ranked[0]
    certain = (
        observations >= minimum
        and scores[best] >= threshold
        and scores[best] - scores[ranked[1]] >= margin
    )
    route = best if certain else "X"
    members = {"U": [0, 1], "R": [2], "D": [3, 4]}.get(route, list(range(5)))
    color = config.COLORS[max(members, key=lambda i: p[i])]
    return route, color, scores[best]


def item_command(session, sequence, lane, route):
    if (
        not 0 < session < 2**32
        or not 0 < sequence < 2**32
        or lane not in range(1, 5)
        or route not in "UDRX"
        or len(route) != 1
    ):
        raise ValueError("Lệnh phân loại không hợp lệ")
    return f"<ITEM:{session}:{sequence}:{lane}:{route}>"


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    area = lambda v: max(0, v[2] - v[0]) * max(0, v[3] - v[1])
    return inter / max(area(a) + area(b) - inter, 1e-9)


def lane_at(point, regions):
    """Số làn (từ 1) có vùng chứa điểm; 0 nếu điểm nằm ngoài mọi vùng."""
    x, y = point
    for number, polygon in enumerate(regions, 1):
        inside = False
        for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1]):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        if inside:
            return number
    return 0


@dataclass
class Track:
    id: int
    lane: int
    bbox: tuple
    missed: int = 0
    observations: int = 0
    probabilities: np.ndarray | None = None
    processed: bool = False
    crossed: bool = False

    def vote(self, p):
        p = np.asarray(p, dtype=float)
        self.probabilities = (
            p if self.probabilities is None else 0.5 * p + 0.5 * self.probabilities
        )
        self.observations += 1


class LaneTracker:
    """Ghép ID bằng IoU/khoảng cách, chỉ trong cùng làn."""

    def __init__(self, max_missing=8, max_distance=100):
        self.tracks = {}
        self.next_id = 1
        self.max_missing = max_missing
        self.max_distance = max_distance

    def update(self, detections, width, trigger_y, direction="down", lane_of=None):
        lane = lane_of or (
            lambda b: min(4, max(1, int(((b[0] + b[2]) / 2) / width * 4) + 1))
        )
        center = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        for t in self.tracks.values():
            t.missed += 1
            t.crossed = False
        pairs = []
        for i, (b, _) in enumerate(detections):
            for tid, t in self.tracks.items():
                if lane(b) != t.lane:
                    continue
                dist = math.dist(center(b), center(t.bbox))
                overlap = iou(b, t.bbox)
                if dist <= self.max_distance and (
                    overlap > 0.05 or dist <= self.max_distance * 0.5
                ):
                    pairs.append((1 - overlap + dist / self.max_distance, i, tid))
        used = set()
        assigned = {}
        for _, i, tid in sorted(pairs):
            if i in assigned or tid in used:
                continue
            assigned[i] = tid
            used.add(tid)
        output = []
        for i, (b, confidence) in enumerate(detections):
            if i in assigned:
                t = self.tracks[assigned[i]]
                old = center(t.bbox)[1]
                new = center(b)[1]
                t.crossed = (
                    (old < trigger_y <= new)
                    if direction == "down"
                    else (old > trigger_y >= new)
                )
                t.bbox = tuple(b)
                t.missed = 0
            else:
                t = Track(self.next_id, lane(b), tuple(b))
                self.next_id += 1
                self.tracks[t.id] = t
            output.append((t, float(confidence)))
        for tid in list(self.tracks):
            if self.tracks[tid].missed > self.max_missing:
                del self.tracks[tid]
        return output
