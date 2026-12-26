"""
카네비컴 뷰게라 VG-EyeQ PLUS 블랙박스 MP4 → 표준 Telemetry CSV 변환기

원본 MP4(카톡 등으로 다시 압축하지 않은 파일) 안에 GPS와 G센서 값이 들어 있다.

  moov/'gps ' 박스 : 데이터 블록의 위치 목록 (빅엔디언 uint32, 위치·크기 쌍)
  'freeGPS ' 블록  : 88바이트, 리틀엔디언
      32  double  위도
      40  double  경도
      48  float   속도 (km/h)
      52  int16×3 가속도 X, Y, Z (원시값, 512 = 0g, 256 = 1g)
      60  int32×6 시, 분, 초, 연, 월, 일 (한국 시간)

  블록은 초당 약 5개. GPS(위치·속도)는 1초마다 바뀌고 가속도는 블록마다 바뀐다.

가속도 축 (실제 주행 5건, GPS 속도 변화와 비교해 확인)
  원시 Z : 앞뒤. GPS 속도가 줄 때 같이 음수가 되고 크기도 거의 같다 (5건 모두 상관 0.4~0.8).
  원시 X : 좌우. 688개 영상에서 GPS로 계산한 구심가속도와 상관 0.75 (오른쪽으로 돌 때 +).
  원시 Y : 위아래. 좌우·앞뒤 어느 쪽과도 거의 무관하고 방지턱에서만 튄다.
  화면 표시줄의 ACC[X Y Z]와 같은 값이다 (원시값 - 512) / 256 g.

  저장 기준 (아이나비 변환기와 같게)
    accel_x = 앞뒤 (원시 Z). +면 가속, -면 감속
    accel_y = 좌우 (원시 X)
    accel_z = 위아래 (원시 Y)

GPS 기록에서 조심할 점 (688개 영상, 약 7.5시간으로 확인)
  - GPS가 끊기면(터널, 지하차도 등) 위치를 0, 0으로 적고 속도는 마지막 값에 멈춰 두는데,
    상태 표시는 여전히 'A'(정상)다. 이런 줄은 위치·속도를 비워 둔다. 전체의 25%가 이렇다.
  - GPS 속도·위치는 가속도보다 약 1.5초 늦게 기록된다. 변환할 때 GPS 값을 그만큼 앞으로 당긴다.

출력 열 (재준 Telemetry CSV와 같은 이름)
  timestamp(UTC ISO), speed(km/h), latitude, longitude, heading(도),
  accel_x, accel_y, accel_z (g), source

사용법
  python vugera_vg_eyeq.py <mp4 파일 또는 폴더>
  → 영상 옆에 <영상이름>_telemetry.csv 생성
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse
import math
import struct

KST = timezone(timedelta(hours=9))
ACC_ZERO = 512
ACC_PER_G = 256
BLOCK_TAG = b"freeGPS "
GPS_DELAY_SEC = 1.5        # GPS 값이 가속도보다 늦게 기록되는 시간


def find_gps_index(data):
    """moov 안의 'gps ' 박스를 찾아 (블록 위치, 크기) 목록을 돌려준다."""
    pos = data.find(b"gps ")
    while pos >= 4:
        size = struct.unpack(">I", data[pos - 4:pos])[0]
        if 16 < size < 1_000_000:
            body = data[pos + 4:pos - 4 + size]
            count = len(body) // 4
            values = struct.unpack(f">{count}I", body[:count * 4])
            pairs = [
                (values[i], values[i + 1])
                for i in range(2, count - 1, 2)
                if values[i] > 0
            ]
            if pairs:
                return pairs
        pos = data.find(b"gps ", pos + 1)
    return []


def has_position(lat, lon, speed):
    """GPS가 끊기면 상태 표시는 'A'인데 위치가 0, 0으로 적힌다."""
    return all(map(math.isfinite, (lat, lon, speed))) and (abs(lat) > 1 or abs(lon) > 1)


def read_blocks(path):
    data = Path(path).read_bytes()
    rows = []

    for offset, size in find_gps_index(data):
        block = data[offset:offset + size]
        if len(block) < 84 or block[4:12] != BLOCK_TAG:
            continue

        lat, lon = struct.unpack_from("<2d", block, 32)
        speed = struct.unpack_from("<f", block, 48)[0]
        raw_x, raw_y, raw_z = struct.unpack_from("<3h", block, 52)
        hour, minute, sec, year, month, day = struct.unpack_from("<6i", block, 60)

        try:
            local = datetime(year, month, day, hour, minute, sec, tzinfo=KST)
        except ValueError:
            continue

        rows.append({
            "time": local,
            "lat": lat,
            "lon": lon,
            "speed": speed,
            "gps_ok": block[24:25] == b"A" and has_position(lat, lon, speed),
            # 축 바꾸기: 위 설명 참고
            "ax": (raw_z - ACC_ZERO) / ACC_PER_G,
            "ay": (raw_x - ACC_ZERO) / ACC_PER_G,
            "az": (raw_y - ACC_ZERO) / ACC_PER_G,
        })

    return rows


def bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def spread_within_second(rows):
    """같은 초에 들어 있는 블록들을 그 초 안에 고르게 나눠 시각을 붙인다."""
    groups = {}
    for row in rows:
        groups.setdefault(row["time"], []).append(row)

    stamped = []
    for second in sorted(groups):
        items = groups[second]
        for i, row in enumerate(items):
            stamped.append((second + timedelta(seconds=i / len(items)), row))
    return stamped


def add_heading(stamped):
    """1초마다 바뀌는 위치로 진행 방향을 계산한다. 거의 서 있으면 직전 값을 쓴다."""
    last_heading = None
    prev = None
    headings = []

    for _, row in stamped:
        if not row["gps_ok"]:
            prev = last_heading = None
            headings.append(None)
            continue
        if prev and (row["lat"], row["lon"]) != (prev["lat"], prev["lon"]) and row["speed"] > 3:
            last_heading = bearing(prev["lat"], prev["lon"], row["lat"], row["lon"])
        if prev is None or (row["lat"], row["lon"]) != (prev["lat"], prev["lon"]):
            prev = row
        headings.append(last_heading)

    return headings


def gps_rows(stamped):
    """각 가속도 시각에 맞는 GPS 줄 번호. GPS_DELAY_SEC 뒤에 적힌 값이 그 순간의 값이다.
    영상 끝이라 뒤 기록이 없으면 None."""
    times = [when for when, _ in stamped]
    delay = timedelta(seconds=GPS_DELAY_SEC)
    result, j = [], 0
    for when in times:
        while j < len(times) and times[j] < when + delay:
            j += 1
        result.append(j if j < len(times) else None)
    return result


def convert(path, out=None):
    """out을 주지 않으면 영상 옆에 <영상이름>_telemetry.csv 로 저장한다."""
    path = Path(path)
    rows = read_blocks(path)
    if not rows:
        print(f"  건너뜀: {path.name} (GPS·G센서 기록 없음. 카톡 등으로 다시 압축된 파일일 수 있음)")
        return None

    stamped = spread_within_second(rows)
    headings = add_heading(stamped)
    out = Path(out) if out else path.with_name(path.stem + "_telemetry.csv")

    with open(out, "w", encoding="utf-8", newline="") as f:
        f.write("timestamp,speed,latitude,longitude,heading,accel_x,accel_y,accel_z,source\n")
        for (when, row), j in zip(stamped, gps_rows(stamped)):
            utc = when.astimezone(timezone.utc)
            gps = stamped[j][1] if j is not None else None
            heading = headings[j] if j is not None else None
            gps_ok = gps is not None and gps["gps_ok"]
            fields = [
                utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
                f"{gps['speed']:.1f}" if gps_ok else "",
                f"{gps['lat']:.8f}" if gps_ok else "",
                f"{gps['lon']:.8f}" if gps_ok else "",
                f"{heading:.2f}" if gps_ok and heading is not None else "",
                f"{row['ax']:.4f}",
                f"{row['ay']:.4f}",
                f"{row['az']:.4f}",
                "dashcam",
            ]
            f.write(",".join(fields) + "\n")

    seconds = len({r["time"] for r in rows})
    print(f"  변환: {path.name} → {out.name} ({len(rows)}줄, {seconds}초, 초당 {len(rows) / max(seconds, 1):.1f}개)")
    return out


def main():
    parser = argparse.ArgumentParser(description="뷰게라 VG-EyeQ PLUS MP4 → Telemetry CSV")
    parser.add_argument("target", help="MP4 파일 또는 MP4가 들어 있는 폴더")
    args = parser.parse_args()

    target = Path(args.target)
    # Windows는 대소문자를 구분하지 않아 두 패턴이 같은 파일을 찾으므로 중복을 뺀다
    files = sorted({*target.glob("*.mp4"), *target.glob("*.MP4")}) if target.is_dir() else [target]
    for file in files:
        convert(file)


if __name__ == "__main__":
    main()
