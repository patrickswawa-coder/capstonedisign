# =========================================================
# 아이나비(iNavi) 블랙박스 영상 → RiskZero 센서 CSV 변환기
#
# 아이나비 V3000K 등은 MP4 안의 자막(텍스트) 트랙에
# G센서 값을 약 20Hz로 기록한다. 한 줄 예:
#     gsensori,4,2048,-09,-487,-08
#     ( 측정범위 ±4g, 2048단계 → 512 = 1g, 이어서 3축 값 )
#
# 축 (V3000K 실제 주행 영상으로 확인)
#     1번째 값 : 좌우
#     2번째 값 : 위아래 (중력, 약 -1g)
#     3번째 값 : 앞뒤 (가속 +, 감속 -)
#
# GPS 모듈이 없으면 위치·속도는 기록되지 않는다.
# (자막 트랙에 GPS 문장이 있으면 함께 읽어 둔다: 현재 형식 미확인)
#
# ffmpeg 없이 MP4 구조를 직접 읽는다.
#
# 사용법 (프로젝트 최상위에서)
#   python backend\adapters\inavi_v3000k.py test_videos\inavi\event
#   python backend\adapters\inavi_v3000k.py EVT_2026_11_14_09_29_09_F.mp4
#   파일 이름에 녹화 시각이 없으면 --start 2026-11-14T09:29:09+09:00 처럼 직접 준다.
#
# 영상 옆에 <영상이름>_sensor.csv 를 만든다.
#
# 출력은 뷰게라 변환기와 같은 표준 Telemetry CSV (서버 POST /analysis에 그대로 올림)
#   timestamp(UTC ISO), speed, latitude, longitude, heading (GPS 없음 → 빈칸),
#   accel_x(앞뒤 g, 가속 +), accel_y(좌우 g), accel_z(위아래 g), source
#   timestamp = 녹화 시작 시각(파일 이름, 한국 시간) + 영상 안 시각
# =========================================================

from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse
import re
import struct
import sys


COUNTS_PER_G_DEFAULT = 512.0
KST = timezone(timedelta(hours=9))
# EVT_2026_11_14_09_29_09_F.mp4 / REC_20261114_092909_F.mp4 모두 읽는다
FILE_TIME = re.compile(
    r"(\d{4})[_-]?(\d{2})[_-]?(\d{2})[_-](\d{2})[_-]?(\d{2})[_-]?(\d{2})"
)


# ---------------------------------------------------------
# MP4 구조 읽기 (필요한 부분만)
# ---------------------------------------------------------

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"dinf", b"edts"}


def iter_boxes(f, start, end):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        header = f.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack(">I4s", header)
        header_len = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            header_len = 16
        elif size == 0:
            size = end - pos
        if size < header_len:
            return
        yield kind, pos + header_len, pos + size
        pos += size


def find_moov(f):
    f.seek(0, 2)
    end = f.tell()
    for kind, body, box_end in iter_boxes(f, 0, end):
        if kind == b"moov":
            return body, box_end
    raise ValueError("MP4 구조(moov)를 찾을 수 없습니다. 손상된 파일일 수 있습니다.")


def read_box(f, body, end):
    f.seek(body)
    return f.read(end - body)


def text_track_samples(f):
    """자막(텍스트) 트랙의 (시작 시각 초, 바이트) 목록."""

    moov_body, moov_end = find_moov(f)

    for kind, trak_body, trak_end in iter_boxes(f, moov_body, moov_end):
        if kind != b"trak":
            continue

        info = {}

        def walk(start, end):
            for k, b, e in iter_boxes(f, start, end):
                if k in CONTAINERS:
                    walk(b, e)
                elif k in (b"hdlr", b"mdhd", b"stts", b"stsz", b"stsc", b"stco", b"co64"):
                    info[k] = read_box(f, b, e)

        walk(trak_body, trak_end)

        hdlr = info.get(b"hdlr", b"")
        if len(hdlr) < 12 or hdlr[8:12] not in (b"text", b"sbtl", b"subt"):
            continue

        mdhd = info[b"mdhd"]
        version = mdhd[0]
        timescale = struct.unpack(">I", mdhd[12:16] if version == 0 else mdhd[20:24])[0]

        stts = info[b"stts"]
        durations = []
        for i in range(struct.unpack(">I", stts[4:8])[0]):
            count, delta = struct.unpack(">II", stts[8 + 8 * i:16 + 8 * i])
            durations += [delta] * count

        stsz = info[b"stsz"]
        fixed, n = struct.unpack(">II", stsz[4:12])
        sizes = [fixed] * n if fixed else list(struct.unpack(f">{n}I", stsz[12:12 + 4 * n]))

        if b"stco" in info:
            stco = info[b"stco"]
            m = struct.unpack(">I", stco[4:8])[0]
            offsets = list(struct.unpack(f">{m}I", stco[8:8 + 4 * m]))
        else:
            co64 = info[b"co64"]
            m = struct.unpack(">I", co64[4:8])[0]
            offsets = list(struct.unpack(f">{m}Q", co64[8:8 + 8 * m]))

        stsc = info[b"stsc"]
        entries = [
            struct.unpack(">III", stsc[8 + 12 * i:20 + 12 * i])
            for i in range(struct.unpack(">I", stsc[4:8])[0])
        ]

        samples = []
        sample = 0
        t = 0
        for chunk_index, offset in enumerate(offsets, start=1):
            per_chunk = 0
            for first, count, _ in entries:
                if first <= chunk_index:
                    per_chunk = count
            pos = offset
            for _ in range(per_chunk):
                if sample >= n:
                    break
                f.seek(pos)
                data = f.read(sizes[sample])
                samples.append((t / timescale, data))
                pos += sizes[sample]
                t += durations[sample] if sample < len(durations) else 0
                sample += 1

        return samples

    return []


# ---------------------------------------------------------
# G센서 값 해석
# ---------------------------------------------------------

def parse_gsensor(samples):
    rows = []
    last = None
    for t, data in samples:
        if len(data) < 2:
            continue
        length = struct.unpack(">H", data[:2])[0]
        text = data[2:2 + length].decode("utf-8", "replace")
        # 화면 표시용 태그 제거
        text = re.sub(r"<[^>]*>|\{[^}]*\}", "", text)
        for part in text.replace(";", "\n").splitlines():
            fields = [p.strip() for p in part.split(",")]
            if len(fields) >= 6 and fields[0].lower().startswith("gsensor"):
                try:
                    g_range, steps = float(fields[1]), float(fields[2])
                    x, y, z = (int(v) for v in fields[3:6])
                except ValueError:
                    continue
                counts_per_g = steps / g_range if g_range > 0 else COUNTS_PER_G_DEFAULT
                value = (x, y, z)
                if value == last and rows and abs(rows[-1][0] - t) < 0.06:
                    continue  # 같은 값이 연달아 두 번 기록된 것
                last = value
                rows.append((t, z / counts_per_g, x / counts_per_g, y / counts_per_g))
    return rows


def recorded_at(path):
    """파일 이름의 녹화 시작 시각(한국 시간). 없으면 None."""
    m = FILE_TIME.search(Path(path).name)
    if not m:
        return None
    try:
        return datetime(*(int(v) for v in m.groups()), tzinfo=KST)
    except ValueError:
        return None


def parse_start(text):
    """--start 값. 시간대가 없으면 한국 시간으로 본다."""
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=KST)


def write_telemetry_csv(out, rows, start):
    """rows: (영상 안 초, 앞뒤 g, 좌우 g, 위아래 g) / start: 녹화 시작 시각"""
    with open(out, "w", encoding="utf-8", newline="") as f:
        f.write("timestamp,speed,latitude,longitude,heading,accel_x,accel_y,accel_z,source\n")
        for t, ax, ay, az in rows:
            utc = (start + timedelta(seconds=t)).astimezone(timezone.utc)
            stamp = utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            f.write(f"{stamp},,,,,{ax:.4f},{ay:.4f},{az:.4f},dashcam\n")


def convert(path, start=None, out=None):
    """out을 주지 않으면 영상 옆에 <영상이름>_sensor.csv 로 저장한다."""
    path = Path(path)  # 문자열 경로도 받기
    start = start or recorded_at(path)
    if start is None:
        print(f"  건너뜀: {path.name} (파일 이름에 녹화 시각이 없음. --start 로 직접 지정)")
        return None

    with open(path, "rb") as f:
        samples = text_track_samples(f)
    rows = parse_gsensor(samples)
    if not rows:
        print(f"  건너뜀: {path.name} (G센서 기록 없음)")
        return None

    out = Path(out) if out else path.with_name(path.stem + "_sensor.csv")
    write_telemetry_csv(out, rows, start)

    duration = rows[-1][0] - rows[0][0]
    rate = (len(rows) - 1) / duration if duration > 0 else 0
    print(f"  변환: {path.name} → {out.name} ({len(rows)}줄, {rate:.0f}Hz, {duration:.0f}초)")
    return out


def main():
    parser = argparse.ArgumentParser(description="아이나비 블랙박스 영상의 G센서를 RiskZero 센서 CSV로 변환")
    parser.add_argument("target", help="영상 파일 또는 영상이 든 폴더")
    parser.add_argument(
        "--start",
        help="녹화 시작 시각 (파일 이름에 없을 때, 예: 2026-11-14T09:29:09+09:00)",
    )
    args = parser.parse_args()

    try:
        start = parse_start(args.start) if args.start else None
    except ValueError:
        sys.exit(f"--start 형식이 올바르지 않습니다: {args.start}")

    target = Path(args.target)
    files = sorted({*target.glob("*.mp4"), *target.glob("*.MP4")}) if target.is_dir() else [target]
    files = [p for p in files if p.is_file()]
    if not files:
        sys.exit(f"영상 파일이 없습니다: {target}")

    done = 0
    for path in files:
        try:
            if convert(path, start):
                done += 1
        except Exception as error:
            print(f"  실패: {path.name} ({error})")
    print(f"\n완료: {done}/{len(files)}개")


if __name__ == "__main__":
    main()
