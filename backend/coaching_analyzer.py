# RiskZero Coaching 분석 모듈
# Safety Score + Risk Fusion 결과를 기반으로
# 맞춤형 안전운전 코칭 생성
#
# 코칭 문장은 감점이 큰 행동부터 보여 준다 (focus_areas).
# 영상과 센서가 같은 순간에 잡은 복합 위험은 원인과 결과를 함께 설명한다.


# =========================================================
# 점수 등급별 요약 메시지
# =========================================================

GRADE_SUMMARIES = {
    "excellent": (
        "전반적으로 매우 안정적인 운전 패턴이 확인되었습니다. "
        "현재의 안전운전 습관을 유지하세요."
    ),

    "good": (
        "전반적으로 안정적인 운전이 확인되었습니다. "
        "일부 위험 행동을 줄이면 더욱 안전한 주행이 가능합니다."
    ),

    "normal": (
        "일부 주행 구간에서 위험 행동이 감지되었습니다. "
        "주행 습관을 점검할 필요가 있습니다."
    ),

    "caution": (
        "주의가 필요한 운전 패턴이 여러 차례 감지되었습니다. "
        "급격한 차량 조작과 전방 위험 상황에 주의하세요."
    ),

    "danger": (
        "위험도가 높은 운전 패턴이 확인되었습니다. "
        "안전거리 확보와 급격한 차량 조작 개선이 필요합니다."
    )
}


# =========================================================
# 이벤트별 코칭 메시지
# =========================================================

EVENT_COACHING = {

    "front_vehicle_risk": (
        "전방 차량과의 안전거리를 충분히 확보하고, "
        "앞차의 움직임을 미리 확인하세요."
    ),

    "hard_acceleration": (
        "급가속을 줄이고 가속 페달을 부드럽게 조작하세요."
    ),

    "hard_braking": (
        "급제동을 줄이기 위해 전방 상황을 미리 확인하고 "
        "충분한 제동거리를 확보하세요."
    ),

    "hard_cornering": (
        "급회전을 피하고 코너 진입 전에 충분히 감속하세요."
    ),

    "lane_departure": (
        "차선을 안정적으로 유지하고 차선 변경 전 "
        "주변 차량을 충분히 확인하세요."
    ),

    "pedestrian_risk": (
        "보행자가 있는 구간에서는 속도를 줄이고 "
        "갑작스러운 보행자 진입에 대비하세요."
    ),

    "hard_deceleration": (
        "앞차와 거리를 넉넉히 두어 갑자기 속도를 줄이는 일을 줄이세요."
    ),

    "overspeed": (
        "제한속도를 지키세요. 특히 나들목·진출로처럼 "
        "제한속도가 낮아지는 구간에서는 미리 감속하세요."
    ),

    "long_overspeed": (
        "제한속도를 넘는 주행이 오래 이어졌습니다. "
        "크루즈 기능이나 속도 알림을 활용해 제한속도를 유지하세요."
    ),

    "side_vehicle_risk": (
        "옆 차로 차량의 끼어들기에 대비해 사각지대를 자주 확인하고 "
        "속도를 조절하세요."
    )
}



# =========================================================
# 이벤트 이름 (코칭 문장 앞에 붙임)
# =========================================================

EVENT_LABELS = {
    "front_vehicle_risk": "앞차 급접근",
    "pedestrian_risk": "보행자 근접",
    "lane_departure": "차선 이탈",
    "side_vehicle_risk": "측면 접근",
    "hard_braking": "급제동",
    "hard_acceleration": "급가속",
    "hard_cornering": "급회전",
    "hard_deceleration": "급감속",
    "overspeed": "과속",
    "long_overspeed": "장기과속",
}


# 영상과 센서가 같은 순간에 잡은 조합별 해설
COMBINED_COACHING = {
    ("front_vehicle_risk", "hard_braking"): (
        "앞차가 가까워진 뒤에야 급제동한 순간이 있었습니다. "
        "앞차와 2초 이상 거리를 두면 급제동 없이 멈출 수 있습니다."
    ),
    ("front_vehicle_risk", "hard_deceleration"): (
        "앞차와 가까워져 급히 속도를 줄인 순간이 있었습니다. "
        "앞차의 브레이크등을 미리 보고 일찍 감속하세요."
    ),
    ("pedestrian_risk", "hard_braking"): (
        "보행자 앞에서 급제동한 순간이 있었습니다. "
        "횡단보도·골목 근처에서는 미리 속도를 낮추세요."
    ),
    ("lane_departure", "hard_cornering"): (
        "급하게 방향을 틀며 차선을 벗어난 순간이 있었습니다. "
        "차선 변경은 방향지시등을 켜고 천천히 하세요."
    ),
}


# =========================================================
# 기본 코칭 메시지
# =========================================================

DEFAULT_COACHING = (
    "위험 이벤트가 감지되었습니다. "
    "주변 교통 상황을 충분히 확인하고 안정적으로 운전하세요."
)

NO_EVENT_COACHING = (
    "특별한 위험 운전 패턴이 감지되지 않았습니다. "
    "현재의 안전운전 습관을 유지하세요."
)

# 코칭 문장 최대 개수 (감점이 큰 순서)
MAX_RECOMMENDATIONS = 4


# =========================================================
# 도우미
# =========================================================

def add_recommendation(
    recommendations: list,
    message: str
):

    if message not in recommendations:
        recommendations.append(
            message
        )


def _risk(value) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 0.0


def _risk_level(safety_score: float) -> str:
    if safety_score >= 90:
        return "very_low"
    if safety_score >= 80:
        return "low"
    if safety_score >= 70:
        return "medium"
    if safety_score >= 60:
        return "high"
    return "very_high"


def _collect_focus(score_result: dict, fusion_result: dict) -> dict:
    """
    이벤트 종류별 건수와 감점을 모은다.
    점수 계산의 penalty_details가 있으면 그 감점을 쓰고,
    없으면 위험도를 그대로 감점 대신 쓴다.
    영상+센서 복합 이벤트는 두 종류에 반씩 나눈다.
    """

    focus = {}

    def add(event_type, penalty, risk):
        item = focus.setdefault(event_type, {"count": 0, "penalty": 0.0, "max_risk": 0.0})
        item["count"] += 1
        item["penalty"] += penalty
        item["max_risk"] = max(item["max_risk"], risk)

    details = score_result.get("penalty_details")

    if details:
        for d in details:
            penalty = float(d.get("penalty", 0.0) or 0.0)
            risk = _risk(d.get("risk_score"))
            types = [t for t in str(d.get("event_type") or "").split("+") if t]
            for t in types or ["unknown"]:
                add(t, penalty / max(1, len(types)), risk)
        return focus

    for e in fusion_result.get("matched_events", []):
        risk = _risk(e.get("fusion_risk_score"))
        add(e.get("video_event_type", "unknown"), risk / 2, risk)
        add(e.get("sensor_event_type", "unknown"), risk / 2, risk)

    for key in ("unmatched_video_events", "unmatched_sensor_events"):
        for e in fusion_result.get(key, []):
            risk = _risk(e.get("risk_score"))
            add(e.get("event_type", "unknown"), risk, risk)

    return focus


# =========================================================
# Coaching 생성 함수
# =========================================================

def generate_coaching(
    fusion_result: dict,
    score_result: dict
) -> dict:

    if not isinstance(fusion_result, dict):
        raise ValueError("fusion_result는 dict 형식이어야 합니다.")

    if not isinstance(score_result, dict):
        raise ValueError("score_result는 dict 형식이어야 합니다.")

    safety_score = float(score_result.get("safety_score", 0.0))
    grade = score_result.get("grade", "normal")
    summary = GRADE_SUMMARIES.get(grade, GRADE_SUMMARIES["normal"])

    matched_events = fusion_result.get("matched_events", [])
    unmatched_video_events = fusion_result.get("unmatched_video_events", [])
    unmatched_sensor_events = fusion_result.get("unmatched_sensor_events", [])
    speed_details = [
        d for d in score_result.get("penalty_details", [])
        if d.get("source") == "speed"
    ]

    # -----------------------------------------------------
    # 감지 패턴 (기존 형식 유지)
    # -----------------------------------------------------

    detected_patterns = []

    for e in matched_events:
        detected_patterns.append({
            "type": "matched",
            "video_event_type": e.get("video_event_type", "unknown"),
            "sensor_event_type": e.get("sensor_event_type", "unknown"),
            "risk_score": float(e.get("fusion_risk_score", 0.0)),
        })

    for kind, events in (
        ("video_only", unmatched_video_events),
        ("sensor_only", unmatched_sensor_events),
    ):
        for e in events:
            detected_patterns.append({
                "type": kind,
                "event_type": e.get("event_type", "unknown"),
                "risk_score": float(e.get("risk_score", 0.0)),
            })

    for d in speed_details:
        detected_patterns.append({
            "type": "speed",
            "event_type": d.get("event_type", "overspeed"),
            "risk_score": float(d.get("risk_score", 0.0)),
        })

    # -----------------------------------------------------
    # 개선할 점: 감점이 큰 종류부터
    # -----------------------------------------------------

    focus = _collect_focus(score_result, fusion_result)

    focus_areas = sorted(
        (
            {
                "event_type": event_type,
                "label": EVENT_LABELS.get(event_type, event_type),
                "count": item["count"],
                "penalty": round(item["penalty"], 2),
                "max_risk_score": round(item["max_risk"], 3),
            }
            for event_type, item in focus.items()
        ),
        key=lambda f: (-f["penalty"], -f["count"]),
    )

    recommendations = []

    # 영상과 센서가 같이 잡은 순간은 원인과 결과를 함께 설명한다
    combined = {}
    for e in matched_events:
        pair = (e.get("video_event_type"), e.get("sensor_event_type"))
        combined[pair] = combined.get(pair, 0) + 1

    for pair, count in sorted(combined.items(), key=lambda kv: -kv[1]):
        message = COMBINED_COACHING.get(pair)
        if message:
            add_recommendation(recommendations, f"[복합 위험 {count}회] {message}")

    for area in focus_areas:
        message = EVENT_COACHING.get(area["event_type"], DEFAULT_COACHING)
        add_recommendation(
            recommendations,
            f"[{area['label']} {area['count']}회] {message}",
        )

    recommendations = recommendations[:MAX_RECOMMENDATIONS]

    if not recommendations:
        recommendations.append(NO_EVENT_COACHING)

    total_risk_events = (
        len(matched_events)
        + len(unmatched_video_events)
        + len(unmatched_sensor_events)
        + len(speed_details)
    )

    return {
        "safety_score": safety_score,
        "grade": grade,
        "risk_level": _risk_level(safety_score),
        "summary": summary,
        "total_risk_events": total_risk_events,
        "recommendations": recommendations,
        "focus_areas": focus_areas,
        "detected_patterns": detected_patterns,
    }
