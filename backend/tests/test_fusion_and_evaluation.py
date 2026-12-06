# 영상·센서 묶기 (fusion_analyzer.py)와 정확도 평가 채점 (evaluation.py)

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import evaluation  # noqa: E402
from fusion_analyzer import analyze_fusion  # noqa: E402


def video(*events):
    return {"risk_events": [{"event_type": t, "timestamp": s, "risk_score": r} for t, s, r in events]}


sensor = video


class FusionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = str(Path(self.tmp.name) / "fusion.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_offset_moves_sensor_time_onto_video_time(self):
        # 센서 3.2초 + (센서 시작이 영상보다 2초 늦음) = 영상 5.2초 → 영상 5.0초와 1초 안
        v = video(("front_vehicle_risk", 5.0, 0.8))
        s = sensor(("hard_braking", 3.2, 0.6))
        matched = analyze_fusion(v, s, self.out, sensor_offset_sec=2.0)
        self.assertEqual(len(matched["matched_events"]), 1)
        event = matched["matched_events"][0]
        self.assertEqual((event["video_event_index"], event["sensor_event_index"]), (0, 0))
        self.assertAlmostEqual(event["fusion_risk_score"], 0.7)

        apart = analyze_fusion(v, s, self.out, sensor_offset_sec=0.0)
        self.assertEqual(apart["matched_events"], [])
        self.assertEqual(len(apart["unmatched_video_events"]), 1)
        self.assertEqual(len(apart["unmatched_sensor_events"]), 1)

    def test_each_sensor_event_is_used_once_and_nearest_wins(self):
        v = video(("front_vehicle_risk", 5.0, 0.8), ("pedestrian_risk", 5.4, 0.7))
        s = sensor(("hard_braking", 5.3, 0.6))
        result = analyze_fusion(v, s, self.out)
        self.assertEqual(len(result["matched_events"]), 1)
        self.assertEqual(result["matched_events"][0]["video_event_type"], "front_vehicle_risk")
        self.assertEqual([e["event_type"] for e in result["unmatched_video_events"]], ["pedestrian_risk"])

    def test_writes_result_file(self):
        analyze_fusion(video(), sensor(), self.out)
        self.assertEqual(json.loads(Path(self.out).read_text(encoding="utf-8"))["matched_events"], [])


class MatchTest(unittest.TestCase):
    def test_closest_pairs_first_one_to_one(self):
        truth = [{"time": 10.0}, {"time": 11.0}]
        preds = [{"time": 10.8}, {"time": 30.0}]
        matched, missed, false_alarms = evaluation.match(truth, preds, tolerance=2.0)
        # 10.8은 11.0과 더 가깝다
        self.assertEqual(matched, [({"time": 11.0}, {"time": 10.8})])
        self.assertEqual(missed, [{"time": 10.0}])
        self.assertEqual(false_alarms, [{"time": 30.0}])

    def test_interval_event_matches_anywhere_inside(self):
        truth = [{"time": 40.0}]
        preds = [{"time": 23.0, "length": 20.0}]  # 23~43초 과속
        matched, missed, _ = evaluation.match(truth, preds, tolerance=2.0)
        self.assertEqual(len(matched), 1)
        self.assertEqual(missed, [])

    def test_outside_tolerance(self):
        matched, missed, false_alarms = evaluation.match([{"time": 10.0}], [{"time": 12.5}], tolerance=2.0)
        self.assertEqual((matched, len(missed), len(false_alarms)), ([], 1, 1))

    def test_scores(self):
        self.assertEqual(evaluation.scores(1, 0, 1), {"precision": 1.0, "recall": 0.5, "f1": 0.667})
        self.assertEqual(evaluation.scores(0, 2, 3), {"precision": 0.0, "recall": 0.0, "f1": 0.0})
        # 정답도 탐지도 없으면 계산할 수 없다
        self.assertEqual(evaluation.scores(0, 0, 0), {"precision": None, "recall": None, "f1": None})
        self.assertEqual(evaluation.scores(0, 0, 2)["precision"], None)


class LabelFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(evaluation, "LABEL_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_rejects_paths_outside_the_label_folder(self):
        for name in ["../secret.mp4", "a/b.mp4", "..", ""]:
            with self.assertRaises(ValueError, msg=name):
                evaluation.label_path(name)

    def test_save_sorts_events_and_round_trips(self):
        saved = evaluation.save_label("MDR_20261201_085740F.mp4", {
            "complete": True,
            "events": [{"time": 23.4, "category": "overspeed"}, {"time": 3.0, "category": "braking"}],
        })
        self.assertEqual([e["time"] for e in saved["events"]], [3.0, 23.4])
        loaded = evaluation.load_label("MDR_20261201_085740F.mp4")
        self.assertEqual(loaded["events"], saved["events"])
        self.assertTrue(loaded["complete"])
        self.assertEqual([item["video"] for item in evaluation.list_labels()], ["MDR_20261201_085740F.mp4"])

    def test_rejects_unknown_category_and_bad_time(self):
        for event in [{"time": 1.0, "category": "teleport"}, {"time": -1, "category": "braking"}, {"time": "x", "category": "braking"}]:
            with self.assertRaises(ValueError, msg=event):
                evaluation.save_label("clip.mp4", {"events": [event]})


class CategoryTest(unittest.TestCase):
    def test_every_analyzer_event_type_has_a_category(self):
        for event_type in ["front_vehicle_risk", "pedestrian_risk", "lane_departure", "side_vehicle_risk",
                           "hard_braking", "hard_deceleration", "hard_acceleration", "hard_cornering",
                           "overspeed", "long_overspeed"]:
            self.assertIn(event_type, evaluation.TYPE_TO_CATEGORY, event_type)

    def test_sensor_and_gps_categories_skip_clips_without_that_data(self):
        clip = {"has_accel": False, "has_gps": False}
        self.assertFalse(evaluation.applicable("braking", clip, link_dir=Path(".")))
        self.assertFalse(evaluation.applicable("overspeed", clip, link_dir=Path(".")))
        self.assertTrue(evaluation.applicable("lane_departure", clip, link_dir=None))


if __name__ == "__main__":
    unittest.main()
