# =========================================================
# RiskZero 센서 분석 모듈
#
# 블랙박스 G센서(가속도)·GPS(속도) CSV를 읽어
# 급가속·급제동·급회전 이벤트를 찾는다.
#
# 입력 CSV (열 이름은 아래 중 하나면 됨, 대소문자 무관)
#   시간   : time, timestamp, t, sec, seconds, time_sec, 시간
#            초 단위 / 밀리초 / 유닉스 시간 / 날짜·시각 문자열 모두 가능
#   가속도 : ax, ay, az  (acc_x, accel_x, acceleration_x, x, gx 등)
#            ax = 차량 진행 방향(앞 +), ay = 좌우, az = 위아래
#            단위는 m/s² 또는 g (자동 판별)
#   속도   : speed, speed_kmh, speed_kph, velocity, 속도 (km/h, 선택)
#            speed_ms, speed_mps 는 m/s 로 읽음
#   방향   : heading, course, bearing, 방향 (도, 선택)
#
# 가속도가 없으면 GPS 속도 변화로 앞뒤 가속도를,
# 속도와 방향 변화로 좌우 가속도를 계산한다.
#
# 백엔드(main.py)로 넘기는 형식은 기존과 같다.
# {
#   "hard_acceleration_count": int,
#   "hard_braking_count": int,
#   "hard_cornering_count": int,
#   "risk_events": [
#     {"timestamp": float, "event_type": str, "risk_score": float, ...}
#   ]
# }
# =========================================================

from datetime import datetime, timezone
from pathlib import Path
import csv
import json
import math

import numpy as np


# =========================================================
# 판단 기준
# =========================================================

GRAVITY = 9.80665

# 0.3g 이상이면 '급' 조작으로 본다 (보험사 운전습관 평가에서 흔히 쓰는 수준)
# 한국교통안전공단 위험운전행동 기준과 맞춤
#   급가속 : 초당 11km/h 이상 가속  ≈ 0.31g
#   급제동 : 초당 11km/h 이상 감속  ≈ 0.31g
#   급감속 : 초당 7.5km/h 이상 감속 ≈ 0.21g
HARD_ACCEL_THRESHOLD = 0.30 * GRAVITY     # 급가속
HARD_BRAKE_THRESHOLD = 0.30 * GRAVITY     # 급제동 (감속 크기)
HARD_DECEL_THRESHOLD = 0.21 * GRAVITY     # 급감속 (급제동보다 약한 감속)
HARD_CORNER_THRESHOLD = 0.30 * GRAVITY    # 급회전 (좌우 가속도 크기)

# 기준을 넘는 상태가 이 시간 이상 이어져야 이벤트 (순간적인 충격·잡음 제외)
MIN_EVENT_DURATION = 0.3

# 같은 종류 이벤트 사이 최소 간격(초)
EVENT_COOLDOWN = 2.0

# 분석용으로 맞추는 표본 주기(Hz)
RESAMPLE_HZ = 10

# 잡음을 줄이는 이동 평균 길이(초)
SMOOTH_SEC = 0.5

# 중력·거치 기울기를 빼기 위한 기준선 길이(초)
# 급가속·급제동(보통 2~4초)보다 충분히 길어야 신호가 깎이지 않는다
BASELINE_SEC = 20.0

# GPS 속도로 급가속·급제동 확인
# 가속도 센서는 과속방지턱·노면 충격에도 순간적으로 크게 튄다.
# 속도 기록이 있으면, 이벤트 앞뒤로 실제 속도가 이만큼 바뀌었을 때만 인정한다.
SPEED_CHECK_KMH = 5.0
SPEED_CHECK_BEFORE_SEC = 1.5
SPEED_CHECK_AFTER_SEC = 2.5

# 속도 기록이 이보다 오래 비면 (터널 등 GPS 끊김) 그 구간은 속도를 모르는 것으로 둔다.
# 앞뒤 값을 이어 붙이면 '속도가 안 변했다'고 잘못 판단하게 된다.
SPEED_GAP_SEC = 3.0
# 확인 구간의 속도가 이 비율보다 적게 남아 있으면 '확인 못 함'으로 둔다.
SPEED_CHECK_COVERAGE = 0.7

# 최소 데이터 길이
MIN_ROWS = 10
MIN_DURATION_SEC = 2.0


# =========================================================
# 열 이름 후보
# =========================================================

TIME_NAMES = [
    "time", "timestamp", "t", "sec", "seconds", "time_sec",
    "time_s", "elapsed", "elapsed_sec", "시간", "time(s)",
]

AXIS_NAMES = {
    "ax": ["ax", "acc_x", "accel_x", "acceleration_x", "x", "gx",
           "g_x", "gsensor_x", "accx"],
    "ay": ["ay", "acc_y", "accel_y", "acceleration_y", "y", "gy",
           "g_y", "gsensor_y", "accy"],
    "az": ["az", "acc_z", "accel_z", "acceleration_z", "z", "gz",
           "g_z", "gsensor_z", "accz"],
}

SPEED_KMH_NAMES = ["speed", "speed_kmh", "speed_kph", "velocity",
                   "speed(km/h)", "속도", "km/h"]
SPEED_MS_NAMES = ["speed_ms", "speed_mps", "speed(m/s)"]
HEADING_NAMES = ["heading", "course", "bearing", "direction", "방향"]


# =========================================================
# CSV 읽기
# =========================================================

def read_csv_rows(path):
    """한글 엑셀(cp949)·BOM 붙은 UTF-8 파일도 읽는다."""

    last_error = None

    for encoding in ("utf-8-sig", "cp949", "latin-1"):
        try:
            with open(path, "r", encoding=encoding, newline="") as f:
                sample = f.read(4096)
                f.seek(0)

                try:
                    dialect = csv.Sniffer().sniff(
                        sample, delimiters=",;\t"
                    )
                except csv.Error:
                    dialect = csv.excel

                rows = list(csv.reader(f, dialect))

            return rows, encoding

        except UnicodeDecodeError as error:
            last_error = error

    raise ValueError(f"CSV 파일 인코딩을 읽을 수 없습니다: {last_error}")


def find_column(header, candidates):
    normalized = [h.strip().lower() for h in header]

    for name in candidates:
        if name in normalized:
            return normalized.index(name)

    return None


def parse_number(text):
    try:
        value = float(str(text).strip())
    except (TypeError, ValueError):
        return math.nan

    return value if math.isfinite(value) else math.nan


_EPOCH = datetime(1970, 1, 1)
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S",
    "%H:%M:%S.%f", "%H:%M:%S",
)


def parse_datetime_seconds(value):
    """
    날짜·시각 문자열을 초로 바꾼다 (행끼리 빼서 쓰므로 기준은 상관없음).
    ISO 8601(2026-11-30T23:57:40.000Z, +09:00 붙은 값 포함)과
    'YYYY-MM-DD HH:MM:SS', 'HH:MM:SS' 형식을 읽는다.
    """

    text = str(value).strip()
    if not text:
        return math.nan

    parsed = None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in _DATETIME_FORMATS:
            try:
                parsed = datetime.strptime(text.replace("T", " "), fmt)
                break
            except ValueError:
                continue

    if parsed is None:
        return math.nan

    # 시간대가 붙은 값은 UTC로 맞춘다.
    # .timestamp()는 Windows에서 1970년 이전(시각만 있는 값 = 1900년)에 오류가 나므로 직접 뺀다.
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return (parsed - _EPOCH).total_seconds()


def parse_time_column(values):
    """
    시간 열을 '첫 행 기준 경과 초'로 바꾼다.
    초, 밀리초, 유닉스 시간(초·밀리초), 날짜·시각 문자열을 처리한다.
    """

    numbers = np.array([parse_number(v) for v in values])

    if np.isfinite(numbers).mean() >= 0.9:

        finite = numbers[np.isfinite(numbers)]
        start = finite[0]

        # 유닉스 시간(밀리초)
        if start > 1e11:
            return (numbers - start) / 1000.0, "unix_ms"

        # 유닉스 시간(초)
        if start > 1e8:
            return numbers - start, "unix_s"

        diffs = np.diff(finite)
        diffs = diffs[diffs > 0]
        step = float(np.median(diffs)) if len(diffs) else 0.0

        # 표본 간격이 5 이상이면 밀리초로 본다 (예: 10, 20, 100)
        if step >= 5:
            return (numbers - start) / 1000.0, "elapsed_ms"

        return numbers - start, "elapsed_s"

    # 날짜·시각 문자열
    parsed = np.array([parse_datetime_seconds(v) for v in values])

    if np.isfinite(parsed).mean() < 0.9:
        raise ValueError(
            "시간 열을 해석할 수 없습니다. 초 단위 숫자나 "
            "'YYYY-MM-DD HH:MM:SS' 형식이어야 합니다."
        )

    start = parsed[np.isfinite(parsed)][0]
    return parsed - start, "datetime"


def load_sensor_csv(path):

    rows, encoding = read_csv_rows(path)

    rows = [r for r in rows if any(cell.strip() for cell in r)]

    if len(rows) < MIN_ROWS + 1:
        raise ValueError(
            f"센서 데이터가 너무 적습니다. (데이터 행 {max(0, len(rows) - 1)}개, "
            f"최소 {MIN_ROWS}개 필요)"
        )

    header, data = rows[0], rows[1:]

    time_idx = find_column(header, TIME_NAMES)

    if time_idx is None:
        raise ValueError(
            "시간 열을 찾을 수 없습니다. 열 이름을 time 또는 timestamp로 해 주세요. "
            f"(현재 열: {', '.join(header)})"
        )

    def column(idx):
        return [r[idx] if idx < len(r) else "" for r in data]

    t, time_format = parse_time_column(column(time_idx))

    columns = {"t": t}

    for key, names in AXIS_NAMES.items():
        idx = find_column(header, names)
        if idx is not None and idx != time_idx:
            columns[key] = np.array([parse_number(v) for v in column(idx)])

    speed_unit = None
    idx = find_column(header, SPEED_KMH_NAMES)
    if idx is not None:
        columns["speed"] = np.array(
            [parse_number(v) for v in column(idx)]
        ) / 3.6
        speed_unit = "km/h"
    else:
        idx = find_column(header, SPEED_MS_NAMES)
        if idx is not None:
            columns["speed"] = np.array(
                [parse_number(v) for v in column(idx)]
            )
            speed_unit = "m/s"

    source_idx = find_column(header, ["source"])
    source = next((v.strip() for v in column(source_idx) if v.strip()), None) \
        if source_idx is not None else None

    idx = find_column(header, HEADING_NAMES)
    if idx is not None:
        columns["heading"] = np.array(
            [parse_number(v) for v in column(idx)]
        )

    has_accel = "ax" in columns or "ay" in columns
    has_speed = "speed" in columns

    if not has_accel and not has_speed:
        raise ValueError(
            "가속도(ax, ay, az) 또는 속도(speed) 열이 필요합니다. "
            f"(현재 열: {', '.join(header)})"
        )

    # 시간이 비어 있거나 뒤로 가는 행 제거, 시간 순 정렬
    valid = np.isfinite(columns["t"])
    order = np.argsort(columns["t"][valid], kind="stable")

    for key in list(columns):
        columns[key] = columns[key][valid][order]

    t = columns["t"]
    keep = np.concatenate([[True], np.diff(t) > 0])

    for key in list(columns):
        columns[key] = columns[key][keep]

    info = {
        "rows": int(len(columns["t"])),
        "encoding": encoding,
        "time_format": time_format,
        "columns_found": sorted(k for k in columns if k != "t"),
        "speed_unit": speed_unit,
        "source": source,
    }

    return columns, info


# =========================================================
# 신호 처리
# =========================================================

def resample(t, values, grid):
    """비어 있는 값은 건너뛰고 일정 간격 시간축으로 보간한다."""

    ok = np.isfinite(values)

    if ok.sum() < 2:
        return None

    return np.interp(grid, t[ok], values[ok])


def blank_gaps(t, values, grid, resampled):
    """SPEED_GAP_SEC보다 오래 빈 구간과 첫 기록 전·마지막 기록 뒤를 NaN으로 되돌린다.
    원래 드문드문 기록하는 CSV는 평소 간격의 2.5배까지를 정상으로 본다."""

    known = t[np.isfinite(values)]
    limit = max(SPEED_GAP_SEC, 2.5 * float(np.median(np.diff(known))))
    after = np.clip(np.searchsorted(known, grid - 1e-6), 0, len(known) - 1)
    before = np.clip(after - 1, 0, len(known) - 1)
    exact = np.abs(known[after] - grid) < 1e-6
    gap = known[after] - known[before] > limit
    outside = (grid < known[0] - 1e-6) | (grid > known[-1] + 1e-6)

    out = resampled.copy()
    out[(gap & ~exact) | outside] = np.nan
    return out


def moving_average(values, window):
    if window <= 1:
        return values

    kernel = np.ones(window) / window
    padded = np.pad(values, (window // 2, window - 1 - window // 2),
                    mode="edge")

    return np.convolve(padded, kernel, mode="valid")


def moving_median(values, window):
    """중력·거치 기울기 같은 느린 성분을 구한다."""

    half = window // 2
    padded = np.pad(values, (half, half), mode="edge")
    out = np.empty_like(values)

    for i in range(len(values)):
        out[i] = np.median(padded[i:i + window])

    return out


def detect_g_unit(ax, ay, az):
    """
    가속도 크기의 중앙값이 1 근처면 g 단위, 9.8 근처면 m/s².
    중력이 빠진 데이터(크기 0 근처)는 값의 범위로 판단한다.
    """

    axes = [a for a in (ax, ay, az) if a is not None]
    magnitude = np.sqrt(sum(a ** 2 for a in axes))
    median = float(np.median(magnitude))

    if 0.5 <= median <= 1.6:
        return "g"

    if 5.0 <= median <= 15.0:
        return "m/s2"

    # 중력 제거된 데이터: 큰 값의 크기로 판단
    p99 = float(np.percentile(magnitude, 99))
    return "g" if p99 < 2.0 else "m/s2"


def longitudinal_from_speed(speed, hz):
    """
    GPS 속도 변화로 앞뒤 가속도를 계산한다.
    GPS는 보통 1초에 1번이라 이미 매끄러우므로 약하게만 다듬는다.
    """

    smooth = moving_average(speed, max(1, int(hz * 0.5)))
    return np.gradient(smooth) * hz


def lateral_from_heading(speed, heading, hz):
    """속도 × 회전 속도로 좌우(구심) 가속도를 계산한다."""

    unwrapped = np.unwrap(np.radians(heading))
    smooth = moving_average(unwrapped, max(1, int(hz * 1.0)))
    yaw_rate = np.gradient(smooth) * hz

    return speed * yaw_rate


def align_axes(ax, ay, speed_accel):
    """
    속도가 있으면 가속도 축 방향을 확인한다.
    ax가 속도 변화와 반대로 움직이면 부호를 뒤집고,
    ay가 더 잘 맞으면 두 축을 바꾼다.
    """

    note = "as_given"

    if speed_accel is None or ax is None:
        return ax, ay, note

    known = np.isfinite(speed_accel)
    if known.sum() < MIN_ROWS:
        return ax, ay, note

    def corr(a, b):
        a, b = a[known], b[known]
        if np.std(a) < 1e-6 or np.std(b) < 1e-6:
            return 0.0
        return float(np.corrcoef(a, b)[0, 1])

    cx = corr(ax, speed_accel)
    cy = corr(ay, speed_accel) if ay is not None else 0.0

    if abs(cy) > abs(cx) + 0.2 and abs(cy) > 0.3:
        ax, ay = ay, ax
        cx = cy
        note = "swapped_xy"

    if cx < -0.3:
        ax = -ax
        note = note + "+flipped_x" if note != "as_given" else "flipped_x"

    return ax, ay, note


# =========================================================
# 이벤트 찾기
# =========================================================

def find_events(times, signal, threshold, event_type, hz, sign=1):
    """
    signal * sign 이 threshold를 넘는 구간 중
    MIN_EVENT_DURATION 이상 이어진 구간을 이벤트로 만든다.
    """

    values = signal * sign
    above = values >= threshold
    min_len = max(1, int(round(MIN_EVENT_DURATION * hz)))

    events = []
    last_time = -1e9
    i = 0
    n = len(values)

    while i < n:

        if not above[i]:
            i += 1
            continue

        j = i
        while j < n and above[j]:
            j += 1

        if j - i >= min_len and times[i] - last_time >= EVENT_COOLDOWN:

            segment = values[i:j]
            peak_idx = i + int(np.argmax(segment))
            peak = float(values[peak_idx])

            # 기준값이면 0.5, 기준의 2배 이상이면 1.0
            score = min(1.0, 0.5 + 0.5 * (peak - threshold) / threshold)

            events.append({
                "timestamp": round(float(times[i]), 2),
                "event_type": event_type,
                "risk_score": round(score, 3),
                "peak_timestamp": round(float(times[peak_idx]), 2),
                "peak_accel_ms2": round(peak, 2),
                "peak_accel_g": round(peak / GRAVITY, 3),
                "duration_sec": round(float(times[j - 1] - times[i]), 2),
            })

            last_time = float(times[i])

        i = j

    return events


# =========================================================
# FastAPI에서 호출하는 센서 분석 함수
# =========================================================

def check_with_speed(events, grid, speed, kind):
    """
    가속도로 찾은 급가속·급제동을 GPS 속도 변화로 확인한다.
    돌려주는 값: (인정한 이벤트, 버린 이벤트, GPS가 없어 확인하지 못한 이벤트)
    """
    kept, dropped, unknown = [], [], []
    for event in events:
        t0 = event["timestamp"]
        before = speed[(grid >= t0 - SPEED_CHECK_BEFORE_SEC) & (grid <= t0)]
        after = speed[(grid >= t0) & (grid <= t0 + SPEED_CHECK_AFTER_SEC)]
        coverage = np.isfinite(after).sum() / (SPEED_CHECK_AFTER_SEC * RESAMPLE_HZ)
        before = before[np.isfinite(before)]
        after = after[np.isfinite(after)]
        if len(before) == 0 or len(after) == 0:
            event["speed_check"] = "no_gps"
            unknown.append(event)
            continue
        if kind == "hard_braking":
            change = (np.max(before) - np.min(after)) * 3.6
        else:
            change = (np.max(after) - np.min(before)) * 3.6
        event["speed_change_kmh"] = round(float(change), 1)
        if change >= SPEED_CHECK_KMH:
            event["speed_check"] = "confirmed"
            kept.append(event)
        elif coverage < SPEED_CHECK_COVERAGE:
            event["speed_check"] = "no_gps"
            unknown.append(event)
        else:
            event["speed_check"] = "rejected"
            dropped.append(event)
    return kept, dropped, unknown


def peak_g(pick, values):
    if not np.isfinite(values).any():
        return None
    return round(float(pick(values)) / GRAVITY, 3)


def analyze_sensor(
    input_path: str,
    output_path: str
) -> dict:

    sensor_path = Path(input_path)

    if not sensor_path.is_file():
        raise FileNotFoundError(
            f"센서 CSV 파일을 찾을 수 없습니다: {input_path}"
        )

    columns, info = load_sensor_csv(sensor_path)

    t = columns["t"]
    duration = float(t[-1] - t[0]) if len(t) else 0.0

    if len(t) < MIN_ROWS or duration < MIN_DURATION_SEC:
        raise ValueError(
            f"센서 데이터가 너무 짧습니다. ({duration:.1f}초, "
            f"최소 {MIN_DURATION_SEC}초 필요)"
        )

    hz = RESAMPLE_HZ
    grid = np.arange(t[0], t[-1], 1.0 / hz)

    raw = {
        key: resample(t, columns[key], grid)
        for key in ("ax", "ay", "az", "speed", "heading")
        if key in columns
    }
    raw = {k: v for k, v in raw.items() if v is not None}
    if "speed" in raw:
        raw["speed"] = blank_gaps(t, columns["speed"], grid, raw["speed"])
    elif "speed" in columns:
        # 속도 열은 있는데 GPS가 한 번도 안 잡힌 영상: 확인할 수 없는 상태로 둔다
        raw["speed"] = np.full(len(grid), np.nan)

    warnings = []

    # ---------------------------------------------
    # 앞뒤(longitudinal)·좌우(lateral) 가속도 만들기
    # ---------------------------------------------

    speed = raw.get("speed")
    speed_accel = (
        longitudinal_from_speed(speed, hz) if speed is not None else None
    )

    ax = raw.get("ax")
    ay = raw.get("ay")
    az = raw.get("az")

    unit = None
    axis_note = None

    if ax is not None or ay is not None:

        unit = detect_g_unit(ax, ay, az)
        factor = GRAVITY if unit == "g" else 1.0

        ax = ax * factor if ax is not None else None
        ay = ay * factor if ay is not None else None

        baseline_window = max(3, int(BASELINE_SEC * hz) | 1)
        smooth_window = max(1, int(SMOOTH_SEC * hz))

        # 중력·거치 기울기(느린 성분)를 빼고 잡음을 줄인다
        if ax is not None:
            ax = moving_average(
                ax - moving_median(ax, baseline_window), smooth_window
            )
        if ay is not None:
            ay = moving_average(
                ay - moving_median(ay, baseline_window), smooth_window
            )

        # 블랙박스 변환기는 축을 이미 맞춰 준다. 회전하며 감속하는 짧은 영상에서
        # 자동 맞춤이 앞뒤와 좌우를 바꿔 버리므로, 축을 모르는 CSV에만 쓴다.
        if info["source"] == "dashcam":
            axis_note = "fixed_by_adapter"
        else:
            ax, ay, axis_note = align_axes(ax, ay, speed_accel)

    longitudinal = ax
    lateral = ay
    longitudinal_source = "accelerometer"
    lateral_source = "accelerometer"

    if longitudinal is None and speed_accel is not None:
        longitudinal = speed_accel
        longitudinal_source = "gps_speed"

    if lateral is None and speed is not None and "heading" in raw:
        lateral = lateral_from_heading(speed, raw["heading"], hz)
        lateral_source = "gps_heading"

    if longitudinal is None:
        longitudinal_source = None
        warnings.append("앞뒤 가속도를 계산할 수 없어 급가속·급제동을 판단하지 않았습니다.")

    if lateral is None:
        lateral_source = None
        warnings.append("좌우 가속도를 계산할 수 없어 급회전을 판단하지 않았습니다.")

    # ---------------------------------------------
    # 이벤트 찾기
    # ---------------------------------------------

    accel_events, brake_events, corner_events, decel_events = [], [], [], []

    if longitudinal is not None:
        accel_events = find_events(
            grid, longitudinal, HARD_ACCEL_THRESHOLD,
            "hard_acceleration", hz, sign=1,
        )
        brake_events = find_events(
            grid, longitudinal, HARD_BRAKE_THRESHOLD,
            "hard_braking", hz, sign=-1,
        )
        decel_events = [
            e for e in find_events(
                grid, longitudinal, HARD_DECEL_THRESHOLD,
                "hard_deceleration", hz, sign=-1,
            )
            if all(abs(e["timestamp"] - b["timestamp"]) > 1.5 for b in brake_events)
        ]

    rejected_events = []
    unverified_events = []
    if (
        longitudinal_source == "accelerometer"
        and speed is not None
    ):
        accel_events, dropped_a, unknown_a = check_with_speed(
            accel_events, grid, speed, "hard_acceleration")
        brake_events, dropped_b, unknown_b = check_with_speed(
            brake_events, grid, speed, "hard_braking")
        decel_events, dropped_d, unknown_d = check_with_speed(
            decel_events, grid, speed, "hard_braking")
        rejected_events = dropped_a + dropped_b + dropped_d
        unverified_events = sorted(
            unknown_a + unknown_b + unknown_d, key=lambda e: e["timestamp"])
        if unverified_events:
            warnings.append(
                f"GPS가 끊긴 구간의 급가속·급제동 후보 {len(unverified_events)}건은 "
                f"속도로 확인할 수 없어 점수에 넣지 않았습니다."
            )
        if rejected_events:
            warnings.append(
                f"가속도는 기준을 넘었지만 GPS 속도가 거의 바뀌지 않은 "
                f"{len(rejected_events)}건은 노면 충격으로 보고 뺐습니다."
            )

    if lateral is not None:
        left = find_events(
            grid, lateral, HARD_CORNER_THRESHOLD,
            "hard_cornering", hz, sign=1,
        )
        right = find_events(
            grid, lateral, HARD_CORNER_THRESHOLD,
            "hard_cornering", hz, sign=-1,
        )
        corner_events = sorted(left + right, key=lambda e: e["timestamp"])

    risk_events = sorted(
        accel_events + brake_events + decel_events + corner_events,
        key=lambda e: e["timestamp"],
    )

    # 화면 타임라인용 앞뒤 가속도 곡선 (2Hz, 단위 g)
    accel_series = []
    if longitudinal is not None and len(grid):
        step = max(1, int(round(hz / 2)))
        accel_series = [
            [round(float(grid[i]), 2), round(float(longitudinal[i]) / GRAVITY, 3)]
            for i in range(0, len(grid), step)
            if np.isfinite(longitudinal[i])
        ]

    # 화면 타임라인용 GPS 속도 곡선 (1Hz, km/h)과 이동 거리
    #   과속 판단(표준노드링크)을 못 해도 속도는 보여 줄 수 있게 따로 만든다.
    speed_series = []
    distance_km = None
    if speed is not None and len(grid) and np.isfinite(speed).mean() > 0.5:
        speed_series = [
            [round(float(grid[i]), 1), round(float(speed[i]) * 3.6, 1)]
            for i in range(0, len(grid), hz)
            if np.isfinite(speed[i])
        ]
        distance_km = round(float(np.nansum(np.clip(speed, 0, None))) / hz / 1000.0, 3)

    result = {
        "hard_acceleration_count": len(accel_events),
        "hard_braking_count": len(brake_events),
        "hard_cornering_count": len(corner_events),
        "hard_deceleration_count": len(decel_events),
        "risk_events": risk_events,
        "rejected_events": rejected_events,
        "unverified_events": unverified_events,
        "accel_series": accel_series,
        "speed_series": speed_series,
        "distance_km": distance_km,
        "analysis_info": {
            **info,
            "duration_sec": round(duration, 2),
            "resample_hz": hz,
            "accel_unit_detected": unit,
            "axis_alignment": axis_note,
            "longitudinal_source": longitudinal_source,
            "lateral_source": lateral_source,
            "thresholds_g": {
                "hard_acceleration": round(HARD_ACCEL_THRESHOLD / GRAVITY, 2),
                "hard_braking": round(HARD_BRAKE_THRESHOLD / GRAVITY, 2),
                "hard_deceleration": round(HARD_DECEL_THRESHOLD / GRAVITY, 2),
                "hard_cornering": round(HARD_CORNER_THRESHOLD / GRAVITY, 2),
            },
            "max_longitudinal_g": None if longitudinal is None
            else peak_g(np.nanmax, longitudinal),
            "min_longitudinal_g": None if longitudinal is None
            else peak_g(np.nanmin, longitudinal),
            "max_abs_lateral_g": None if lateral is None
            else peak_g(np.nanmax, np.abs(lateral)),
            "warnings": warnings,
        },
    }

    result_path = Path(output_path)
    result_path.parent.mkdir(parents=True, exist_ok=True)

    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    return result
