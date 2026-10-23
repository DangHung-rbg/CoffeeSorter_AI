"""Tracker v2: từng quy tắc được ghim bằng một test, và các tình huống đã làm lệch số lệnh trên băng tải demo.

Phần đầu dùng khung hạt giả có kích thước tuỳ ý (khung dài ra, khung sai bám theo hạt, khung yếu). Phần cuối chạy
lại khung hạt thật của detector trên hai clip tư thế demo, cắt quanh từng hạt đã từng bị đếm sai
(tests/fixtures/demo_fruit.json; không cần video hay model).
Ảnh 320x480, vạch ở y = 240, 30 khung mỗi giây nếu không nói khác. Ở cỡ ảnh này: bán kính đứng yên 5,76 px, sai số
vị trí 9,6 px, quãng tối thiểu 14,4 px, hạt nhanh nhất 160 px mỗi khung hình.
"""

import json
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import config
from domain import FrameClock, GateTracker, shared
from pipeline import FramePipeline
from test_tracker import H, TWO_LANES, VOTES, W, items, path, play, scene, steps


# Các cảnh tổng hợp trong tệp này đặt quả theo 4 cột đều nhau và không vẽ vùng làn: chúng được viết khi app còn chia
# ảnh không có vùng làn thành 4 cột. Logic theo vết và chấm điểm không phụ thuộc số cột, nên tệp này giữ 4 cột. Máy
# thật có 3 làn (config.NUM_LANES = 3) được kiểm ở test_app.ThreeLaneTests.
_NUM_LANES = config.NUM_LANES


def setUpModule():
    config.NUM_LANES = 4


def tearDownModule():
    config.NUM_LANES = _NUM_LANES


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "demo_fruit.json"


class BoxAI:
    """AI giả với khung tuỳ ý: mỗi khung hình là một danh sách (x1, y1, x2, y2, độ tin, nhóm)."""

    def __init__(self, height=H, width=W):
        self.image = np.zeros((height, width, 3), np.uint16)
        self.image[..., 0] = np.arange(width)[None, :]
        self.image[..., 1] = np.arange(height)[:, None]
        self.boxes = []

    def detect(self, frame):
        return [((float(x1), float(y1), float(x2), float(y2)), conf) for x1, y1, x2, y2, conf, _ in self.boxes]

    def classify(self, crops):
        corners = {(max(0, int(x1)), max(0, int(y1))): vote for x1, y1, _, _, _, vote in self.boxes}
        return [np.array(VOTES[corners[(int(c[0, 0, 0]), int(c[0, 0, 1]))]], float) for c in crops]


def box(y, length=20, x=40, width=20, conf=0.9, vote="R"):
    """Khung có tâm (x, y), dài `length` dọc làn."""
    return (x - width / 2, y - length / 2, x + width / 2, y + length / 2, conf, vote)


def span(top, bottom, x=40, width=20, conf=0.9, vote="R"):
    """Khung từ y = top tới y = bottom."""
    return (x - width / 2, top, x + width / 2, bottom, conf, vote)


def run(frames, times=None, indices=None, tracker="v2", **settings):
    """Chạy các khung hình (mỗi khung là danh sách khung hạt) qua FramePipeline; trả về (lệnh, đường xử lý)."""
    ai = BoxAI()
    pipeline = FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5, tracker=tracker, **settings), ai)
    events = []
    for k, boxes in enumerate(frames):
        ai.boxes = boxes
        when = k / 30 if times is None else times[k]
        index = None if indices is None else indices[k]
        _, found = pipeline.process(ai.image, draw=False, when=when, index=index)
        events += [dict(event, frame=k) for event in found]
    return events, pipeline


def summary(events):
    return [(e["frame"], e["lane"], e["route"]) for e in events]


def fruit(first, step, count, start=0, **kwargs):
    """Một hạt chạy đều: {số khung: khung hạt}."""
    return {start + k: box(first + step * k, **kwargs) for k in range(count)}


def merge(*tracks, length=None):
    length = length or max(max(t) for t in tracks) + 1
    return [[t[k] for t in tracks if k in t] for k in range(length)]


class OneFruitSeveralBoxesTests(unittest.TestCase):
    """Detector vẽ thêm khung quanh hạt: vẫn chỉ một lệnh cho một hạt."""

    def test_weak_box_between_a_fruit_and_the_lane_end_does_not_get_its_own_item(self):
        # Hạt 20 px mỗi khung. Từ khung 6, một khung yếu, dài, phiếu "D", nối từ mép trước của hạt xuống cuối làn
        # (thấy ở làn 3 của băng tải demo). Tâm của khung đó qua vạch trước hạt ba khung hình.
        real = fruit(30, 20, 16)
        bridge = {k: span(30 + 20 * k + 6, 30 + 20 * k + 90, conf=0.3, vote="D") for k in range(6, 12)}
        events, _ = run(merge(real, bridge))
        self.assertEqual([(e["lane"], e["route"]) for e in events], [(1, "R")])
        # Lệnh mang phiếu của hạt và không phát trước khi mép trước của hạt chạm vạch (khung 10: tâm 230, mép 240).
        self.assertGreaterEqual(events[0]["frame"], 10)
        self.assertLessEqual(events[0]["frame"], 11)
        self.assertGreaterEqual(events[0]["observations"], 10)

    def test_second_box_trailing_a_fruit_is_not_a_second_fruit(self):
        # Khung sai độ tin cao bám ngay sau hạt (chồng lên đuôi hạt 5 px) suốt 4 khung quanh vạch, rồi còn lại một
        # mình thêm hai khung nữa sau khi hạt đã đi: không có lệnh thứ hai, kể cả lệnh dự đoán.
        real = fruit(30, 20, 13)
        ghost = {k: box(30 + 20 * k - 15, conf=0.7, vote="U") for k in range(7, 12)}
        events, pipeline = run(merge(real, ghost, length=30))
        self.assertEqual(summary(events), [(11, 1, "R")])
        self.assertEqual(pipeline.predicted_items, 0)

    def test_weak_box_trailing_the_fruit_before_the_gate_gives_no_predicted_second_item(self):
        # Khung yếu bám sau hạt 25 px trong ba khung trước vạch rồi biến mất sát vạch.
        real = fruit(30, 20, 14)
        ghost = {k: box(30 + 20 * k - 25, length=40, conf=0.3) for k in range(8, 11)}
        events, _ = run(merge(real, ghost, length=30))
        self.assertEqual(summary(events), [(11, 1, "R")])

    def test_duplicate_box_on_a_fruit_for_many_frames_is_one_fruit(self):
        # Hai khung trên cùng một hạt (khung thứ hai lệch 6 px) trong sáu khung hình quanh vạch.
        real = fruit(30, 20, 15)
        double = {k: box(30 + 20 * k + 6, conf=0.7) for k in range(8, 14)}
        self.assertEqual(len(run(merge(real, double))[0]), 1)

    def test_track_that_jumps_onto_a_fruit_after_its_item_is_absorbed(self):
        # Hạt đã có lệnh ở khung 11. Một vết khác (sinh ra từ khung sai ở xa phía sau, đã có hai bước của riêng nó)
        # ở khung 12 nhận đúng khung của hạt, còn vết của hạt nhận một khung dài trùm lên chỗ đó: vẫn một lệnh.
        # (Trên băng tải demo chuyện này làm hạt R052 có hai lệnh; xem DemoPoseRegressionTests.)
        real = {k: box(30 + 20 * k) for k in range(12)}
        other = {k: box(100 + 20 * (k - 8), x=44, conf=0.7) for k in range(8, 12)}  # 100, 120, 140, 160
        frames = merge(real, other)
        frames.append([span(250, 330), box(270, x=44, conf=0.7)])  # khung 12
        frames.append([box(290)])
        frames.append([box(310)])
        self.assertEqual(len(run(frames)[0]), 1)

    def test_two_real_fruit_nose_to_tail_are_two_items(self):
        # Hai hạt thật chạm đuôi nhau (khung 20 px, tâm cách 20 px), hạt sau vào hình muộn hơn ba khung nên được
        # thấy lần đầu khi đã chạm hạt trước. Nó được thấy rõ, tách khỏi hạt trước, đủ lâu: hai lệnh.
        front = fruit(30, 10, 30)
        back = fruit(10, 10, 30, start=0)
        frames = merge(front, {k: v for k, v in back.items() if k >= 3})
        events, _ = run(frames)
        self.assertEqual([(e["lane"], e["route"]) for e in events], [(1, "R"), (1, "R")])
        self.assertEqual(events[1]["frame"] - events[0]["frame"], 2)
        # Cùng lúc vào hình thì dĩ nhiên là hai hạt.
        self.assertEqual(len(run(merge(front, back))[0]), 2)

    def test_shared_means_real_overlap_not_touching(self):
        a = (0, 0, 20, 40)
        self.assertTrue(shared(a, (0, 39, 20, 79), 0))  # chạm 1 px: "chạm nhau"
        self.assertFalse(shared(a, (0, 39, 20, 79), 1 / 3))  # nhưng không phải "cùng một chỗ"
        self.assertTrue(shared(a, (0, 25, 20, 65), 1 / 3))
        self.assertFalse(shared(a, (15, 0, 35, 40), 1 / 3))  # nằm cạnh nhau: chỉ chồng một phần tư bề ngang
        self.assertTrue(shared(a, (0, 45, 20, 85), 0, slack=6))  # hở 5 px, cho hở tối đa 6 px


class BoxShapeTests(unittest.TestCase):
    """Khung của detector đổi hình dạng: vết vẫn đi theo hạt."""

    def test_box_that_grows_into_the_lane_end_keeps_the_track_and_the_crossing_time(self):
        # Hạt 10 px mỗi khung (khung dài 30). Từ khung 18, khung của nó dính vào đầu chặn cuối làn: mép sau vẫn đi
        # đúng nhịp, mép trước nhảy xuống y = 330, nên tâm khung nhảy 55 px, quá tầm của vết (2,5 x 10 + 9,6).
        frames = [[box(40 + 10 * k, length=30)] for k in range(18)]
        frames += [[span(40 + 10 * k - 15, 330)] for k in range(18, 26)]
        events, pipeline = run(frames)
        # Tâm thật của hạt qua vạch ở khung 20; tracker cũ không phát lệnh nào (vết bỏ hạt, vết mới sinh sau vạch).
        self.assertEqual(summary(events), [(20, 1, "R")])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_weak_box_that_grows_into_the_lane_end_is_followed_by_its_trailing_edge(self):
        # Như trên nhưng khung dính cuối làn là khung YẾU (độ tin 0,4; thấy ở làn 1 demo, hạt G023): lượt ghép thứ hai
        # không cứu khung yếu và hai khung chồng nhau quá ít (IoU 0,15), nên chỉ có mép sau đi đúng nhịp giữ được vết.
        frames = [[box(40 + 10 * k, length=30)] for k in range(18)]
        frames += [[span(40 + 10 * k - 15, 330, conf=0.4)] for k in range(18, 26)]
        events, pipeline = run(frames)
        self.assertEqual(summary(events), [(20, 1, "R")])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_streak_drawn_backwards_is_followed_by_its_leading_edge(self):
        # Hạt 20 px mỗi khung, sinh ra ngay trên vạch. Ở khung 2 detector vẽ một vệt mờ kéo dài 50 px về phía sau:
        # mép trước đi đúng nhịp (hạt đã qua vạch: tâm thật 245), tâm của khung detector lại lùi về 220. Lệnh phát
        # ngay ở khung đó theo khung ước lượng, không chờ khung sau.
        events, pipeline = run([[box(205)], [box(225)], [span(185, 255)], [box(265)], [box(285)]])
        self.assertEqual(summary(events), [(2, 1, "R")])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_one_box_drawn_longer_backwards_does_not_slow_the_track(self):
        # Một khung bị vẽ dài ra về phía sau (mép sau lùi 17 px) rồi khung kế dính vào cuối làn (thấy ở làn 2 demo):
        # trước đây tốc độ đo được tụt một nửa và khung kế nằm ngoài tầm.
        frames = [[box(60 + 20 * k, length=30)] for k in range(8)]  # tới y = 200
        frames.append([span(220 - 15 - 17, 220 + 15 + 4)])  # khung 8
        frames.append([span(240 - 15, 240 + 15 + 90)])  # khung 9: tâm thật ở vạch
        frames.append([span(260 - 15, 260 + 15 + 70)])
        events, pipeline = run(frames)
        self.assertEqual(summary(events), [(9, 1, "R")])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_blurred_box_whose_length_changes_every_frame_still_counts_steps(self):
        # Vệt mờ: mỗi khung hình chỉ một mép đi đúng nhịp, mép kia co giãn. Vẫn là một hạt, một lệnh.
        tops = [40, 60, 70, 100, 110, 140, 150, 180, 190, 220, 230, 260]
        bottoms = [80, 90, 120, 130, 160, 170, 200, 210, 240, 250, 280, 290]
        events, _ = run([[span(a, b)] for a, b in zip(tops, bottoms)])
        self.assertEqual(len(events), 1)

    def test_shrinking_box_with_a_fixed_edge_is_still_not_a_fruit(self):
        # Mép dưới đứng yên, mép trên co dần với nhiều tốc độ: tâm "đi" qua vạch nhưng không có bước rõ ràng nào.
        for step in (6, 12, 24, 40):
            frames = [[span(120 + step * k, 300, conf=0.7)] for k in range(8) if 120 + step * k < 290]
            self.assertEqual(run(frames)[0], [], step)


class ReachTests(unittest.TestCase):
    def test_fruit_faster_than_six_frame_heights_per_second(self):
        # 120 px mỗi khung = 7,5 chiều cao ảnh mỗi giây (đã đo tới 9,4 trên băng tải demo); trần cũ là 6.
        self.assertEqual(config.DEFAULTS["track_max_speed"], 10.0)
        self.assertEqual(summary(run([[box(30 + 120 * k, length=60)] for k in range(4)])[0]), [(2, 1, "R")])
        self.assertEqual(run([[box(30 + 120 * k, length=60)] for k in range(4)], track_max_speed=6.0)[0], [])

    def test_slow_track_does_not_take_a_box_far_ahead(self):
        # Tầm của vết là 2,5 x tốc độ của chính nó (sàn 8 px mỗi khung) cộng sai số 9,6 px, không phải tốc độ tối đa.
        # Vết mới có một bước 6 px: khung hiện ra cách 44 px phía trước là vật khác.
        _, pipeline = run([[box(100)], [box(106)], [box(150)]])
        self.assertEqual(pipeline.tracker.next_id, 3)
        # Hạt bò 6 px mỗi khung đã theo lâu; một khung YẾU hiện ra cách 60 px phía trước ở khung mà hạt không được
        # thấy: không phải nó, hạt thấy lại ở khung sau vẫn là vết cũ. (Khung MẠNH không ai nhận ở phía trước một
        # vết đã có hai bước thì thuộc lượt ghép thứ hai, xem test_strong_box_that_nobody_claims...)
        frames = [[box(100 + 6 * k)] for k in range(8)] + [[box(100 + 6 * 7 + 60, conf=0.4)]] + [[box(100 + 6 * 9)]]
        _, pipeline = run(frames)
        self.assertEqual(pipeline.tracker.next_id, 3)
        self.assertEqual({t.hits: t.position for t in pipeline.tracker.tracks.values()}, {9: 154.0, 1: 202.0})

    def test_top_speed_caps_the_reach_of_a_fast_track(self):
        # Vết 100 px mỗi khung: 2,5 x tốc độ là 250 px, nhưng không hạt nào đi quá 160 px mỗi khung (track_max_speed).
        _, pipeline = run([[box(30, length=60)], [box(130, length=60)], [box(330, length=60)]])
        self.assertEqual(pipeline.tracker.next_id, 3)
        _, pipeline = run([[box(30, length=60)], [box(130, length=60)], [box(290, length=60)]])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_small_backward_jitter_is_still_the_same_track(self):
        # Khung rung lùi 8 px (cho phép 9,6); khung ngắn nên hai khung gần như không chồng nhau (IoU 0,11).
        _, pipeline = run([[box(100, length=10)], [box(120, length=10)], [box(140, length=10)], [box(132, length=10)]])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_floor_speed_lets_a_stopped_fruit_start_again(self):
        # Hạt đứng lại ba khung (chưa đủ lâu để thành vết đứng yên) rồi đi tiếp 7 px mỗi khung: vẫn một vết.
        ys = steps(100, 20, 4) + [160, 160, 160] + [167 + 7 * k for k in range(14)]
        events, pipeline = run([[box(y)] for y in ys])
        self.assertEqual(pipeline.tracker.next_id, 2)
        self.assertEqual(len(events), 1)
        # Vết gần như đứng lại (tốc độ đo được còn 2 px mỗi khung) rồi nhích 16 px: trong tầm nhờ sàn 8 px mỗi khung
        # (8 + 9,6); chỉ theo 2,5 x tốc độ của nó thì tầm là 5 + 9,6.
        _, pipeline = run([[box(100)], [box(107)], [box(108)], [box(108)], [box(124)]])
        self.assertEqual(pipeline.tracker.next_id, 2)

    def test_lateral_limit(self):
        # Khung kế nằm lệch ngang 45 px (giới hạn 38,4): không phải hạt này.
        _, pipeline = run([[box(100)], [box(120)], [box(140)], [box(160, x=85)]])
        self.assertEqual(pipeline.tracker.next_id, 3)

    def test_backward_step_beyond_the_tolerance_is_a_new_track_unless_boxes_overlap(self):
        _, far = run([[box(100)], [box(120)], [box(140)], [box(110)]])  # lùi 30 px, không chồng khung
        self.assertEqual(far.tracker.next_id, 3)
        _, near = run([[box(100, length=60)], [box(120, length=60)], [box(140, length=60)], [box(125, length=60)]])
        self.assertEqual(near.tracker.next_id, 2)  # lùi 15 px nhưng khung chồng 0,6: cùng một hạt

    def test_tracks_expire_after_the_gap_and_never_issue_then(self):
        frames = [[box(100)], [box(120)], [box(140)]] + [[] for _ in range(9)]
        events, pipeline = run(frames)
        self.assertEqual((events, len(pipeline.tracker.tracks)), ([], 0))
        _, kept = run(frames[:9])  # 6 khung trống = 0,2 giây: vết còn
        self.assertEqual(len(kept.tracker.tracks), 1)

    def test_strong_box_that_nobody_claims_ahead_of_a_lost_track_is_its_fruit(self):
        # Khung hình lúc qua vạch bị bỏ và hạt tăng tốc: bước 150 px, quá tầm của vết (2,5 x 2 x 20 + 9,6).
        times = [k / 30 for k in range(6)] + [7 / 30, 8 / 30]
        ys = steps(60, 20, 6) + [310, 340]  # thấy lần cuối ở y = 160, cách vạch 0,13 giây đường: không dự đoán
        events, pipeline = run([[box(y)] for y in ys], times=times)
        self.assertEqual([(e["frame"], e["predicted"]) for e in events], [(6, False)])
        self.assertEqual(pipeline.tracker.next_id, 2)
        # Khung yếu thì không: một khung sai mờ ở xa không kéo vết đi và không thành lệnh.
        weak, pipeline = run([[box(y)] for y in ys[:6]] + [[box(310, conf=0.4)], []], times=times)
        self.assertEqual(weak, [])
        self.assertEqual(pipeline.tracker.next_id, 3)


class UnconfirmedTrackTests(unittest.TestCase):
    def test_fruit_seen_on_every_second_or_third_frame_gets_its_item(self):
        for gap in (2, 3):
            for step in (8, 15, 25, 40):
                frames = [[box(30 + step * k)] if k % gap == 0 else [] for k in range(60) if 30 + step * k < 470]
                self.assertEqual(len(run(frames)[0]), 1, (gap, step))

    def test_three_weak_sightings_on_one_line_are_one_fruit_even_with_frames_missing(self):
        # Hạt mờ ở làn tối: thấy ở khung 0, sót hai khung, thấy ở khung 3 và 4 (50 px mỗi khung), không thấy nữa.
        frames = [[box(60, length=90, conf=0.3)], [], [], [box(210, length=90, conf=0.5)],
                  [box(260, length=90, conf=0.4)], [], []]
        events, _ = run(frames)
        self.assertEqual([(e["frame"], e["observations"]) for e in events], [(4, 3)])
        # Lần thấy đầu không nằm trên đường đó (lệch 60 px) thì không tính.
        frames[0] = [box(120, length=90, conf=0.3)]
        self.assertEqual(run(frames)[0], [])

    def test_once_seen_track_that_missed_a_frame_takes_only_its_own_spot_or_a_strong_box_straight_ahead(self):
        _, weak = run([[box(100)], [], [box(160, conf=0.4)]])
        self.assertEqual(weak.tracker.next_id, 3)  # khung yếu phía trước: vết mới
        _, aside = run([[box(100)], [], [box(160, x=55)]])
        self.assertEqual(aside.tracker.next_id, 3)  # lệch ngang 15 px: không thẳng phía trước
        _, same = run([[box(100)], [], [box(103, conf=0.4)]])
        self.assertEqual(same.tracker.next_id, 2)  # đúng chỗ cũ: chỗ hay nhấp nháy
        _, ahead = run([[box(100)], [], [box(160)]])
        self.assertEqual(ahead.tracker.next_id, 2)
        self.assertTrue(next(iter(ahead.tracker.tracks.values())).loose)

    def test_step_across_missed_frames_must_be_confirmed_on_the_same_line(self):
        # Bước nối qua khung sót cho tốc độ 30 px mỗi khung; lần thấy kế lệch 40 px khỏi đường đó: không nối, không lệnh.
        frames = [[box(150)], [], [box(210)], [box(280)], [box(300)]]
        events, pipeline = run(frames)
        self.assertEqual(events, [])
        self.assertGreater(pipeline.tracker.next_id, 2)

    def test_stale_track_with_one_step_does_not_take_a_box_much_nearer_than_its_prediction(self):
        # Vết sinh từ một khung sai dài (hai lần thấy, một bước, 50 px mỗi khung), khuất 5 khung, rồi một khung mạnh
        # hiện ra chỉ cách 110 px (dự đoán: 300 px). Trước đây nó nhận khung đó và phát lệnh ngay.
        frames = [[box(60, length=120, conf=0.32)], [box(110, length=120, conf=0.32)], [], [], [], [], [],
                  [box(250)], [box(270)]]
        events, pipeline = run(frames)
        self.assertEqual(events, [])
        self.assertEqual(pipeline.tracker.next_id, 3)

    def test_stale_track_that_takes_a_fruits_box_does_not_add_an_item(self):
        # Một vết cũ mới có một bước (sinh từ khung sai dài nằm cạnh hạt) không làm hạt có thêm lệnh.
        real = fruit(30, 20, 14)
        stale = {4: box(40, length=70, x=46, conf=0.32), 5: box(76, length=70, x=46, conf=0.32)}
        frames = merge(real, stale)
        events, _ = run(frames)
        self.assertEqual(len(events), 1)

    def test_weak_box_does_not_revive_a_track_lost_three_frames_ago(self):
        # Vết của hạt mất khung giữa làn; sau ba khung trống, một khung yếu hiện đúng chỗ dự đoán: vết cũ không nhận
        # nó (không sống lại nhờ một khung mờ), khung mạnh thì nhận.
        frames = [[box(30 + 10 * k)] for k in range(8)] + [[], [], [], [box(140, conf=0.3)], [], []]
        events, pipeline = run(frames)
        self.assertEqual(events, [])
        self.assertEqual(pipeline.tracker.tracks[1].hits, 8)
        frames[11] = [box(140)]
        self.assertEqual(run(frames)[1].tracker.tracks[1].hits, 9)

    def test_two_flickering_sites_never_give_an_item(self):
        # Hai chỗ khung sai, trên và dưới vạch, thẳng hàng, nhấp nháy đủ mọi kiểu trong 60 giây.
        import random

        for seed in range(4):
            rng = random.Random(seed)
            conf = (0.9, 0.4)[seed % 2]
            frames = []
            for _ in range(1800):
                boxes = []
                if rng.random() < 0.4:
                    boxes.append(box(200 + rng.randint(-2, 2), x=40 + rng.randint(-2, 2), conf=conf))
                if rng.random() < 0.4:
                    boxes.append(box(262 + rng.randint(-2, 2), x=40 + rng.randint(-2, 2), conf=conf))
                frames.append(boxes)
            self.assertEqual(run(frames)[0], [], seed)


class ParkedTrackTests(unittest.TestCase):
    def test_box_that_stays_put_becomes_parked_and_keeps_only_boxes_at_its_spot(self):
        still = [[box(250 + k % 2, conf=0.4)] for k in range(20)]
        _, pipeline = run(still)
        (track,) = pipeline.tracker.tracks.values()
        self.assertTrue(track.parked)  # 0,5 giây trong bán kính 5,76 px
        _, early = run(still[:14])
        self.assertFalse(next(iter(early.tracker.tracks.values())).parked)
        _, moved = run(still + [[box(262, conf=0.4)]])  # 12 px khỏi chỗ đứng: không phải nó
        self.assertEqual(moved.tracker.next_id, 3)
        self.assertEqual(moved.tracker.tracks[1].position, track.position)

    def test_parked_track_is_remembered_for_two_seconds_and_never_issues(self):
        still = [[box(236 + k % 2, conf=0.9)] for k in range(20)]
        _, kept = run(still + [[] for _ in range(45)] + [[box(236)]])  # khuất 1,5 giây rồi hiện lại
        self.assertEqual(kept.tracker.next_id, 2)
        _, gone = run(still + [[] for _ in range(70)] + [[box(236)]])  # khuất 2,3 giây: vết mới
        self.assertEqual(gone.tracker.next_id, 3)
        # Chỗ đứng yên nằm sát trên vạch rồi "trượt" qua vạch từng chút: không bao giờ là lệnh của vết đứng yên.
        events, _ = run(still + [[box(238 + k, conf=0.9)] for k in range(1, 6)])
        self.assertEqual(events, [])

    def test_fruit_passing_over_a_parked_false_box_keeps_its_box(self):
        # Khung sai cố định nằm ngay dưới vạch. Hạt nhanh (40 px mỗi khung) rơi đúng chỗ đó ở khung qua vạch và
        # detector chỉ trả một khung: hạt giữ khung và có lệnh với phiếu của chính nó.
        still = {k: box(250, conf=0.4, vote="D") for k in range(30)}
        real = {k: box(90 + 40 * (k - 30), length=40) for k in range(30, 36)}  # 90 ... 250 (khung 34), 290
        frames = merge(still, real)
        events, _ = run(frames)
        self.assertEqual([(e["frame"], e["route"], e["observations"]) for e in events], [(34, "R", 5)])

    def test_new_or_unconfirmed_track_cannot_hop_onto_a_parked_spot(self):
        # Ba chỗ khung sai đứng yên thẳng hàng; một khung nhấp nháy mới hiện ở chỗ thứ nhất không được "đi" sang
        # chỗ thứ hai rồi thứ ba. Vết đứng yên nhường khung cho hạt đang chạy, nên phải có luật này: vết chưa có
        # hai bước rõ ràng không được lấy khung ở chỗ một vết đứng yên (thiếu nó, clip thử nhỏ có lệnh ma ở làn 4).
        sites = [150, 215, 280]
        frames = [[box(y, conf=0.5) for y in sites] for _ in range(20)]
        frames += [[box(150, length=44, conf=0.9), box(215, conf=0.5), box(280, conf=0.5)]]  # khung khác cỡ ở chỗ 1
        frames += [[box(215, conf=0.9), box(280, conf=0.5)]]
        frames += [[box(280, conf=0.9)]]
        frames += [[box(y, conf=0.5) for y in sites] for _ in range(5)]
        self.assertEqual(run(frames)[0], [])


class RollBackTests(unittest.TestCase):
    def test_fruit_that_rolls_back_above_the_gate_rests_and_rolls_down_again_is_counted_once(self):
        down = steps(30, 20, 12)  # lệnh ở khung 11 (y = 250)
        for rest in (20, 45):
            ys = down + [230, 205, 190] + [190 + j % 2 for j in range(rest)] + steps(205, 20, 6)
            self.assertEqual(len(run([[box(y, length=40)] for y in ys])[0]), 1, rest)

    def test_fruit_that_rolls_back_and_is_hidden_for_a_third_of_a_second_is_counted_once(self):
        ys = steps(30, 20, 12) + [230, 205, 190] + [None] * 10 + steps(195, 20, 6)
        events, _ = run([[box(y, length=40)] if y is not None else [] for y in ys])
        self.assertEqual(len(events), 1)

    def test_object_swaying_across_the_gate_is_counted_once(self):
        # Không có hạt nào chạy: một khung (hạt kẹt, khung sai) lắc chậm qua lại trên vạch vì hình rung, ±16 px, hai
        # giây một lượt, suốt một phút. Mỗi lượt lắc xuống trước đây thành một lệnh mới (29 lệnh); nay nhiều nhất một.
        import math

        for amplitude, hz in ((16, 0.5), (30, 0.2), (40, 1.0)):
            frames = [[box(230 + amplitude * math.sin(2 * math.pi * hz * k / 30))] for k in range(1800)]
            self.assertLessEqual(len(run(frames)[0]), 1, (amplitude, hz))

    def test_remembered_place_does_not_swallow_the_next_fruit(self):
        # Hạt A có lệnh rồi khuất khi đang chạy xuôi làn. Một giây sau hạt B đi qua đúng chỗ đó: B có lệnh của nó.
        first = fruit(30, 20, 13)
        second = fruit(30, 20, 16, start=40)
        self.assertEqual(len(run(merge(first, second))[0]), 2)


class PredictionRuleTests(unittest.TestCase):
    def test_prediction_only_within_two_processed_frames(self):
        # Hạt khuất khi còn cách vạch 0,09 giây đường, nhưng app chỉ xử lý khung kế sau 0,03 giây một lần: tới lúc
        # nó "qua vạch" theo dự đoán đã là khung xử lý thứ ba không thấy hạt.
        ys = [30, 42, 54, 66, 78, 90, 102, 114, 126, 138, 150, 162, 174, 186, 198, 210]
        events, _ = run([[box(y)] for y in ys] + [[] for _ in range(8)])
        self.assertEqual(events, [])  # cách vạch 30 px, 12 px mỗi khung: 2,5 khung = 0,083 giây, tới hạn ở khung thứ ba
        ys.append(222)
        events, _ = run([[box(y)] for y in ys] + [[] for _ in range(8)])
        self.assertEqual([(e["frame"], e["predicted"]) for e in events], [(18, True)])

    def test_prediction_only_within_coast_seconds_of_the_gate(self):
        ys = steps(30, 20, 9)  # thấy lần cuối ở y = 190: cách vạch 50 px = 0,083 giây đường
        base = [[box(y)] for y in ys] + [[] for _ in range(8)]
        self.assertEqual(len(run(base)[0]), 0)  # tới hạn ở khung thứ ba không thấy hạt
        self.assertEqual(len(run(base, track_coast_seconds=0.05)[0]), 0)
        times = [k / 30 for k in range(9)] + [(8 + 3 * j) / 30 for j in range(1, 9)]  # app chậm: 0,1 giây mỗi khung
        self.assertEqual([e["predicted"] for e in run(base, times=times)[0]], [True])
        self.assertEqual(len(run(base, times=times, track_coast_seconds=0.05)[0]), 0)

    def test_parked_or_slowing_fruit_is_not_predicted(self):
        ys = steps(30, 20, 10) + [228 + k % 2 for k in range(20)]  # dừng ngay trước vạch 0,67 giây rồi khuất
        self.assertEqual(run([[box(y)] for y in ys] + [[] for _ in range(10)])[0], [])

    def test_prediction_checks_the_lane_at_the_gate(self):
        # Hạt bay chéo 30 px mỗi khung về phía vách giữa hai làn: tới vạch nó đã sang làn 2.
        flying = [[box(150 + 20 * k, x=40 + 30 * k)] for k in range(4)] + [[] for _ in range(6)]
        self.assertEqual(run(flying, lanes=TWO_LANES)[0], [])
        straight = [[box(150 + 20 * k, x=100)] for k in range(4)] + [[] for _ in range(6)]
        self.assertEqual([e["lane"] for e in run(straight, lanes=TWO_LANES)[0]], [1])

    def test_no_predicted_item_while_another_track_of_the_same_fruit_sees_it_above_the_gate(self):
        # Vết của hạt mất khung sát vạch vì khung của nó thành khung yếu, dài (bị từ chối); một vết mới mọc ngay
        # trên hạt. Hạt còn ở trên vạch và đang được thấy: chờ nó qua vạch, một lệnh, không phải lệnh dự đoán sớm.
        frames = [[box(30 + 20 * k)] for k in range(10)]  # tới y = 210
        frames += [[span(190, 232, conf=0.3)], [span(194, 236, conf=0.3)], [span(198, 240, conf=0.3)],
                   [box(262)], [box(282)]]
        events, _ = run(frames)
        self.assertEqual(len(events), 1)
        self.assertGreaterEqual(events[0]["frame"], 13)

    def test_stall_longer_than_the_gap_still_issues_for_a_fruit_that_was_at_the_gate(self):
        # App đứng 0,4 giây đúng lúc hạt (cách vạch 10 px) rời làn: khung kế không còn hạt, lệnh phát theo dự đoán.
        times = [k / 30 for k in range(11)] + [10 / 30 + 0.4, 10 / 30 + 0.433]
        events, _ = run([[box(y)] for y in steps(30, 20, 11)] + [[], []], times=times)
        self.assertEqual([(e["frame"], e["predicted"]) for e in events], [(11, True)])


class OrderTests(unittest.TestCase):
    def test_items_of_one_frame_are_sorted_by_lane_then_front_fruit_first(self):
        # Hạt làn 3 và hai hạt làn 1 cùng qua vạch; thứ tự khung hạt trong danh sách của detector bị đảo.
        frames = []
        for k in range(14):
            frames.append([box(32 + 20 * k, x=200, vote="D"), box(30 + 20 * k, x=56, vote="U"), box(36 + 20 * k, x=30)])
        events, _ = run(frames)
        self.assertEqual([(e["lane"], e["route"]) for e in events], [(1, "R"), (1, "U"), (3, "D")])
        self.assertEqual([e["seq"] for e in events], [1, 2, 3])

    def test_predicted_fruit_in_front_is_ordered_before_a_fruit_seen_crossing_in_the_same_frame(self):
        # Hạt A (đi trước, x = 30) khuất sát vạch và tới hạn dự đoán ở khung 11; hạt B (x = 56, sau A 6 px) được thấy
        # qua vạch ở chính khung đó. A ở phía trước nên lệnh của A phải đi trước.
        a = {k: box(36 + 20 * k, x=30, vote="U") for k in range(11)}  # thấy lần cuối ở y = 236
        b = {k: box(30 + 20 * k, x=56) for k in range(14)}
        events, _ = run(merge(a, b))
        self.assertEqual([(e["frame"], e["route"], e["predicted"]) for e in events],
                         [(11, "U", True), (11, "R", False)])


class WiringTests(unittest.TestCase):
    def test_unknown_tracker_value_means_v2_in_the_pipeline(self):
        ai = BoxAI()
        for value in ("v9", None, "V1", 1):
            self.assertIsInstance(FramePipeline(dict(config.DEFAULTS, tracker=value), ai).tracker, GateTracker, value)

    def test_bad_tuning_values_fall_back_to_the_defaults_and_are_reported(self):
        ai = BoxAI()
        bad = dict(config.DEFAULTS, track_max_speed=-3, track_slack="abc", track_gap_seconds=None,
                   track_park_radius=float("nan"), track_coast_seconds=0)
        pipeline = FramePipeline(bad, ai)
        self.assertEqual(sorted(pipeline.rejected_settings),
                         ["track_gap_seconds", "track_max_speed", "track_park_radius", "track_slack"])
        tracker = pipeline.tracker
        self.assertEqual((tracker.max_speed, tracker.slack, tracker.gap_seconds, tracker.park_radius, tracker.coast_seconds),
                         (10.0, 0.02, 0.25, 0.012, 0.0))
        # Chạy được ngay khung đầu, và vẫn đếm hạt.
        ai.boxes = [box(30)]
        pipeline.process(ai.image, draw=False, when=0.0)
        self.assertEqual(FramePipeline(dict(config.DEFAULTS), ai).rejected_settings, [])
        self.assertEqual(FramePipeline(dict(config.DEFAULTS, tracker="v1", track_slack="abc"), ai).rejected_settings, [])

    def test_clock_going_backwards_starts_over(self):
        events, pipeline = run([[box(30 + 20 * k)] for k in range(8)] + [[box(200)]],
                               times=[100 + k / 30 for k in range(8)] + [5.0])
        self.assertEqual(len(pipeline.tracker.tracks), 1)
        self.assertEqual(next(iter(pipeline.tracker.tracks.values())).hits, 1)

    def test_without_any_time_each_call_is_one_thirtieth_of_a_second(self):
        tracker = GateTracker(dict(config.DEFAULTS))
        for _ in range(4):
            tracker.update([], W, H, H / 2)
        self.assertAlmostEqual(tracker.clock, 3 / 30)

    def test_event_reports_the_fruit_box_and_carries_votes_of_the_best_observed_track(self):
        (event,), _ = run([[box(30 + 20 * k)] for k in range(14)])
        self.assertEqual(event["bbox"], [30.0, 240.0, 50.0, 260.0])
        self.assertEqual((event["observations"], event["predicted"]), (12, False))


class FrameClockTests(unittest.TestCase):
    """Giờ khung tới nơi không đều; tracker chạy theo số khung camera đã qua."""

    def test_steady_time_from_jittery_arrival_stamps(self):
        import random

        rng = random.Random(3)
        clock = FrameClock()
        out, late = [], 0.0
        for k in range(300):
            # Khung tới muộn 0-8 ms, thỉnh thoảng muộn 60 ms rồi khung kế tới dồn; đồng hồ nhảy nấc 15,6 ms.
            late = max(late - 1 / 30, rng.uniform(0, 0.008) + (0.06 if k % 37 == 5 else 0.0))
            arrival = int((10 + k / 30 + late) * 64) / 64
            out.append(clock.at(arrival, k))
        steps_ = [b - a for a, b in zip(out[60:], out[61:])]
        # Giờ tới nơi cách nhau từ 0 tới 94 ms; giờ đưa cho tracker tiến mỗi khung một chu kỳ, lệch không quá 15 %.
        self.assertLess(max(steps_), 1 / 30 * 1.15)
        self.assertGreater(min(steps_), 1 / 30 * 0.85)
        self.assertEqual(out, sorted(out))
        self.assertAlmostEqual(clock.period, 1 / 30, delta=0.001)
        self.assertLess(abs(out[-1] - (10 + 299 / 30)), 0.03)  # không trôi khỏi giờ thật

    def test_skipped_frames_count_as_whole_frame_periods(self):
        clock = FrameClock()
        for k in range(100):
            clock.at(k / 30, k)
        before = clock.at(100 / 30, 100)
        self.assertAlmostEqual(clock.at(103 / 30 + 0.02, 103) - before, 3 / 30, delta=0.004)

    def test_two_frames_arriving_together_are_still_one_period_apart(self):
        clock = FrameClock()
        for k in range(100):
            last = clock.at(k / 30, k)
        self.assertAlmostEqual(clock.at(99 / 30 + 0.001, 100) - last, 1 / 30, delta=0.004)

    def test_real_stall_moves_the_clock_and_measures_other_frame_rates(self):
        clock = FrameClock()
        for k in range(100):
            last = clock.at(k / 30, k)
        self.assertAlmostEqual(clock.at(99 / 30 + 0.5, 100) - last, 0.5, delta=0.001)  # camera đứng hình thật
        fast = FrameClock()
        for k in range(200):
            fast.at(k / 60, k)
        self.assertAlmostEqual(fast.period, 1 / 60, delta=0.0005)  # clip 60 khung mỗi giây

    def test_without_frame_numbers_the_time_is_passed_through_and_a_new_source_starts_over(self):
        clock = FrameClock()
        self.assertEqual(clock.at(12.5), 12.5)
        self.assertIsNone(clock.at())
        self.assertAlmostEqual(clock.at(None, 6), 6 / 30)
        clock.at(50.0, 10)
        clock.at(50.033, 11)
        self.assertEqual(clock.at(3.0, 0), 3.0)  # số khung quay về 0: nguồn hình mới

    def test_measured_step_is_capped_so_a_tiny_interval_cannot_inflate_the_speed(self):
        # Không có số khung, hai khung mang giờ cách nhau 1 ms trong khi hạt đi 20 px: bước đó được tính không quá
        # tốc độ tối đa (4800 px/giây ở cỡ ảnh này; trước đây là 20000), nên tốc độ của vết không vọt lên.
        times = [0, 1 / 30, 2 / 30, 2 / 30 + 0.001, 4 / 30, 5 / 30, 6 / 30, 7 / 30, 8 / 30, 9 / 30, 10 / 30, 11 / 30]
        tracker = GateTracker(dict(config.DEFAULTS))
        speeds = []
        for k, when in enumerate(times[:5]):
            y = 30 + 20 * k
            tracker.update([((30, y - 10, 50, y + 10), 0.9)], W, H, H / 2, when=when)
            speeds.append(max(t.speed or 0 for t in tracker.tracks.values()))
        self.assertLessEqual(max(speeds), 10 * H)
        events, _ = run([[box(30 + 20 * k)] for k in range(12)], times=times)
        self.assertEqual(len(events), 1)

    def test_pipeline_uses_the_frame_number_when_it_is_given(self):
        # Giờ tới nơi lệch lung tung (có hai khung cùng giờ), số khung thì đúng: kết quả như giờ đúng.
        ys = steps(30, 20, 14)
        exact, _ = run([[box(y)] for y in ys])
        noisy = [k / 30 + (0.02 if k % 3 == 0 else 0.0) for k in range(14)]
        noisy[7] = noisy[6]
        jittered, pipeline = run([[box(y)] for y in ys], times=noisy, indices=list(range(14)))
        self.assertEqual(summary(jittered), summary(exact))
        self.assertEqual(pipeline.tracker.next_id, 2)


class DemoPoseRegressionTests(unittest.TestCase):
    """Khung hạt thật của detector quanh từng hạt đã bị đếm sai trên hai clip tư thế demo."""

    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def replay(self, case, keep=lambda k: True):
        class Detections:
            boxes = []

            def detect(self, frame):
                return [((b[0], b[1], b[2], b[3]), b[4]) for b in self.boxes]

            def classify(self, crops):
                return [np.array(VOTES["R"], float) for _ in crops]

        ai = Detections()
        width, height = self.data["size"]
        image = np.zeros((height, width, 3), np.uint8)
        pipeline = FramePipeline(dict(config.DEFAULTS, lanes=self.data["lanes"], trigger_fraction=case["gate"]), ai)
        found = []
        for k, (index, when, boxes) in enumerate(case["frames"]):
            if keep(k):
                ai.boxes = boxes
                found += [(index, e["lane"]) for e in pipeline.process(image, draw=False, when=when, index=index)[1]]
        return found

    def near(self, case, found, frames=12):
        return [f for f, lane in found if lane == case["lane"] and abs(f - case["cross_frame"]) <= frames]

    def test_each_fruit_gets_exactly_one_item_in_its_lane(self):
        for case in self.data["cases"]:
            found = self.replay(case)
            self.assertEqual(len(self.near(case, found)), 1, (case["clip"], case["fruit"], case["was"], found))
            if not case["partly_in_window"]:
                # Không có lệnh nào khác ngoài lệnh của các hạt nằm trọn trong đoạn này.
                self.assertEqual([lane for _, lane in found], case["expected_lanes"], (case["fruit"], found))

    def test_same_fruit_when_the_app_processes_every_second_frame(self):
        # Hạt bay hết làn trong 4-5 khung hình (R041, R026) và hạt chỉ được thấy ba lần (G032) không qua được bài
        # này: bỏ nửa số khung thì chỉ còn hai lần thấy. Giới hạn đã biết, ghi trong báo cáo.
        for case in self.data["cases"]:
            if case["fruit"] in ("R041", "R026", "G032"):
                continue
            for parity in (0, 1):
                found = self.replay(case, keep=lambda k: k % 2 == parity)
                self.assertEqual(len(self.near(case, found)), 1, (case["fruit"], parity, found))


if __name__ == "__main__":
    unittest.main()
