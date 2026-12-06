# 안전점수 규칙 (score_analyzer.py)과 코칭 연결 (coaching_analyzer.py)

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import score_analyzer as sa  # noqa: E402
from coaching_analyzer import generate_coaching  # noqa: E402

EMPTY = {"matched_events": [], "unmatched_video_events": [], "unmatched_sensor_events": []}


def fusion(video=(), sensor=(), matched=()):
    return {"matched_events": list(matched), "unmatched_video_events": list(video), "unmatched_sensor_events": list(sensor)}


def speed(*events):
    return {"risk_events": list(events), "speed_summary": {"distance_km": 2.0}}


def overspeed(over, seconds, limit=60, event_type="overspeed"):
    return {
        "event_type": event_type, "timestamp": 10.0, "risk_score": 0.6, "duration_sec": seconds,
        "speed_limit_kmh": limit, "max_speed_kmh": limit + over, "max_over_limit_kmh": over,
    }


class EventPenaltyTest(unittest.TestCase):
    def test_no_events_is_full_score(self):
        result = sa.calculate_safety_score(EMPTY)
        self.assertEqual(result["safety_score"], 100.0)
        self.assertEqual(result["grade"], "excellent")
        self.assertEqual(result["penalty_details"], [])

    def test_penalty_runs_from_base_at_threshold_to_max_at_worst(self):
        low, high = sa.PENALTY_RANGES["hard_braking"]
        for risk, expected in [(0.5, low), (0.75, (low + high) / 2), (1.0, high), (0.2, low)]:
            result = sa.calculate_safety_score(fusion(sensor=[{"event_type": "hard_braking", "timestamp": 3, "risk_score": risk}]))
            self.assertAlmostEqual(result["total_penalty"], expected, places=2, msg=f"risk {risk}")

    def test_unknown_event_type_uses_default_range(self):
        result = sa.calculate_safety_score(fusion(video=[{"event_type": "something_new", "timestamp": 1, "risk_score": 0.5}]))
        self.assertEqual(result["total_penalty"], sa.DEFAULT_RANGE[0])

    def test_reason_describes_evidence(self):
        result = sa.calculate_safety_score(fusion(
            video=[
                {"event_type": "front_vehicle_risk", "timestamp": 1, "risk_score": 0.9, "evidence": {"time_to_collision_sec": 1.13}},
                {"event_type": "lane_departure", "timestamp": 10, "risk_score": 0.6, "evidence": {"direction": "left"}},
            ],
            sensor=[{"event_type": "hard_braking", "timestamp": 20, "risk_score": 0.6, "peak_accel_g": -0.37}],
        ))
        reasons = {d["event_type"]: d["reason"] for d in result["penalty_details"]}
        self.assertEqual(reasons["front_vehicle_risk"], "충돌 예상 1.1초")
        self.assertEqual(reasons["lane_departure"], "왼쪽으로 벗어남")
        self.assertEqual(reasons["hard_braking"], "G센서 최대 0.37g")

    def test_details_are_sorted_by_penalty_and_score_never_negative(self):
        events = [{"event_type": "pedestrian_risk", "timestamp": t * 10, "risk_score": 1.0} for t in range(6)]
        events.append({"event_type": "lane_departure", "timestamp": 100, "risk_score": 0.5})
        result = sa.calculate_safety_score(fusion(video=events))
        penalties = [d["penalty"] for d in result["penalty_details"]]
        self.assertEqual(penalties, sorted(penalties, reverse=True))
        self.assertEqual(result["safety_score"], 0.0)
        self.assertEqual(result["grade"], "danger")


class CombinedAndRepeatedTest(unittest.TestCase):
    def test_video_and_sensor_at_once_cost_both_penalties(self):
        matched = {
            "video_event_type": "front_vehicle_risk", "sensor_event_type": "hard_braking",
            "video_timestamp": 5.0, "video_risk_score": 0.8, "sensor_risk_score": 0.7, "fusion_risk_score": 0.75,
        }
        together = sa.calculate_safety_score(fusion(matched=[matched]))
        apart = sa.calculate_safety_score(fusion(
            video=[{"event_type": "front_vehicle_risk", "timestamp": 5.0, "risk_score": 0.8}],
            sensor=[{"event_type": "hard_braking", "timestamp": 40.0, "risk_score": 0.7}],
        ))
        self.assertAlmostEqual(together["total_penalty"], apart["total_penalty"], places=1)
        detail = together["penalty_details"][0]
        self.assertEqual(detail["event_type"], "front_vehicle_risk+hard_braking")
        self.assertEqual(detail["reason"], "영상·센서 동시")
        self.assertEqual(together["penalty_breakdown"]["matched_event_penalty"], together["total_penalty"])

    def test_same_kind_within_three_seconds_counts_once(self):
        result = sa.calculate_safety_score(fusion(video=[
            {"event_type": "pedestrian_risk", "timestamp": 0.2, "risk_score": 0.75},
            {"event_type": "pedestrian_risk", "timestamp": 0.2, "risk_score": 0.74},
            {"event_type": "pedestrian_risk", "timestamp": 1.0, "risk_score": 0.55},
        ]))
        self.assertEqual(len(result["penalty_details"]), 1)
        kept = result["penalty_details"][0]
        self.assertEqual(kept["risk_score"], 0.75)
        self.assertEqual(kept["merged_count"], 3)

    def test_same_kind_far_apart_counts_twice(self):
        result = sa.calculate_safety_score(fusion(sensor=[
            {"event_type": "hard_braking", "timestamp": 3, "risk_score": 0.6},
            {"event_type": "hard_braking", "timestamp": 13, "risk_score": 0.6},
        ]))
        self.assertEqual(len(result["penalty_details"]), 2)
        self.assertNotIn("merged_count", result["penalty_details"][0])

    def test_different_kinds_and_time_bases_are_not_merged(self):
        result = sa.calculate_safety_score(fusion(
            video=[{"event_type": "lane_departure", "timestamp": 5.0, "risk_score": 0.6}],
            # 센서 시각은 기준이 달라 같은 숫자라도 같은 순간이 아니다
            sensor=[{"event_type": "hard_cornering", "timestamp": 5.0, "risk_score": 0.6},
                    {"event_type": "hard_braking", "timestamp": 5.5, "risk_score": 0.6}],
        ))
        self.assertEqual(len(result["penalty_details"]), 3)

    def test_combined_moment_absorbs_extra_video_detection_of_same_vehicle(self):
        result = sa.calculate_safety_score(fusion(
            matched=[{"video_event_type": "front_vehicle_risk", "sensor_event_type": "hard_braking",
                      "video_timestamp": 5.0, "video_risk_score": 0.8, "sensor_risk_score": 0.7}],
            video=[{"event_type": "front_vehicle_risk", "timestamp": 6.0, "risk_score": 0.6}],
        ))
        self.assertEqual(len(result["penalty_details"]), 1)
        self.assertEqual(result["penalty_details"][0]["source"], "fusion")


class OverspeedPenaltyTest(unittest.TestCase):
    def penalty(self, event):
        return sa.calculate_safety_score(EMPTY, speed(event))["penalty_details"][0]

    def test_just_over_margin_short(self):
        self.assertAlmostEqual(self.penalty(overspeed(20, 4))["penalty"], 10.0)

    def test_more_excess_costs_more(self):
        self.assertAlmostEqual(self.penalty(overspeed(30, 4))["penalty"], 15.0)

    def test_excess_part_is_capped(self):
        self.assertAlmostEqual(self.penalty(overspeed(90, 4))["penalty"], sa.OVERSPEED_MAX)

    def test_longer_than_ten_seconds_adds_time_penalty(self):
        self.assertAlmostEqual(self.penalty(overspeed(20, 40))["penalty"], 13.0)
        self.assertAlmostEqual(self.penalty(overspeed(20, 1000))["penalty"], 10.0 + sa.OVERSPEED_DURATION_MAX)

    def test_long_overspeed_takes_full_time_penalty(self):
        detail = self.penalty(overspeed(45, 200, limit=100, event_type="long_overspeed"))
        self.assertAlmostEqual(detail["penalty"], 10 + 0.5 * 25 + sa.OVERSPEED_DURATION_MAX)
        self.assertEqual(detail["reason"], "제한 100 · 최고 145km/h (+45) · 200초")

    def test_old_results_without_excess_fall_back_to_risk(self):
        detail = self.penalty({"event_type": "overspeed", "timestamp": 0, "risk_score": 0.67, "duration_sec": 4})
        self.assertAlmostEqual(detail["penalty"], 10 + 0.5 * (0.17 * 60), places=1)
        self.assertEqual(detail["reason"], "제한 +30km/h · 4초")

    def test_overspeed_is_never_merged(self):
        result = sa.calculate_safety_score(EMPTY, speed(overspeed(25, 5), {**overspeed(25, 5), "timestamp": 11.0}))
        self.assertEqual(len(result["penalty_details"]), 2)


class GradeAndSummaryTest(unittest.TestCase):
    def test_grade_boundaries(self):
        cases = [(100, "excellent"), (90, "excellent"), (89.9, "good"), (80, "good"), (79.9, "normal"),
                 (70, "normal"), (60, "caution"), (59.9, "danger"), (0, "danger")]
        for score, grade in cases:
            self.assertEqual(sa.get_score_grade(score), grade, msg=score)

    def test_events_per_100km_needs_at_least_1km(self):
        result = sa.calculate_safety_score(EMPTY, {"risk_events": [overspeed(25, 5)], "speed_summary": {"distance_km": 2.0}})
        self.assertEqual(result["events_per_100km"], 50.0)
        short = sa.calculate_safety_score(EMPTY, {"risk_events": [overspeed(25, 5)], "speed_summary": {"distance_km": 0.5}})
        self.assertIsNone(short["events_per_100km"])

    def test_driver_summary_weights_by_distance(self):
        trips = [
            {"safety_score": 100.0, "distance_km": 9.0, "penalty_details": []},
            {"safety_score": 50.0, "distance_km": 1.0, "penalty_details": [{}, {}]},
        ]
        summary = sa.summarize_driver(trips)
        self.assertEqual(summary["distance_weighted_score"], 95.0)
        self.assertEqual(summary["events_per_100km"], 20.0)
        self.assertEqual(summary["grade"], "excellent")


class CoachingTest(unittest.TestCase):
    def test_coaching_follows_largest_penalty_first(self):
        fused = fusion(
            video=[{"event_type": "lane_departure", "timestamp": 3, "risk_score": 0.55}],
            sensor=[{"event_type": "hard_braking", "timestamp": 20, "risk_score": 0.9}],
        )
        score = sa.calculate_safety_score(fused)
        coaching = generate_coaching(fused, score)
        self.assertEqual(coaching["grade"], score["grade"])
        self.assertEqual(coaching["focus_areas"][0]["event_type"], "hard_braking")
        self.assertEqual(coaching["total_risk_events"], 2)

    def test_clean_trip_gets_encouragement(self):
        coaching = generate_coaching(EMPTY, sa.calculate_safety_score(EMPTY))
        self.assertEqual(coaching["focus_areas"], [])
        self.assertEqual(len(coaching["recommendations"]), 1)


if __name__ == "__main__":
    unittest.main()
