"""Unit test của nhánh shadow Decisions: lược đồ, cấu hình, request, parser, mapping, crop, chống trùng, ngân sách,
cổng mở mạng và che key (kế hoạch mục 6.1). Không mạng, không key thật."""

import json
import math
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decisions_helpers import SCHEMA, ShadowTestCase, body, config, frame_with, textured  # noqa: E402

from decisions_shadow.budget import Budget  # noqa: E402
from decisions_shadow.client import FakeDecisionsClient, NullDecisionsClient, toy_answers  # noqa: E402
from decisions_shadow.client_http import HttpDecisionsClient, _Secret, redact  # noqa: E402
from decisions_shadow.config import ConfigError, build_config, load_shadow_config  # noqa: E402
from decisions_shadow.contract import Candidate, RequestState, RunInfo, ShadowJob  # noqa: E402
from decisions_shadow.crops import CandidateBuffer, hamming, phash64, select_stable_crop, sharpness  # noqa: E402
from decisions_shadow.dedup import DuplicateGuard, FruitLedger, LedgerError  # noqa: E402
from decisions_shadow.gate import CONFIRMATION, GateFlags, SourceInfo, open_client, sha256_file  # noqa: E402
from decisions_shadow.mapping import derive_quality, mapping_sha256  # noqa: E402
from decisions_shadow.parser import (MalformedResponse, classify_http_error, parse_response,  # noqa: E402
                                     retry_after_seconds)
from decisions_shadow.request import build_request, encode_png  # noqa: E402
from decisions_shadow.schema import SchemaError, load_decision_schema, schema_from_dict  # noqa: E402

CFG = config()
RULES = dict(CFG["crop"])


def derive(**kwargs):
    return derive_quality(parse_response(body(**kwargs), SCHEMA), SCHEMA, CFG)


class SchemaTests(ShadowTestCase):
    def test_default_schema_has_six_questions_seventeen_choices_and_a_complete_level_table(self):
        self.assertEqual([q["name"] for q in SCHEMA.questions],
                         ["is_coffee", "appearance_class", "is_husk_intact", "is_dry", "is_damaged", "has_mold"])
        self.assertEqual(len(SCHEMA.choices()), 17)
        self.assertEqual(set(SCHEMA.level_of_class), set(SCHEMA.choices()))
        levels = {v: SCHEMA.level_of_class[v] for v in SCHEMA.choices()}
        self.assertTrue(all(levels[v] == "level1" for v in SCHEMA.choices() if v.startswith("level1_")))
        self.assertTrue(all(levels[v] == "level2" for v in SCHEMA.choices() if v.startswith("level2_")))
        self.assertTrue(all(levels[v] == "level3" for v in SCHEMA.choices() if v.startswith("level3_")))
        self.assertIsNone(levels["uncertain"])
        self.assertEqual(load_decision_schema().sha256, SCHEMA.sha256)

    def test_level_table_must_cover_exactly_every_choice_and_no_score_questions(self):
        raw = json.loads(Path(SCHEMA_PATH).read_text(encoding="utf-8"))
        broken = json.loads(json.dumps(raw))
        del broken["level_of_class"]["level3_red_peeled"]
        with self.assertRaises(SchemaError):
            schema_from_dict(broken)
        broken = json.loads(json.dumps(raw))
        broken["level_of_class"]["level9_extra"] = "level1"
        with self.assertRaises(SchemaError):
            schema_from_dict(broken)
        broken = json.loads(json.dumps(raw))
        broken["questions"][0]["type"] = "score"
        with self.assertRaises(SchemaError):
            schema_from_dict(broken)
        broken = json.loads(json.dumps(raw))
        broken["questions"][2]["name"] = "is_coffee"
        with self.assertRaises(SchemaError):
            schema_from_dict(broken)
        changed = json.loads(json.dumps(raw))
        changed["intro_text"] += " "
        self.assertNotEqual(schema_from_dict(changed).sha256, SCHEMA.sha256)


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "decisions_shadow" / "schema" / "coffee_decisions_v1.json"


class ConfigTests(ShadowTestCase):
    def test_unknown_keys_bad_values_and_a_key_in_place_of_a_name_are_refused(self):
        for override in ({"typo": 1}, {"timeouts": {"conect_s": 1}}, {"client": "openai"}, {"mode": "control"},
                         {"endpoint": "https://example.com/v1/decisions"}, {"api_key_env": "sk-abc123"},
                         {"thresholds": {"is_coffee": {"true_min": 0.2, "false_max": 0.8}}},
                         {"retry": {"max_attempts": 3}}, {"mock_endpoint": "http://10.0.0.1:80/v1/decisions"},
                         {"prompt_cache_options": {"mode": "implicit", "ttl": "30m"}}, {"queue": {"max_size": 0}},
                         {"api_key_env": "HF_TOKEN"}, {"budget": {"lock_wait_s": 10.5}},
                         {"budget": {"lock_wait_s": 10**6}}, {"client": "http", "budget": {"max_sends_per_fruit": 2}}):
            with self.assertRaises(ConfigError, msg=override):
                build_config(override)
        self.assertEqual(build_config({"budget": {"lock_wait_s": 10}})["budget"]["lock_wait_s"], 10)

    def test_a_config_file_with_a_key_written_twice_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "decisions_shadow.json"
            # Người đọc thấy allow_network false; json.loads thường giữ giá trị sau, true.
            path.write_text('{"enabled": true, "network": {"allow_network": false, "allow_network": true}}',
                            encoding="utf-8")
            with self.assertRaises(ConfigError) as caught:
                load_shadow_config(path)
            self.assertIn("'allow_network' ghi hai lần", str(caught.exception))
            path.write_text('{"enabled": true, "network": {"allow_network": false}}', encoding="utf-8")
            self.assertFalse(load_shadow_config(path)["network"]["allow_network"])

    def test_defaults_are_off_and_offline_and_the_sha_is_stable(self):
        default = build_config()
        self.assertFalse(default["enabled"])
        self.assertEqual(default["client"], "fake")
        self.assertFalse(default["network"]["allow_network"])
        self.assertEqual(build_config().sha256, default.sha256)
        self.assertNotEqual(build_config({"queue": {"max_size": 8}}).sha256, default.sha256)


class RequestTests(ShadowTestCase):
    def test_request_has_exactly_the_documented_shape_and_no_cache_key(self):
        png = encode_png(textured())
        request = build_request(png, SCHEMA, CFG)
        self.assertEqual(set(request), {"model", "input", "questions"})
        self.assertEqual(request["model"], "gpt-6-luna")
        (message,) = request["input"]
        self.assertEqual(message["role"], "user")
        text, image = message["content"]
        self.assertEqual(text["type"], "input_text")
        self.assertEqual(image["type"], "input_image")
        self.assertTrue(image["image_url"].startswith("data:image/png;base64,"))
        self.assertNotIn("detail", image)
        self.assertEqual(request["questions"], list(SCHEMA.questions))
        cfg = config(crop={"detail": "auto"}, prompt_cache_options={"mode": "explicit"})
        request = build_request(png, SCHEMA, cfg)
        self.assertEqual(request["input"][0]["content"][1]["detail"], "auto")
        self.assertEqual(request["prompt_cache_options"], {"mode": "explicit"})
        self.assertNotIn("prompt_cache_key", json.dumps(request))

    def test_png_is_lossless(self):
        image = textured(5)
        decoded = cv2.imdecode(np.frombuffer(encode_png(image), np.uint8), cv2.IMREAD_COLOR)
        self.assertTrue(np.array_equal(decoded, image))
        self.assertEqual(cv2.imdecode(np.frombuffer(encode_png(image, 2), np.uint8), 1).shape[:2],
                         (image.shape[0] * 2, image.shape[1] * 2))


class ParserTests(ShadowTestCase):
    def test_valid_answers_by_name_or_by_position_and_refusals(self):
        parsed = parse_response(body(), SCHEMA)
        self.assertEqual(parsed.get("is_coffee"), {"type": "predicate", "probability": 0.97})
        self.assertEqual(parsed.get("appearance_class")["choice"], "level1_fresh_red")
        self.assertEqual(len(parsed.get("appearance_class")["probabilities"]), 17)
        self.assertEqual(parse_response(body(names=False), SCHEMA).get("is_dry")["probability"], 0.05)
        parsed = parse_response(body(refusals=("has_mold",)), SCHEMA)
        self.assertEqual(parsed.get("has_mold"), {"type": "refusal"})
        self.assertEqual(parsed.refusals, ["has_mold"])
        self.assertEqual(parsed.usage["input_tokens"], 1200)

    def test_anything_outside_the_documented_shape_is_malformed(self):
        good = body()
        cases = []
        broken = json.loads(json.dumps(good)); broken["answers"].append(dict(broken["answers"][0])); cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"].pop(); cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][0]["name"] = "other"; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][0]["type"] = "choice"; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][1]["choice"] = "level7"; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][1]["choice"] = True; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][0]["probability"] = 1.5; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][0]["probability"] = "0.9"; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][1]["confidence"] = -0.1; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][1] = {"type": "score", "name": "appearance_class",
                                                                     "score": 1.0}; cases.append(broken)
        broken = json.loads(json.dumps(good)); broken["answers"][1]["probabilities"].append(
            {"value": "level9", "probability": 0.0}); cases.append(broken)
        nameless = body(names=False); nameless["answers"].pop(); cases.append(nameless)
        cases += [{}, {"answers": "x"}, {"answers": [1, 2]}]
        for case in cases:
            with self.assertRaises(MalformedResponse, msg=json.dumps(case)[:200]):
                parse_response(case, SCHEMA)
        nan = json.loads(json.dumps(good)); nan["answers"][0]["probability"] = math.nan
        with self.assertRaises(MalformedResponse):
            parse_response(nan, SCHEMA)

    def test_missing_choice_probabilities_count_as_zero_with_a_warning(self):
        partial = body()
        partial["answers"][1]["probabilities"] = [{"value": "level1_fresh_red", "probability": 0.9},
                                                  {"value": "uncertain", "probability": 0.1}]
        parsed = parse_response(partial, SCHEMA)
        self.assertEqual(parsed.get("appearance_class")["probabilities"]["level2_green"], 0.0)
        self.assertTrue(any(w.startswith("probabilities_missing") for w in parsed.warnings))

    def test_http_errors_are_split_into_transient_and_permanent(self):
        quota = {"error": {"code": "project_spend_limit_exceeded"}}
        row = lambda status, payload=None: (lambda c: (c.kind, c.reason, c.stop_run))(classify_http_error(status, payload))
        self.assertEqual(row(429, quota), ("permanent", "quota", True))
        # Hết hạn mức chỉ báo bằng error.type (trang error-codes, đọc 2026-10-21): dừng, không thử lại.
        self.assertEqual(row(429, {"error": {"type": "insufficient_quota", "code": "billing_x"}}),
                         ("permanent", "quota", True))
        self.assertEqual(row(429, {"error": {"code": "slow_down"}}), ("transient", "rate_limited", False))
        self.assertEqual(row(429)[0], "transient")
        for status in (500, 502, 503, 504):
            self.assertEqual(row(status)[0], "transient")
        for status, reason in ((400, "bad_request"), (401, "auth"), (403, "auth"), (302, "redirect_refused")):
            self.assertEqual(row(status), ("permanent", reason, True))
        self.assertEqual(row(404), ("permanent", "http_404", False))

    def test_retry_after_reads_seconds_and_http_dates(self):
        self.assertEqual(retry_after_seconds("2"), 2.0)
        now = datetime(2026, 10, 21, 10, 0, 0, tzinfo=timezone.utc)
        later = (now + timedelta(seconds=7)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.assertAlmostEqual(retry_after_seconds(later, now), 7.0)
        self.assertIsNone(retry_after_seconds("soon"))
        self.assertIsNone(retry_after_seconds(None))


class MappingTests(ShadowTestCase):
    def test_clean_answers_give_the_three_levels(self):
        self.assertEqual((derive().quality_level, derive().review_required), ("level1", False))
        self.assertEqual(derive(choice="level2_green").quality_level, "level2")
        result = derive(choice="level3_dry_brown", dry=0.9)
        self.assertEqual((result.quality_level, result.review_required), ("level3", False))

    def test_every_rule_in_priority_order(self):
        cases = [
            (dict(coffee=0.1), "review_required", "not_coffee"),
            (dict(coffee=0.5), "review_required", "is_coffee_uncertain"),
            (dict(refusals=("is_coffee",)), "review_required", "is_coffee_uncertain"),
            (dict(refusals=("appearance_class",)), "review_required", "appearance_refusal"),
            (dict(choice="uncertain"), "review_required", "api_uncertain"),
            (dict(confidence=0.5), "review_required", "low_confidence"),
            (dict(husk=0.05), "level3", "husk_not_intact"),
            (dict(damaged=0.9), "level3", "defect_attribute_conflict"),
            (dict(dry=0.9, choice="level2_green"), "level3", "defect_attribute_conflict"),
            (dict(refusals=("has_mold",)), "review_required", "defect_attribute_uncertain"),
            (dict(mold=0.5), "review_required", "defect_attribute_uncertain"),
            (dict(husk=0.5), "review_required", "husk_uncertain"),
            (dict(refusals=("is_husk_intact",)), "review_required", "husk_uncertain"),
            (dict(choice="level3_red_peeled", husk=0.95, damaged=0.9), "level3", "peeled_but_husk_intact"),
            # Bất định ưu tiên trước: is_coffee chưa chắc thắng mọi luật sau nó.
            (dict(coffee=0.5, husk=0.05, damaged=0.9), "review_required", "is_coffee_uncertain"),
        ]
        for kwargs, level, reason in cases:
            result = derive(**kwargs)
            self.assertEqual((result.quality_level, result.reasons), (level, [reason]), kwargs)
            self.assertTrue(result.review_required, kwargs)

    def test_choice_must_be_top_and_its_level_must_win_the_level_sums(self):
        values = SCHEMA.choices()
        probs = {v: 0.0 for v in values}
        probs.update({"level1_fresh_red": 0.4, "level3_dry_brown": 0.3, "level3_red_brown": 0.3})
        result = derive(probabilities=probs)
        self.assertEqual(result.reasons, ["level_sum_disagrees"])
        probs = {v: 0.0 for v in values}
        probs.update({"level1_fresh_red": 0.3, "level1_deep_red": 0.7})
        self.assertEqual(derive(probabilities=probs).reasons, ["choice_not_top"])

    def test_level3_with_an_unknown_attribute_stays_level3_with_a_warning(self):
        result = derive(choice="level3_black_complete", mold=0.5)
        self.assertEqual((result.quality_level, result.review_required), ("level3", False))
        self.assertIn("attribute_unknown:has_mold", result.warnings)
        self.assertEqual(derive_quality(None, SCHEMA, CFG).reasons, ["no_answer"])

    def test_mapping_sha_follows_the_thresholds(self):
        other = config(thresholds={"is_coffee": {"true_min": 0.9, "false_max": 0.2}})
        self.assertNotEqual(mapping_sha256(SCHEMA, other), mapping_sha256(SCHEMA, CFG))

    def test_an_exact_tie_for_the_top_choice_or_the_top_level_sum_is_reviewed(self):
        values = SCHEMA.choices()
        probs = {v: 0.0 for v in values}
        probs.update({"level1_fresh_red": 0.45, "level1_deep_red": 0.45, "uncertain": 0.10})
        result = derive(probabilities=probs)
        self.assertEqual((result.quality_level, result.reasons), ("review_required", ["tie"]))
        self.assertEqual(result.warnings, ["tie:choice:level1_deep_red"])
        # Hai mức cùng tổng: trước đây thứ tự trong dict chọn level1; với ngưỡng lỏng thì quả được nhận vào Mức 1.
        lenient = config(thresholds={"appearance_class": {"confidence_min": 0.6, "level_prob_min": 0.3,
                                                          "level_margin_min": 0.0}})
        probs = {v: 0.0 for v in values}
        probs.update({"level1_fresh_red": 0.40, "level3_dry_brown": 0.20, "level3_red_brown": 0.20, "uncertain": 0.20})
        result = derive_quality(parse_response(body(probabilities=probs), SCHEMA), SCHEMA, lenient)
        self.assertEqual((result.quality_level, result.reasons, result.warnings),
                         ("review_required", ["tie"], ["tie:level_sum:level3"]))
        probs["level1_fresh_red"] = 0.41  # hết hòa: luật thường chạy tiếp
        result = derive_quality(parse_response(body(probabilities=probs), SCHEMA), SCHEMA, lenient)
        self.assertEqual((result.quality_level, result.reasons), ("level1", []))

    def test_defect_questions_come_from_the_schema(self):
        extra = schema_variant(add_defects=("has_insect_holes",))
        for p, level, reasons in ((0.9, "level3", ["defect_attribute_conflict"]),
                                  (0.5, "review_required", ["defect_attribute_uncertain"]), (0.05, "level1", [])):
            result = derive_quality(parse_response(body_for(extra, has_insect_holes=p), extra), extra, CFG)
            self.assertEqual((result.quality_level, result.reasons), (level, reasons), p)
            # Câu lỗi không có ngưỡng riêng trong cấu hình: dùng ngưỡng chặt nhất của ba câu lỗi chuẩn, có cảnh báo.
            self.assertIn("threshold_default:has_insect_holes", result.warnings)
        self.assertEqual(result.to_json()["has_insect_holes"], "false")
        fewer = schema_variant(drop_defects=("has_mold",))
        result = derive_quality(parse_response(body_for(fewer), fewer), fewer, CFG)
        self.assertEqual((result.quality_level, result.to_json()["has_mold"]), ("level1", "not_asked"))


def schema_variant(add_defects=(), drop_defects=()):
    """Lược đồ mặc định có thêm hoặc bớt câu lỗi (biến thể 3.2c)."""
    raw = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    for name in add_defects:
        raw["questions"].append({"type": "predicate", "name": name, "instructions": f"Does the cherry show {name}?"})
        raw["defect_questions"].append(name)
    for name in drop_defects:
        raw["questions"] = [q for q in raw["questions"] if q["name"] != name]
        raw["defect_questions"].remove(name)
    return schema_from_dict(raw)


def body_for(schema, **probabilities):
    """Response sạch (level1) cho một lược đồ biến thể; predicate lạ mặc định 0,05."""
    known = {a["name"]: a for a in body()["answers"]}
    answers = []
    for q in schema.questions:
        answer = dict(known.get(q["name"]) or {"type": "predicate", "name": q["name"], "probability": 0.05})
        if q["name"] in probabilities:
            answer["probability"] = probabilities[q["name"]]
        answers.append(answer)
    return {"answers": answers, "model": "gpt-6-luna", "usage": {"input_tokens": 1200}}


def candidate(i, image=None, side=90, conf=0.9, overlap=0.0, border=False, track=1, group=1, behind=False, when=None):
    image = textured(i) if image is None else image
    return Candidate(frame_id=i, frame_time_s=when if when is not None else i / 30, wall_time="t", track_id=track,
                     group_id=group, behind=behind, lane=1, bbox=(0.0, 0.0, float(side), float(side)),
                     crop_box=(0, 0, side, side), detector_conf=conf, image=image, touches_border=border,
                     max_overlap_other=overlap)


class CropTests(ShadowTestCase):
    def test_buffer_keeps_copies_with_margin_and_measures_neighbours(self):
        buffer = CandidateBuffer(margin_fraction=0.15, border_px=2)
        frame = frame_with([(100, 200, 190, 300), (185, 210, 260, 300)])
        sightings = [(5, 5, False, 2, 0.9, (100.0, 200.0, 190.0, 300.0))]
        raw = [(100.0, 200.0, 190.0, 300.0), (185.0, 210.0, 260.0, 300.0)]
        buffer.add(frame, 10, 0.33, sightings, raw)
        frame[:] = 0
        taken, used, excluded = buffer.take_group(5, {5: (5, False)}, carrier=5)
        (c,) = taken
        self.assertGreater(c.image.mean(), 10)  # bản sao: xóa khung sau đó không đổi crop
        self.assertEqual(c.crop_box, (86, 185, 204, 315))
        self.assertGreater(c.max_overlap_other, 0.0)
        self.assertFalse(c.touches_border)
        self.assertEqual((used, excluded), ((5,), ()))
        self.assertEqual(len(buffer), 0)

    def test_group_collection_follows_tracker_groups_and_leaves_behind_tracks(self):
        buffer = CandidateBuffer()
        frame = frame_with([(100, 200, 190, 300)])
        box = (100.0, 200.0, 190.0, 300.0)
        buffer.add(frame, 1, 0.0, [(1, 1, False, 1, 0.9, box)], [box])  # vết đầu, sau đó bị tracker xóa
        buffer.add(frame, 2, 0.03, [(2, 2, False, 1, 0.9, box)], [box])  # vết mới, vào nhóm 1 ở lần thấy thứ 2
        buffer.add(frame, 3, 0.06, [(3, 1, True, 1, 0.9, box)], [box])  # vết bám đuôi (behind)
        buffer.add(frame, 4, 0.09, [(9, 9, False, 2, 0.9, box)], [box])  # hạt khác
        groups = {2: (1, False), 3: (1, True), 9: (9, False)}
        taken, used, excluded = buffer.take_group(1, groups, carrier=2)
        self.assertEqual([c.track_id for c in taken], [1, 2])
        self.assertEqual((used, excluded), ((1, 2), (3,)))
        self.assertEqual(len(buffer), 2)  # vết behind và hạt khác vẫn còn
        # Vết bám đuôi tách nhóm thành hạt riêng: ITEM sau của nó lấy được crop (theo nhóm, không cần biết carrier).
        taken, used, _ = buffer.take_group(3, {3: (3, False), 9: (9, False)})
        self.assertEqual(used, (3,))

    def test_the_carrier_always_gets_its_own_crops_even_when_it_is_a_behind_track(self):
        # GateTracker chọn vết mang lệnh là vết thấy hạt nhiều nhất trong nhóm, kể cả một vết behind.
        buffer = CandidateBuffer()
        frame = frame_with([(100, 200, 190, 300)])
        box = (100.0, 200.0, 190.0, 300.0)
        buffer.add(frame, 1, 0.0, [(3, 3, False, 1, 0.9, box)], [box])  # vết gốc của nhóm 3, sau đó bị xóa
        for i in range(2, 8):
            buffer.add(frame, i, i / 30, [(5, 3, True, 1, 0.9, box)], [box])  # vết 5 vào nhóm 3 từ phía sau
        buffer.add(frame, 8, 8 / 30, [(7, 3, True, 1, 0.9, box)], [box])  # một vết bám đuôi khác của nhóm 3
        groups = {5: (3, True), 7: (3, True)}
        taken, used, excluded = buffer.take_group(3, groups, carrier=5)
        self.assertEqual([c.frame_id for c in taken], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual((used, excluded), ((3, 5), (7,)))
        self.assertEqual(len(buffer), 1)  # chỉ còn lần thấy của vết behind KHÔNG mang lệnh
        # Cách gọi cũ (không biết carrier) vẫn chạy: vết behind không bao giờ bị lấy.
        taken, used, excluded = buffer.take_group(3, {7: (3, True)})
        self.assertEqual((taken, used, excluded), ([], (), (7,)))

    def test_prune_drops_only_lost_old_groups(self):
        buffer = CandidateBuffer(keep_s=2.0)
        frame = frame_with([(100, 200, 190, 300)])
        box = (100.0, 200.0, 190.0, 300.0)
        buffer.add(frame, 1, 0.0, [(1, 1, False, 1, 0.9, box)], [box])
        buffer.add(frame, 2, 0.0, [(2, 2, False, 1, 0.9, box)], [box])
        self.assertEqual(buffer.prune({1: (1, False)}, 1.0), 0)  # chưa đủ 2 s
        self.assertEqual(buffer.prune({1: (1, False)}, 3.0), 1)  # vết 2 mất, nhóm 2 không còn ai, quá 2 s
        self.assertEqual(buffer.prune({}, 3.0), 1)
        self.assertEqual((len(buffer), buffer.expired_groups), (0, 2))

    def test_stable_crop_needs_enough_good_sightings_and_picks_the_sharpest(self):
        sharp, soft = textured(1), textured(1, blur=3)
        self.assertGreater(sharpness(sharp), sharpness(soft))
        cands = [candidate(1, soft), candidate(2, sharp), candidate(3, soft)]
        best, why, stats = select_stable_crop(cands, RULES, 3)
        self.assertEqual((best.frame_id, why, stats["eligible_candidates"]), (2, None, 3))
        bad = [candidate(1, side=40), candidate(2, border=True), candidate(3, conf=0.3), candidate(4, overlap=0.5),
               candidate(5, np.zeros((90, 90, 3), np.uint8)), candidate(6)]
        best, why, stats = select_stable_crop(bad, RULES, 2)
        self.assertEqual((best, why), (None, "no_stable_crop"))
        self.assertEqual(stats["rejected"], {"too_small": 1, "touches_border": 1, "low_detector_conf": 1,
                                             "neighbour_overlap": 1, "exposure": 1})

    def test_phash_tells_same_from_different(self):
        image = textured(4)
        self.assertEqual(hamming(phash64(image), phash64(image.copy())), 0)
        self.assertGreater(hamming(phash64(image), phash64(textured(9))), 10)


def job(seq, lane=1, when=1.0, predicted=False, cands=()):
    run = RunInfo("replay", "r")
    return ShadowJob(fruit_key=f"r:{seq}", run=run, seq=seq, track_id=seq, group_id=seq, member_track_ids=(seq,),
                     excluded_behind_track_ids=(), lane=lane, predicted=predicted, local_event={}, candidates=cands,
                     item_frame_id=None, item_when_s=when, created_s=time.monotonic(),
                     deadline_s=time.monotonic() + 30)


class LedgerAndGuardTests(ShadowTestCase):
    def test_ledger_allows_only_the_documented_edges_and_one_retry(self):
        ledger = FruitLedger(max_attempts=2)
        self.assertTrue(ledger.begin("a"))
        self.assertFalse(ledger.begin("a"))
        with self.assertRaises(LedgerError):
            ledger.transition("a", RequestState.SUCCEEDED)
        ledger.transition("a", RequestState.PENDING)
        ledger.transition("a", RequestState.RETRYABLE)
        ledger.transition("a", RequestState.PENDING)
        ledger.transition("a", RequestState.RETRYABLE)
        with self.assertRaises(LedgerError):
            ledger.transition("a", RequestState.PENDING)  # lần gửi thứ 3
        ledger.transition("a", RequestState.REVIEW)
        with self.assertRaises(LedgerError):
            ledger.transition("a", RequestState.PENDING)
        self.assertEqual((ledger.attempts("a"), ledger.open_keys()), (2, []))
        self.assertTrue(ledger.begin("b"))
        self.assertEqual(ledger.open_keys(), ["b"])

    def test_guard_drops_only_the_predicted_twin_in_a_nearby_lane(self):
        guard = DuplicateGuard(ttl_s=1.0)
        image = textured(2)
        real = job(1, lane=2, when=10.3, cands=(candidate(1, image),))
        twin = job(2, lane=1, when=10.0, predicted=True, cands=(candidate(2, image),))
        guard.register(twin)
        guard.register(real)
        pick = lambda cands: cands[-1] if cands else None
        self.assertEqual(guard.check(twin, twin.candidates[-1], pick), 1)
        self.assertIsNone(guard.check(real, real.candidates[-1], pick))
        far = job(3, lane=1, when=12.0, predicted=True, cands=(candidate(3, image),))
        guard.register(far)
        self.assertIsNone(guard.check(far, far.candidates[-1], pick))
        other = job(4, lane=2, when=10.35, predicted=True, cands=(candidate(4, textured(9)),))
        guard.register(other)
        self.assertIsNone(guard.check(other, other.candidates[-1], pick))  # ảnh khác hẳn

    def test_two_real_items_in_one_lane_are_only_counted(self):
        guard = DuplicateGuard(ttl_s=1.0)
        guard.register(job(1, lane=1, when=5.0))
        guard.register(job(2, lane=1, when=5.28))
        self.assertEqual(guard.same_lane_close_pairs, 1)
        self.assertIsNone(guard.check(job(2, lane=1, when=5.28), candidate(1), lambda c: None))

    def test_guard_memory_stays_bounded_and_crops_are_dropped_once_hashed(self):
        guard = DuplicateGuard(ttl_s=1.0)
        pick = lambda cands: cands[-1] if cands else None
        image = textured(3)
        for seq in range(1, 401):  # 400 ITEM, mỗi 0,5 s theo `when`; mỗi job check rồi xong như ở worker
            item = job(seq, lane=1 + seq % 4, when=seq * 0.5, predicted=seq % 5 == 0, cands=(candidate(seq, image),))
            guard.register(item)
            guard.check(item, item.candidates[-1], pick)
            guard.release(seq, pick)
        self.assertLessEqual(len(guard), 5)  # chỉ các ITEM trong ttl_s + lề (2 s) của ITEM mới nhất
        self.assertTrue(all(row[3] is None for row in guard._jobs.values()))  # chỉ còn pHash, không còn crop
        self.assertEqual(guard.evicted, 400 - len(guard))

    def test_a_late_check_still_sees_its_twin_after_many_later_items(self):
        guard = DuplicateGuard(ttl_s=1.0)
        image = textured(2)
        pick = lambda cands: cands[-1] if cands else None
        twin = job(1, lane=1, when=10.0, predicted=True, cands=(candidate(1, image),))
        real = job(2, lane=2, when=10.3, cands=(candidate(2, image),))
        guard.register(twin)
        guard.register(real)
        guard.release(2, pick)
        for seq in range(3, 60):  # job dự đoán còn chờ (hàng đợi dài): các ITEM sau không đẩy ITEM gốc ra
            later = job(seq, lane=4, when=10.3 + seq, cands=(candidate(seq, textured(seq)),))
            guard.register(later)
            guard.release(seq, pick)
        self.assertEqual(guard.check(twin, twin.candidates[-1], pick), 2)
        guard.release(1, pick)
        guard.register(job(99, lane=4, when=200.0))
        self.assertEqual(len(guard), 1)


class BudgetTests(ShadowTestCase):
    def test_run_cap_and_cost_cap(self):
        budget = Budget(config(budget={"max_requests_per_run": 2}))
        self.assertEqual([budget.reserve(), budget.reserve(), budget.reserve()], [None, None, "budget_exhausted"])
        budget = Budget(config(budget={"max_estimated_usd_per_day": 0.0003}))  # 2.000 token x 0,1 $/1M = 0,0002 $
        self.assertEqual([budget.reserve(), budget.reserve()], [None, "budget_exhausted"])

    def test_daily_file_is_shared_between_runs_and_waits_for_the_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            # Chỉ client http ghi trạng thái (bind_approval); thư mục trạng thái là thư mục tạm của test.
            cfg = config(budget={"max_requests_per_day": 3, "lock_wait_s": 0.2})
            first, second, late = (Budget(cfg, today=day) for day in ("2026-10-21", "2026-10-21", "2026-10-22"))
            for budget in (first, second, late):
                budget.bind_approval("a" * 64, max_requests=100, max_usd=1.0, state_dir=folder)
            self.assertEqual([first.reserve(), first.reserve(), second.reserve(), second.reserve()],
                             [None, None, None, "budget_exhausted"])
            state = json.loads((Path(folder) / "budget-2026-10-21.json").read_text())
            self.assertEqual(state["requests"], 3)
            first.settle(1000)
            self.assertLess(json.loads((Path(folder) / "budget-2026-10-21.json").read_text())["usd"], state["usd"])
            (Path(folder) / "budget.lock").write_text("")
            self.assertEqual(late.reserve(), "budget_lock_timeout")


class GateAndSecretTests(ShadowTestCase):
    def source(self):
        return SourceInfo("clip", "do.mp4", ("a" * 64,))

    def test_fake_is_offline_and_http_without_every_lock_is_null(self):
        client, report = open_client(CFG, GateFlags(), self.source(), SCHEMA.sha256, "m")
        self.assertIsInstance(client, FakeDecisionsClient)
        client, report = open_client(CFG, GateFlags(client="http"), self.source(), SCHEMA.sha256, "m")
        self.assertIsInstance(client, NullDecisionsClient)
        joined = " | ".join(report.reasons)
        for words in ("client khác", "allow_network", "--allow-network", "--allow-upload", "--confirmation",
                      "thiếu file duyệt"):
            self.assertIn(words, joined)

    def test_http_opens_only_with_config_flags_a_matching_approval_and_the_key(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg0 = config(client="http", network={"allow_network": True})
            mapping = mapping_sha256(SCHEMA, cfg0)
            # Upload manifest của lần dry-run (tests/test_decisions_gate.py thử kỹ phần này).
            manifest = {"crops": [{"seq": 1, "sha256": "c" * 64}], "count": 1, "crop_variant": "x1",
                        "decision_schema_sha256": SCHEMA.sha256, "mapping_sha256": mapping,
                        "runs": [{"clip_sha256": ["a" * 64]}]}
            manifest_path = Path(folder) / "upload-manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            approval = {"status": "approved", "scope": "decisions_api_shadow_crop_upload", "provider": "OpenAI",
                        "endpoint": "/v1/decisions", "model": "gpt-6-luna", "decision_schema_sha256": SCHEMA.sha256,
                        "mapping_sha256": mapping, "label_source_allowed": False, "actuator_control_granted": False,
                        "test_media_allowed": False, "derived_crops_only": True,
                        "allowed_sources": [{"name": "do.mp4", "sha256": "a" * 64}], "max_requests": 20,
                        "max_usd": 1.0, "max_sends_per_fruit": 1, "crop_variants": ["x1"],
                        "upload_manifest_sha256": sha256_file(manifest_path), "api_key_env": "OPENAI_API_KEY"}
            path = Path(folder) / "approval.json"
            path.write_text(json.dumps(approval), encoding="utf-8")
            cfg = config(client="http", network={"allow_network": True, "approval_sha256": sha256_file(path)})
            flags = GateFlags(client="http", allow_network=True, allow_upload=True, confirmation=CONFIRMATION,
                              approval_path=str(path), upload_manifest_path=str(manifest_path))
            client, report = open_client(cfg, flags, self.source(), SCHEMA.sha256, mapping, environ={})
            self.assertIsInstance(client, NullDecisionsClient)
            self.assertIn("OPENAI_API_KEY", " ".join(report.reasons))
            # Client thật: key của dịch vụ khác (giá trị giả) không mở được khóa 4, chỉ OPENAI_API_KEY mới mở.
            client, report = open_client(cfg, flags, self.source(), SCHEMA.sha256, mapping,
                                         environ={"HF_TOKEN": "hf-fake-not-secret"})
            self.assertIsInstance(client, NullDecisionsClient)
            self.assertIn("thiếu biến môi trường OPENAI_API_KEY", " ".join(report.reasons))
            client, report = open_client(cfg, flags, self.source(), SCHEMA.sha256, mapping,
                                         environ={"OPENAI_API_KEY": "test-key-not-secret"})
            self.assertIsInstance(client, HttpDecisionsClient)  # chỉ dựng, KHÔNG gửi gì
            self.assertEqual((report.client, report.caps["max_requests"]), ("http", 20))
            self.assertEqual(report.allowed_crop_sha256, frozenset({"c" * 64}))
            self.assertNotIn("test-key-not-secret", repr(client) + json.dumps(report.to_json()))
            other = SourceInfo("clip", "x.mp4", ("b" * 64,))
            client, report = open_client(cfg, flags, other, SCHEMA.sha256, mapping,
                                         environ={"OPENAI_API_KEY": "test-key-not-secret"})
            self.assertIsInstance(client, NullDecisionsClient)
            self.assertIn("allowed_sources", " ".join(report.reasons))
            client, report = open_client(cfg, flags, self.source(), "other-schema", mapping,
                                         environ={"OPENAI_API_KEY": "test-key-not-secret"})
            self.assertIsInstance(client, NullDecisionsClient)

    def test_secrets_never_show(self):
        secret = _Secret("sk-live-abcdef123456")
        self.assertEqual(repr(secret), "***")
        self.assertEqual(f"{secret}", "***")
        self.assertNotIn("abcdef", redact("Authorization: Bearer sk-live-abcdef123456 failed", secret))
        self.assertNotIn("OPENAI_API_KEY", json.dumps(CFG.data).replace('"OPENAI_API_KEY"', ""))

    def test_toy_answers_have_the_documented_shape(self):
        request = build_request(encode_png(textured(1)), SCHEMA, CFG)
        parsed = parse_response(toy_answers(request), SCHEMA)
        self.assertEqual(set(parsed.answers), {q["name"] for q in SCHEMA.questions})


if __name__ == "__main__":
    unittest.main()
