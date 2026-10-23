"""Tracker v2 (domain.GateTracker): mỗi hạt qua vạch đúng một lệnh ITEM, theo thứ tự trong làn.

Mỗi test dựng một kịch bản bằng khung hạt giả (không model, không video) rồi chạy qua đúng FramePipeline của app.
Ảnh 320x480, vạch ở y = 240, 30 khung mỗi giây nếu không nói khác; khung hạt 20x20 px.
Nơi tracker cũ (v1) xử lý khác, test ghi luôn kết quả của v1 để thấy lỗi nào đã được sửa.
"""

import random
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from domain import GateTracker, LaneTracker
from pipeline import FramePipeline


# Các cảnh tổng hợp trong tệp này đặt quả theo 4 cột đều nhau và không vẽ vùng làn: chúng được viết khi app còn chia
# ảnh không có vùng làn thành 4 cột. Logic theo vết và chấm điểm không phụ thuộc số cột, nên tệp này giữ 4 cột. Máy
# thật có 3 làn (config.NUM_LANES = 3) được kiểm ở test_app.ThreeLaneTests.
_NUM_LANES = config.NUM_LANES


def setUpModule():
    config.NUM_LANES = 4


def tearDownModule():
    config.NUM_LANES = _NUM_LANES


H, W = 480, 320
VOTES = {"U": [0, 1, 0, 0, 0], "R": [0, 0, 1, 0, 0], "D": [0, 0, 0, 1, 0]}
TWO_LANES = [[[0, 0], [0.5, 0], [0.5, 1], [0, 1]], [[0.5, 0], [1, 0], [1, 1], [0.5, 1]]]


class ScriptAI:
    """AI giả: mỗi khung trả về đúng các khung hạt đã viết sẵn; phiếu màu đi theo từng khung hạt.

    Ảnh đưa vào đường xử lý ghi toạ độ của chính nó (kênh 0 = x, kênh 1 = y), nên mảnh ảnh mà đường xử lý cắt cho
    classifier cho biết nó thuộc khung hạt nào.
    """

    def __init__(self, height=H, width=W):
        self.image = np.zeros((height, width, 3), np.uint16)
        self.image[..., 0] = np.arange(width)[None, :]
        self.image[..., 1] = np.arange(height)[:, None]
        self.half = round(10 * height / H)
        self.boxes = []  # [(x tâm, y tâm, nhóm, độ tin detector)]

    def detect(self, frame):
        r = self.half
        return [((x - r, y - r, x + r, y + r), conf) for x, y, _, conf in self.boxes]

    def classify(self, crops):
        r = self.half
        corners = {(int(x - r), int(y - r)): vote for x, y, vote, _ in self.boxes}
        return [np.array(VOTES[corners[(int(c[0, 0, 0]), int(c[0, 0, 1]))]], float) for c in crops]


def path(x, ys, start=0, vote="R", conf=0.9):
    """Một hạt: tâm ở (x, ys[k]) tại khung start + k. Phần tử None = detector không thấy; (x, y) = đổi cả x."""
    boxes = {}
    for k, y in enumerate(ys):
        if y is not None:
            boxes[start + k] = (*(y if isinstance(y, tuple) else (x, y)), vote, conf)
    return boxes


def scene(*paths, length=None):
    length = length or max(max(p) for p in paths) + 1
    return [[p[k] for p in paths if k in p] for k in range(length)]


def play(frames, tracker="v2", times="30fps", size=(H, W), **settings):
    """Chạy kịch bản qua FramePipeline; trả về (các lệnh kèm số khung, đường xử lý)."""
    ai = ScriptAI(*size)
    pipeline = FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5, tracker=tracker, **settings), ai)
    events = []
    for k, boxes in enumerate(frames):
        ai.boxes = boxes
        when = None if times is None else k / 30 if times == "30fps" else times[k]
        _, found = pipeline.process(ai.image, draw=False, when=when)
        events += [dict(event, frame=k) for event in found]
    return events, pipeline


def items(frames, tracker="v2", **options):
    """(khung phát lệnh, làn, nhóm, số lần quan sát) của từng lệnh."""
    return [(e["frame"], e["lane"], e["route"], e["observations"]) for e in play(frames, tracker, **options)[0]]


def steps(first, step, count):
    return [first + step * k for k in range(count)]


class OneItemPerFruitTests(unittest.TestCase):
    def test_fast_fruit_is_followed_by_time_and_speed_not_by_a_pixel_limit(self):
        # 80 px mỗi khung (5 lần chiều cao ảnh mỗi giây). v1 chỉ ghép trong 100 px và cần chồng khung hoặc gần
        # hơn 50 px, nên mỗi khung thành một vết mới và hạt không bao giờ "qua vạch".
        frames = scene(path(40, steps(30, 80, 6)))
        self.assertEqual(items(frames), [(3, 1, "R", 4)])
        self.assertEqual(items(frames, "v1"), [])

    def test_distances_are_fractions_of_the_frame_height_so_any_resolution_behaves_the_same(self):
        for height, width in ((1280, 720), (540, 960), (1707, 960)):
            ys = [round(height * (1 / 16 + k / 6)) for k in range(6)]  # cùng kịch bản hạt nhanh, theo tỉ lệ ảnh
            frames = scene(path(width // 8, ys))
            found = items(frames, size=(height, width))
            self.assertEqual([(frame, route) for frame, _, route, _ in found], [(3, "R")], (height, width))

    def test_static_false_box_below_the_gate_does_not_take_the_fruit_or_issue_an_item(self):
        # Khung sai cố định (độ tin thấp, phiếu "D") nằm ngay dưới vạch suốt clip; lúc hạt đi ngang chỗ đó detector
        # chỉ trả một khung. v2: hạt giữ vết của nó, lệnh có đúng 12 phiếu của hạt. v1: vết đứng yên nuốt hạt
        # đúng lúc qua vạch và phát lệnh mang theo mấy chục phiếu cũ của khung sai, rồi vết của chính hạt lại
        # phát thêm một lệnh nữa: một hạt, hai lệnh.
        fruit = path(40, steps(30, 20, 22), start=30)
        still = {k: (40, 250 + k % 3 - 1, "D", 0.4) for k in range(70)
                 if not (k in fruit and abs(fruit[k][1] - 250) < 25)}
        frames = scene(fruit, still)
        self.assertEqual(items(frames), [(41, 1, "R", 12)])
        self.assertEqual(items(frames, "v1"), [(41, 1, "R", 42), (43, 1, "X", 11)])

    def test_static_false_box_at_the_lane_top_does_not_leak_its_votes_into_the_fruit(self):
        # Khung sai đứng ở đầu làn 40 khung (phiếu "D"); hạt đi vào ngay chỗ đó. v2: vết đứng yên chỉ nhận khung
        # nằm đúng chỗ nó, hạt thành vết mới với 11 phiếu của chính nó. v1: vết đứng yên đi theo hạt.
        fruit = path(40, steps(40, 20, 14), start=40)
        still = {k: (40, 30 + k % 3 - 1, "D", 0.4) for k in range(80)
                 if not (k in fruit and abs(fruit[k][1] - 30) < 35)}
        frames = scene(fruit, still)
        self.assertEqual(items(frames), [(50, 1, "R", 11)])
        (old,) = items(frames, "v1")
        self.assertGreater(old[3], 40)

    def test_strong_static_box_is_not_an_item_either(self):
        # Không dựa vào độ tin: khung sai cố định có độ tin cao cũng không phát lệnh và không nuốt hạt.
        fruit = path(40, steps(30, 20, 22), start=30)
        still = {k: (40, 250 + k % 3 - 1, "D", 0.9) for k in range(70)
                 if not (k in fruit and abs(fruit[k][1] - 250) < 25)}
        self.assertEqual(items(scene(fruit, still)), [(41, 1, "R", 12)])

    def test_processed_track_does_not_capture_the_fruit_that_follows_closely(self):
        # Hạt A qua vạch ở khung 11 rồi ra khỏi hình; hạt B đi sau 34 px. v1: vết của A (đã phát lệnh, còn sống 8
        # khung) nhận luôn B, nên B không bao giờ có lệnh. v2: vết không đi lùi, B giữ vết của nó.
        a = path(40, steps(30, 20, 12))
        b = path(40, steps(36, 20, 14), start=2)
        frames = scene(a, b)
        self.assertEqual(items(frames), [(11, 1, "R", 12), (13, 1, "R", 12)])
        self.assertEqual(len(items(frames, "v1")), 1)

    def test_track_lost_and_found_before_the_gate_keeps_its_votes(self):
        # Detector sót hạt 3 khung giữa làn. v2 nối lại theo tốc độ × thời gian: một vết, 9 phiếu. v1: bước 80 px
        # không chồng khung nên thành vết mới, phiếu trước đó mất.
        frames = scene(path(40, [30, 50, 70, None, None, None, 150, 170, 190, 210, 230, 250]))
        events, pipeline = play(frames)
        self.assertEqual([(e["frame"], e["route"], e["observations"]) for e in events], [(11, "R", 9)])
        self.assertEqual(pipeline.tracker.next_id, 2)  # chỉ có một vết
        self.assertEqual(items(frames, "v1"), [(11, 1, "R", 6)])

    def test_track_lost_just_above_the_gate_and_found_below_it_still_gets_its_item_once(self):
        ys = steps(30, 20, 10) + [None, None, None, 290, 310]
        frames = scene(path(40, ys))
        # v1: vết mới sinh ra dưới vạch, hạt bị bỏ sót.
        self.assertEqual(items(frames, "v1"), [])
        # v2, tắt dự đoán: lệnh phát khi thấy lại hạt ở dưới vạch.
        events, _ = play(frames, track_coast_seconds=0)
        self.assertEqual([(e["frame"], e["observations"], e["predicted"]) for e in events], [(13, 11, False)])
        # v2 mặc định: hạt khuất khi còn cách vạch 0,05 giây đường, lệnh phát ở thời điểm dự đoán qua vạch (khung
        # 11); thấy lại ở dưới vạch thì vẫn là vết đó, không có lệnh thứ hai.
        events, _ = play(frames)
        self.assertEqual([(e["frame"], e["observations"], e["predicted"]) for e in events], [(11, 10, True)])

    def test_fruit_first_seen_below_the_gate_gets_no_item(self):
        frames = scene(path(40, steps(260, 20, 10)))
        self.assertEqual(items(frames), [])
        self.assertEqual(items(frames, "v1"), [])

    def test_box_centre_flipping_between_two_lanes_is_one_fruit_in_the_majority_lane(self):
        # Hạt chạy sát vách giữa làn 1 và làn 2 (x = 160): tâm khung lúc bên này lúc bên kia.
        mostly_left = scene(path(0, [((157, 157, 163)[k % 3], 30 + 20 * k) for k in range(15)]))
        self.assertEqual(items(mostly_left, lanes=TWO_LANES), [(11, 1, "R", 12)])
        alternating = scene(path(0, [((157, 163)[k % 2], 30 + 20 * k) for k in range(15)]))
        self.assertEqual(items(alternating, lanes=TWO_LANES), [(11, 2, "R", 12)])
        # v1 khóa vết theo làn: mỗi làn một vết, cùng một hạt được đếm hai lần.
        self.assertEqual([lane for _, lane, _, _ in items(alternating, "v1", lanes=TWO_LANES)], [2, 1])

    def test_stop_and_go_gives_exactly_one_item(self):
        still = lambda y: [y + j % 3 - 1 for j in range(45)]  # đứng yên 1,5 giây, khung rung 1 px
        # Dừng trước vạch rồi đi tiếp: vết đứng yên không đi theo, hạt thành vết mới và phát một lệnh (6 phiếu mới).
        before = scene(path(40, steps(30, 20, 6) + still(130) + steps(150, 20, 7)))
        self.assertEqual(items(before), [(56, 1, "R", 6)])
        # Qua vạch rồi mới dừng, sau đó đi tiếp: không có lệnh thứ hai.
        after = scene(path(40, steps(30, 20, 12) + still(250) + steps(270, 20, 4)))
        self.assertEqual(items(after), [(11, 1, "R", 12)])
        # Dừng ngay trên vạch, khung rung qua lại hai bên vạch, rồi đi tiếp.
        on_gate = scene(path(40, steps(30, 20, 11) + [(238, 242)[j % 2] for j in range(45)] + steps(262, 20, 3)))
        self.assertEqual(items(on_gate), [(12, 1, "R", 13)])

    def test_fruit_that_bounces_back_above_the_gate_after_its_item_is_not_counted_again(self):
        # Qua vạch (lệnh ở khung 11), đập cuối làn nảy ngược lên trên vạch 60 px, rồi lăn xuống lại.
        frames = scene(path(40, steps(30, 20, 12) + [220, 190, 200, 220, 240, 260, 280]))
        self.assertEqual(items(frames), [(11, 1, "R", 12)])

    def test_skipped_frames_need_the_frame_time(self):
        # Hạt 900 px/giây; app bỏ 4 khung ngay lúc hạt qua vạch (bước 150 px giữa hai khung được xử lý).
        times = [0, 1 / 30, 2 / 30, 7 / 30, 8 / 30, 9 / 30]
        frames = scene(path(40, [round(50 + 900 * t) for t in times]))
        events, pipeline = play(frames, times=times)
        self.assertEqual([(e["frame"], e["observations"], e["predicted"]) for e in events], [(3, 4, False)])
        self.assertEqual(pipeline.tracker.next_id, 2)
        # Không có giờ của khung, tracker coi mỗi lần gọi cách nhau 1/30 giây: bước 150 px gấp 5 lần bước của hạt,
        # ngoài tầm của vết; nó chỉ còn được nối ở lượt hai (khung mạnh không ai nhận, trong quãng của hạt nhanh nhất).
        # Với trần tốc độ thấp hơn bước đó (4 chiều cao ảnh mỗi giây = 64 px mỗi khung) thì hạt bị rơi.
        self.assertEqual(items(frames, times=None, track_max_speed=4.0), [])
        self.assertEqual(items(frames, times=times, track_max_speed=4.0), [(3, 1, "R", 4)])
        self.assertEqual(items(frames, "v1", times=times), [])

    def test_irregular_frame_times_like_a_busy_machine(self):
        kept = [0, 1, 3, 4, 6, 8, 9, 11, 12, 14]  # số khung camera được xử lý; các khung khác bị bỏ
        frames = scene(path(40, [30 + 20 * k for k in kept]))
        self.assertEqual(items(frames, times=[k / 30 for k in kept]), [(7, 1, "R", 8)])

    def test_without_frame_times_each_call_counts_as_one_thirtieth_of_a_second(self):
        self.assertEqual(items(scene(path(40, steps(30, 20, 14))), times=None), [(11, 1, "R", 12)])

    def test_two_fruit_crossing_in_the_same_frame_each_get_an_item_in_order(self):
        # Hai hạt cạnh nhau trong làn 1 (hạt đỏ đi trước 6 px) và một hạt ở làn 3, cùng qua vạch ở khung 11.
        frames = scene(path(30, steps(36, 20, 14), vote="R"), path(56, steps(30, 20, 14), vote="U"),
                       path(200, steps(32, 20, 14), vote="D"))
        events, _ = play(frames)
        self.assertEqual([(e["frame"], e["lane"], e["route"], e["observations"]) for e in events],
                         [(11, 1, "R", 12), (11, 1, "U", 12), (11, 3, "D", 12)])
        self.assertEqual([e["seq"] for e in events], [1, 2, 3])
        self.assertEqual(len({e["track_id"] for e in events}), 3)

    def test_empty_belt_with_flickering_boxes_around_the_gate_gives_no_item(self):
        # Không có hạt. Khung sai nhấp nháy (mỗi khung hình có hoặc không) ở: hai chỗ sát trên và sát dưới vạch
        # trong làn 1, một chỗ rung qua lại ngay trên vạch ở làn 2, một chỗ ở đầu làn 3, và một khung độ tin cao
        # rung qua lại trên vạch ở làn 4.
        rng = random.Random(7)
        frames = []
        for _ in range(600):
            boxes = []
            for x, y, jitter, conf in ((40, 228, 2, 0.4), (46, 252, 2, 0.35), (120, 240, 3, 0.5), (200, 60, 2, 0.3),
                                       (280, 240, 3, 0.9)):
                if rng.random() < 0.5:
                    boxes.append((x + rng.randint(-jitter, jitter), y + rng.randint(-jitter, jitter), "R", conf))
            frames.append(boxes)
        self.assertEqual(items(frames), [])
        self.assertGreater(len(items(frames, "v1")), 0)  # v1: khung rung qua vạch là "qua vạch"

    def test_box_that_only_shrinks_towards_the_lane_end_is_not_a_fruit(self):
        # Khung sai nằm giữa hạt và cuối làn (thấy trên IMG_5965): mép dưới đứng yên, mép trên co dần, nên tâm
        # của nó "đi" qua vạch. Phải cả hai mép cùng tiến mới là hạt đi xuôi làn.
        ai = ScriptAI()
        pipeline = FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5), ai)
        ai.classify = lambda crops: [np.array(VOTES["R"], float) for _ in crops]
        events = []
        for k in range(12):
            top = 170 + 12 * k  # tâm đi từ 225 tới 291, vạch ở 240
            ai.detect = lambda frame, top=top: [((30.0, float(top), 50.0, 280.0), 0.6)]
            events += pipeline.process(ai.image, draw=False, when=k / 30)[1]
        self.assertEqual(events, [])


class PredictedCrossingTests(unittest.TestCase):
    def test_fruit_that_vanishes_right_before_the_gate_gets_its_item_at_the_predicted_crossing(self):
        frames = scene(path(40, steps(30, 20, 11)), length=40)  # thấy lần cuối ở y = 230, cách vạch 10 px
        events, pipeline = play(frames)
        self.assertEqual([(e["frame"], e["observations"], e["predicted"]) for e in events], [(11, 11, True)])
        self.assertEqual(pipeline.predicted_items, 1)
        self.assertEqual(items(frames, track_coast_seconds=0), [])  # tắt được bằng cấu hình

    def test_prediction_is_bounded_and_expiry_never_issues_an_item(self):
        # Khuất khi còn cách vạch 0,15 giây đường (quá track_coast_seconds = 0,1): không có lệnh, kể cả khi vết hết hạn.
        self.assertEqual(items(scene(path(40, steps(30, 20, 7)), length=60)), [])
        # Khuất giữa làn, rất xa vạch.
        self.assertEqual(items(scene(path(40, steps(30, 20, 4)), length=60)), [])
        # Hạt chậm dần rồi đứng lại ngay trước vạch và detector sót một khung: chưa qua vạch, chưa có lệnh.
        slowing = scene(path(40, [30, 70, 110, 150, 185, 210, 225, 232, 235, 236, None, 236, 236]), length=30)
        self.assertEqual(items(slowing), [])

    def test_prediction_needs_two_clear_steps(self):
        # Chỉ thấy hai lần (một bước) rồi khuất sát vạch: có thể là hai khung sai nhấp nháy, không phát lệnh.
        self.assertEqual(items(scene(path(40, [150, 230]), length=20)), [])

    def test_fruit_flying_sideways_out_of_its_lane_is_not_predicted(self):
        # Hạt bay chéo từ làn 1 sang phải 50 px mỗi khung rồi khuất sát vạch: tới vạch nó không còn ở làn 1.
        flying = scene(path(0, [(20 + 50 * k, 150 + 20 * k) for k in range(5)]), length=20)
        self.assertEqual(items(flying, lanes=TWO_LANES), [])
        straight = scene(path(0, [(100, 150 + 20 * k) for k in range(5)]), length=20)
        self.assertEqual([(lane, route) for _, lane, route, _ in items(straight, lanes=TWO_LANES)], [(1, "R")])


class TrackerChoiceTests(unittest.TestCase):
    def test_setting_selects_the_tracker_and_v2_is_the_default(self):
        ai = ScriptAI()
        self.assertEqual(config.DEFAULTS["tracker"], "v2")
        self.assertIsInstance(FramePipeline(dict(config.DEFAULTS), ai).tracker, GateTracker)
        self.assertIsInstance(FramePipeline(dict(config.DEFAULTS, tracker="v1"), ai).tracker, LaneTracker)
        # Cấu hình cũ chưa có khóa tracker vẫn chạy: dùng mặc định.
        old = {key: value for key, value in config.DEFAULTS.items() if not key.startswith("track")}
        self.assertIsInstance(FramePipeline(old, ai).tracker, GateTracker)

    def test_event_keys_are_the_ones_the_app_relies_on(self):
        for tracker in ("v1", "v2"):
            (event,), _ = play(scene(path(40, steps(30, 20, 14))), tracker)
            for key in ("seq", "track_id", "lane", "route", "color", "confidence", "probabilities", "captured",
                        "observations", "bbox"):
                self.assertIn(key, event, tracker)
            self.assertEqual((event["lane"], event["route"], event["color"], event["predicted"]), (1, "R", "red", False))

    def test_direction_up_mirrors_the_rules(self):
        frames = scene(path(40, steps(450, -20, 14)))
        self.assertEqual(items(frames, direction="up"), [(11, 1, "R", 12)])
        self.assertEqual(items(scene(path(40, steps(220, -20, 8))), direction="up"), [])  # sinh ra sau vạch

    def test_tuning_keys_are_read_from_settings(self):
        tracker = GateTracker(dict(config.DEFAULTS, track_max_speed=3.0, track_gap_seconds=0.5))
        self.assertEqual((tracker.max_speed, tracker.gap_seconds), (3.0, 0.5))
        # Trần tốc độ thấp hơn tốc độ thật của hạt thì hạt nhanh lại bị rơi vết, như dự kiến.
        self.assertEqual(items(scene(path(40, steps(30, 80, 6))), track_max_speed=3.0), [])


if __name__ == "__main__":
    unittest.main()
