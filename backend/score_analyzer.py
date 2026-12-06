# =========================================================
# RiskZero 안전운전 점수 모듈
#
# 주행 1회 점수
#   100점에서 이벤트마다 "가중치 × 위험도(0~1)"를 뺀다.
#   이벤트 판단 기준은 한국교통안전공단 운행기록 위험운전행동 정의를 따른다.
#     급가속 초당 11km/h 이상, 급제동 초당 11km/h 이상, 급감속 초당 7.5km/h 이상,
#     과속 제한속도 +20km/h 초과, 장기과속 그 상태로 3분 이상
#   영상 이벤트(앞차 급접근, 보행자 근접, 차선 이탈)는 RiskZero 기준이다.
#
# 운전자 종합 지표
#   100km당 위험운전 건수 (공단 지표와 같은 단위) -> summarize_driver()
#
# 등급: 90 이상 매우 안전, 80 이상 안전, 70 이상 보통, 60 이상 주의, 그 아래 위험
# =========================================================

BASE_SCORE = 100.0

# 영상과 센서가 1초 안에 같이 잡은 복합 위험
MATCHED_EVENT_WEIGHT = 20.0

# 이벤트 종류별 가중치 (위험도 1.0일 때 감점)
EVENT_WEIGHTS = {
    "front_vehicle_risk": 15.0,   # 앞차 급접근 (충돌 예상 3초 이내)
    "pedestrian_risk": 15.0,      # 보행자 근접
    "hard_braking": 10.0,         # 급제동
    "hard_cornering": 8.0,        # 급회전
    "lane_departure": 8.0,        # 차선 이탈
    "side_vehicle_risk": 8.0,     # 측면 접근
    "hard_acceleration": 6.0,     # 급가속
    "hard_deceleration": 6.0,     # 급감속
}
DEFAULT_WEIGHT = 6.0

# 과속: 1분(시작된 분 단위)마다 감점
OVERSPEED_WEIGHT_PER_MIN = 3.0
LONG_OVERSPEED_EXTRA = 5.0        # 장기과속이면 한 번 더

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


def event_penalty(event: dict, source: str) -> dict:
    event_type = event.get("event_type", "")
    risk = clamp01(event.get("risk_score", 0.0))
    weight = EVENT_WEIGHTS.get(event_type, DEFAULT_WEIGHT)
    return {
        "source": source,
        "event_type": event_type,
        "timestamp": event.get("timestamp"),
        "risk_score": round(risk, 3),
        "weight": weight,
        "penalty": round(weight * risk, 2),
    }


def overspeed_penalty(event: dict) -> dict:
    import math

    minutes = max(1, math.ceil(float(event.get("duration_sec", 1)) / 60.0))
    risk = clamp01(event.get("risk_score", 0.5))
    penalty = OVERSPEED_WEIGHT_PER_MIN * minutes * risk
    if event.get("event_type") == "long_overspeed":
        penalty += LONG_OVERSPEED_EXTRA
    return {
        "source": "speed",
        "event_type": event.get("event_type"),
        "timestamp": event.get("timestamp"),
        "risk_score": round(risk, 3),
        "weight": OVERSPEED_WEIGHT_PER_MIN,
        "penalty": round(penalty, 2),
    }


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

    details = []

    for event in matched:
        risk = clamp01(event.get("fusion_risk_score", 0.0))
        details.append({
            "source": "fusion",
            "event_type": f"{event.get('video_event_type')}+{event.get('sensor_event_type')}",
            "timestamp": event.get("video_timestamp"),
            "risk_score": round(risk, 3),
            "weight": MATCHED_EVENT_WEIGHT,
            "penalty": round(MATCHED_EVENT_WEIGHT * risk, 2),
        })
    details += [event_penalty(e, "video") for e in video_only]
    details += [event_penalty(e, "sensor") for e in sensor_only]
    details += [overspeed_penalty(e) for e in speed_events]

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
        "penalty_details": details,
        "criteria": {
            "matched_weight": MATCHED_EVENT_WEIGHT,
            "event_weights": EVENT_WEIGHTS,
            "overspeed_weight_per_min": OVERSPEED_WEIGHT_PER_MIN,
            "long_overspeed_extra": LONG_OVERSPEED_EXTRA,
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
