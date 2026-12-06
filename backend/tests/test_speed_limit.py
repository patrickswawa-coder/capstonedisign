# 과속 판단 (speed_limit.py)
#   도로 고르기, 제한속도가 내려가는 곳의 감속 여유, 과속 구간 묶기,
#   그리고 작은 가짜 표준노드링크 파일로 처음부터 끝까지

import csv
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import speed_limit as sl  # noqa: E402

try:
    import pyproj
    import shapefile
except ImportError:  # 과속 판단 패키지가 없으면 처음부터 끝까지 테스트만 건너뛴다
    pyproj = shapefile = None

T0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)


def point(second, speed, limit):
    return {"time": T0 + timedelta(seconds=second), "speed": float(speed), "limit": limit}


class GeometryTest(unittest.TestCase):
    def test_angle_gap_wraps_around_north(self):
        self.assertEqual(sl.angle_gap(350, 10), 20)
        self.assertEqual(sl.angle_gap(10, 190), 180)

    def test_point_segment_distance_and_bearing(self):
        distance, bearing = sl.point_segment(10, 50, 0, 0, 0, 100)
        self.assertAlmostEqual(distance, 10)
        self.assertAlmostEqual(bearing, 0)
        distance, _ = sl.point_segment(0, 130, 0, 0, 0, 100)  # 끝점 밖은 끝점까지 거리
        self.assertAlmostEqual(distance, 30)


class MatchPointTest(unittest.TestCase):
    def setUp(self):
        # 북쪽으로 가는 차로(제한 100)와 8m 옆 남쪽으로 가는 반대 차로(제한 80)
        self.links = [
            {"name": "북행", "max_spd": 100.0, "points": [[0, 0], [0, 500]]},
            {"name": "남행", "max_spd": 80.0, "points": [[8, 500], [8, 0]]},
            {"name": "옆길", "max_spd": 30.0, "points": [[25, 0], [25, 500]]},
        ]
        self.segments, self.grid = sl.build_segment_index(self.links)

    def match(self, x, y, heading, prev=None):
        return sl.match_point(x, y, heading, self.links, self.segments, self.grid, prev)

    def test_prefers_road_going_the_same_way(self):
        # 반대 차로가 더 가깝지만 진행 방향이 반대
        self.assertEqual(self.match(6, 200, heading=0)[0], "북행")

    def test_roads_too_close_to_tell_apart_use_higher_limit(self):
        # x=15: 옆길 10m, 북행 15m → 10m 안쪽 차이라 GPS로 구분할 수 없으니 높은 제한속도
        self.assertEqual(self.match(15, 200, heading=0), ("옆길", 100.0))

    def test_clearly_nearer_road_wins(self):
        self.assertEqual(self.match(2, 200, heading=0), ("북행", 100.0))
        # x=21: 옆길 4m, 북행 21m → 옆길만
        self.assertEqual(self.match(21, 200, heading=0), ("옆길", 30.0))

    def test_nothing_within_radius(self):
        self.assertIsNone(self.match(200, 200, heading=0))


class SlowdownTest(unittest.TestCase):
    def test_limit_drop_comes_down_gradually(self):
        points = [point(0, 90, 100), point(1, 90, 60), point(2, 90, 60), point(10, 90, 60)]
        sl.apply_slowdown(points)
        self.assertEqual([p["allowed"] for p in points], [100, 92.5, 85.0, 60])

    def test_limit_rise_applies_at_once(self):
        points = [point(0, 50, 60), point(1, 50, 100)]
        sl.apply_slowdown(points)
        self.assertEqual(points[1]["allowed"], 100)

    def test_unknown_limit_in_between_keeps_counting_time(self):
        points = [point(0, 90, 100), point(1, 90, None), point(3, 90, 60)]
        sl.apply_slowdown(points)
        self.assertIsNone(points[1]["allowed"])
        self.assertEqual(points[2]["allowed"], 100 - 7.5 * 3)


class FindOverspeedTest(unittest.TestCase):
    def events(self, speeds, limit=60):
        points = [point(i, v, limit) for i, v in enumerate(speeds)]
        sl.apply_slowdown(points)
        return sl.find_overspeed(points, T0)

    def test_shorter_than_three_seconds_is_dropped(self):
        self.assertEqual(self.events([70, 85, 85, 70]), [])

    def test_three_seconds_over_is_one_event(self):
        [event] = self.events([70, 85, 90, 85, 70])
        self.assertEqual(event["event_type"], "overspeed")
        self.assertEqual(event["timestamp"], 1.0)
        self.assertEqual(event["duration_sec"], 3.0)
        self.assertEqual(event["max_over_limit_kmh"], 30.0)
        self.assertEqual(event["speed_limit_kmh"], 60)

    def test_short_dip_is_joined_into_one_event(self):
        events = self.events([85, 85, 85, 70, 70, 85, 85, 85])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["duration_sec"], 8.0)

    def test_three_minutes_is_long_overspeed(self):
        [event] = self.events([90] * 181)
        self.assertEqual(event["event_type"], "long_overspeed")

    def test_slowing_down_into_lower_limit_is_not_overspeed(self):
        # 100 → 60 구간에 들어가며 초당 3~5km/h씩 줄이는 차 (실제 진출로 주행과 같은 모양)
        points = [point(0, 92, 100), point(1, 92, 100)]
        points += [point(2 + i, v, 60) for i, v in enumerate([90.3, 87.8, 85.8, 81.1, 76.1, 73.6, 71.7, 71])]
        sl.apply_slowdown(points)
        self.assertEqual(sl.find_overspeed(points, T0), [])

    def test_not_slowing_down_is_caught_within_seconds(self):
        points = [point(0, 92, 100), point(1, 92, 100)] + [point(2 + i, 92, 60) for i in range(10)]
        sl.apply_slowdown(points)
        [event] = sl.find_overspeed(points, T0)
        self.assertLessEqual(event["timestamp"], 2 + 4)
        self.assertEqual(event["max_over_limit_kmh"], 32.0)  # 넘은 속도는 도로 제한속도 기준


@unittest.skipIf(pyproj is None, "pyproj·pyshp가 없어 건너뜀")
class AnalyzeSpeedEndToEndTest(unittest.TestCase):
    """직선 도로: 0~1000m 제한 100 → 1000~2000m 제한 60 (진출로처럼)"""

    LAT, LON = 37.40, 126.90

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        to_map = pyproj.Transformer.from_crs("EPSG:4326", sl.DEFAULT_CRS, always_xy=True)
        cls.to_gps = pyproj.Transformer.from_crs(sl.DEFAULT_CRS, "EPSG:4326", always_xy=True)
        cls.x0, cls.y0 = to_map.transform(cls.LON, cls.LAT)

        with shapefile.Writer(str(cls.dir / "MOCT_LINK"), shapeType=shapefile.POLYLINE, encoding="cp949") as w:
            w.field("LINK_ID", "C", 10)
            w.field("ROAD_NAME", "C", 30)
            w.field("ROAD_RANK", "C", 3)
            w.field("MAX_SPD", "N", 3)
            for link_id, start, end, limit in [("1", 0, 1000, 100), ("2", 1000, 2000, 60)]:
                w.line([[[cls.x0, cls.y0 + start], [cls.x0, cls.y0 + end]]])
                w.record(link_id, "시험고속도로", "101", limit)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def drive(self, speeds, start_m=200.0, no_gps_first=0):
        """북쪽으로 1초마다 달린 기록. 처음 no_gps_first초는 GPS 없이 시각만 있다."""
        path = self.dir / f"drive_{len(speeds)}_{speeds[-1]}_{no_gps_first}.csv"
        y = self.y0 + start_m
        crossing = None
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp", "speed", "latitude", "longitude", "heading"])
            for second in range(no_gps_first):
                writer.writerow([(T0 + timedelta(seconds=second)).isoformat(), "", "", "", ""])
            for i, v in enumerate(speeds):
                second = no_gps_first + i
                lon, lat = self.to_gps.transform(self.x0, y)
                writer.writerow([(T0 + timedelta(seconds=second)).isoformat(), v, f"{lat:.8f}", f"{lon:.8f}", 0])
                if crossing is None and y >= self.y0 + 1000:
                    crossing = second
                y += v / 3.6
        return path, crossing

    def analyze(self, path):
        return sl.analyze_speed(str(path), str(self.dir))

    def test_matches_roads_and_reports_limits(self):
        path, crossing = self.drive([92] * 40)
        result = self.analyze(path)
        series = {round(t): (speed, limit, judged) for t, speed, limit, judged in result["speed_series"]}
        self.assertEqual(series[crossing - 2][1], 100.0)
        self.assertEqual(series[crossing + 2][1], 60.0)
        self.assertGreater(series[crossing + 1][2], 60.0)  # 막 내려간 곳은 판단 기준이 아직 높다
        self.assertEqual(result["analysis_info"]["matched_ratio"], 1.0)
        self.assertAlmostEqual(result["speed_summary"]["distance_km"], 92 / 3.6 * 39 / 1000, places=2)

    def test_slowing_down_on_the_exit_is_fine(self):
        speeds = [92] * 32 + [max(70, 92 - 3 * i) for i in range(1, 20)]
        result = self.analyze(self.drive(speeds)[0])
        self.assertEqual(result["risk_events"], [])

    def test_keeping_motorway_speed_on_the_exit_is_overspeed(self):
        path, crossing = self.drive([92] * 45)
        [event] = self.analyze(path)["risk_events"]
        self.assertEqual(event["speed_limit_kmh"], 60)
        self.assertEqual(event["road_name"], "시험고속도로")
        self.assertTrue(crossing + 2 <= event["timestamp"] <= crossing + 5, (crossing, event["timestamp"]))

    def test_event_time_counts_from_first_csv_row(self):
        # G센서 기록과 같은 시간축: GPS가 3초 늦게 잡혀도 CSV 첫 줄부터 센다
        path, crossing = self.drive([92] * 45, no_gps_first=3)
        [event] = self.analyze(path)["risk_events"]
        self.assertTrue(crossing + 2 <= event["timestamp"] <= crossing + 5, (crossing, event["timestamp"]))
        self.assertEqual(self.analyze(path)["speed_series"][0][0], 3.0)

    def test_no_gps_at_all(self):
        path = self.dir / "no_gps.csv"
        path.write_text("timestamp,speed,latitude,longitude,heading\n2026-12-01T00:00:00+00:00,,,,\n", encoding="utf-8")
        result = self.analyze(path)
        self.assertEqual(result["risk_events"], [])
        self.assertIsNone(result["speed_summary"])


if __name__ == "__main__":
    unittest.main()
