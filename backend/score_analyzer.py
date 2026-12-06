# =========================================================
# RiskZero 안전운전 점수 모듈
#
# 주행 1회 점수 = 100 − 이벤트별 감점의 합
#
#   이벤트별 감점은 "얼마나 심했나"에 따라 기본 감점과 최대 감점 사이에서 정한다.
#     위험도 0.5 (판단 기준에 막 닿음) → 기본 감점
#     위험도 1.0 (가장 심함)           → 최대 감점
#   모든 분석기의 위험도는 0.5~1.0 범위다 (기준값이면 0.5, 기준의 2배·충돌 직전이면 1.0).
#
#   과속은 위험도 대신 실제로 넘은 속도와 이어진 시간으로 감점한다.
#     제한 +20km/h → 10점, 1km/h 더 넘을 때마다 0.5점 (최대 30점)
#     10초 넘게 이어지면 10초마다 1점 더 (최대 10점)
#
#   영상과 센서가 1초 안에 같이 잡은 순간은 한 건으로 묶고 두 감점을 더한다.
#   같은 종류가 3초 안에 다시 잡히면 같은 상황으로 보고 가장 큰 감점 하나만 쓴다.
#
#   이벤트 판단 기준은 한국교통안전공단 운행기록 위험운전행동 정의를 따른다.
#     급가속 초당 11km/h 이상, 급제동 초당 11km/h 이상, 급감속 초당 7.5km/h 이상,
#     과속 제한속도 +20km/h 초과, 장기과속 그 상태로 3분 이상
#   영상 이벤트(앞차 급접근, 보행자 근접, 차선 이탈, 측면 접근)는 RiskZero 기준이다.
#
# 등급: 90 이상 매우 안전, 80 이상 안전, 70 이상 보통, 60 이상 주의, 그 아래 위험
#   매우 안전 = 이벤트가 없거나 가벼운 것 한두 건
#   안전     = 눈에 띄는 위험 한 건 (예: 제한 60에서 90km/h로 20초)
#   보통·주의 = 위험이 여러 건이거나 아주 심한 한 건
#   위험     = 충돌 직전 같은 순간이 여러 번
#
# 운전자 종합 지표
#   100km당 위험운전 건수 (공단 지표와 같은 단위) -> summarize_driver()
# =========================================================

BASE_SCORE = 100.0

# (기본 감점, 최대 감점)
PENALTY_RANGES = {
    "front_vehicle_risk": (10.0, 25.0),   # 앞차 급접근: 충돌 예상 3초 이내 → 0.8초 이하
    "pedestrian_risk": (10.0, 25.0),      # 보행자 근접
    "hard_braking": (8.0, 20.0),          # 급제동
    "side_vehicle_risk": (6.0, 15.0),     # 측면 접근
    "hard_cornering": (5.0, 12.0),        # 급회전
    "lane_departure": (5.0, 12.0),        # 차선 이탈
    "hard_acceleration": (4.0, 10.0),     # 급가속
    "hard_deceleration": (4.0, 10.0),     # 급감속
}
DEFAULT_RANGE = (4.0, 10.0)

# 영상과 센서가 1초 안에 같이 잡은 순간 (예: 앞차 급접근 + 급제동)은 한 건으로 묶되,
# 두 이벤트의 감점을 더한다. 따로 잡힌 두 건보다 덜 깎이면 안 되기 때문이다.

# 과속
OVERSPEED_MARGIN_KMH = 20.0
OVERSPEED_BASE = 10.0             # 제한 +20km/h에 막 닿았을 때
OVERSPEED_PER_KMH = 0.5           # 그보다 1km/h 더 넘을 때마다
OVERSPEED_MAX = 30.0
OVERSPEED_GRACE_SEC = 10.0        # 이보다 길게 이어지면 시간 감점
OVERSPEED_PER_10_SEC = 1.0
OVERSPEED_DURATION_MAX = 10.0     # 장기과속(3분 이상)이면 이만큼 다 깎인다

# 같은 종류가 이 시간 안에 다시 잡히면 같은 상황으로 보고 가장 큰 감점 하나만 쓴다.
# (보행자 한 명을 추적 번호 두 개로 잡는 것처럼 한 순간이 여러 건으로 나오는 경우)
SAME_MOMENT_SEC = 3.0

GRADES = [
    (90, "excellent"),
    (80, "good"),
    (70, "normal"),
    (60, "caution"),
]


def get_score_grade(safety_score: float) -> str:
    for cut, name in GRADES:
        if safety_score >= cut:
            return name
    return "danger"


def clamp01(value) -> float:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(value, 1.0))


def scaled_penalty(risk: float, penalty_range) -> float:
    """위험도 0.5 → 기본 감점, 1.0 → 최대 감점 (0.5 아래로 들어와도 기본 감점)."""
    low, high = penalty_range
    severity = max(0.0, min((risk - 0.5) / 0.5, 1.0))
    return low + (high - low) * severity


def event_reason(event: dict) -> str:
    """감점 근거를 짧게 (화면에 이벤트 이름 옆에 붙는다)."""
    evidence = event.get("evidence") or {}
    ttc = evidence.get("time_to_collision_sec")
    if ttc is not None:
        return f"충돌 예상 {float(ttc):.1f}초"
    if event.get("event_type") == "lane_departure":
        side = {"left": "왼쪽", "right": "오른쪽"}.get(evidence.get("direction"))
        return f"{side}으로 벗어남" if side else ""
    if event.get("event_type") == "pedestrian_risk":
        return "진행 경로 안 · 다가옴" if evidence.get("relative_motion") == "approaching" else "진행 경로 안"
    g = event.get("peak_accel_g")
    if g is not None:
        return f"G센서 최대 {abs(float(g)):.2f}g"
    return ""


def event_penalty(event: dict, source: str) -> dict:
    event_type = event.get("event_type", "")
    risk = clamp01(event.get("risk_score", 0.0))
    penalty_range = PENALTY_RANGES.get(event_type, DEFAULT_RANGE)
    return {
        "source": source,
        "event_type": event_type,
        "timestamp": event.get("timestamp"),
        "risk_score": round(risk, 3),
        "penalty_range": list(penalty_range),
        "penalty": round(scaled_penalty(risk, penalty_range), 2),
        "reason": event_reason(event),
    }


def matched_penalty(event: dict) -> dict:
    video_type, sensor_type = event.get("video_event_type"), event.get("sensor_event_type")
    fallback = clamp01(event.get("fusion_risk_score", 0.0))
    video_risk = clamp01(event.get("video_risk_score", fallback))
    sensor_risk = clamp01(event.get("sensor_risk_score", fallback))
    penalty = (
        scaled_penalty(video_risk, PENALTY_RANGES.get(video_type, DEFAULT_RANGE))
        + scaled_penalty(sensor_risk, PENALTY_RANGES.get(sensor_type, DEFAULT_RANGE))
    )
    return {
        "source": "fusion",
        "event_type": f"{video_type}+{sensor_type}",
        "timestamp": event.get("video_timestamp"),
        "risk_score": round(clamp01(event.get("fusion_risk_score", (video_risk + sensor_risk) / 2)), 3),
        "penalty": round(penalty, 2),
        "reason": "영상·센서 동시",
    }


def overspeed_penalty(event: dict) -> dict:
    duration = float(event.get("duration_sec") or 1.0)
    over = event.get("max_over_limit_kmh")
    if over is None:
        # 예전 결과처럼 넘은 속도가 없으면 위험도로 되돌려 계산 (0.5 = +20, 1.0 = +50)
        over = OVERSPEED_MARGIN_KMH + (clamp01(event.get("risk_score", 0.5)) - 0.5) * 60.0
    over = float(over)

    speed_part = min(OVERSPEED_MAX, OVERSPEED_BASE + OVERSPEED_PER_KMH * max(0.0, over - OVERSPEED_MARGIN_KMH))
    time_part = min(
        OVERSPEED_DURATION_MAX,
        OVERSPEED_PER_10_SEC * max(0.0, duration - OVERSPEED_GRACE_SEC) / 10.0,
    )
    if event.get("event_type") == "long_overspeed":
        time_part = OVERSPEED_DURATION_MAX

    limit, top = event.get("speed_limit_kmh"), event.get("max_speed_kmh")
    parts = []
    if limit is not None and top is not None:
        parts.append(f"제한 {limit:g} · 최고 {float(top):.0f}km/h (+{over:.0f})")
    else:
        parts.append(f"제한 +{over:.0f}km/h")
    parts.append(f"{duration:.0f}초")

    return {
        "source": "speed",
        "event_type": event.get("event_type"),
        "timestamp": event.get("timestamp"),
        "risk_score": round(clamp01(event.get("risk_score", 0.5)), 3),
        "duration_sec": round(duration, 1),
        "penalty": round(speed_part + time_part, 2),
        "reason": " · ".join(parts),
    }


def merge_same_moment(details: list) -> list:
    """같은 종류가 SAME_MOMENT_SEC 안에 여러 번 잡혔으면 감점이 가장 큰 한 건만 남긴다.
    과속은 분석 단계에서 이미 이어 붙였으므로 그대로 둔다.
    영상·센서 동시는 영상 이벤트 종류로 묶는다 (같은 앞차를 영상만으로 한 번 더 잡은 경우)."""
    def group(d):
        if d["source"] == "speed":
            return None
        kind = str(d["event_type"]).split("+")[0]
        # 영상 시각과 센서 시각은 기준이 달라 서로 섞지 않는다
        return ("sensor" if d["source"] == "sensor" else "video", kind)

    kept, clusters = [], {}
    for d in sorted(details, key=lambda d: float(d.get("timestamp") or 0.0)):
        key = group(d)
        if key is None:
            kept.append(d)
            continue
        time = float(d.get("timestamp") or 0.0)
        cluster = clusters.get(key)
        if cluster and time - cluster["start"] <= SAME_MOMENT_SEC:
            cluster["items"].append(d)
            continue
        cluster = clusters[key] = {"start": time, "items": [d]}
        kept.append(cluster)

    result = []
    for item in kept:
        if isinstance(item, dict) and "items" in item:
            best = dict(max(item["items"], key=lambda d: d["penalty"]))
            if len(item["items"]) > 1:
                best["merged_count"] = len(item["items"])
            result.append(best)
        else:
            result.append(item)
    return result


def calculate_safety_score(fusion_result: dict, speed_result: dict = None) -> dict:
    """
    fusion_result : analyze_fusion() 결과
    speed_result  : speed_limit.analyze_speed() 결과 (없으면 과속은 빼고 계산)
    """
    if not isinstance(fusion_result, dict):
        raise ValueError("fusion_result는 dict 형식이어야 합니다.")

    matched = fusion_result.get("matched_events", [])
    video_only = fusion_result.get("unmatched_video_events", [])
    sensor_only = fusion_result.get("unmatched_sensor_events", [])
    speed_events = (speed_result or {}).get("risk_events", [])

    details = [matched_penalty(e) for e in matched]
    details += [event_penalty(e, "video") for e in video_only]
    details += [event_penalty(e, "sensor") for e in sensor_only]
    details += [overspeed_penalty(e) for e in speed_events]
    details = merge_same_moment(details)

    def total(source):
        return round(sum(d["penalty"] for d in details if d["source"] == source), 2)

    total_penalty = round(sum(d["penalty"] for d in details), 2)
    safety_score = round(max(0.0, min(BASE_SCORE - total_penalty, 100.0)), 1)

    summary = (speed_result or {}).get("speed_summary") or {}
    distance_km = summary.get("distance_km")
    event_total = len(details)

    return {
        "safety_score": safety_score,
        "grade": get_score_grade(safety_score),
        "base_score": BASE_SCORE,
        "total_penalty": total_penalty,
        "penalty_breakdown": {
            "matched_event_penalty": total("fusion"),
            "video_event_penalty": total("video"),
            "sensor_event_penalty": total("sensor"),
            "speed_event_penalty": total("speed"),
        },
        "event_count": {
            "matched_events": len(matched),
            "video_only_events": len(video_only),
            "sensor_only_events": len(sensor_only),
            "speed_events": len(speed_events),
        },
        "distance_km": distance_km,
        "events_per_100km": (
            round(event_total / distance_km * 100, 1)
            if distance_km and distance_km >= 1 else None
        ),
        # 감점이 큰 것부터 (화면의 감점 내역, 코칭의 개선할 점이 이 순서를 쓴다)
        "penalty_details": sorted(details, key=lambda d: -d["penalty"]),
        "criteria": {
            "penalty_ranges": {k: list(v) for k, v in PENALTY_RANGES.items()},
            "overspeed": {
                "base": OVERSPEED_BASE,
                "per_kmh_over_margin": OVERSPEED_PER_KMH,
                "max": OVERSPEED_MAX,
                "per_10_sec_after": OVERSPEED_GRACE_SEC,
                "duration_max": OVERSPEED_DURATION_MAX,
            },
            "grades": {"excellent": 90, "good": 80, "normal": 70, "caution": 60},
        },
    }


def summarize_driver(trip_scores: list) -> dict:
    """
    여러 주행을 합친 운전자 종합 지표.
    trip_scores: calculate_safety_score() 결과 목록
    """
    distance = sum(t.get("distance_km") or 0 for t in trip_scores)
    events = sum(len(t.get("penalty_details", [])) for t in trip_scores)
    scores = [t["safety_score"] for t in trip_scores]
    weights = [max(t.get("distance_km") or 0, 0.1) for t in trip_scores]
    avg = sum(s * w for s, w in zip(scores, weights)) / sum(weights) if scores else None
    return {
        "trips": len(trip_scores),
        "distance_km": round(distance, 2),
        "risk_events": events,
        "events_per_100km": round(events / distance * 100, 1) if distance >= 1 else None,
        "distance_weighted_score": round(avg, 1) if avg is not None else None,
        "grade": get_score_grade(avg) if avg is not None else None,
    }
