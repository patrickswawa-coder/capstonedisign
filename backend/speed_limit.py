"""
RiskZero 과속 판단 모듈

GPS 위치를 국토교통부 표준노드링크(MOCT_LINK)의 도로에 맞춰
그 도로의 최고제한속도(MAX_SPD)와 실제 속도를 비교한다.

판단 기준 (한국교통안전공단 운행기록 위험운전행동 정의)
  과속     : 제한속도보다 20km/h 초과. 3초 이내로 끊긴 구간은 한 건으로 본다.
  장기과속 : 제한속도보다 20km/h 초과 상태가 3분 이상 이어진 경우

제한속도가 내려가는 곳 (예: 고속도로 100 → 진출로 60)
  지도의 도로 경계를 지나자마자 낮은 제한속도를 적용하면, 정상적으로 속도를 줄이며
  들어가는 차도 처음 몇 초가 과속으로 잡힌다. 그래서 판단에 쓰는 제한속도는
  초당 7.5km/h씩만 내려가게 한다. 공단 급감속 기준(초당 7.5km/h)이라,
  급감속 없이 줄여 나가는 운전자는 과속이 아니고 속도를 안 줄이면 몇 초 안에 잡힌다.
  넘은 속도(+몇 km/h)는 그대로 그 도로의 제한속도 기준으로 적는다.

필요한 파일
  MOCT_LINK.shp / .dbf / .shx / .prj  (https://www.its.go.kr/nodelink/nodelinkRef)
  전국 파일이 크므로, 처음 한 번 주행 지역만 잘라 links_cache 폴더에 저장해 두고 다시 쓴다.

사용
  from speed_limit import analyze_speed
  result = analyze_speed("주행_telemetry.csv", "MOCT_LINK가 있는 폴더", "결과.json")
"""

from datetime import datetime
from pathlib import Path
import csv
import json
import math

import numpy as np

OVERSPEED_MARGIN_KMH = 20.0      # 제한속도 + 20km/h 초과
MERGE_GAP_SEC = 3.0              # 3초 이내로 끊기면 한 건
MIN_OVERSPEED_SEC = 3.0          # 이보다 짧으면 도로 경계·GPS 오차로 보고 버린다
LONG_OVERSPEED_SEC = 180.0       # 3분 이상이면 장기과속
SLOWDOWN_KMH_PER_SEC = 7.5       # 제한속도가 내려갈 때 판단 기준이 따라 내려가는 빠르기 (공단 급감속 기준)
MATCH_RADIUS_M = 30.0            # 이 거리 안의 도로만 후보
HEADING_TOLERANCE_DEG = 60.0     # 진행 방향과 도로 방향 차이 허용
NEAR_TIE_M = 10.0                # 가장 가까운 도로와 이 거리 안에 다른 도로가 있으면
                                 # GPS 오차로 구분할 수 없으므로 더 높은 제한속도를 쓴다 (과속을 억울하게 잡지 않도록)
KOREA_BOUNDS = (33.0, 39.0, 124.0, 132.0)   # 위도·경도 범위 밖 GPS는 버린다
REGION_MARGIN_M = 500.0          # 주행 범위보다 넓게 자를 여유
GRID_M = 100.0                   # 도로 조각 검색용 격자 크기
DEFAULT_CRS = "EPSG:5179"        # 표준노드링크 좌표계 (.prj가 없을 때)


# ---------------------------------------------------------
# Telemetry 읽기 (1초에 한 점)
# ---------------------------------------------------------

def parse_time(text):
    text = text.strip().replace("Z", "+00:00")
    return datetime.fromisoformat(text)


def load_points(telemetry_csv):
    """
    돌려주는 값: (GPS 점 목록, CSV 첫 기록 시각)
    이벤트 시각은 'CSV 첫 기록부터 초'로 센서 분석(sensor_analyzer)과 같은 기준을 쓴다.
    (GPS가 처음 몇 초 잡히지 않아도 시간축이 어긋나지 않도록)
    """
    points = []
    last_second = None
    first_time = None
    with open(telemetry_csv, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                when = parse_time(row.get("timestamp") or "")
            except ValueError:
                continue
            if first_time is None or when < first_time:
                first_time = when
            try:
                lat = float(row["latitude"])
                lon = float(row["longitude"])
                speed = float(row["speed"])
            except (KeyError, ValueError, TypeError):
                continue
            if not (KOREA_BOUNDS[0] < lat < KOREA_BOUNDS[1] and KOREA_BOUNDS[2] < lon < KOREA_BOUNDS[3]):
                continue
            second = when.replace(microsecond=0)
            if second == last_second:
                continue
            last_second = second
            heading = row.get("heading")
            points.append({
                "time": second,
                "lat": lat,
                "lon": lon,
                "speed": speed,
                "heading": float(heading) if heading not in (None, "") else None,
            })
    return points, first_time


# ---------------------------------------------------------
# 표준노드링크 읽기 (주행 지역만)
# ---------------------------------------------------------

def make_transformer(link_dir):
    from pyproj import CRS, Transformer

    prj = next(Path(link_dir).glob("MOCT_LINK*.prj"), None)
    target = CRS.from_wkt(prj.read_text(encoding="utf-8", errors="ignore")) if prj else CRS.from_user_input(DEFAULT_CRS)
    return Transformer.from_crs("EPSG:4326", target, always_xy=True)


def load_region_links(link_dir, bbox, cache_dir=None):
    """bbox = (minx, miny, maxx, maxy) 표준노드링크 좌표계 기준"""
    import shapefile

    link_dir = Path(link_dir)
    cache_dir = Path(cache_dir or link_dir / "links_cache")
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 이미 잘라 둔 지역이 이 범위를 덮으면 그것을 쓴다
    for cache in cache_dir.glob("links_*.json"):
        data = json.loads(cache.read_text(encoding="utf-8"))
        cb = data["bbox"]
        if cb[0] <= bbox[0] and cb[1] <= bbox[1] and cb[2] >= bbox[2] and cb[3] >= bbox[3]:
            return data["links"]

    shp = next(link_dir.glob("MOCT_LINK*.shp"), None)
    if shp is None:
        raise FileNotFoundError(f"MOCT_LINK.shp를 찾을 수 없습니다: {link_dir}")

    links = []
    # 다 읽으면 파일을 닫는다 (Windows는 열린 파일을 옮기거나 지울 수 없다)
    with shapefile.Reader(str(shp), encoding="cp949") as reader:
        fields = [f[0] for f in reader.fields[1:]]
        for rec in reader.iterShapeRecords(bbox=list(bbox)):
            attrs = dict(zip(fields, rec.record))
            points = [list(map(float, p)) for p in rec.shape.points]
            if len(points) < 2:
                continue
            try:
                max_spd = float(attrs.get("MAX_SPD") or 0)
            except ValueError:
                max_spd = 0.0
            links.append({
                "id": str(attrs.get("LINK_ID", "")),
                "name": str(attrs.get("ROAD_NAME", "")).strip(),
                "rank": str(attrs.get("ROAD_RANK", "")),
                "max_spd": max_spd if max_spd > 0 else None,
                "points": points,
            })

    stamp = "_".join(str(int(v)) for v in bbox)
    (cache_dir / f"links_{stamp}.json").write_text(
        json.dumps({"bbox": list(bbox), "links": links}, ensure_ascii=False),
        encoding="utf-8",
    )
    return links


# ---------------------------------------------------------
# 지도 맞추기
# ---------------------------------------------------------

def build_segment_index(links):
    segments = []
    grid = {}
    for li, link in enumerate(links):
        pts = link["points"]
        for a, b in zip(pts, pts[1:]):
            si = len(segments)
            segments.append((li, a[0], a[1], b[0], b[1]))
            for gx in range(int(min(a[0], b[0]) // GRID_M), int(max(a[0], b[0]) // GRID_M) + 1):
                for gy in range(int(min(a[1], b[1]) // GRID_M), int(max(a[1], b[1]) // GRID_M) + 1):
                    grid.setdefault((gx, gy), []).append(si)
    return segments, grid


def point_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    cx, cy = ax + t * dx, ay + t * dy
    bearing = (math.degrees(math.atan2(dx, dy)) + 360) % 360
    return math.hypot(px - cx, py - cy), bearing


def angle_gap(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


def match_point(x, y, heading, links, segments, grid, prev_name=None):
    """
    가까운 도로 후보 중에서 고른다.
      1) 진행 방향이 맞는 도로, 또는 직전과 같은 이름의 도로(반대 차로 포함)를 우선
      2) 가장 가까운 후보와 NEAR_TIE_M 안에 있는 후보들은 구분하기 어려우므로
         그중 가장 높은 제한속도를 쓴다
    돌려주는 값: (도로 이름, 제한속도 또는 None) / 후보가 없으면 None
    """
    reach = int(math.ceil(MATCH_RADIUS_M / GRID_M))
    gx, gy = int(x // GRID_M), int(y // GRID_M)
    best = {}
    for i in range(gx - reach, gx + reach + 1):
        for j in range(gy - reach, gy + reach + 1):
            for si in grid.get((i, j), ()):
                li, ax, ay, bx, by = segments[si]
                dist, bearing = point_segment(x, y, ax, ay, bx, by)
                if dist > MATCH_RADIUS_M:
                    continue
                if li not in best or dist < best[li][0]:
                    best[li] = (dist, bearing)
    if not best:
        return None

    candidates = []
    for li, (dist, bearing) in best.items():
        link = links[li]
        ok_dir = heading is None or angle_gap(heading, bearing) <= HEADING_TOLERANCE_DEG
        same_road = prev_name and link["name"] and link["name"] == prev_name
        candidates.append((dist, ok_dir or same_road, link))

    preferred = [c for c in candidates if c[1]] or candidates
    nearest = min(preferred, key=lambda c: c[0])
    near = [c for c in preferred if c[0] <= nearest[0] + NEAR_TIE_M]
    limits = [c[2]["max_spd"] for c in near if c[2]["max_spd"]]
    return nearest[2]["name"], (max(limits) if limits else None)


# ---------------------------------------------------------
# 과속 이벤트
# ---------------------------------------------------------

def haversine_m(a, b):
    r = 6371000.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp = p2 - p1
    dl = math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def apply_slowdown(points):
    """판단에 쓰는 제한속도(p["allowed"])를 정한다.
    제한속도가 오르면 바로 따라가고, 내려가면 초당 SLOWDOWN_KMH_PER_SEC씩만 내려간다."""
    prev_allowed = prev_time = None
    for p in points:
        limit = p.get("limit")
        if limit is None:
            p["allowed"] = None
            continue
        allowed = limit
        if prev_allowed is not None and limit < prev_allowed:
            seconds = (p["time"] - prev_time).total_seconds()
            allowed = max(limit, prev_allowed - SLOWDOWN_KMH_PER_SEC * seconds)
        p["allowed"] = allowed
        prev_allowed, prev_time = allowed, p["time"]


def find_overspeed(points, start):
    events = []
    current = None
    for p in points:
        limit = p.get("limit")
        allowed = p.get("allowed", limit)
        over = allowed is not None and p["speed"] > allowed + OVERSPEED_MARGIN_KMH
        t = (p["time"] - start).total_seconds()
        if over:
            if current and t - current["end"] <= MERGE_GAP_SEC:
                current["end"] = t
                current["max_speed"] = max(current["max_speed"], p["speed"])
                current["max_over"] = max(current["max_over"], p["speed"] - limit)
            else:
                if current:
                    events.append(current)
                current = {"start": t, "end": t, "limit": limit,
                           "max_speed": p["speed"], "max_over": p["speed"] - limit,
                           "road": p.get("road", "")}
    if current:
        events.append(current)

    result = []
    for e in events:
        duration = e["end"] - e["start"] + 1
        if duration < MIN_OVERSPEED_SEC:
            continue
        long_over = duration >= LONG_OVERSPEED_SEC
        # 위험도: 초과 정도(20km/h 초과 = 0.5, 50km/h 초과 = 1.0)와 지속 시간 반영
        severity = min(1.0, 0.5 + (e["max_over"] - OVERSPEED_MARGIN_KMH) / 60.0)
        result.append({
            "timestamp": round(e["start"], 1),
            "event_type": "long_overspeed" if long_over else "overspeed",
            "risk_score": round(severity, 3),
            "duration_sec": round(duration, 1),
            "speed_limit_kmh": e["limit"],
            "max_speed_kmh": round(e["max_speed"], 1),
            "max_over_limit_kmh": round(e["max_over"], 1),
            "road_name": e["road"],
        })
    return result


def analyze_speed(telemetry_csv, link_dir, output_path=None):
    points, first_time = load_points(telemetry_csv)
    if len(points) < 2:
        result = {
            "risk_events": [],
            "speed_summary": None,
            "analysis_info": {"points": len(points), "warnings": ["GPS 위치가 없어 과속을 판단하지 않았습니다."]},
        }
        if output_path:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            Path(output_path).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    transformer = make_transformer(link_dir)
    for p in points:
        p["x"], p["y"] = transformer.transform(p["lon"], p["lat"])

    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    bbox = (min(xs) - REGION_MARGIN_M, min(ys) - REGION_MARGIN_M,
            max(xs) + REGION_MARGIN_M, max(ys) + REGION_MARGIN_M)
    links = load_region_links(link_dir, bbox)
    segments, grid = build_segment_index(links)

    matched = 0
    with_limit = 0
    prev_name = None
    for p in points:
        hit = match_point(p["x"], p["y"], p["heading"], links, segments, grid, prev_name) if p["speed"] > 3 else None
        if hit:
            matched += 1
            p["road"], p["limit"] = hit
            prev_name = hit[0] or prev_name
            if hit[1]:
                with_limit += 1
        else:
            p["limit"] = None

    # CSV 첫 기록 시각 기준 (초 단위로 맞춤: GPS 점은 초 단위로 잘려 있다)
    start = first_time.replace(microsecond=0) if first_time is not None else points[0]["time"]
    apply_slowdown(points)
    events = find_overspeed(points, start)

    distance_m = sum(haversine_m(a, b) for a, b in zip(points, points[1:]) if (b["time"] - a["time"]).total_seconds() <= 5)
    moving = [p["speed"] for p in points if p["speed"] > 3]
    over_limit_sec = sum(1 for p in points if p.get("limit") and p["speed"] > p["limit"])

    result = {
        "risk_events": events,
        # 화면 타임라인용 1초 단위 [초, 속도, 제한속도, 판단에 쓴 제한속도]
        # 판단에 쓴 제한속도는 제한속도가 내려간 직후에만 제한속도보다 높다
        "speed_series": [
            [
                round((p["time"] - start).total_seconds(), 1),
                round(p["speed"], 1),
                p.get("limit"),
                round(p["allowed"], 1) if p.get("allowed") is not None else None,
            ]
            for p in points
        ],
        "speed_summary": {
            "distance_km": round(distance_m / 1000, 3),
            "duration_sec": round((points[-1]["time"] - start).total_seconds(), 1),
            "max_speed_kmh": round(max(p["speed"] for p in points), 1),
            "avg_moving_speed_kmh": round(float(np.mean(moving)), 1) if moving else 0.0,
            "seconds_over_limit": over_limit_sec,
            "seconds_over_limit_plus_20": int(sum(e["duration_sec"] for e in events)),
        },
        "analysis_info": {
            "points": len(points),
            "matched_ratio": round(matched / len(points), 3),
            "limit_known_ratio": round(with_limit / len(points), 3),
            "links_in_region": len(links),
            "rule": "제한속도 +20km/h 초과(3초 이내 끊김은 한 건), 3분 이상이면 장기과속, "
                    "제한속도가 내려가는 곳은 초당 7.5km/h씩 낮춰 적용",
            "source": "국토교통부 표준노드링크 MOCT_LINK.MAX_SPD",
        },
    }

    if output_path:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
