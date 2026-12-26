# G센서·GPS 속도 분석 (sensor_analyzer.py)

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sensor_analyzer as sa  # noqa: E402


def speed_profile(changes, hz=1, total=30.0, start=60.0):
    """changes: [(시작 초, 끝 초, 초당 km/h 변화)] → [(초, 속도)]"""
    rows, v, t = [], start, 0.0
    while t <= total + 1e-9:
        rows.append((round(t, 3), round(v, 3)))
        step = 1.0 / hz
        for begin, end, rate in changes:
            if begin <= t < end:
                v += rate * step
        t += step
    return rows


class SensorCsvMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, header, rows):
        path = self.dir / name
        lines = [",".join(header)] + [",".join(str(v) for v in row) for row in rows]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def analyze(self, path):
        return sa.analyze_sensor(str(path), str(self.dir / "out.json"))

    def types(self, result):
        return [e["event_type"] for e in result["risk_events"]]


class SpeedOnlyTest(SensorCsvMixin, unittest.TestCase):
    """가속도 없이 GPS 속도만 있을 때: 속도 변화로 앞뒤 가속도를 계산한다."""

    def test_hard_braking_from_speed_drop(self):
        # 10초부터 3초 동안 초당 14km/h씩 감속 (약 0.4g)
        rows = speed_profile([(10, 13, -14)], hz=1)
        result = self.analyze(self.write("brake.csv", ["time", "speed"], rows))
        self.assertIn("hard_braking", self.types(result))
        event = next(e for e in result["risk_events"] if e["event_type"] == "hard_braking")
        self.assertTrue(9 <= event["timestamp"] <= 13, event["timestamp"])
        self.assertTrue(0.5 <= event["risk_score"] <= 1.0)

    def test_gentle_slowdown_is_not_an_event(self):
        # 초당 3km/h 감속 (약 0.08g)
        rows = speed_profile([(10, 20, -3)], hz=1)
        result = self.analyze(self.write("gentle.csv", ["time", "speed"], rows))
        self.assertEqual(result["risk_events"], [])

    def test_hard_acceleration_from_speed_rise(self):
        rows = speed_profile([(10, 13, 14)], hz=1, start=20.0)
        result = self.analyze(self.write("accel.csv", ["time", "speed"], rows))
        self.assertIn("hard_acceleration", self.types(result))


class AccelerometerTest(SensorCsvMixin, unittest.TestCase):
    """가속도(g)와 GPS 속도가 함께 있을 때"""

    HZ = 10

    def rows(self, speed_changes, bump=None):
        speeds = dict(speed_profile(speed_changes, hz=self.HZ))
        rows = []
        for i, (t, v) in enumerate(sorted(speeds.items())):
            rate = next((r for b, e, r in speed_changes if b <= t < e), 0.0)
            ax = rate / 3.6 / sa.GRAVITY  # 속도 변화와 같은 가속도
            if bump and bump[0] <= t < bump[1]:
                ax += bump[2]
            rows.append((t, f"{ax:.4f}", "0.0000", "1.0000", v))
        return rows

    def test_braking_with_matching_speed_drop_is_kept(self):
        path = self.write("brake.csv", ["time", "ax", "ay", "az", "speed"], self.rows([(10, 13, -14)]))
        result = self.analyze(path)
        self.assertIn("hard_braking", self.types(result))
        self.assertEqual(result["analysis_info"]["longitudinal_source"], "accelerometer")

    def test_road_bump_without_speed_change_is_dropped(self):
        # 0.5초 동안 -0.5g 충격, 속도는 그대로 (과속방지턱)
        path = self.write("bump.csv", ["time", "ax", "ay", "az", "speed"], self.rows([], bump=(10.0, 10.5, -0.5)))
        result = self.analyze(path)
        self.assertNotIn("hard_braking", self.types(result))
        self.assertIn("hard_braking", [e["event_type"] for e in result["rejected_events"]])
        warnings = result["analysis_info"]["warnings"]
        self.assertTrue(any("노면 충격" in w for w in warnings), warnings)


    def test_braking_without_gps_is_left_unverified(self):
        # 8~16초에 GPS가 끊긴 상태에서 급제동: 버리지도, 점수에 넣지도 않는다
        rows = [(t, x, y, z, "" if 8 <= t < 16 else v)
                for t, x, y, z, v in self.rows([(10, 13, -14)])]
        result = self.analyze(self.write("tunnel.csv", ["time", "ax", "ay", "az", "speed"], rows))
        self.assertNotIn("hard_braking", self.types(result))
        self.assertEqual(result["rejected_events"], [])
        event = result["unverified_events"][0]
        self.assertEqual((event["event_type"], event["speed_check"]), ("hard_braking", "no_gps"))

    def test_braking_with_no_gps_at_all_is_left_unverified(self):
        rows = [(t, x, y, z, "") for t, x, y, z, _ in self.rows([(10, 13, -14)])]
        result = self.analyze(self.write("nogps.csv", ["time", "ax", "ay", "az", "speed"], rows))
        self.assertEqual(result["risk_events"], [])
        self.assertEqual([e["event_type"] for e in result["unverified_events"]], ["hard_braking"])
        self.assertIsNone(result["distance_km"])

    def test_dashcam_axes_are_not_swapped(self):
        # 돌면서 감속하면 좌우 가속도가 속도 변화와 더 비슷할 수 있다. 블랙박스 축은 바꾸지 않는다.
        rows = [(t, "0.0000", x, z, v, "dashcam") for t, x, _, z, v in self.rows([(10, 13, -14)])]
        header = ["time", "ax", "ay", "az", "speed", "source"]
        result = self.analyze(self.write("turn.csv", header, rows))
        self.assertEqual(result["analysis_info"]["axis_alignment"], "fixed_by_adapter")
        self.assertIn("hard_cornering", self.types(result))
        self.assertNotIn("hard_braking", self.types(result))
        # 출처를 모르는 CSV는 지금처럼 자동으로 맞춘다
        unknown = self.analyze(self.write("unknown.csv", header[:-1], [r[:-1] for r in rows]))
        self.assertIn("hard_braking", self.types(unknown))


class InputCheckTest(SensorCsvMixin, unittest.TestCase):
    def test_too_short_is_rejected(self):
        path = self.write("short.csv", ["time", "speed"], [(0, 50), (0.5, 50)])
        with self.assertRaises(ValueError):
            self.analyze(path)

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            self.analyze(self.dir / "nope.csv")

    def test_iso_timestamps_and_korean_column_names(self):
        rows = [(f"2026-12-01T00:00:{int(s):02d}Z", v) for s, v in speed_profile([(10, 13, -14)], hz=1)]
        result = self.analyze(self.write("iso.csv", ["timestamp", "속도"], rows))
        self.assertIn("hard_braking", self.types(result))


if __name__ == "__main__":
    unittest.main()
