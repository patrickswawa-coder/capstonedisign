# 블랙박스 원본 → 표준 Telemetry CSV 변환기 (adapters/)
#   실제 영상 대신, 각 기종의 기록 형식대로 만든 작은 가짜 MP4로 확인한다.

import csv
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters import extract_telemetry, inavi_v3000k, vugera_vg_eyeq  # noqa: E402

KST = timezone(timedelta(hours=9))


# ---------------------------------------------------------
# 가짜 MP4 만들기
# ---------------------------------------------------------

def box(kind, body=b""):
    return struct.pack(">I4s", 8 + len(body), kind) + body


def vugera_block(lat, lon, speed, raw_xyz, when, gps_ok=True):
    """'freeGPS ' 블록 88바이트 (뷰게라 변환기 설명의 배치 그대로)"""
    block = bytearray(88)
    block[4:12] = b"freeGPS "
    block[24:25] = b"A" if gps_ok else b"V"
    struct.pack_into("<2d", block, 32, lat, lon)
    struct.pack_into("<f", block, 48, speed)
    struct.pack_into("<3h", block, 52, *raw_xyz)
    struct.pack_into("<6i", block, 60, when.hour, when.minute, when.second, when.year, when.month, when.day)
    return bytes(block)


def vugera_mp4(blocks):
    data = bytearray(box(b"ftyp", b"isom\x00\x00\x02\x00"))
    offsets = []
    for block in blocks:
        offsets.append((len(data), len(block)))
        data += block
    values = [0, len(offsets)] + [v for pair in offsets for v in pair]
    data += box(b"moov", box(b"gps ", struct.pack(f">{len(values)}I", *values)))
    return bytes(data)


def inavi_mp4(lines, timescale=1000, step=50):
    """자막(텍스트) 트랙 하나에 G센서 줄을 하나씩 넣은 MP4"""
    samples = [struct.pack(">H", len(t.encode())) + t.encode() for t in lines]
    head = box(b"ftyp", b"isom\x00\x00\x02\x00")
    mdat_body = b"".join(samples)
    first_offset = len(head) + 8

    offsets, pos = [], first_offset
    for s in samples:
        offsets.append(pos)
        pos += len(s)

    full = lambda kind, body: box(kind, b"\x00\x00\x00\x00" + body)  # noqa: E731 (version·flags 0)
    stbl = box(b"stbl", b"".join([
        full(b"stts", struct.pack(">III", 1, len(samples), step)),
        full(b"stsz", struct.pack(">II", 0, len(samples)) + b"".join(struct.pack(">I", len(s)) for s in samples)),
        full(b"stsc", struct.pack(">IIII", 1, 1, 1, 1)),
        full(b"stco", struct.pack(">I", len(offsets)) + b"".join(struct.pack(">I", o) for o in offsets)),
    ]))
    mdia = box(b"mdia", b"".join([
        full(b"mdhd", struct.pack(">IIII", 0, 0, timescale, step * len(samples)) + b"\x00" * 4),
        full(b"hdlr", struct.pack(">I4s", 0, b"text") + b"\x00" * 12),
        box(b"minf", stbl),
    ]))
    moov = box(b"moov", box(b"trak", mdia))
    return head + box(b"mdat", mdat_body) + moov


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


class TempDirMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


# ---------------------------------------------------------
# 뷰게라 VG-EyeQ
# ---------------------------------------------------------

class VugeraTest(TempDirMixin, unittest.TestCase):
    START = datetime(2026, 12, 1, 8, 57, 42, tzinfo=KST)

    def make(self, seconds=3, per_second=5, gps_ok=True):
        blocks = []
        for s in range(seconds):
            when = self.START + timedelta(seconds=s)
            for i in range(per_second):
                # 북쪽으로 1초에 약 25m (위도 0.000225도), 앞뒤(원시 Z)는 -0.25g
                blocks.append(vugera_block(37.4 + 0.000225 * s, 126.9, 90.0, (512, 768, 448), when, gps_ok))
        path = self.dir / "MDR_20261201_085740F.mp4"
        path.write_bytes(vugera_mp4(blocks))
        return path

    def test_converts_gps_and_g_sensor(self):
        out = vugera_vg_eyeq.convert(self.make(), out=self.dir / "out.csv")
        rows = read_csv(out)
        self.assertEqual(len(rows), 15)
        first = rows[0]
        # 한국 시간 08:57:42 → UTC 23:57:42 (전날)
        self.assertEqual(first["timestamp"], "2026-11-30T23:57:42.000Z")
        self.assertEqual(rows[1]["timestamp"], "2026-11-30T23:57:42.200Z")  # 1초 안 5개를 고르게
        self.assertEqual(float(first["speed"]), 90.0)
        # GPS는 1.5초 늦게 적히므로 첫 줄에는 1.5초 뒤(두 번째 초)의 위치가 들어간다
        self.assertAlmostEqual(float(first["latitude"]), 37.4 + 0.000225)
        self.assertEqual(rows[-1]["speed"], "")  # 영상 끝 1.5초는 뒤 기록이 없어 비운다
        # 축: 원시 Z → 앞뒤(accel_x), 원시 X → 좌우, 원시 Y → 위아래
        self.assertEqual((float(first["accel_x"]), float(first["accel_y"]), float(first["accel_z"])), (-0.25, 0.0, 1.0))
        self.assertEqual(first["source"], "dashcam")

    def test_heading_from_movement(self):
        rows = read_csv(vugera_vg_eyeq.convert(self.make(), out=self.dir / "out.csv"))
        self.assertAlmostEqual(float(rows[0]["heading"]), 0.0, places=1)  # 북쪽

    def test_no_gps_fix_leaves_position_blank_but_keeps_g_sensor(self):
        rows = read_csv(vugera_vg_eyeq.convert(self.make(gps_ok=False), out=self.dir / "out.csv"))
        self.assertEqual((rows[0]["speed"], rows[0]["latitude"]), ("", ""))
        self.assertEqual(float(rows[0]["accel_x"]), -0.25)

    def test_tunnel_with_frozen_speed_is_blank(self):
        # 터널에서는 상태가 'A'인데 위치가 0, 0이고 속도는 들어가기 전 값에 멈춰 있다
        blocks = []
        for s in range(9):
            tunnel = 3 <= s < 6
            for _ in range(5):
                blocks.append(vugera_block(0.0 if tunnel else 37.4 + 0.000225 * s, 0.0 if tunnel else 126.9,
                                           90.0, (512, 512, 512), self.START + timedelta(seconds=s)))
        path = self.dir / "MDR_20261201_085740F.mp4"
        path.write_bytes(vugera_mp4(blocks))
        rows = read_csv(vugera_vg_eyeq.convert(path, out=self.dir / "out.csv"))
        blank = [i / 5 for i, r in enumerate(rows) if r["speed"] == ""]
        # 1.5초 당기고 0.2초 간격에 맞추면 1.4~4.2초와 영상 끝 1.5초가 빈다
        self.assertEqual((blank[0], [b for b in blank if b < 5][-1]), (1.4, 4.2))
        self.assertTrue(all(b >= 7.4 for b in blank if b > 5), blank)


# ---------------------------------------------------------
# 아이나비 V3000K
# ---------------------------------------------------------

class InaviTest(TempDirMixin, unittest.TestCase):
    LINES = [
        "gsensori,4,2048,-09,-487,-08",
        "gsensori,4,2048,-09,-487,-08",   # 같은 값이 바로 다시 → 한 번만
        "gsensori,4,2048,10,-512,-256",   # 앞뒤 -0.5g
        "<font>gsensori,4,2048,0,-512,256</font>",  # 화면 표시 태그는 무시
        "not a sensor line",
    ]

    def make(self, name="EVT_2026_11_14_09_29_09_F.mp4"):
        path = self.dir / name
        path.write_bytes(inavi_mp4(self.LINES))
        return path

    def test_reads_text_track_samples(self):
        with open(self.make(), "rb") as f:
            samples = inavi_v3000k.text_track_samples(f)
        self.assertEqual(len(samples), 5)
        self.assertEqual([round(t, 2) for t, _ in samples], [0.0, 0.05, 0.1, 0.15, 0.2])

    def test_converts_with_start_time_from_file_name(self):
        out = inavi_v3000k.convert(self.make(), out=self.dir / "out.csv")
        rows = read_csv(out)
        self.assertEqual(len(rows), 3)
        # 파일 이름 09:29:09 한국 시간 → UTC 00:29:09, 세 번째 줄은 영상 0.1초
        self.assertEqual(rows[0]["timestamp"], "2026-11-14T00:29:09.000Z")
        self.assertEqual(rows[1]["timestamp"], "2026-11-14T00:29:09.100Z")
        # 512단계 = 1g, 축: 3번째 값 → 앞뒤, 1번째 → 좌우, 2번째 → 위아래
        self.assertEqual((float(rows[1]["accel_x"]), float(rows[1]["accel_y"]), float(rows[1]["accel_z"])), (-0.5, 0.0195, -1.0))
        self.assertEqual(rows[0]["speed"], "")  # GPS 없음

    def test_needs_a_start_time(self):
        self.assertIsNone(inavi_v3000k.convert(self.make("clip.mp4"), out=self.dir / "out.csv"))
        start = datetime(2026, 11, 14, 9, 0, 0, tzinfo=KST)
        out = inavi_v3000k.convert(self.make("clip.mp4"), start=start, out=self.dir / "out.csv")
        self.assertEqual(read_csv(out)[0]["timestamp"], "2026-11-14T00:00:00.000Z")

    def test_recorded_at_reads_both_name_styles(self):
        for name in ["EVT_2026_11_14_09_29_09_F.mp4", "REC_20261114_092909_F.mp4"]:
            self.assertEqual(inavi_v3000k.recorded_at(name), datetime(2026, 11, 14, 9, 29, 9, tzinfo=KST), name)
        self.assertEqual(inavi_v3000k.recorded_at("MDR_20261201_085740F.mp4"), datetime(2026, 12, 1, 8, 57, 40, tzinfo=KST))
        self.assertIsNone(inavi_v3000k.recorded_at("KakaoTalk_clip.mp4"))
        self.assertIsNone(inavi_v3000k.recorded_at("EVT_2026_13_40_09_29_09.mp4"))  # 없는 날짜


# ---------------------------------------------------------
# 서버가 쓰는 자동 선택 (extract_telemetry)
# ---------------------------------------------------------

class ExtractTelemetryTest(TempDirMixin, unittest.TestCase):
    def test_picks_vugera(self):
        path = self.dir / "MDR_20261201_085740F.mp4"
        when = datetime(2026, 12, 1, 8, 57, 42, tzinfo=KST)
        path.write_bytes(vugera_mp4([vugera_block(37.4, 126.9, 50.0, (512, 768, 512), when)] * 3))
        out = self.dir / "telemetry.csv"
        self.assertEqual(extract_telemetry(path, out), "vugera_vg_eyeq")
        self.assertTrue(out.exists())

    def test_falls_back_to_inavi_when_start_is_known(self):
        path = self.dir / "EVT_2026_11_14_09_29_09_F.mp4"
        path.write_bytes(inavi_mp4(InaviTest.LINES))
        out = self.dir / "telemetry.csv"
        self.assertIsNone(extract_telemetry(path, out))  # 시작 시각 없이는 아이나비를 시도하지 않는다
        start = inavi_v3000k.recorded_at(path)
        self.assertEqual(extract_telemetry(path, out, start=start), "inavi_v3000k")
        self.assertEqual(len(read_csv(out)), 3)

    def test_other_video_gives_nothing_and_leaves_no_file(self):
        path = self.dir / "KakaoTalk_clip.mp4"
        path.write_bytes(box(b"ftyp", b"isom") + box(b"mdat", b"\x00" * 64) + box(b"moov", box(b"mvhd", b"\x00" * 100)))
        out = self.dir / "telemetry.csv"
        self.assertIsNone(extract_telemetry(path, out, start=datetime(2026, 1, 1, tzinfo=KST)))
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
