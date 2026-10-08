"""Đường xử lý một khung hình: đổi cỡ, tìm hạt, theo vết, bỏ phiếu, phát quyết định.

Không phụ thuộc giao diện hay camera; app và công cụ chạy lại clip dùng chung lớp này,
nên kết quả đo trên clip là kết quả của chính app.
"""

import cv2
import numpy as np

import config
from domain import LaneTracker, lane_at, route_from_probabilities
from storage import now

MAX_WIDTH = 960
ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def orient(frame, rotation):
    """Xoay hình vừa đọc từ camera theo cài đặt; áp dụng ở nơi đọc camera, trước mọi xử lý và trước khi ghi clip."""
    code = ROTATIONS.get(rotation)
    return frame if code is None else cv2.rotate(frame, code)


def fit_width(frame):
    """Khung hình rộng hơn 960 px được thu về 960 px trước khi xử lý và hiển thị."""
    h, w = frame.shape[:2]
    if w <= MAX_WIDTH:
        return frame
    return cv2.resize(frame, (MAX_WIDTH, round(h * MAX_WIDTH / w)), interpolation=cv2.INTER_AREA)


def lane_regions(settings, w, h):
    """Vùng từng làn theo pixel; rỗng nghĩa là chia đều ảnh thành 4 cột."""
    return [
        [(x * w, y * h) for x, y in polygon] for polygon in settings.get("lanes") or []
    ]


def draw_guides(out, settings):
    h, w = out.shape[:2]
    regions = lane_regions(settings, w, h)
    for number, polygon in enumerate(regions, 1):
        points = np.array(polygon, np.int32)
        cv2.polylines(out, [points], True, (255, 200, 0), 2)
        x, y = points.mean(axis=0)
        cv2.putText(
            out,
            f"L{number}",
            (int(x) - 12, int(y)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 200, 0),
            2,
        )
    if not regions:
        for i in range(1, 4):
            cv2.line(out, (round(w*i/4), 0), (round(w*i/4), h), (220, 220, 220), 1)
    gate = round(h * settings["trigger_fraction"])
    cv2.line(out, (0, gate), (w, gate), (0, 160, 255), 2)


class FramePipeline:
    def __init__(self, settings, ai):
        self.settings = dict(settings)
        self.ai = ai
        self.tracker = LaneTracker()
        self.sequence = 0

    def process(self, frame, health=None, draw=True):
        """Trả về (ảnh đã vẽ hoặc None, danh sách quyết định phát ra ở khung này)."""
        frame = fit_width(frame)
        h, w = frame.shape[:2]
        gate = h * self.settings["trigger_fraction"]
        detections = self.ai.detect(frame)
        regions = lane_regions(self.settings, w, h)
        lane_of = None
        if regions:
            # Chỉ xét hạt có tâm nằm trong vùng làn đã vẽ; mọi thứ bên ngoài bị bỏ.
            lane_of = lambda b: lane_at(
                ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), regions
            )
            detections = [d for d in detections if lane_of(d[0])]
        tracked = self.tracker.update(
            detections, w, gate, self.settings["direction"], lane_of
        )
        pending = []
        crops = []
        for t, conf in tracked:
            if t.processed:
                continue
            x1, y1, x2, y2 = t.bbox
            crop = frame[
                max(0, int(y1)) : min(h, int(np.ceil(y2))),
                max(0, int(x1)) : min(w, int(np.ceil(x2))),
            ]
            if crop.size:
                pending.append(t)
                crops.append(crop)
        probabilities = self.ai.classify(crops)
        if len(probabilities) != len(pending):
            raise RuntimeError("Classifier thiếu kết quả")
        for t, p in zip(pending, probabilities):
            t.vote(p)
        if health is not None:
            # Camera chết trong lúc suy luận thì dừng ở đây, không phát quyết định từ hình cũ.
            health()
        # Các hạt cùng làn qua vạch trong một frame: hạt đi trước được xếp trước.
        order = lambda item: (
            item[0].lane,
            (-1 if self.settings["direction"] == "down" else 1)
            * (item[0].bbox[1] + item[0].bbox[3]),
        )
        events = []
        for t, detector_conf in sorted(tracked, key=order):
            if not t.crossed or t.processed:
                continue
            p = t.probabilities if t.probabilities is not None else np.ones(5) / 5
            route, color, confidence = route_from_probabilities(
                p,
                t.observations,
                self.settings["min_observations"],
                self.settings["group_conf"],
                self.settings["group_margin"],
            )
            t.processed = True
            self.sequence += 1
            events.append(
                {
                    "seq": self.sequence,
                    "track_id": t.id,
                    "lane": t.lane,
                    "route": route,
                    "color": color,
                    "confidence": confidence,
                    "probabilities": [float(v) for v in p],
                    "captured": now(),
                    "observations": t.observations,
                    # Khung của hạt tại khung hình phát lệnh, theo pixel của ảnh đã thu về 960 px.
                    "bbox": [float(v) for v in t.bbox],
                }
            )
        if not draw:
            return None, events
        out = frame.copy()
        for t, _ in tracked:
            if t.probabilities is None:
                continue
            route, color, confidence = route_from_probabilities(
                t.probabilities,
                t.observations,
                self.settings["min_observations"],
                self.settings["group_conf"],
                self.settings["group_margin"],
            )
            x1, y1, x2, y2 = [int(v) for v in t.bbox]
            bgr = config.COLOR_BGR[color]
            cv2.rectangle(out, (x1, y1), (x2, y2), bgr, 2)
            cv2.putText(
                out,
                f"L{t.lane} #{t.id} {color} {route} {confidence:.0%}",
                (x1, max(18, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                bgr,
                1,
            )
        draw_guides(out, self.settings)
        return out, events
