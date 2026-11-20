"""Đường xử lý một khung hình: đổi cỡ, tìm hạt, theo vết, bỏ phiếu, phát quyết định.

Không phụ thuộc giao diện hay camera; app và công cụ chạy lại clip dùng chung lớp này,
nên kết quả đo trên clip là kết quả của chính app.
"""

import cv2
import numpy as np

import config
from domain import FrameClock, GateTracker, LaneTracker, lane_at, route_from_probabilities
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


def shown_class(color, groups_only=False):
    """Chữ và màu khung vẽ lên ảnh AI cho một hạt mà đường xử lý đang gọi là `color`.

    Classifier 5 màu: tên màu và màu của nó, như trước nay. Classifier 3 nhóm và 4 nhóm (groups_only) không cho màu;
    `color` lúc đó chỉ là tên thay cho nhóm (config.GROUP_SLOT), nên vẽ tên nhóm và màu của nhóm, không vẽ một màu mà
    model chưa hề đoán.
    """
    if not groups_only:
        return color, config.COLOR_BGR[color]
    group = config.COLOR_GROUP[color]
    return config.GROUP_NAMES[group], config.GROUP_BGR[group]


def shown_label(route, name):
    """Chữ nhóm trên ảnh AI: tên nhóm của app (config.ROUTE_TAGS, X = "loi"), kèm trong ngoặc điều model thấy (màu,
    hoặc nhóm dẫn đầu của hạt lỗi) khi nó nói thêm được điều gì."""
    tag = config.ROUTE_TAGS[route]
    return tag if name == tag else f"{tag} ({name})"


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
        for i in range(1, config.NUM_LANES):
            x = round(w * i / config.NUM_LANES)
            cv2.line(out, (x, 0), (x, h), (220, 220, 220), 1)
    gate = round(h * settings["trigger_fraction"])
    cv2.line(out, (0, gate), (w, gate), (0, 160, 255), 2)


class FramePipeline:
    def __init__(self, settings, ai, observer=None):
        self.settings = dict(settings)
        self.ai = ai
        # Nhánh shadow Decisions (decisions_shadow.ShadowObserver), mặc định tắt: None thì hành vi y như trước. Nó chỉ
        # được chép crop ở mỗi khung; event ITEM được đưa cho nó ở nơi gọi process (decisions_shadow.observe_events).
        self.observer = observer
        self.observer_errors = 0
        # Classifier 4 nhóm (ai_engine.CoffeeAI.groups = U, R, D, V): phiếu là vectơ 4 nhóm, biểu quyết theo nhóm (V là
        # một nhóm riêng). Mọi AI khác (5 màu, 3 nhóm, AI giả của test) dùng vectơ 5 màu như trước nay.
        groups = getattr(ai, "groups", None)
        self.groups = (
            config.FOUR_GROUPS if isinstance(groups, (tuple, list)) and tuple(groups) == config.FOUR_GROUPS else None
        )
        # Classifier 3 nhóm và 4 nhóm (ai_engine.CoffeeAI.groups_only): ảnh AI ghi tên nhóm thay cho tên màu.
        self.groups_only = getattr(ai, "groups_only", False) is True or self.groups is not None
        # Hạt qua vạch mà chưa có phiếu nào được chia đều cho năm màu, như trước nay; với classifier 3 nhóm thì chia
        # đều cho ba ô của ba nhóm, để ô vàng và ô đen của model đó luôn bằng 0; với classifier 4 nhóm thì chia đều
        # cho bốn nhóm. Cách nào cũng ra "lỗi" (X).
        self.no_vote = np.ones(5) / 5
        if self.groups is not None:
            self.no_vote = np.ones(len(self.groups)) / len(self.groups)
        elif self.groups_only:
            self.no_vote = np.zeros(5)
            self.no_vote[[config.COLORS.index(config.GROUP_SLOT[group]) for group in config.GROUPS]] = 1 / 3
        # "v1" giữ nguyên tracker cũ để chủ máy quay về được; mọi giá trị khác dùng tracker v2.
        self.v1 = self.settings.get("tracker", config.DEFAULTS["tracker"]) == "v1"
        self.tracker = LaneTracker() if self.v1 else GateTracker(self.settings)
        # Tham số tracker sai kiểu trong cấu hình (chữ, null, số âm): tracker dùng giá trị mặc định; app ghi ra log.
        self.rejected_settings = [] if self.v1 else list(self.tracker.rejected)
        self.clock = FrameClock()
        self.sequence = 0
        self.predicted_items = 0  # số lệnh phát theo vị trí dự đoán (chỉ tracker v2)

    def _raw_boxes(self, detections):
        try:
            return [tuple(float(v) for v in box) for box, _ in detections]
        except Exception:  # noqa: BLE001
            self.observer_errors += 1
            return None

    def _observe(self, method, *args):
        """Gọi observer của shadow; mọi lỗi của nó bị nuốt và đếm, không bao giờ làm dừng phiên hay đổi ITEM."""
        try:
            getattr(self.observer, method)(*args)
        except Exception:  # noqa: BLE001
            self.observer_errors += 1

    def _read_only(self, frame):
        """View CHỈ ĐỌC của khung mà classifier dùng: observer lỗi không ghi được vào nó. None nếu không dựng được."""
        try:
            view = frame.view()
            view.flags.writeable = False
            return view
        except Exception:  # noqa: BLE001
            self.observer_errors += 1
            return None

    def process(self, frame, health=None, draw=True, when=None, index=None):
        """Trả về (ảnh đã vẽ hoặc None, danh sách quyết định phát ra ở khung này).

        when: giờ khung hình tới nơi, tính bằng giây trên một đồng hồ chỉ tăng (giờ luồng camera nhận khung, hoặc
        giờ của khung trong clip). index: số thứ tự của khung trong dòng khung của camera hay của clip (khung bị
        bỏ vẫn được đếm). Tracker v2 ghép hạt theo thời gian trôi qua giữa hai khung được xử lý; có index thì thời
        gian đó là số khung camera đã qua nhân chu kỳ khung (domain.FrameClock), vì giờ tới nơi của từng khung
        không đều. Không đưa gì thì coi mỗi lần gọi cách nhau 1/30 giây. Tracker v1 không dùng thời gian.
        """
        frame = fit_width(frame)
        h, w = frame.shape[:2]
        gate = h * self.settings["trigger_fraction"]
        detections = self.ai.detect(frame)
        # Mọi khung của detector, TRƯỚC lọc làn: shadow dùng để biết crop có dính quả bên cạnh không.
        raw_boxes = self._raw_boxes(detections) if self.observer is not None else None
        regions = lane_regions(self.settings, w, h)
        lane_of = None
        if regions:
            # Chỉ xét hạt có tâm nằm trong vùng làn đã vẽ; mọi thứ bên ngoài bị bỏ.
            lane_of = lambda b: lane_at(
                ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), regions
            )
            detections = [d for d in detections if lane_of(d[0])]
        if self.v1:
            tracked = self.tracker.update(
                detections, w, gate, self.settings["direction"], lane_of
            )
            due = None
        else:
            tracked, due = self.tracker.update(
                detections, w, h, gate, self.settings["direction"], lane_of, self.clock.at(when, index)
            )
        pending = []
        crops = []
        sightings = [] if self.observer is not None else None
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
                if sightings is not None:
                    try:
                        sightings.append(
                            (t.id, getattr(t, "group", None) or t.id, bool(getattr(t, "behind", False)), t.lane,
                             float(conf), tuple(float(v) for v in t.bbox))
                        )
                    except Exception:  # noqa: BLE001 - shadow không bao giờ làm hỏng khung hình
                        self.observer_errors += 1
                        sightings = None
        if sightings is not None and raw_boxes is not None:
            view = self._read_only(frame)
            if view is not None:
                self._observe("on_crops", view, index, when, sightings, raw_boxes)
        probabilities = self.ai.classify(crops)
        if len(probabilities) != len(pending):
            raise RuntimeError("Classifier thiếu kết quả")
        for t, p in zip(pending, probabilities):
            t.vote(p)
        if health is not None:
            # Camera chết trong lúc suy luận thì dừng ở đây, không phát quyết định từ hình cũ.
            health()
        # Các hạt cùng làn qua vạch trong một frame: hạt đi trước được xếp trước.
        # Tracker v2 đưa sẵn vị trí ước lượng lúc phát lệnh (hạt khuất được tính theo chỗ nó đang tới, không theo
        # chỗ thấy lần cuối); tracker v1 dùng khung thấy gần nhất.
        order = lambda t: (
            t.lane,
            -t.order
            if hasattr(t, "order")
            else (-1 if self.settings["direction"] == "down" else 1) * (t.bbox[1] + t.bbox[3]),
        )
        if due is None:
            due = [t for t, _ in tracked if t.crossed and not t.processed]
        events = []
        for t in sorted(due, key=order):
            p = t.probabilities if t.probabilities is not None else self.no_vote
            route, color, confidence = route_from_probabilities(
                p,
                t.observations,
                self.settings["min_observations"],
                self.settings["group_conf"],
                self.settings["group_margin"],
                groups=self.groups,
            )
            t.processed = True
            self.sequence += 1
            predicted = bool(getattr(t, "predicted", False))
            self.predicted_items += predicted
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
                    "bbox": [float(v) for v in getattr(t, "place", None) or t.bbox],
                    # True: hạt khuất ngay trước vạch, lệnh phát theo vị trí dự đoán (chỉ tracker v2).
                    "predicted": predicted,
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
                groups=self.groups,
            )
            x1, y1, x2, y2 = [int(v) for v in t.bbox]
            name, bgr = shown_class(color, self.groups_only)
            cv2.rectangle(out, (x1, y1), (x2, y2), bgr, 2)
            cv2.putText(
                out,
                f"L{t.lane} #{t.id} {shown_label(route, name)} {confidence:.0%}",
                (x1, max(18, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                bgr,
                1,
            )
        draw_guides(out, self.settings)
        return out, events
