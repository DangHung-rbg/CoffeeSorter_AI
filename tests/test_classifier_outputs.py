"""Classifier 5 màu, classifier 3 nhóm (U, R, D) và classifier 4 nhóm (U, R, D, V) trong app: nạp, vectơ xác suất,
định tuyến, nhãn trên ảnh AI.

Mỗi test tự viết các file ONNX tí hon của nó (tests/tiny_onnx.py; không cần gói onnx) rồi nạp bằng đúng
ai_engine.CoffeeAI của app, chạy trên CPU. Classifier giả tính
    logits = (trung bình kênh R, G, B của mảnh ảnh đã chuẩn hóa) x weight + bias,
nên một mảnh ảnh thuần đỏ, lục hay lam rơi đúng vào một lớp, và test tự tính lại được từng con số.
"""

import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import ai_engine
import config
import pipeline
import replay
import tiny_onnx
import video_thread
from domain import Track, item_command, route_from_probabilities
from storage import Store


# Các cảnh tổng hợp trong tệp này đặt quả theo 4 cột đều nhau và không vẽ vùng làn: chúng được viết khi app còn chia
# ảnh không có vùng làn thành 4 cột. Logic theo vết và chấm điểm không phụ thuộc số cột, nên tệp này giữ 4 cột. Máy
# thật có 3 làn (config.NUM_LANES = 3) được kiểm ở test_app.ThreeLaneTests.
_NUM_LANES = config.NUM_LANES


def setUpModule():
    config.NUM_LANES = 4


def tearDownModule():
    config.NUM_LANES = _NUM_LANES


SIZE = 8  # cạnh ảnh mà classifier giả nhận
RED, GREEN, BLUE, YELLOW, GRAY, BLACK = (0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 255, 255), (128, 128, 128), (0, 0, 0)
# Classifier giả 3 nhóm, đầu ra theo thứ tự U, R, D: U đọc kênh lục, R đọc kênh đỏ, D đọc kênh lam.
# Hàng là kênh R, G, B của ảnh; cột là đầu ra.
GROUP_WEIGHT = [[0, 2, 0], [2, 0, 0], [0, 0, 2]]
GROUP_BIAS = [0.0, 0.0, 0.0]
# Classifier giả 5 màu (green, yellow, red, brown, black): green đọc kênh lục, yellow đọc đỏ + lục, red đọc kênh đỏ,
# brown đọc kênh lam, black đọc ảnh tối.
COLOR_WEIGHT = [[0, 1, 2, 0, -1], [2, 1, 0, 0, -1], [0, 0, 0, 2, -1]]
COLOR_BIAS = [0.0, 1.5, 0.0, 0.0, 0.25]
SLOTS = [0, 2, 3]  # ô green, red, brown của vectơ 5 màu: nơi ba nhóm U, R, D được ghi vào
# Classifier giả 4 nhóm, đầu ra theo thứ tự U, R, D, V: U đọc kênh lục, R đọc kênh đỏ, D đọc kênh lam, V (vật khác) đọc
# đỏ + lục, nên mảnh vàng là vật khác.
FOUR_WEIGHT = [[0, 2, 0, 1.5], [2, 0, 0, 1.5], [0, 0, 2, 0]]
FOUR_BIAS = [0.0, 0.0, 0.0, 0.0]
FOUR = ("U", "R", "D", "V")
FOUR_REFUSAL = ("Classifier 4 đầu ra phải ghi metadata class_names là bốn nhóm theo đúng thứ tự U, R, D, V (chưa chín, "
                "chín, khô, vật khác); file ghi ")


def patch_colour(bgr, side=12):
    return np.full((side, side, 3), bgr, np.uint8)


def noise_crops(count, seed=5):
    """Mảnh ảnh nhiễu đủ cỡ, để mỗi mảnh cho một bộ logits khác nhau."""
    rng = np.random.default_rng(seed)
    return [rng.integers(0, 256, (int(rng.integers(5, 40)), int(rng.integers(5, 40)), 3), dtype=np.uint8)
            for _ in range(count)]


def softmax_by_hand(ai, crop, weight, bias):
    """Xác suất mà classifier giả phải cho mảnh ảnh này, tính lại bằng số thực 64 bit từ chính weight và bias."""
    channels = ai.preprocess(crop).astype(np.float64).mean(axis=(1, 2))
    logits = channels @ np.asarray(weight, float) + np.asarray(bias, float)
    exp = np.exp(logits - logits.max())
    return exp / exp.sum()


def classify_as_before(ai, crops):
    """CoffeeAI.classify đúng từng dòng như trước khi app biết classifier 3 nhóm (commit d1ab38b)."""
    if not crops:
        return []
    batch = np.stack([ai.preprocess(c) for c in crops])
    chunk = ai.fixed_batch or min(16, len(batch))
    rows = []
    for start in range(0, len(batch), chunk):
        part = batch[start : start + chunk]
        actual = len(part)
        if ai.fixed_batch and actual < chunk:
            part = np.concatenate([part, np.repeat(part[-1:], chunk - actual, axis=0)])
        logits = np.asarray(ai.classifier.run(None, {ai.classifier_name: part})[0])[:actual]
        if logits.shape != (actual, 5) or not np.isfinite(logits).all():
            raise ValueError("Đầu ra classifier không hợp lệ")
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        rows.extend(exp / exp.sum(axis=1, keepdims=True))
    return rows


class Watch:
    """Bọc phiên ONNX của classifier để biết mỗi lần chạy nhận một lô mấy ảnh."""

    def __init__(self, session):
        self.session, self.batches = session, []

    def run(self, names, feeds):
        (batch,) = feeds.values()
        self.batches.append(len(batch))
        return self.session.run(names, feeds)


def belt(y, colours):
    """Ảnh 100x400 chia bốn làn; làn thứ i có một hạt 20x20 màu colours[i], mép trên ở y."""
    frame = np.full((100, 400, 3), 40, np.uint8)
    for lane, colour in enumerate(colours):
        frame[y : y + 20, 10 + 100 * lane : 30 + 100 * lane] = colour
    return frame


def run_scene(ai, colours):
    """Bốn hạt chạy xuống qua vạch (y = 50) trong đúng FramePipeline của app, classifier là model ONNX thật của test;
    chỉ khung hạt là viết sẵn. Trả về (các lệnh, chữ vẽ lên ảnh AI ở khung cuối)."""
    spot = {"y": 10}
    ai.detect = lambda frame: [
        ((10 + 100 * lane, spot["y"], 30 + 100 * lane, spot["y"] + 20), 0.9) for lane in range(len(colours))
    ]
    line = pipeline.FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5, min_observations=3), ai)
    events, texts, draw = [], [], cv2.putText

    def record(image, text, *args, **more):
        texts.append(text)
        return draw(image, text, *args, **more)

    with patch.object(pipeline.cv2, "putText", record):
        for y in (10, 25, 45, 65, 80):
            spot["y"] = y
            texts.clear()
            events += line.process(belt(y, colours))[1]
    return events, list(texts)


def squares(frame):
    """Detector giả cho clip thử: mỗi ô sáng trên nền tối là một hạt."""
    mask = cv2.bitwise_not(cv2.inRange(frame, (0, 0, 0), (150, 150, 150)))
    stats = cv2.connectedComponentsWithStats(mask)[2]
    return [((float(x), float(y), float(x + w), float(y + h)), 0.9) for x, y, w, h, area in stats[1:] if area >= 200]


def write_video(path, colours, frames=45):
    """Clip 320x480, 30 khung mỗi giây: làn thứ i có một hạt 24x24 màu colours[i] chạy từ trên xuống, 12 px mỗi khung."""
    writer = cv2.VideoWriter(str(path), cv2.CAP_OPENCV_MJPEG, cv2.VideoWriter_fourcc(*"MJPG"), 30.0, (320, 480))
    try:
        for index in range(frames):
            frame = np.full((480, 320, 3), 40, np.uint8)
            y = 32 + 12 * index
            if y + 12 <= 480:
                for lane, colour in enumerate(colours):
                    frame[y - 12 : y + 12, 80 * lane + 28 : 80 * lane + 52] = colour
            writer.write(frame)
    finally:
        writer.release()
    return path


class ModelCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.detector = tiny_onnx.detector(self.folder / "detector.onnx")

    def groups(self, name="nhom.onnx", **options):
        """File classifier 3 đầu ra; metadata class_names mặc định là U, R, D (class_names=None: không ghi)."""
        options.setdefault("class_names", ["U", "R", "D"])
        return tiny_onnx.classifier(self.folder / name, GROUP_WEIGHT, GROUP_BIAS, size=SIZE, **options)

    def colours(self, name="mau.onnx", **options):
        """File classifier 5 đầu ra; metadata class_names mặc định là năm màu của app."""
        options.setdefault("class_names", list(config.COLORS))
        return tiny_onnx.classifier(self.folder / name, COLOR_WEIGHT, COLOR_BIAS, size=SIZE, **options)

    def four(self, name="bon-nhom.onnx", **options):
        """File classifier 4 đầu ra; metadata class_names mặc định là U, R, D, V (đúng như model mới sẽ ghi)."""
        options.setdefault("class_names", list(FOUR))
        return tiny_onnx.classifier(self.folder / name, FOUR_WEIGHT, FOUR_BIAS, size=SIZE, **options)

    def cpu(self):
        """Từ đây model chỉ chạy trên CPU: kết quả không phụ thuộc máy thử có GPU hay không."""
        return patch.object(ai_engine.ort, "get_available_providers", return_value=["CPUExecutionProvider"])

    def load(self, classifier):
        with self.cpu():
            return ai_engine.CoffeeAI(self.detector, classifier)

    def settings(self, classifier, **more):
        return dict(config.DEFAULTS, detector=str(self.detector), classifier=str(classifier), **more)


class LayoutTests(unittest.TestCase):
    """ai_engine.classifier_layout: đọc số đầu ra và tên lớp từ cỡ đầu ra và metadata của file."""

    @staticmethod
    def layout(shape, names=None, **metadata):
        if names is not None:
            metadata["class_names"] = json.dumps(names)
        return ai_engine.classifier_layout(shape, metadata)

    def test_five_colours_three_groups_and_four_groups_are_the_only_layouts(self):
        self.assertEqual(self.layout(["batch", 5], list(config.COLORS)), (5, config.COLORS, True))
        self.assertEqual(self.layout(["batch", 3], ["U", "R", "D"]), (3, ("U", "R", "D"), True))
        self.assertEqual(self.layout([8, 3], ["U", "R", "D"]), (3, ("U", "R", "D"), True))  # cỡ lô cố định
        self.assertEqual(self.layout(["batch", 4], list(FOUR)), (4, FOUR, True))
        self.assertEqual(self.layout([8, 4], list(FOUR)), (4, FOUR, True))
        self.assertEqual(config.FOUR_GROUPS, FOUR)
        for count in (1, 2, 6, 1000):
            with self.assertRaisesRegex(ValueError, f"Classifier có {count} đầu ra; app chỉ dùng được classifier 5 đầu ra"):
                self.layout(["batch", count], ["a"] * count)
            with self.assertRaisesRegex(ValueError, f"Classifier có {count} đầu ra"):
                self.layout(["batch", count])

    def test_three_group_names_must_say_u_r_d_in_that_order(self):
        # Các cách viết tên nhóm được nhận, không phân biệt hoa thường, dấu hay gạch nối. Nhóm D nhận cả tên khô, dry
        # và tên "không đạt", reject (đặt ngày 29/10/2026).
        for names in (["u", "r", "d"], ["unripe", "ripe", "dry"], ["chua-chin", "chin", "kho"],
                      ["Chưa chín", "Chín", "Khô"], ["chua_chin", "CHIN", "Kho"], ["chua-chin", "chin", "khong-dat"],
                      ["Chưa chín", "Chín", "Không đạt"], ["unripe", "ripe", "reject"]):
            self.assertEqual(self.layout(["batch", 3], names), (3, ("U", "R", "D"), True), names)
        # Thứ tự khác, lớp khác, thiếu hay thừa tên: từ chối, và câu báo nêu đúng những gì file ghi.
        for names in (["R", "U", "D"], ["U", "D", "R"], ["D", "R", "U"], ["chin", "chua-chin", "kho"],
                      ["green", "yellow", "red"], ["green", "red", "brown"], ["U", "R", "X"], ["U", "U", "D"],
                      ["U", "R"], ["U", "R", "D", "X"], ["U", "R", "V"], list(FOUR), list(config.COLORS), []):
            with self.assertRaises(ValueError) as refused:
                self.layout(["batch", 3], names)
            self.assertIn("theo đúng thứ tự U, R, D (chưa chín, chín, khô)", str(refused.exception))
            self.assertIn(str(names), str(refused.exception))

    def test_four_group_names_must_say_u_r_d_v_in_that_order(self):
        # Cách viết nào của bốn nhóm cũng được nhận (như ba nhóm), miễn đúng thứ tự U, R, D, V.
        for names in (list(FOUR), ["u", "r", "d", "v"], ["unripe", "ripe", "dry", "other"],
                      ["chua-chin", "chin", "kho", "vat-khac"], ["Chưa chín", "Chín", "Khô", "Vật khác"],
                      ["unripe", "ripe", "dry", "foreign"], ["U", "R", "D", "not-coffee"]):
            self.assertEqual(self.layout(["batch", 4], names), (4, FOUR, True), names)
        # Thứ tự khác, lớp khác (X là quyết định của app, không phải lớp của model), thiếu hay thừa tên: từ chối.
        for names in (["U", "R", "V", "D"], ["V", "U", "R", "D"], ["R", "U", "D", "V"], ["U", "R", "D", "X"],
                      ["green", "yellow", "red", "brown"], ["U", "U", "D", "V"], ["U", "R", "D"],
                      ["U", "R", "D", "V", "X"], ["a", "b", "c", "d"], []):
            with self.assertRaises(ValueError) as refused:
                self.layout(["batch", 4], names)
            self.assertEqual(str(refused.exception), FOUR_REFUSAL + str(names))

    def test_four_outputs_without_class_names_are_refused_not_guessed(self):
        # Một file 4 đầu ra không ghi tên lớp có thể là bốn màu: không đoán thứ tự như với ba nhóm.
        with self.assertRaises(ValueError) as refused:
            self.layout(["batch", 4])
        self.assertEqual(str(refused.exception), FOUR_REFUSAL + "không có class_names")

    def test_three_outputs_without_class_names_are_taken_as_u_r_d_and_marked_as_undeclared(self):
        self.assertEqual(self.layout(["batch", 3]), (3, ("U", "R", "D"), False))

    def test_five_outputs_still_need_the_five_colour_names_as_before(self):
        for names, shown in ((None, "[]"), (["green", "yellow", "red", "black", "brown"], None),
                             (["U", "R", "D"], None), (list(config.COLORS[:4]), None)):
            with self.assertRaises(ValueError) as refused:
                self.layout(["batch", 5], names)
            # Đúng câu báo cũ của app.
            self.assertEqual(str(refused.exception), f"Sai thứ tự màu classifier: {shown or names}")

    def test_file_that_does_not_state_its_output_count_is_read_from_the_class_names(self):
        for shape in (["batch", "classes"], ["batch", None], [], None):
            self.assertEqual(self.layout(shape, ["U", "R", "D"]), (3, ("U", "R", "D"), True), shape)
            self.assertEqual(self.layout(shape, list(config.COLORS)), (5, config.COLORS, True), shape)
            self.assertEqual(self.layout(shape, list(FOUR)), (4, FOUR, True), shape)
            with self.assertRaisesRegex(ValueError, "Classifier 4 đầu ra phải ghi metadata class_names"):
                self.layout(shape, ["a", "b", "c", "d"])
            with self.assertRaisesRegex(ValueError, "Classifier có 6 đầu ra"):
                self.layout(shape, ["a", "b", "c", "d", "e", "f"])
            with self.assertRaisesRegex(ValueError, "Không biết classifier có mấy đầu ra"):
                self.layout(shape)
        # Cỡ đầu ra của file nói 3 mà metadata còn ghi năm màu (hoặc ngược lại): không đoán, từ chối.
        with self.assertRaisesRegex(ValueError, "theo đúng thứ tự U, R, D"):
            self.layout(["batch", 3], list(config.COLORS))
        with self.assertRaisesRegex(ValueError, "Sai thứ tự màu classifier"):
            self.layout(["batch", 5], ["U", "R", "D"])

    def test_unreadable_class_names_are_refused_in_words(self):
        for raw in ("khong phai json", '"U,R,D"', "3", '{"U": 0, "R": 1, "D": 2}', "[0, 1, 2]", "null"):
            with self.assertRaisesRegex(ValueError, "Metadata class_names của classifier phải là một danh sách tên lớp"):
                ai_engine.classifier_layout(["batch", 3], {"class_names": raw})


class ThreeGroupTests(ModelCase):
    def test_three_outputs_load_as_groups_u_r_d(self):
        ai = self.load(self.groups())
        self.assertEqual((ai.classifier_outputs, ai.class_names, ai.groups_only), (3, ("U", "R", "D"), True))
        self.assertEqual((ai.class_names_declared, ai.classifier_size, ai.fixed_batch), (True, SIZE, None))
        self.assertTrue(ai.classifier_note.startswith("Classifier 3 nhóm: chưa chín, chín, khô."))
        self.assertNotIn("không ghi tên lớp", ai.classifier_note)
        self.assertEqual(ai_engine.GROUP_COLUMNS, SLOTS)
        self.assertEqual(ai.classify([]), [])

    def test_each_group_goes_to_one_colour_slot_and_yellow_and_black_stay_zero(self):
        ai = self.load(self.groups())
        crops = [patch_colour(GREEN), patch_colour(RED), patch_colour(BLUE), patch_colour(GRAY), *noise_crops(9)]
        rows = ai.classify(crops)
        self.assertEqual(len(rows), len(crops))
        for crop, row in zip(crops, rows):
            self.assertEqual((row.shape, row.dtype), ((5,), np.float32))
            self.assertEqual((float(row[1]), float(row[4])), (0.0, 0.0))  # model không hề đoán vàng hay đen
            # Ba ô còn lại đúng là softmax của ba đầu ra U, R, D.
            np.testing.assert_allclose(row[SLOTS], softmax_by_hand(ai, crop, GROUP_WEIGHT, GROUP_BIAS), rtol=1e-4, atol=1e-7)
            self.assertAlmostEqual(float(row.sum()), 1.0, places=6)
        routed = [route_from_probabilities(row, observations=3) for row in rows[:4]]
        self.assertEqual([(route, colour) for route, colour, _ in routed],
                         [("U", "green"), ("R", "red"), ("D", "brown"), ("X", "brown")])
        self.assertGreater(min(score for _, _, score in routed[:3]), 0.999)
        self.assertAlmostEqual(routed[3][2], 0.468, places=3)  # mảnh xám: nhóm dẫn đầu là D nhưng chưa tới ngưỡng

    def test_group_scores_and_routes_are_exactly_those_of_the_three_probabilities(self):
        ai = self.load(self.groups())
        rows = ai.classify(noise_crops(60, seed=11) + [patch_colour(colour) for colour in (GREEN, RED, BLUE, GRAY, YELLOW)])
        routes = set()
        wide, narrow = Track(1, 1, (0, 0, 1, 1)), None
        for row in rows:
            three = row[SLOTS].astype(float)
            scores = dict(zip("URD", (float(value) for value in three / three.sum())))
            ranked = sorted(scores, key=scores.get, reverse=True)
            sure = scores[ranked[0]] >= 0.70 and scores[ranked[0]] - scores[ranked[1]] >= 0.15
            route, colour, confidence = route_from_probabilities(row, observations=3)
            # Không lệch một bit nào: điểm của nhóm dẫn đầu chính là xác suất của nhóm đó.
            self.assertEqual((route, confidence), (ranked[0] if sure else "X", scores[ranked[0]]))
            self.assertEqual(colour, config.GROUP_SLOT[ranked[0]])
            routes.add(route)
            # Phiếu cộng dồn của một vết (Track.vote) cũng giữ đúng ba số đó, hai ô vàng và đen vẫn bằng 0.
            wide.vote(row)
            narrow = three if narrow is None else 0.5 * three + 0.5 * narrow
            self.assertEqual(wide.probabilities.tolist(), [narrow[0], 0.0, narrow[1], narrow[2], 0.0])
        self.assertEqual(routes, set("URDX"))  # các mảnh thử đi qua đủ ba nhóm và cả "lỗi" (X)

    def test_fruit_run_through_the_app_pipeline_get_their_group_and_the_picture_names_groups_not_colours(self):
        ai = self.load(self.groups())
        events, texts = run_scene(ai, (GREEN, BLUE, RED, GRAY))
        self.assertEqual([(e["lane"], e["route"], e["color"], e["observations"]) for e in events],
                         [(1, "U", "green", 3), (2, "D", "brown", 3), (3, "R", "red", 3), (4, "X", "brown", 3)])
        for event in events:
            self.assertEqual((event["probabilities"][1], event["probabilities"][4]), (0.0, 0.0))
            self.assertAlmostEqual(event["confidence"], max(event["probabilities"]), places=6)
            self.assertEqual(item_command(1, event["seq"], event["lane"], event["route"]),
                             f"<ITEM:1:{event['seq']}:{event['lane']}:{event['route']}>")  # lệnh gửi ESP32 không đổi
        # Ảnh AI: tên nhóm, không có tên màu nào (model 3 nhóm chưa hề đoán màu).
        # Hạt chưa chắc (X) ghi "chua-chac" kèm nhóm dẫn đầu trong ngoặc.
        self.assertEqual(texts, ["L1 #1 chua-chin 100%", "L2 #2 khong-dat 100%", "L3 #3 chin 100%", "L4 #4 chua-chac (khong-dat) 47%"])
        self.assertFalse({word for text in texts for word in text.split()} & set(config.COLORS))
        # Lịch sử và file CSV giữ nguyên dạng cũ: cột color chỉ còn green / red / brown thay cho nhóm.
        store = Store(self.folder / "lich-su.sqlite3")
        self.addCleanup(store.close)
        session = store.start_session("ba nhóm", "PREVIEW", {})
        for event in events:
            self.assertTrue(store.add_item(session, event))
        self.assertEqual(store.stats(session), {1: {"U": 1, "D": 0, "R": 0, "V": 0, "X": 0},
                                                2: {"U": 0, "D": 1, "R": 0, "V": 0, "X": 0},
                                                3: {"U": 0, "D": 0, "R": 1, "V": 0, "X": 0},
                                                4: {"U": 0, "D": 0, "R": 0, "V": 0, "X": 1}})
        self.assertEqual(store.export_csv(session, self.folder / "phien.csv"), 4)
        with open(self.folder / "phien.csv", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([(row["route"], row["color"]) for row in rows],
                         [("U", "green"), ("D", "brown"), ("R", "red"), ("X", "brown")])
        self.assertEqual([len(json.loads(row["probabilities"])) for row in rows], [5, 5, 5, 5])

    def test_label_on_the_picture_is_the_group_only_for_a_three_group_model(self):
        self.assertEqual([pipeline.shown_class(colour, True)[0] for colour in config.COLORS],
                         ["chua-chin", "chua-chin", "chin", "khong-dat", "khong-dat"])
        self.assertEqual([pipeline.shown_class(colour, True)[1] for colour in ("green", "red", "brown")],
                         [config.GROUP_BGR[group] for group in "URD"])
        for colour in config.COLORS:
            self.assertEqual(pipeline.shown_class(colour), (colour, config.COLOR_BGR[colour]))
        # AI không nói mình là model 3 nhóm (AI giả của các test khác) thì ảnh AI vẫn ghi màu như trước nay.
        self.assertFalse(pipeline.FramePipeline(dict(config.DEFAULTS), object()).groups_only)
        self.assertIsNone(pipeline.FramePipeline(dict(config.DEFAULTS), object()).groups)
        # Mỗi nhóm được ghi vào ô của một màu thuộc đúng nhóm đó.
        self.assertEqual([config.COLOR_GROUP[config.GROUP_SLOT[group]] for group in config.GROUPS], list(config.GROUPS))

    def test_fruit_that_crossed_without_any_vote_is_uncertain_and_never_gets_a_colour_the_model_cannot_give(self):
        class Unseen:
            """AI giả: một hạt chạy xuống ngay ngoài mép phải của ảnh, nên không có mảnh ảnh nào để phân loại."""

            def __init__(self, **facts):
                self.y = 10
                self.__dict__.update(facts)

            def detect(self, frame):
                return [((400, self.y, 420, self.y + 20), 0.9)]

            def classify(self, crops):
                if crops:
                    raise AssertionError("không được có mảnh ảnh nào")
                return []

        found = {}
        for name, ai in (("năm màu", Unseen()), ("ba nhóm", Unseen(groups_only=True)),
                         ("bốn nhóm", Unseen(groups_only=True, groups=FOUR))):
            line = pipeline.FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5), ai)
            events = []
            for y in (10, 25, 45, 65, 80):
                ai.y = y
                events += line.process(np.full((100, 400, 3), 40, np.uint8))[1]
            (event,) = events
            self.assertEqual((event["route"], event["observations"], event["lane"]), ("X", 0, 4), name)
            found[name] = (event["probabilities"], event["color"])
        self.assertEqual(found["năm màu"], ([0.2] * 5, "green"))  # như trước nay
        self.assertEqual(found["ba nhóm"], ([1 / 3, 0.0, 1 / 3, 1 / 3, 0.0], "green"))
        self.assertEqual(found["bốn nhóm"], ([0.25] * 4, "green"))

    def test_fixed_batch_three_group_model_pads_the_batch_and_returns_one_row_per_crop(self):
        crops = noise_crops(6, seed=3)
        expected = self.load(self.groups()).classify(crops)
        ai = self.load(self.groups("nhom-lo-4.onnx", batch=4))
        self.assertEqual((ai.classifier_outputs, ai.groups_only, ai.fixed_batch), (3, True, 4))
        ai.classifier = watch = Watch(ai.classifier)
        rows = ai.classify(crops)
        self.assertEqual(watch.batches, [4, 4])  # lô thứ hai chỉ có 2 mảnh, được độn cho đủ 4
        self.assertEqual(len(rows), 6)
        for row, wanted in zip(rows, expected):
            self.assertEqual((row.shape, row.dtype, float(row[1]), float(row[4])), ((5,), np.float32, 0.0, 0.0))
            np.testing.assert_allclose(row, wanted, rtol=1e-6, atol=1e-8)
        self.assertEqual(len(ai.classify(crops[:1])), 1)
        self.assertEqual(watch.batches, [4, 4, 4])

    def test_gpu_style_fixed_batch_of_eight_works_with_three_outputs(self):
        # Trên GPU app luôn đưa classifier lô 8 ảnh (GPU_BATCH), kể cả khi file nhận cỡ lô tự do.
        crops = noise_crops(19, seed=4)
        ai = self.load(self.groups())
        expected = ai.classify(crops)
        ai.fixed_batch = ai_engine.GPU_BATCH
        ai._warm_up()  # lần chạy thử lúc nạp trên GPU: detector một ảnh, classifier một lô 8 ảnh
        ai.classifier = watch = Watch(ai.classifier)
        rows = ai.classify(crops)
        self.assertEqual(watch.batches, [8, 8, 8])
        self.assertEqual(len(rows), 19)
        for row, wanted in zip(rows, expected):
            self.assertEqual((float(row[1]), float(row[4])), (0.0, 0.0))
            np.testing.assert_allclose(row, wanted, rtol=1e-6, atol=1e-8)

    def test_three_outputs_without_class_names_load_and_the_log_says_the_order_is_assumed(self):
        ai = self.load(self.groups(class_names=None))
        self.assertEqual((ai.classifier_outputs, ai.class_names, ai.groups_only, ai.class_names_declared),
                         (3, ("U", "R", "D"), True, False))
        self.assertIn("File model không ghi tên lớp; app coi thứ tự đầu ra là chưa chín, chín, khô.", ai.classifier_note)
        self.assertEqual(route_from_probabilities(ai.classify([patch_colour(RED)])[0], observations=3)[:2], ("R", "red"))

    def test_other_spellings_of_the_three_groups_load(self):
        for number, names in enumerate((["unripe", "ripe", "dry"], ["chua-chin", "chin", "kho"])):
            ai = self.load(self.groups(f"ten-{number}.onnx", class_names=names))
            self.assertEqual((ai.class_names, ai.groups_only, ai.class_names_declared), (("U", "R", "D"), True, True))


class FourGroupTests(ModelCase):
    """Classifier 4 nhóm U, R, D, V: vectơ 4 nhóm giữ nguyên, V (vật khác) là một nhóm riêng khi biểu quyết, được lưu
    và đếm riêng, nhưng đi xuống ESP32 thành D (khối 2)."""

    def test_four_outputs_load_as_groups_u_r_d_v(self):
        ai = self.load(self.four())
        self.assertEqual((ai.classifier_outputs, ai.class_names, ai.groups_only, ai.groups), (4, FOUR, True, FOUR))
        self.assertEqual((ai.class_names_declared, ai.classifier_size, ai.fixed_batch), (True, SIZE, None))
        self.assertTrue(ai.classifier_note.startswith("Classifier 4 nhóm: chưa chín, chín, khô, vật khác."))
        self.assertIn("Vật khác được gửi xuống ESP32 như quả không đạt (khối 2).", ai.classifier_note)
        self.assertEqual(ai.classify([]), [])
        # Classifier 3 nhóm và 5 màu không có nhóm V: đường xử lý của chúng vẫn dùng vectơ 5 màu.
        self.assertIsNone(self.load(self.groups()).groups)
        self.assertIsNone(self.load(self.colours()).groups)
        for names in (["unripe", "ripe", "dry", "other"], ["Chưa chín", "Chín", "Khô", "Vật khác"]):
            self.assertEqual(self.load(self.four(f"ten-{len(names[0])}.onnx", class_names=names)).groups, FOUR)

    def test_probabilities_are_the_four_outputs_unchanged_and_v_is_its_own_route(self):
        ai = self.load(self.four())
        crops = [patch_colour(GREEN), patch_colour(RED), patch_colour(BLUE), patch_colour(YELLOW), patch_colour(GRAY),
                 *noise_crops(9)]
        rows = ai.classify(crops)
        self.assertEqual(len(rows), len(crops))
        for crop, row in zip(crops, rows):
            self.assertEqual((row.shape, row.dtype), ((4,), np.float32))
            np.testing.assert_allclose(row, softmax_by_hand(ai, crop, FOUR_WEIGHT, FOUR_BIAS), rtol=1e-4, atol=1e-7)
        routed = [route_from_probabilities(row, observations=3, groups=FOUR) for row in rows[:5]]
        self.assertEqual([(route, colour) for route, colour, _ in routed],
                         [("U", "green"), ("R", "red"), ("D", "brown"), ("V", "other"), ("X", "brown")])
        # Điểm của nhóm dẫn đầu là đúng xác suất của nhóm đó (không cộng ô nào vào ô nào).
        for row, (route, _, confidence) in zip(rows, routed):
            self.assertAlmostEqual(confidence, float(row.max()) / float(row.sum()), places=6)
        # Vectơ 4 nhóm không bao giờ được đọc như vectơ 5 màu.
        with self.assertRaises(ValueError):
            route_from_probabilities(rows[0], observations=3)

    def test_fixed_batch_four_group_model_pads_the_batch(self):
        crops = noise_crops(6, seed=3)
        expected = self.load(self.four()).classify(crops)
        ai = self.load(self.four("bon-lo-4.onnx", batch=4))
        ai.classifier = watch = Watch(ai.classifier)
        rows = ai.classify(crops)
        self.assertEqual(watch.batches, [4, 4])
        for row, wanted in zip(rows, expected):
            self.assertEqual(row.shape, (4,))
            np.testing.assert_allclose(row, wanted, rtol=1e-6, atol=1e-8)

    def test_other_objects_run_through_the_app_are_v_stored_apart_and_sent_to_the_board_as_d(self):
        ai = self.load(self.four())
        events, texts = run_scene(ai, (GREEN, BLUE, RED, YELLOW))
        self.assertEqual([(e["lane"], e["route"], e["color"], e["observations"]) for e in events],
                         [(1, "U", "green", 3), (2, "D", "brown", 3), (3, "R", "red", 3), (4, "V", "other", 3)])
        for event in events:
            self.assertEqual(len(event["probabilities"]), 4)
            self.assertAlmostEqual(event["confidence"], max(event["probabilities"]), places=6)
        # Lệnh gửi ESP32: giao thức không đổi, V đi xuống thành D.
        self.assertEqual([item_command(1, e["seq"], e["lane"], e["route"]) for e in events],
                         ["<ITEM:1:1:1:U>", "<ITEM:1:2:2:D>", "<ITEM:1:3:3:R>", "<ITEM:1:4:4:D>"])
        # Ảnh AI: tên nhóm, kể cả vật khác.
        self.assertEqual(texts, [f"L{e['lane']} #{e['track_id']} {config.ROUTE_TAGS[e['route']]} {e['confidence']:.0%}"
                                 for e in events])
        self.assertEqual([text.split()[2] for text in texts], ["chua-chin", "khong-dat", "chin", "vat-khac"])
        self.assertEqual(pipeline.shown_class("other", True), ("vat-khac", config.GROUP_BGR["V"]))
        # Lịch sử và file CSV: V riêng, không lẫn với D.
        store = Store(self.folder / "lich-su.sqlite3")
        self.addCleanup(store.close)
        session = store.start_session("bốn nhóm", "PREVIEW", {})
        for event in events:
            self.assertTrue(store.add_item(session, event))
        self.assertEqual({lane: (row["D"], row["V"]) for lane, row in store.stats(session).items()},
                         {1: (0, 0), 2: (1, 0), 3: (0, 0), 4: (0, 1)})
        self.assertEqual(store.export_csv(session, self.folder / "phien.csv"), 4)
        with open(self.folder / "phien.csv", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([(row["route"], row["color"], row["route_label"]) for row in rows],
                         [("U", "green", "Chưa chín"), ("D", "brown", "Không đạt"), ("R", "red", "Chín"),
                          ("V", "other", "Vật khác")])
        self.assertEqual([len(json.loads(row["probabilities"])) for row in rows], [4, 4, 4, 4])

    def test_uncertain_other_object_is_error_with_the_leading_group_in_brackets(self):
        # Vật khác chưa đủ chắc (ngưỡng cao hơn điểm của nó) là chưa chắc (X), ảnh AI ghi "chua-chac (vat-khac)".
        ai = self.load(self.four())
        spot = {"y": 10}
        ai.detect = lambda frame: [((10, spot["y"], 30, spot["y"] + 20), 0.9)]
        line = pipeline.FramePipeline(dict(config.DEFAULTS, trigger_fraction=0.5, group_conf=0.999), ai)
        events, texts, draw = [], [], cv2.putText

        def record(image, text, *args, **more):
            texts.append(text)
            return draw(image, text, *args, **more)

        with patch.object(pipeline.cv2, "putText", record):
            for y in (10, 25, 45, 65):
                spot["y"] = y
                texts.clear()
                events += line.process(belt(y, (YELLOW,)))[1]
        (event,) = events
        self.assertEqual((event["route"], event["color"]), ("X", "other"))
        self.assertEqual(texts, [f"L1 #1 chua-chac (vat-khac) {event['confidence']:.0%}"])
        self.assertEqual(item_command(1, event["seq"], 1, event["route"]), "<ITEM:1:1:1:X>")


class FiveColourTests(ModelCase):
    def test_five_outputs_load_as_before(self):
        ai = self.load(self.colours())
        self.assertEqual((ai.classifier_outputs, ai.class_names, ai.groups_only, ai.class_names_declared),
                         (5, config.COLORS, False, True))
        self.assertEqual(ai.classifier_note, "Classifier 5 màu: xanh, vàng, đỏ, nâu, đen.")
        for crop in (patch_colour(YELLOW), patch_colour(BLACK), *noise_crops(4)):
            (row,) = ai.classify([crop])
            np.testing.assert_allclose(row, softmax_by_hand(ai, crop, COLOR_WEIGHT, COLOR_BIAS), rtol=1e-4, atol=1e-7)

    def test_five_colour_probabilities_are_bit_for_bit_what_the_app_gave_before(self):
        crops = noise_crops(21) + [patch_colour(colour) for colour in (RED, GREEN, BLUE, YELLOW, GRAY, BLACK)]
        cases = {"lô tự do": (self.colours(), None), "file lô cố định 4": (self.colours("mau-lo-4.onnx", batch=4), None),
                 "lô 8 như trên GPU": (self.colours("mau-gpu.onnx"), ai_engine.GPU_BATCH)}
        for name, (path, forced) in cases.items():
            ai = self.load(path)
            if forced:
                ai.fixed_batch = forced
            for count in (1, 3, 8, 16, 17, len(crops)):
                now, before = ai.classify(crops[:count]), classify_as_before(ai, crops[:count])
                self.assertEqual(len(now), count, name)
                for row, old in zip(now, before):
                    self.assertEqual((row.shape, row.dtype), (old.shape, old.dtype), name)
                    self.assertEqual(row.tobytes(), old.tobytes(), name)

    def test_five_colour_fruit_keep_their_colour_names_on_the_picture_and_in_the_items(self):
        events, texts = run_scene(self.load(self.colours()), (YELLOW, BLACK, RED, BLUE))
        self.assertEqual([(e["lane"], e["route"], e["color"]) for e in events],
                         [(1, "U", "yellow"), (2, "D", "black"), (3, "R", "red"), (4, "D", "brown")])
        self.assertTrue(all(min(event["probabilities"]) > 0 for event in events))
        # Ảnh AI: tên nhóm của app, rồi màu model thấy trong ngoặc.
        self.assertEqual(texts, [f"L{e['lane']} #{e['track_id']} {config.ROUTE_TAGS[e['route']]} ({e['color']}) "
                                 f"{e['confidence']:.0%}" for e in events])
        self.assertEqual([text.split()[2] for text in texts], ["chua-chin", "khong-dat", "chin", "khong-dat"])
        self.assertEqual([text.split()[3] for text in texts], ["(yellow)", "(black)", "(red)", "(brown)"])


class RefusalTests(ModelCase):
    def refusal(self, classifier):
        with self.assertRaises(ValueError) as refused:
            self.load(classifier)
        return str(refused.exception)

    def test_three_outputs_in_another_order_or_with_other_classes_are_refused(self):
        for number, names in enumerate((["R", "U", "D"], ["D", "R", "U"], ["chin", "chua-chin", "kho"],
                                        ["green", "yellow", "red"], list(config.COLORS))):
            message = self.refusal(self.groups(f"sai-{number}.onnx", class_names=names))
            self.assertEqual(message, "Classifier 3 đầu ra phải là ba nhóm theo đúng thứ tự U, R, D (chưa chín, chín, "
                                      f"khô); metadata class_names của file ghi {names}")

    def test_four_outputs_other_than_u_r_d_v_are_refused_in_vietnamese(self):
        weight, bias = [[0, 1, 2, 0], [2, 1, 0, 0], [0, 0, 0, 2]], [0.0] * 4
        for number, names in enumerate((["green", "yellow", "red", "brown"], ["U", "R", "D", "X"], ["U", "R", "V", "D"],
                                        None)):
            path = tiny_onnx.classifier(self.folder / f"bon-{number}.onnx", weight, bias, size=SIZE, class_names=names)
            self.assertEqual(self.refusal(path), FOUR_REFUSAL + (str(names) if names else "không có class_names"))

    def test_other_output_counts_are_refused_in_vietnamese(self):
        weight, bias = [[0, 1, 2, 0, 0, 1], [2, 1, 0, 0, 1, 0], [0, 0, 0, 2, 1, 1]], [0.0] * 6
        wanted = ("Classifier có 6 đầu ra; app chỉ dùng được classifier 5 đầu ra (5 màu: green, yellow, red, brown, "
                  "black), 3 đầu ra (3 nhóm theo thứ tự U, R, D: chưa chín, chín, khô) hoặc 4 đầu ra (4 nhóm theo thứ "
                  "tự U, R, D, V: chưa chín, chín, khô, vật khác)")
        for number, names in enumerate((["a", "b", "c", "d", "e", "f"], None)):
            path = tiny_onnx.classifier(self.folder / f"sau-{number}.onnx", weight, bias, size=SIZE, class_names=names)
            self.assertEqual(self.refusal(path), wanted)

    def test_five_outputs_with_missing_or_wrong_colour_names_are_refused_as_before(self):
        self.assertEqual(self.refusal(self.colours("thieu.onnx", class_names=None)), "Sai thứ tự màu classifier: []")
        swapped = ["green", "yellow", "red", "black", "brown"]
        self.assertEqual(self.refusal(self.colours("dao.onnx", class_names=swapped)), f"Sai thứ tự màu classifier: {swapped}")
        self.assertEqual(self.refusal(self.colours("nhom.onnx", class_names=["U", "R", "D"])),
                         "Sai thứ tự màu classifier: ['U', 'R', 'D']")

    def test_app_stops_with_the_reason_in_its_log_and_never_opens_the_camera(self):
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])

        def camera(*args):
            raise AssertionError("model bị từ chối thì không được mở camera")

        worker = video_thread.VideoAIThread(self.settings(self.groups("sai.onnx", class_names=["R", "U", "D"]), camera="0"))
        faults = []
        worker.fatal_signal.connect(faults.append)
        with self.cpu(), patch.object(video_thread, "LatestCamera", camera):
            worker.run()
        self.assertEqual(len(faults), 1)
        self.assertIn("theo đúng thứ tự U, R, D (chưa chín, chín, khô); metadata class_names của file ghi ['R', 'U', 'D']",
                      faults[0])

    def test_replay_refuses_the_same_files_and_writes_no_report(self):
        video = write_video(self.folder / "clip.avi", (RED,), frames=5)
        four = tiny_onnx.classifier(self.folder / "bon.onnx", [[0, 1, 2, 0], [2, 1, 0, 0], [0, 0, 0, 2]], [0.0] * 4,
                                    size=SIZE, class_names=["a", "b", "c", "d"])
        for classifier, reason in ((four, "Classifier 4 đầu ra phải ghi metadata class_names là bốn nhóm"),
                                   (self.groups("sai.onnx", class_names=["D", "R", "U"]), "theo đúng thứ tự U, R, D")):
            printed = io.StringIO()
            with self.cpu(), contextlib.redirect_stdout(printed):
                code = replay.main([str(video), "--out", str(self.folder / "bao-cao"), "--set",
                                    f"detector={self.detector}", "--set", f"classifier={classifier}"])
            self.assertEqual(code, 2)
            self.assertIn("KHÔNG CHẠY: Không nạp được model: ", printed.getvalue())
            self.assertIn(reason, printed.getvalue())
        self.assertEqual(list((self.folder / "bao-cao").glob("*.json")), [])


class AppLogTests(ModelCase):
    def start_log(self, classifier):
        """Nhật ký của app từ lúc bấm BẮT ĐẦU tới khi camera giả hết hình (hai khung)."""
        from PyQt6.QtCore import QCoreApplication

        app = QCoreApplication.instance() or QCoreApplication([])

        class Camera:
            backend = "giả"

            def __init__(self, source, cancel):
                self.cancel, self.count = cancel, 0

            def start(self):
                pass

            def take(self, after, timeout):
                self.count += 1
                if self.count > 2:
                    self.cancel.set()
                    return None
                return self.count, np.full((64, 64, 3), 40, np.uint8), 100.0 + self.count / 30

            def check(self):
                pass

            def close(self):
                pass

        worker = video_thread.VideoAIThread(self.settings(classifier, camera="0"))
        logs, faults = [], []
        worker.log_signal.connect(logs.append)
        worker.fatal_signal.connect(faults.append)
        with self.cpu(), patch.object(video_thread, "LatestCamera", Camera):
            worker.run()
        self.assertEqual(faults, [])
        return logs

    def test_log_says_which_kind_of_classifier_is_loaded(self):
        logs = self.start_log(self.groups())
        self.assertEqual(logs[:2], ["Đang nạp detector và classifier…", "AI chạy trên: CPU"])
        self.assertEqual(logs[2], "Classifier 3 nhóm: chưa chín, chín, khô. Model không phân biệt xanh với vàng, nâu với "
                                  "đen: nhãn trên ảnh AI ghi tên nhóm; cột color trong lịch sử và file CSV ghi green, "
                                  "red, brown thay cho ba nhóm.")
        self.assertEqual(self.start_log(self.colours())[2], "Classifier 5 màu: xanh, vàng, đỏ, nâu, đen.")
        logs = self.start_log(self.four())
        self.assertEqual(logs[2], "Classifier 4 nhóm: chưa chín, chín, khô, vật khác. Model không cho màu: nhãn trên ảnh "
                                  "AI ghi tên nhóm; cột color trong lịch sử và file CSV ghi green, red, brown, other thay "
                                  "cho bốn nhóm, cột probabilities ghi bốn số theo thứ tự U, R, D, V. Vật khác được gửi "
                                  "xuống ESP32 như quả không đạt (khối 2).")
        self.assertIn("AI sẵn sàng: chưa chín → khối 1; không đạt + vật khác → khối 2; chín → cuối băng.", logs)
        self.assertTrue(self.start_log(self.groups("khong-ten.onnx", class_names=None))[2].endswith(
            "File model không ghi tên lớp; app coi thứ tự đầu ra là chưa chín, chín, khô."))


class ReplayReportTests(ModelCase):
    def replay(self, classifier, colours, *more):
        """Chạy tools/replay.py trên một clip thử với classifier ONNX thật của test; khung hạt do detector giả đọc từ hình."""
        ai = self.load(classifier)
        ai.detect = squares
        video = write_video(self.folder / "clip.avi", colours)
        out = self.folder / f"bao-cao-{Path(classifier).stem}"
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = replay.main([str(video), "--out", str(out), "--set", f"detector={self.detector}",
                                "--set", f"classifier={classifier}", *more], ai=ai)
        self.assertEqual(code, 0)
        (path,) = out.glob("replay_*.json")
        return json.loads(path.read_text(encoding="utf-8")), printed.getvalue()

    def test_report_records_four_outputs_and_counts_other_objects_apart(self):
        report, printed = self.replay(self.four(), (RED, GREEN, BLUE, YELLOW), "--group", "vat-khac", "--count", "1")
        self.assertEqual((report["provenance"]["classifier_outputs"], report["provenance"]["classifier_classes"]),
                         (4, ["U", "R", "D", "V"]))
        self.assertIn("Classifier: 4 đầu ra (U, R, D, V).", printed)
        self.assertIn("color của mỗi lệnh chỉ là green / red / brown / other ghi thay cho nhóm U / R / D / V; "
                      "probabilities là bốn số theo thứ tự U, R, D, V.", printed)
        self.assertEqual([(item["lane"], item["route"], item["color"]) for item in report["items"]],
                         [(1, "R", "red"), (2, "U", "green"), (3, "D", "brown"), (4, "V", "other")])
        self.assertEqual({len(item["probabilities"]) for item in report["items"]}, {4})
        score = report["score"]
        self.assertEqual(score["per_route"], {"U": 1, "R": 1, "D": 1, "V": 1, "X": 0})
        # Clip nhóm "vat-khac": nhóm kỳ vọng là V; ba hạt kia là sai nhóm (và là lệnh thừa so với 1 vật).
        self.assertEqual((score["expected_route"], score["correct"], score["wrong"], score["uncertain"]), ("V", 1, 3, 0))
        self.assertIn("Lệnh ITEM: 4 (U 1, R 1, D 1, V 1, X 0).", printed)

    def test_report_records_three_outputs_and_what_colour_means_then(self):
        report, printed = self.replay(self.groups(), (RED, GREEN, BLUE))
        self.assertEqual((report["provenance"]["classifier_outputs"], report["provenance"]["classifier_classes"]),
                         (3, ["U", "R", "D"]))
        self.assertIn("Classifier: 3 đầu ra (U, R, D).", printed)
        self.assertIn("color của mỗi lệnh chỉ là green / red / brown ghi thay cho nhóm U / R / D.", printed)
        self.assertEqual([(item["lane"], item["route"], item["color"]) for item in report["items"]],
                         [(1, "R", "red"), (2, "U", "green"), (3, "D", "brown")])
        for item in report["items"]:
            self.assertEqual((item["probabilities"][1], item["probabilities"][4]), (0.0, 0.0))
        self.assertEqual(report["report_version"], 2)

    def test_report_records_five_outputs_for_a_five_colour_model(self):
        report, printed = self.replay(self.colours(), (YELLOW, RED, BLUE))
        self.assertEqual((report["provenance"]["classifier_outputs"], report["provenance"]["classifier_classes"]),
                         (5, list(config.COLORS)))
        self.assertIn("Classifier: 5 đầu ra (green, yellow, red, brown, black).", printed)
        self.assertNotIn("ghi thay cho nhóm", printed)
        self.assertEqual([(item["lane"], item["route"], item["color"]) for item in report["items"]],
                         [(1, "U", "yellow"), (2, "R", "red"), (3, "D", "brown")])

    def test_ai_that_does_not_say_its_output_count_is_recorded_as_unknown(self):
        class Silent:
            device = "AI giả"

        self.assertEqual((replay.classifier_outputs(Silent()), replay.classifier_classes(Silent())), (None, None))
        Silent.classifier_outputs, Silent.class_names = 3, ("U", "R", "D")
        self.assertEqual((replay.classifier_outputs(Silent()), replay.classifier_classes(Silent())), (3, ["U", "R", "D"]))


if __name__ == "__main__":
    unittest.main()
