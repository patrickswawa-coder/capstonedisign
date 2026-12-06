# =========================================================
# RiskZero 영상 분석 모듈
#
# YOLO11n + ByteTrack으로 차량·보행자를 탐지·추적하고,
# OpenCV로 차선을 찾아 아래 3가지 위험 이벤트를 만든다.
#
#   front_vehicle_risk : 전방 차량 접근 위험
#   pedestrian_risk    : 진행 경로 위 보행자 위험
#   lane_departure     : 차선 이탈 위험
#
# 백엔드(main.py)로 넘기는 최종 형식
# {
#   "vehicle_count": int,
#   "pedestrian_count": int,
#   "risk_events": [
#     {"timestamp": float, "event_type": str, "risk_score": float, ...}
#   ]
# }
#
# 모든 판단 기준은 단안 카메라 화면 좌표 기반의 근사치다.
# 실제 거리(m)나 충돌 확률이 아니다.
# =========================================================

from collections import deque
from pathlib import Path
import json
import math
import os
import shutil
import tempfile


# =========================================================
# PyTorch는 반드시 다른 라이브러리(OpenCV 등)보다 먼저 불러온다.
#
# Windows + torch 2.9 이후 버전에서 다른 라이브러리를 먼저 불러오면
# "Error loading c10.dll" (WinError 1114) 오류로 서버가 켜지지 않는
# 문제가 보고되어 있다. 먼저 c10.dll을 직접 올려 두고 torch를 불러온다.
#
# 그래도 실패하면 서버는 켜 두고, 영상 분석을 요청할 때
# 원인과 해결 방법을 오류 메시지로 알려 준다.
# =========================================================

TORCH_IMPORT_ERROR = None

try:
    if os.name == "nt":
        import ctypes
        import importlib.util

        _spec = importlib.util.find_spec("torch")
        if _spec is not None and _spec.submodule_search_locations:
            _torch_lib = Path(list(_spec.submodule_search_locations)[0]) / "lib"
            if _torch_lib.is_dir():
                os.add_dll_directory(str(_torch_lib))
                _c10 = _torch_lib / "c10.dll"
                if _c10.is_file():
                    ctypes.CDLL(str(_c10))

    import torch  # noqa: F401
    from ultralytics import YOLO

except Exception as _error:  # DLL 오류, 설치 누락 등
    TORCH_IMPORT_ERROR = _error
    YOLO = None

import cv2
import numpy as np


# =========================================================
# 기본 설정
# =========================================================

BASE_DIR = Path(__file__).resolve().parent

# 가중치 파일은 backend 폴더에 둔다 (없으면 처음 실행 때 자동으로 받음)
MODEL_NAME = "yolo11n.pt"
MODEL_PATH = BASE_DIR / MODEL_NAME

IMAGE_SIZE = 1280
CONFIDENCE = 0.25

# 영상 앞부분 최대 분석 길이(초)
MAX_SECONDS = 60

# 초당 분석 프레임 수
TRACK_FPS = 5

# COCO 클래스: 0 사람, 1 자전거, 2 승용차, 3 오토바이, 5 버스, 7 트럭
TARGET_CLASSES = [0, 1, 2, 3, 5, 7]
VEHICLE_CLASSES = {2, 3, 5, 7}
PEDESTRIAN_CLASSES = {0}
CYCLE_CLASSES = {1}

# 추적 기록 길이(분석 프레임 수, 5fps 기준 0.8초)
HISTORY_FRAMES = 5

# 매우 작은 탐지 박스 제외 (화면 대비 면적)
MIN_AREA_RATIO = 0.001


# =========================================================
# 1) 전방 차량 접근 위험 기준
# =========================================================

# 충돌 예상 시간(TTC, 초)이 이 값 이하이면 위험
#   TTC = 관찰 시간 / (박스 너비 증가 비율 - 1)
#   앞차 박스가 빨리 커질수록 TTC가 짧다.
VEHICLE_TTC_WARN = 3.0

# TTC를 계산할 때 쓰는 최근 분석 프레임 수 (5fps 기준 3장 = 0.4초)
VEHICLE_TTC_FIT_FRAMES = 3

# TTC가 이 값 이하이면 최고 위험(1.0)
VEHICLE_TTC_CRITICAL = 0.8

# 너무 멀리 있는 차(작은 박스)는 크기 변화가 흔들려서 제외
# (박스 너비 / 화면 너비)
VEHICLE_MIN_WIDTH = 0.14

# 내 차 바로 앞 진행 경로로 보는 화면 가로 범위 (화면 너비 대비)
#   블랙박스가 차 한가운데에 정확히 달려 있지 않아 같은 차로 앞차도
#   화면 중앙에서 꽤 벗어나 찍히므로, 박스 '중심'이 아니라
#   박스가 이 범위와 얼마나 겹치는지로 판단한다.
PATH_X_MIN = 0.35
PATH_X_MAX = 0.65

# 앞차로 볼 최소 겹침 (박스 너비와 경로 폭 중 작은 쪽 대비)
VEHICLE_PATH_OVERLAP = 0.4

# 관찰 구간 동안 박스 중심의 좌우 이동 허용치
#   max(고정값, 박스 너비 × 비율). 가까운 앞차는 박스가 커서 조금만 틀어도
#   중심이 많이 움직이므로 너비에 비례해 허용한다.
#   마주 오는 차·옆 차로 차는 너비보다 훨씬 크게 옆으로 빠져나가므로 제외
VEHICLE_MAX_LATERAL_SHIFT = 0.025
VEHICLE_LATERAL_SHIFT_RATIO = 0.3

# 추적 번호가 바뀌어도(추적 끊김) 같은 차로 이어 붙이는 기준
#   직전 몇 장 안에 사라진 같은 종류 박스와 겹침(IoU)이 이 값 이상
TRACK_STITCH_IOU = 0.3
TRACK_STITCH_MAX_GAP = 3  # 분석 프레임 수


# =========================================================
# 1-2) 측면 접근·끼어들기 위험 기준
#   옆 차로나 교차로에서 다가오는 차가 내 진행 경로로 들어오며
#   빠르게 가까워지는 경우 (앞차 판단에서 빠지는 사고 유형)
# =========================================================

# 박스 높이 증가로 계산한 충돌 예상 시간(초)이 이 값 이하이면 위험
#   옆에서 오는 차는 방향이 돌아가며 너비가 들쭉날쭉해 높이를 쓴다
SIDE_TTC_WARN = 2.0

# 충분히 가까운 차만 (박스 높이 / 화면 높이)
SIDE_MIN_HEIGHT = 0.12

# 관찰 시작 때 경로와의 겹침보다 이만큼 이상 경로 쪽으로 들어와야 함
SIDE_MIN_INWARD = 0.05

# 마지막에 경로와 겹치는 정도 (박스 너비 대비)
SIDE_PATH_OVERLAP = 0.25

SIDE_HISTORY_MIN = 3

# 측면 접근 판단 사용 여부
#   Nexar 개발용 영상 20개로 시험했을 때 사고를 더 잡지 못하고 오탐만 늘어
#   기본은 꺼 둔다. (실험용으로 코드는 남겨 둠)
SIDE_VEHICLE_ENABLED = False

# 도로 위로 보는 박스 아래쪽 위치 범위
VEHICLE_BOTTOM_MIN = 0.55
#   보닛 위치 추정이 약간 높게 잡혀도 바로 앞까지 다가온 차를 놓치지 않도록 1보다 크게
#   (보닛 자체를 차로 잘못 잡은 박스는 is_hood_detection이 따로 거른다)
VEHICLE_BOTTOM_MAX = 1.3


# =========================================================
# 2) 보행자 위험 기준
# =========================================================

# 차량 진행 경로로 보는 화면 가로 범위 (차량보다 조금 넓게)
PED_X_MIN = 0.30
PED_X_MAX = 0.70

# 가까이 있는 사람만 본다 (박스 높이 / 화면 높이)
# 멀리 횡단보도를 건너는 사람은 제외
PED_MIN_HEIGHT = 0.08

# 박스 아래쪽이 이 값보다 아래면 도로 위로 본다
PED_BOTTOM_MIN = 0.55

# 보행자 탐지 신뢰도 하한
PED_MIN_CONFIDENCE = 0.35

# 위험 구역 안에 연속으로 보여야 하는 분석 프레임 수
PED_MIN_FRAMES = 2


# =========================================================
# 3) 차선 이탈 위험 기준
# =========================================================

# 차선을 찾을 화면 영역 (세로 비율)
LANE_ROI_TOP = 0.66
LANE_ROI_BOTTOM = 0.95

# 차선 위치를 읽는 기준 높이
LANE_EVAL_Y = 0.92

# 흰 차선으로 볼 밝기(HLS의 L, 0~255)
#   기본은 LANE_WHITE_MAX 고정.
#   영상 앞부분에서 그 기준으로 차선이 잘 안 잡히면(LANE_FOUND_MIN 미만)
#   도로 밝기 + 여유값(최소~최대 사이)으로 바꿔서 영상 전체에 쓴다.
LANE_WHITE_MARGIN = 60
LANE_WHITE_MIN = 110
LANE_WHITE_MAX = 190

LANE_FOUND_MIN = 0.5

# 차선 기울기 허용 범위 (|dy/dx|)
LANE_MIN_SLOPE = 0.35
LANE_MAX_SLOPE = 3.0

# 차로 폭으로 인정할 범위 (화면 너비 대비)
LANE_MIN_WIDTH = 0.25
LANE_MAX_WIDTH = 1.10

# 한 프레임의 차선 위치가 주변 프레임 중앙값에서
# 이만큼 넘게 튀면 잘못 잡은 선으로 보고 버린다
LANE_OUTLIER = 0.08

# 차로 폭이 영상 전체 중앙값에서 이 비율 넘게 다르면 버린다
LANE_WIDTH_TOLERANCE = 0.25

# 차선이 평소 위치에서 밀려난 정도(차로 폭의 절반 = 1.0)가
# 이 값을 넘는 상태가 이어지면 이탈 후보
LANE_DEPARTURE_OFFSET = 0.50

# 차로 폭을 알 수 없을 때 쓰는 기본값 (화면 너비 대비)
LANE_DEFAULT_WIDTH = 0.50

# 끊김 없이 추적된 차선만 쓴다
#   한 분석 프레임 사이 위치 변화가 이 값 이하이면 같은 선으로 이어 봄
LANE_TRACK_STEP = 0.04
#   이어진 구간이 이 프레임 수 이상이어야 판단 (5fps 기준 2초)
LANE_MIN_TRACK_FRAMES = 10
#   구간 시작 몇 프레임의 위치를 '평소 위치'로 삼음
LANE_BASELINE_FRAMES = 5

# 연속으로 벗어나 있어야 하는 분석 프레임 수 (5fps 기준 0.6초)
LANE_MIN_FRAMES = 3

# 같은 이탈을 여러 번 세지 않도록 쉬는 시간(초)
LANE_COOLDOWN_SEC = 3.0


# =========================================================
# 4) 카메라 시야(보닛) 자동 보정
#
# 위 기준값들은 보닛이 거의 안 보이는 블랙박스 화면을 기준으로 정했다.
# 카메라가 낮게 달려 화면 아래에 보닛이 크게 보이면 차선·거리 판단이
# 보닛 위를 보게 되어 틀어진다.
#
# 영상 앞부분에서 차선 표시가 화면 어디까지 내려와 보이는지 재서
# 그 아래를 보닛(도로가 안 보이는 곳)으로 보고,
# 세로 기준을 "도로가 보이는 맨 아래 = 1.0"으로 바꿔서 판단한다.
# 보닛이 없으면(도로가 화면 끝까지 보이면) 기존 기준을 그대로 쓴다.
# =========================================================

# 보정에 쓰는 영상 앞부분 길이(초)와 뽑아 보는 장면 수
VIEW_CALIB_SECONDS = 20
VIEW_CALIB_SAMPLES = 40

# 차선 조각이 이만큼 이상 모여야 보정 결과를 믿는다
VIEW_MIN_LINES = 20

# 도로가 보이는 맨 아래가 이 값보다 위면 보닛이 있다고 본다
VIEW_HOOD_THRESHOLD = 0.90

# 보닛이 있다고 봐도 이보다 위로는 올리지 않는다
VIEW_MIN_ROAD_BOTTOM = 0.50

# 화면 아래쪽까지 내려온 차선 조각이 이 비율 이상이면 보닛이 없다고 본다
VIEW_HOOD_MAX_REACH = 0.02

# 보정 때 도로 밝기를 재는 세로 범위 (보닛 위치를 아직 모를 때)
VIEW_LEVEL_ROWS = (0.45, 0.75)

# 직접 지정하고 싶으면 0.5~1.0 사이 값으로 바꾼다 (None이면 자동)
VIEW_ROAD_BOTTOM_OVERRIDE = None


# =========================================================
# 공통 도우미
# =========================================================

def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def box_geometry(bbox, width, height, road_bottom=1.0):
    """
    박스를 화면 비율 값으로 바꾼다.
    bottom은 "도로가 보이는 맨 아래 = 1.0" 기준으로 바꾼 값이다.
    (보닛이 없으면 화면 비율과 같다)
    """

    x1, y1, x2, y2 = bbox

    return {
        "center_x": (x1 + x2) / (2 * width),
        "bottom": (y2 / height) / road_bottom,
        "width": max(0.0, x2 - x1) / width,
        "height": max(0.0, y2 - y1) / height,
        "area": (
            max(0.0, x2 - x1) * max(0.0, y2 - y1)
        ) / (width * height),
    }


def path_overlap(geometry):
    """박스가 내 진행 경로(PATH_X_MIN~MAX)와 겹치는 가로 길이 (화면 너비 대비)."""

    left = geometry["center_x"] - geometry["width"] / 2
    right = geometry["center_x"] + geometry["width"] / 2
    return max(0.0, min(right, PATH_X_MAX) - max(left, PATH_X_MIN))


def box_iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / union if union > 0 else 0.0


def proximity(object_kind, geometry):
    """
    박스 크기로 가까운 정도를 0~1로 근사한다. (1에 가까울수록 가까움)
    차량은 너비, 사람·자전거는 높이를 쓴다.
    실제 거리(m)가 아니라 화면 크기 기준이다.
    """

    if object_kind == "vehicle":
        value = (geometry["width"] - 0.05) / 0.25
    else:
        value = (geometry["height"] - 0.04) / 0.26

    return round(clamp(value), 3)


def relative_motion(history):
    """최근 기록의 면적 변화로 접근/멀어짐/유지를 판단한다."""

    if len(history) < 2 or history[0]["area"] <= 0:
        return "unknown", 1.0

    growth = history[-1]["area"] / history[0]["area"]

    if growth >= 1.15:
        return "approaching", growth

    if growth <= 0.87:
        return "receding", growth

    return "stable", growth


# =========================================================
# 자기 차량 보닛 오탐 필터
# =========================================================

def is_hood_detection(bbox, width, height, road_bottom=1.0):
    """
    자기 차 보닛을 차량으로 잘못 잡은 박스이거나,
    보닛 위에 비친 다른 차(반사)이면 True.
    """

    x1, y1, x2, y2 = bbox

    box_width = (x2 - x1) / width
    top_ratio = y1 / height
    bottom_ratio = y2 / height
    center_x = (x1 + x2) / (2 * width)
    center_y = (y1 + y2) / (2 * height)

    # 보닛이 보이는 영상: 박스 중심이 보닛 영역 안이면 반사·보닛
    if road_bottom < 1.0 and center_y > road_bottom:
        return True

    return (
        box_width >= 0.40
        and top_ratio >= 0.60 * road_bottom
        and bottom_ratio >= 0.97 * road_bottom
        and 0.35 <= center_x <= 0.65
    )


# =========================================================
# 1) 전방 차량 접근 판정
# =========================================================

def estimate_ttc(history, key="width", frames=None):
    """
    박스 크기 변화로 충돌 예상 시간(TTC, 초)을 구한다.

    거리는 박스 크기에 반비례하므로 1/크기를 '거리 비슷한 값'으로 보고,
    최근 몇 장에 직선을 맞춰 줄어드는 속도를 구한다.
      TTC = 현재 거리 / 줄어드는 속도
    최근 장면만 쓰므로 앞차가 급정거하는 경우(점점 빨리 다가옴)에도 늦지 않는다.
    """

    recent = list(history)[-(frames or VEHICLE_TTC_FIT_FRAMES):]
    if len(recent) < 3:
        return None

    ts = np.array([h["timestamp"] for h in recent])
    sizes = np.array([h[key] for h in recent])
    if np.any(sizes <= 0) or ts[-1] - ts[0] <= 0:
        return None

    fit = np.polyfit(ts - ts[-1], 1.0 / sizes, 1)
    slope, current = float(fit[0]), float(fit[1])
    if slope >= 0 or current <= 0:
        return None

    return current / -slope


def check_front_vehicle(history):

    if len(history) < VEHICLE_TTC_FIT_FRAMES:
        return None

    last = history[-1]
    recent = list(history)[-VEHICLE_TTC_FIT_FRAMES:]
    first = recent[0]

    path_width = PATH_X_MAX - PATH_X_MIN
    if path_overlap(last) < VEHICLE_PATH_OVERLAP * min(last["width"], path_width):
        return None

    if not (
        VEHICLE_BOTTOM_MIN <= last["bottom"] <= VEHICLE_BOTTOM_MAX
    ):
        return None

    if last["width"] < VEHICLE_MIN_WIDTH or first["width"] <= 0:
        return None

    # 같은 차로의 앞차는 옆으로 크게 움직이지 않는다
    if abs(last["center_x"] - first["center_x"]) > max(
        VEHICLE_MAX_LATERAL_SHIFT,
        VEHICLE_LATERAL_SHIFT_RATIO * last["width"],
    ):
        return None

    # 최근 구간 동안 대부분 커지는 추세여야 함 (흔들림 제거)
    increases = sum(
        recent[i]["width"] > recent[i - 1]["width"]
        for i in range(1, len(recent))
    )
    if increases < len(recent) - 2:
        return None

    scale = last["width"] / first["width"]
    if scale <= 1.02:
        return None

    ttc = estimate_ttc(recent)
    if ttc is None or ttc > VEHICLE_TTC_WARN:
        return None

    # TTC 경고 기준 → 0.5, 0.8초 이하 → 1.0
    score = clamp(
        0.5 + 0.5 * (VEHICLE_TTC_WARN - ttc)
        / (VEHICLE_TTC_WARN - VEHICLE_TTC_CRITICAL)
    )

    return {
        "risk_score": round(score, 3),
        "evidence": {
            "time_to_collision_sec": round(ttc, 2),
            "proximity": proximity("vehicle", last),
            "relative_motion": "approaching",
            "bbox_width_growth_ratio": round(scale, 3),
            "observation_sec": round(last["timestamp"] - first["timestamp"], 3),
        },
    }


# =========================================================
# 1-2) 측면 접근·끼어들기 판정
# =========================================================

def check_side_vehicle(history):

    if len(history) < SIDE_HISTORY_MIN:
        return None

    first = history[0]
    last = history[-1]

    if last["height"] < SIDE_MIN_HEIGHT or first["height"] <= 0:
        return None

    if not (VEHICLE_BOTTOM_MIN <= last["bottom"] <= VEHICLE_BOTTOM_MAX):
        return None

    # 경로 쪽으로 들어오고 있어야 함 (이미 정면에 있던 앞차는 앞차 판단이 맡음)
    inward = path_overlap(last) - path_overlap(first)
    if inward < SIDE_MIN_INWARD:
        return None

    if path_overlap(last) < SIDE_PATH_OVERLAP * last["width"]:
        return None

    scale = last["height"] / first["height"]
    elapsed = last["timestamp"] - first["timestamp"]
    if scale <= 1.02 or elapsed <= 0:
        return None

    ttc = elapsed / (scale - 1.0)
    if ttc > SIDE_TTC_WARN:
        return None

    score = clamp(
        0.5 + 0.5 * (SIDE_TTC_WARN - ttc)
        / (SIDE_TTC_WARN - VEHICLE_TTC_CRITICAL)
    )

    return {
        "risk_score": round(score, 3),
        "evidence": {
            "time_to_collision_sec": round(ttc, 2),
            "proximity": proximity("vehicle", last),
            "relative_motion": "cutting_in",
            "path_overlap_gain": round(inward, 3),
            "bbox_height_growth_ratio": round(scale, 3),
            "from_side": "left" if first["center_x"] < 0.5 else "right",
            "observation_sec": round(elapsed, 3),
        },
    }


# =========================================================
# 2) 보행자 위험 판정
# =========================================================

def check_pedestrian(history):

    if len(history) < PED_MIN_FRAMES:
        return None

    recent = list(history)[-PED_MIN_FRAMES:]

    # 최근 프레임이 모두 진행 경로 위험 구역 안에 있어야 함
    for h in recent:
        if not (PED_X_MIN <= h["center_x"] <= PED_X_MAX):
            return None
        if h["bottom"] < PED_BOTTOM_MIN:
            return None
        if h["height"] < PED_MIN_HEIGHT:
            return None
        if h["confidence"] < PED_MIN_CONFIDENCE:
            return None

    last = recent[-1]
    near = proximity("person", last)
    motion, growth = relative_motion(history)

    approach_bonus = 0.15 if motion == "approaching" else 0.0

    score = clamp(0.5 + 0.35 * near + approach_bonus)

    return {
        "risk_score": round(score, 3),
        "evidence": {
            "proximity": near,
            "relative_motion": motion,
            "bbox_area_growth_ratio": round(growth, 3),
            "center_x_ratio": round(last["center_x"], 3),
        },
    }


# =========================================================
# 3) 차선 검출 (OpenCV)
# =========================================================

def lane_mask_edges(frame, road_bottom=1.0, white_mode="fixed", level_rows=None):
    """
    흰색·노란색 차선을 강조한 경계선 영상.

    white_mode
      "fixed"    : 흰 차선 밝기 기준 LANE_WHITE_MAX(190) 고정 (기본)
      "adaptive" : 도로 밝기 중앙값 + LANE_WHITE_MARGIN
                   (LANE_WHITE_MIN~LANE_WHITE_MAX 사이)
                   흐린 날·역광·카메라 노출 때문에 차선 페인트가
                   회색빛으로 찍히는 영상에서 쓴다.
    """

    hls = cv2.cvtColor(frame, cv2.COLOR_BGR2HLS)

    white_level = LANE_WHITE_MAX

    if white_mode == "adaptive":
        height = frame.shape[0]
        # 도로 밝기를 잴 세로 범위 (기본: 차선 관심 영역)
        top, bottom = level_rows or (
            LANE_ROI_TOP * road_bottom, LANE_ROI_BOTTOM * road_bottom
        )
        road = hls[int(height * top):int(height * bottom), :, 1]
        road_level = float(np.median(road)) if road.size else 120.0
        white_level = int(clamp(
            road_level + LANE_WHITE_MARGIN, LANE_WHITE_MIN, LANE_WHITE_MAX
        ))

    white = cv2.inRange(
        hls,
        np.array([0, white_level, 0]),
        np.array([180, 255, 255]),
    )

    yellow = cv2.inRange(
        hls,
        np.array([15, 80, 90]),
        np.array([40, 220, 255]),
    )

    mask = cv2.bitwise_or(white, yellow)

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.bitwise_and(gray, gray, mask=mask)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)

    return cv2.Canny(gray, 60, 150)


def detect_lanes(frame, road_bottom=1.0, white_mode="fixed", votes=30):
    """
    한 프레임에서 왼쪽·오른쪽 차선을 찾아
    기준 높이(LANE_EVAL_Y)에서의 x 위치(화면 비율)를 돌려준다.
    못 찾은 쪽은 None.
    road_bottom: 도로가 보이는 맨 아래(화면 비율). 보닛 위쪽만 본다.
    """

    height, width = frame.shape[:2]

    y_top = int(height * LANE_ROI_TOP * road_bottom)
    y_bottom = int(height * LANE_ROI_BOTTOM * road_bottom)

    # 흰색·노란색 차선 강조
    edges = lane_mask_edges(frame, road_bottom, white_mode)

    # 도로 쪽 사다리꼴 관심 영역만 남김
    roi = np.zeros_like(edges)

    polygon = np.array([[
        (int(width * 0.05), y_bottom),
        (int(width * 0.42), y_top),
        (int(width * 0.58), y_top),
        (int(width * 0.95), y_bottom),
    ]], dtype=np.int32)

    cv2.fillPoly(roi, polygon, 255)
    edges = cv2.bitwise_and(edges, roi)

    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180,
        threshold=votes,
        minLineLength=int(height * 0.04),
        maxLineGap=int(height * 0.06),
    )

    if lines is None:
        return None, None

    eval_y = height * LANE_EVAL_Y * road_bottom
    center = width / 2

    left, right = [], []

    # OpenCV 버전에 따라 (N, 1, 4) 또는 (N, 4)로 나오므로 통일
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = float(x1), float(y1), float(x2), float(y2)

        if x2 == x1:
            continue

        slope = (y2 - y1) / (x2 - x1)

        if not (LANE_MIN_SLOPE <= abs(slope) <= LANE_MAX_SLOPE):
            continue

        # 선을 기준 높이까지 연장한 x 위치
        x_at = x1 + (eval_y - y1) / slope
        length = math.hypot(x2 - x1, y2 - y1)

        # 영상 좌표에서 왼쪽 차선은 기울기 음수, 오른쪽은 양수
        if slope < 0 and x_at < center * 1.15:
            left.append((x_at, length))
        elif slope > 0 and x_at > center * 0.85:
            right.append((x_at, length))

    def weighted(points):
        if not points:
            return None
        total = sum(w for _, w in points)
        return sum(x * w for x, w in points) / total / width

    return weighted(left), weighted(right)


def rolling_median(values, window=5):
    """None을 건너뛰고 앞뒤 window 범위의 중앙값으로 흔들림을 줄인다."""

    half = window // 2
    out = []

    for i in range(len(values)):
        near = [
            v for v in values[max(0, i - half): i + half + 1]
            if v is not None
        ]
        out.append(float(np.median(near)) if len(near) >= 2 else None)

    return out


def remove_outliers(values):
    """주변 프레임 중앙값에서 크게 튀는 값을 None으로 바꾼다."""

    smooth = rolling_median(values, window=7)

    return [
        v if v is not None and m is not None
        and abs(v - m) <= LANE_OUTLIER
        else None
        for v, m in zip(values, smooth)
    ]


def estimate_lane_width(lefts, rights):
    """양쪽 차선이 함께 보인 프레임으로 평소 차로 폭을 추정한다."""

    widths = [
        r - l for l, r in zip(lefts, rights)
        if l is not None and r is not None
        and LANE_MIN_WIDTH <= r - l <= LANE_MAX_WIDTH
    ]

    if len(widths) < 5:
        return LANE_DEFAULT_WIDTH

    return float(np.median(widths))


def tracked_segments(values):
    """
    값이 끊기지 않고 부드럽게 이어지는 구간들을 찾는다.
    잘못 잡은 선(연석, 차 모서리 등)은 들쭉날쭉해서 구간이 짧게 끊긴다.
    """

    segments = []
    current = []

    for i, v in enumerate(values):

        if v is not None and (
            not current
            or abs(v - values[current[-1]]) <= LANE_TRACK_STEP
        ):
            current.append(i)
            continue

        if len(current) >= LANE_MIN_TRACK_FRAMES:
            segments.append(current)

        current = [i] if v is not None else []

    if len(current) >= LANE_MIN_TRACK_FRAMES:
        segments.append(current)

    return segments


def lane_deviations(lane_samples):
    """
    프레임별로 '차가 차로 중앙에서 평소보다 얼마나 치우쳤는지'를 계산한다.
    차로 폭의 절반을 1.0으로 본다.
    양수는 오른쪽으로 치우침, 음수는 왼쪽으로 치우침.

    왼쪽·오른쪽 차선을 따로 추적해서
    각 선이 '평소 위치'에서 밀려난 양을 쓴다.
    (차가 왼쪽으로 가면 화면에서 차선은 오른쪽으로 밀린다)
    """

    lefts = rolling_median(
        remove_outliers([s["left_x"] for s in lane_samples]), window=3
    )
    rights = rolling_median(
        remove_outliers([s["right_x"] for s in lane_samples]), window=3
    )

    lane_width = estimate_lane_width(lefts, rights)
    half = lane_width / 2

    per_side = {"left": [None] * len(lane_samples),
                "right": [None] * len(lane_samples)}

    for side, values in (("left", lefts), ("right", rights)):
        for seg in tracked_segments(values):
            base = float(np.median(
                [values[i] for i in seg[:LANE_BASELINE_FRAMES]]
            ))
            for i in seg:
                # 선이 오른쪽으로 밀림(+) → 차는 왼쪽으로 치우침(-)
                per_side[side][i] = -(values[i] - base) / half

    deviations = []

    for l, r in zip(per_side["left"], per_side["right"]):

        if l is not None and r is not None:
            # 차가 실제로 치우치면 양쪽 선이 같은 방향으로 함께 밀린다.
            # 한쪽만 밀리면(합류·분기 차로, 차로 폭 변화) 차의 이동이 아니므로
            # 둘 중 작게 움직인 쪽을 쓴다. 방향이 서로 반대면 0으로 본다.
            if (l > 0) != (r > 0):
                deviations.append(0.0)
            else:
                deviations.append(l if abs(l) < abs(r) else r)
        # 한쪽 선만 보이면 그 선이 차 쪽(화면 가운데)으로 다가올 때만 센다.
        # 실제 이탈은 넘어가려는 선이 다가오고,
        # 분기·합류 차로는 선이 바깥으로 멀어진다.
        #   왼쪽 선이 다가옴 = 오른쪽으로 밀림 → 값이 음수
        #   오른쪽 선이 다가옴 = 왼쪽으로 밀림 → 값이 양수
        elif l is not None:
            deviations.append(l if l < 0 else 0.0)
        elif r is not None:
            deviations.append(r if r > 0 else 0.0)
        else:
            deviations.append(None)

    return deviations, lane_width


def find_lane_departures(lane_samples):
    """프레임별 치우침이 일정 시간 이어지면 차선 이탈 이벤트를 만든다."""

    deviations, lane_width = lane_deviations(lane_samples)

    for sample, dev in zip(lane_samples, deviations):
        sample["offset"] = dev

    events = []
    streak = []
    last_event_time = -1e9

    for sample, dev in zip(lane_samples, deviations):

        if dev is None or abs(dev) < LANE_DEPARTURE_OFFSET:
            streak = []
            continue

        # 같은 방향으로 이어질 때만 연속으로 본다
        if streak and (streak[-1]["deviation"] > 0) != (dev > 0):
            streak = []

        streak.append({
            "timestamp": sample["timestamp"],
            "deviation": dev,
        })

        if (
            len(streak) >= LANE_MIN_FRAMES
            and streak[0]["timestamp"] - last_event_time
            >= LANE_COOLDOWN_SEC
        ):
            peak = max(abs(p["deviation"]) for p in streak)

            events.append({
                "timestamp": streak[0]["timestamp"],
                "event_type": "lane_departure",
                "risk_score": round(
                    clamp(
                        0.5 + 0.5 * (peak - LANE_DEPARTURE_OFFSET)
                        / (1.0 - LANE_DEPARTURE_OFFSET)
                    ),
                    3,
                ),
                "score_type": "lane_shift_heuristic",
                "evidence": {
                    "direction": "right" if dev > 0 else "left",
                    "max_shift_ratio": round(peak, 3),
                    "estimated_lane_width_ratio": round(lane_width, 3),
                },
            })

            last_event_time = streak[0]["timestamp"]
            streak = []

    valid = [d for d in deviations if d is not None]
    coverage = len(valid) / len(deviations) if deviations else 0.0

    return events, round(coverage, 3)


# =========================================================
# 실행 환경 점검
# =========================================================

def check_ai_environment():
    """PyTorch·YOLO를 불러오지 못했으면 원인과 해결 방법을 알려 준다."""

    if TORCH_IMPORT_ERROR is None:
        return

    raise RuntimeError(
        "PyTorch(YOLO)를 불러오지 못해 영상 분석을 할 수 없습니다: "
        f"{TORCH_IMPORT_ERROR}\n"
        "해결 방법: 1) 가상환경에서 python -c \"import torch\" 로 단독 실행이 되는지 확인, "
        "2) Microsoft Visual C++ 재배포 패키지(x64) 최신 버전 설치, "
        "3) 안 되면 torch를 다시 설치 "
        "(python -m pip install --force-reinstall torch torchvision "
        "--index-url https://download.pytorch.org/whl/cu128)"
    ) from TORCH_IMPORT_ERROR


def check_tracker_dependency():
    """
    ByteTrack 추적에는 lap 패키지(lap.lapjv)가 필요하다.

    lap이 없거나, Windows 스마트 앱 컨트롤 같은 애플리케이션 제어 정책이
    lap의 DLL을 차단해 불러오지 못하면, 같은 기능을 numpy로 만든
    lap_fallback 모듈을 'lap' 이름으로 등록해서 추적이 그대로 되게 한다.
    (ultralytics가 분석 도중 lap 자동 설치를 시도하다 실패하는 것도 막는다)
    """

    import sys

    try:
        import lap

        assert lap.__version__
        return "lap_fallback" if lap.__name__ == "lap_fallback" else "lap"
    except Exception as error:
        import lap_fallback

        sys.modules["lap"] = lap_fallback
        print(
            "[ai_analyzer] lap 패키지를 쓸 수 없어 numpy 대체 모듈로 추적합니다. "
            f"(원인: {type(error).__name__}: {str(error)[:120]})"
        )
        return "lap_fallback"


def load_model():
    """backend 폴더의 가중치를 쓰고, 없으면 그 위치로 내려받는다."""

    if MODEL_PATH.is_file():
        return YOLO(str(MODEL_PATH))

    model = YOLO(MODEL_NAME)

    # 현재 폴더에 내려받아졌으면 다음부터 쓰도록 backend로 옮겨 둔다
    downloaded = Path(MODEL_NAME)
    try:
        if downloaded.is_file() and downloaded.resolve() != MODEL_PATH:
            shutil.copy2(downloaded, MODEL_PATH)
    except OSError:
        pass

    return model


def open_video(video_path):
    """
    영상을 연다.
    Windows에서 OpenCV는 경로에 한글이 있으면 파일을 못 여는 경우가 있어
    실패하면 짧은 경로(8.3)나 영문 경로 임시 복사본으로 다시 연다.
    돌려주는 값: (VideoCapture, 실제로 연 경로, 지워야 할 임시 파일 경로 또는 None)
    """

    cap = cv2.VideoCapture(str(video_path))

    if cap.isOpened():
        return cap, str(video_path), None

    cap.release()

    if os.name == "nt":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(1024)
            length = ctypes.windll.kernel32.GetShortPathNameW(
                str(video_path), buffer, len(buffer)
            )
            if 0 < length < len(buffer) and buffer.value.isascii():
                cap = cv2.VideoCapture(buffer.value)
                if cap.isOpened():
                    return cap, buffer.value, None
                cap.release()
        except (OSError, AttributeError):
            pass

    if str(video_path).isascii():
        raise RuntimeError(
            "영상 파일을 열 수 없습니다. 손상되었거나 지원하지 않는 코덱일 수 있습니다."
        )

    # 영문 경로에 임시 복사본을 만들어 연다
    temp_root = Path(tempfile.gettempdir())
    if not str(temp_root).isascii():
        temp_root = Path(Path(video_path).anchor or "/") / "riskzero_tmp"

    try:
        temp_root.mkdir(parents=True, exist_ok=True)
        temp_path = temp_root / f"video_{os.getpid()}_{id(video_path)}{Path(video_path).suffix}"
        shutil.copy2(video_path, temp_path)
    except OSError as error:
        raise RuntimeError(
            "영상 파일을 열 수 없습니다. 프로젝트 폴더를 영문 경로"
            "(예: C:\\dev\\capstonedisign)로 옮겨 다시 시도해 주세요."
        ) from error

    cap = cv2.VideoCapture(str(temp_path))

    if not cap.isOpened():
        cap.release()
        temp_path.unlink(missing_ok=True)
        raise RuntimeError(
            "영상 파일을 열 수 없습니다. 손상되었거나 지원하지 않는 코덱일 수 있습니다."
        )

    return cap, str(temp_path), temp_path


# =========================================================
# 카메라 시야(보닛) 추정
# =========================================================

def estimate_view(cap, fps, total_frames):
    """
    카메라 시야 보정 전체.
    1) 도로가 보이는 맨 아래(보닛) 추정
    2) 그 결과로 차선을 찾아 보고, 흰 차선 밝기 기준(고정/자동)을 정한다
    """

    info, small_frames = estimate_road_bottom(cap, fps, total_frames)

    # 줄인 장면에서는 선의 픽셀 수가 줄어드므로 직선 인정 기준도 같은 비율로 낮춘다
    frame_width = cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640
    small_votes = max(10, int(round(30 * 640 / frame_width)))

    info["white_mode"] = "fixed"
    info["lane_found_fixed"] = None
    info["lane_found_adaptive"] = None

    if not small_frames:
        return info

    def found_rate(mode):
        hits = 0
        for frame in small_frames:
            left, right = detect_lanes(
                frame, info["road_bottom"], mode, small_votes
            )
            if left is not None or right is not None:
                hits += 1
        return hits / len(small_frames)

    fixed = found_rate("fixed")
    info["lane_found_fixed"] = round(fixed, 3)

    if fixed < LANE_FOUND_MIN:
        adaptive = found_rate("adaptive")
        info["lane_found_adaptive"] = round(adaptive, 3)
        if adaptive >= fixed + 0.2:
            info["white_mode"] = "adaptive"

    return info


def estimate_road_bottom(cap, fps, total_frames):
    """
    영상 앞부분에서 차선 표시가 화면 어디까지 내려와 보이는지 재서
    도로가 보이는 맨 아래 위치(화면 비율)를 추정한다.

    1. 장면마다 차선 후보 선분을 찾는다 (왼쪽 차선과 오른쪽 차선)
    2. 왼쪽·오른쪽 선분이 만나는 점들의 중앙값 = 소실점
    3. 소실점을 지나는 선분들만 차선으로 보고,
       그 선분들이 내려온 가장 아래 위치(상위 5%)를 도로 끝으로 본다
       (보닛에 가려진 아래로는 차선이 보이지 않으므로)

    결과를 못 믿을 만하면 1.0(보정 안 함)을 돌려준다.
    """

    info = {
        "road_bottom": 1.0,
        "hood_detected": False,
        "method": "default",
        "lines_used": 0,
    }

    if VIEW_ROAD_BOTTOM_OVERRIDE is not None:
        value = clamp(float(VIEW_ROAD_BOTTOM_OVERRIDE), VIEW_MIN_ROAD_BOTTOM, 1.0)
        info.update(
            road_bottom=round(value, 3),
            hood_detected=value < VIEW_HOOD_THRESHOLD,
            method="manual",
        )
        if not info["hood_detected"]:
            info["road_bottom"] = 1.0
        return info, []

    last_frame = (
        total_frames - 1 if total_frames > 0 else int(VIEW_CALIB_SECONDS * fps)
    )
    end_frame = min(last_frame, int(VIEW_CALIB_SECONDS * fps))
    if end_frame <= 0:
        return info, []

    wanted = set(
        np.linspace(0, end_frame, VIEW_CALIB_SAMPLES).astype(int).tolist()
    )

    # 흰 차선 밝기 기준별로 차선 조각을 모은다
    #   fixed    : 기본 기준(밝기 190)
    #   adaptive : 도로 밝기에 맞춘 기준 (안개·흐린 날처럼 차선이 흐린 영상용)
    collected = {
        "fixed": {"segments": [], "crossings": []},
        "adaptive": {"segments": [], "crossings": []},
    }
    small_frames = []

    def collect(frame, mode):
        height, width = frame.shape[:2]

        edges = lane_mask_edges(
            frame, white_mode=mode, level_rows=VIEW_LEVEL_ROWS
        )
        edges[: int(height * 0.25)] = 0  # 하늘·건물 위쪽은 제외

        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=30,
            minLineLength=int(height * 0.04),
            maxLineGap=int(height * 0.06),
        )
        if lines is None:
            return

        left, right = [], []
        for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4).astype(float):
            if x1 == x2:
                continue
            # 화면 비율 좌표에서의 기울기
            slope = ((y2 - y1) / height) / ((x2 - x1) / width)
            if not (LANE_MIN_SLOPE <= abs(slope) <= LANE_MAX_SLOPE):
                continue
            mid_x = (x1 + x2) / (2 * width)
            seg = (
                x1 / width, y1 / height,
                x2 / width, y2 / height,
                slope,
            )
            if slope < 0 and mid_x < 0.55:
                left.append(seg)
            elif slope > 0 and mid_x > 0.45:
                right.append(seg)

        bucket = collected[mode]
        bucket["segments"].extend(left + right)

        for a in left[:5]:
            for b in right[:5]:
                x = (b[1] - a[1] + a[4] * a[0] - b[4] * b[0]) / (a[4] - b[4])
                y = a[1] + a[4] * (x - a[0])
                if 0.1 < x < 0.9 and 0.1 < y < 0.85:
                    bucket["crossings"].append((x, y))

    for frame_index in range(end_frame + 1):
        ok = cap.grab()
        if not ok:
            break
        if frame_index not in wanted:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            continue

        height, width = frame.shape[:2]

        # 차선 밝기 기준을 정할 때 다시 쓰도록 작게 줄여 보관
        small_frames.append(cv2.resize(frame, (640, int(640 * height / width))))

        collect(frame, "fixed")
        collect(frame, "adaptive")

    # 기본 기준으로 충분히 모였으면 그것을, 아니면 도로 밝기 기준 결과를 쓴다
    mode = "fixed"
    if len(collected["fixed"]["crossings"]) < 5 or (
        len(collected["fixed"]["segments"]) < VIEW_MIN_LINES * 3
        and len(collected["adaptive"]["segments"])
        > len(collected["fixed"]["segments"]) * 2
    ):
        mode = "adaptive"
    info["calib_white_mode"] = mode
    segments = collected[mode]["segments"]
    crossings = collected[mode]["crossings"]

    if len(crossings) < 5:
        return info, small_frames

    vanish_x, vanish_y = np.median(np.array(crossings), axis=0)

    lowest = []
    for x1, y1, x2, y2, slope in segments:
        # 소실점 높이까지 연장했을 때 소실점 근처를 지나는 선분만 차선으로 봄
        x_at = x1 + (vanish_y - y1) / slope
        if abs(x_at - vanish_x) >= 0.08:
            continue
        # 화면 맨 아래까지 연장했을 때 화면 안에 들어오는 선분만 씀
        # (옆으로 화면 밖에 나가는 선은 보닛이 없어도 아래까지 안 보이므로)
        x_bottom = x1 + (1.0 - y1) / slope
        if 0.03 < x_bottom < 0.97:
            lowest.append(max(y1, y2))

    info["lines_used"] = len(lowest)
    if len(lowest) < VIEW_MIN_LINES:
        return info, small_frames

    lowest = np.array(lowest)
    road_bottom = float(np.percentile(lowest, 95))
    # 화면 아래쪽(보닛이 있다면 가려질 곳)까지 내려온 차선 조각의 비율
    reach_bottom = float((lowest > VIEW_HOOD_THRESHOLD).mean())

    info["method"] = "lane_extent"
    info["reach_bottom_ratio"] = round(reach_bottom, 3)

    # 아래쪽까지 내려온 차선이 거의 없을 때만 보닛으로 판단
    # (보닛이 없으면 일부 차선이라도 화면 끝까지 보인다)
    if (
        road_bottom < VIEW_HOOD_THRESHOLD
        and reach_bottom < VIEW_HOOD_MAX_REACH
    ):
        info["road_bottom"] = round(
            clamp(road_bottom, VIEW_MIN_ROAD_BOTTOM, 1.0), 3
        )
        info["hood_detected"] = True

    return info, small_frames


def estimate_view_separately(source, fps, total_frames):
    """
    시야 보정은 같은 영상을 따로 하나 더 열어서 한다.

    분석용 영상을 보정에 쓰고 cap.set(CAP_PROP_POS_FRAMES, 0)으로 되돌리면,
    일부 블랙박스 영상(뷰게라 2560x1440 등)에서는 위치가 0이라고 보고하면서
    실제로는 600여 프레임 뒤부터 읽혀 이벤트 시각이 20초 넘게 당겨지고
    영상 뒷부분은 분석되지 않았다. 되감기 대신 따로 열면 이 문제가 없다.
    """

    calib = cv2.VideoCapture(source)

    try:
        if not calib.isOpened():
            return {
                "road_bottom": 1.0,
                "hood_detected": False,
                "method": "default",
                "lines_used": 0,
                "white_mode": "fixed",
            }
        return estimate_view(calib, fps, total_frames)
    finally:
        calib.release()


# =========================================================
# FastAPI에서 호출하는 영상 분석 함수
# =========================================================

def analyze_video(
    input_path: str,
    output_path: str
) -> dict:

    video_path = Path(input_path)

    if not video_path.is_file():
        raise FileNotFoundError(
            f"영상 파일이 없습니다: {input_path}"
        )

    print("[AI] 분석 시작:", video_path.name)

    # 영상마다 새 모델 → 추적 ID가 영상 사이에 섞이지 않음
    check_ai_environment()
    assignment_backend = check_tracker_dependency()
    model = load_model()

    cap, source, temp_copy = open_video(video_path)

    timeline = []
    object_events = []
    lane_samples = []

    vehicle_ids = set()
    pedestrian_ids = set()

    track_histories = {}
    # 추적 번호가 바뀐 같은 차를 이어 붙이기 위한 기록
    #   last_seen[track_id] = (분석 프레임 번호, bbox, 종류)
    #   alias[새 번호] = 처음 번호 (이벤트를 한 대상에 한 번만 만들기 위해)
    last_seen = {}
    alias = {}
    sample_index = -1
    # (event_type, track_id) → 이벤트
    # 같은 대상은 이벤트를 한 번만 만들고, 위험이 더 커지면 점수만 갱신
    reported = {}

    max_visible_vehicles = 0
    max_visible_pedestrians = 0

    try:
        fps = cap.get(cv2.CAP_PROP_FPS)

        # 일부 블랙박스 파일은 FPS를 0이나 1000처럼 잘못 기록한다
        if not math.isfinite(fps) or fps <= 1 or fps > 240:
            fps = 30.0

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        if (
            not math.isfinite(fps)
            or fps <= 0
            or width <= 0
            or height <= 0
        ):
            raise RuntimeError("영상 정보가 올바르지 않습니다.")

        frame_step = max(1, round(fps / TRACK_FPS))
        max_frames = math.ceil(MAX_SECONDS * fps)

        if total_frames > 0:
            max_frames = min(max_frames, total_frames)

        sample_gap = frame_step / fps

        print(f"[AI] FPS: {fps:.2f} / 분석 간격: {frame_step}프레임")

        # 카메라 시야 보정 (보닛이 보이면 그 위쪽 도로만 기준으로)
        view_info = estimate_view_separately(source, fps, total_frames)
        road_bottom = view_info["road_bottom"]
        white_mode = view_info["white_mode"]

        print(
            "[AI] 시야 보정:",
            f"보닛 {'있음' if view_info['hood_detected'] else '없음'}",
            f"/ 도로 아래끝 {road_bottom:.2f}",
            f"/ 차선 조각 {view_info['lines_used']}개",
            f"/ 차선 밝기 기준 {'자동' if white_mode == 'adaptive' else '고정'}",
        )

        for frame_index in range(max_frames):

            ret, frame = cap.read()

            if not ret:
                break

            if frame_index % frame_step != 0:
                continue

            timestamp = round(frame_index / fps, 3)
            sample_index += 1
            seen_now = set()

            # -------------------------------------------
            # 차선
            # -------------------------------------------

            left_x, right_x = detect_lanes(frame, road_bottom, white_mode)

            lane_samples.append({
                "timestamp": timestamp,
                "left_x": left_x,
                "right_x": right_x,
            })

            # -------------------------------------------
            # 객체 탐지·추적
            # -------------------------------------------

            result = model.track(
                source=frame,
                persist=True,
                tracker="bytetrack.yaml",
                imgsz=IMAGE_SIZE,
                conf=CONFIDENCE,
                classes=TARGET_CLASSES,
                verbose=False,
            )[0]

            detections = []
            vehicle_count = 0
            pedestrian_count = 0
            excluded_hood = 0

            for box in result.boxes:

                class_id = int(box.cls.item())
                confidence = float(box.conf.item())
                bbox = [float(v) for v in box.xyxy[0].tolist()]
                track_id = (
                    int(box.id.item())
                    if box.id is not None
                    else None
                )

                # 보닛에 비친 사람·차(반사)는 제외
                if (
                    road_bottom < 1.0
                    and (bbox[1] + bbox[3]) / (2 * height) > road_bottom
                ):
                    excluded_hood += 1
                    continue

                if class_id in VEHICLE_CLASSES:
                    if is_hood_detection(bbox, width, height, road_bottom):
                        excluded_hood += 1
                        continue
                    vehicle_count += 1
                    if track_id is not None:
                        vehicle_ids.add(track_id)

                elif class_id in PEDESTRIAN_CLASSES:
                    pedestrian_count += 1
                    if track_id is not None:
                        pedestrian_ids.add(track_id)

                geometry = box_geometry(bbox, width, height, road_bottom)
                motion = "unknown"

                # ---------------------------------------
                # 추적 기록 갱신
                # ---------------------------------------

                if track_id is not None:

                    kind = (
                        "vehicle" if class_id in VEHICLE_CLASSES else "person"
                    )

                    # 처음 보는 번호면, 직전에 사라진 같은 종류 박스와 많이 겹치는지 확인해
                    # 같은 대상이면 기록을 이어 받는다 (추적 번호 바뀜 대응)
                    if track_id not in track_histories:
                        best, best_iou = None, TRACK_STITCH_IOU
                        for old_id, (old_idx, old_box, old_kind) in last_seen.items():
                            if (
                                old_kind != kind
                                or old_id in seen_now
                                or not 0 < sample_index - old_idx <= TRACK_STITCH_MAX_GAP
                            ):
                                continue
                            iou = box_iou(bbox, old_box)
                            if iou >= best_iou:
                                best, best_iou = old_id, iou
                        if best is not None:
                            track_histories[track_id] = deque(
                                track_histories.get(best, []),
                                maxlen=HISTORY_FRAMES,
                            )
                            alias[track_id] = alias.get(best, best)
                            last_seen.pop(best, None)

                    history = track_histories.setdefault(
                        track_id, deque(maxlen=HISTORY_FRAMES)
                    )
                    last_seen[track_id] = (sample_index, bbox, kind)
                    seen_now.add(track_id)

                    # 추적이 끊겼다가 다시 나오면 기록 초기화
                    if history and (
                        timestamp - history[-1]["timestamp"]
                        > sample_gap * (TRACK_STITCH_MAX_GAP + 0.6)
                    ):
                        history.clear()

                    history.append({
                        "timestamp": timestamp,
                        "confidence": confidence,
                        **geometry,
                    })

                    motion, _ = relative_motion(history)

                    # -----------------------------------
                    # 위험 이벤트 판정
                    # -----------------------------------

                    candidate = None
                    event_type = None

                    if class_id in VEHICLE_CLASSES:
                        event_type = "front_vehicle_risk"
                        candidate = check_front_vehicle(history)
                        if candidate is None and SIDE_VEHICLE_ENABLED:
                            side = check_side_vehicle(history)
                            if side is not None:
                                event_type = "side_vehicle_risk"
                                candidate = side

                    elif class_id in PEDESTRIAN_CLASSES | CYCLE_CLASSES:
                        event_type = "pedestrian_risk"
                        candidate = check_pedestrian(history)

                    key = (event_type, alias.get(track_id, track_id))

                    if candidate is not None and key in reported:

                        event = reported[key]

                        if candidate["risk_score"] > event["risk_score"]:
                            event["risk_score"] = candidate["risk_score"]
                            event["evidence"] = candidate["evidence"]
                            event["peak_timestamp"] = timestamp

                    elif candidate is not None:

                        event = {
                            "timestamp": timestamp,
                            "event_type": event_type,
                            "risk_score": candidate["risk_score"],
                            "track_id": track_id,
                            "object_type": model.names[class_id],
                            "score_type": (
                                "ttc_heuristic"
                                if event_type == "front_vehicle_risk"
                                else "proximity_heuristic"
                            ),
                            "evidence": candidate["evidence"],
                        }

                        object_events.append(event)
                        reported[key] = event

                        print("[AI] 위험 이벤트:", event)

                detections.append({
                    "track_id": track_id,
                    "object_type": model.names[class_id],
                    "confidence": round(confidence, 4),
                    "bbox": [round(v, 2) for v in bbox],
                    "proximity": proximity(
                        "vehicle" if class_id in VEHICLE_CLASSES
                        else "person",
                        geometry,
                    ),
                    "relative_motion": motion,
                })

            max_visible_vehicles = max(
                max_visible_vehicles, vehicle_count
            )
            max_visible_pedestrians = max(
                max_visible_pedestrians, pedestrian_count
            )

            timeline.append({
                "timestamp": timestamp,
                "vehicle_count": vehicle_count,
                "pedestrian_count": pedestrian_count,
                "excluded_hood_candidates": excluded_hood,
                "lane": {
                    "left_x": None if left_x is None
                    else round(left_x, 3),
                    "right_x": None if right_x is None
                    else round(right_x, 3),
                },
                "detections": detections,
            })

        if not timeline:
            raise RuntimeError("분석 가능한 프레임이 없습니다.")

    finally:
        cap.release()
        if temp_copy is not None:
            try:
                Path(temp_copy).unlink(missing_ok=True)
            except OSError:
                pass

    # 차선 이탈은 영상 전체 차선 기록을 본 뒤 판단
    lane_events, lane_coverage = find_lane_departures(lane_samples)

    # 부드럽게 만든 차선 오프셋을 프레임 기록에 붙임
    for frame_info, sample in zip(timeline, lane_samples):
        offset = sample.get("offset")
        frame_info["lane"]["offset"] = (
            None if offset is None else round(offset, 3)
        )

    risk_events = sorted(
        object_events + lane_events,
        key=lambda e: e["timestamp"],
    )

    event_counts = {}
    for e in risk_events:
        event_counts[e["event_type"]] = (
            event_counts.get(e["event_type"], 0) + 1
        )

    analysis_result = {
        "vehicle_count": len(vehicle_ids),
        "pedestrian_count": len(pedestrian_ids),
        "risk_events": risk_events,
        "analysis_info": {
            "video_name": video_path.name,
            "model": MODEL_NAME,
            "tracker": "ByteTrack",
            "tracker_assignment": assignment_backend,
            "lane_detector": "OpenCV Canny + Hough",
            "analyzed_frames": len(timeline),
            "sampled_fps": round(fps / frame_step, 3),
            "analysis_window_sec": round(
                timeline[-1]["timestamp"], 3
            ),
            "count_method": "unique_track_ids",
            "max_visible_vehicles": max_visible_vehicles,
            "max_visible_pedestrians": max_visible_pedestrians,
            # 차선을 안정적으로 추적해 판단할 수 있었던 프레임 비율
            "lane_tracking_rate": lane_coverage,
            # 카메라 시야 보정 결과 (보닛 감지)
            "view_geometry": view_info,
            "event_counts": event_counts,
            "risk_assessment_method": "experimental_heuristics",
        },
        "frames": timeline,
    }

    # 프레임별 상세까지 포함한 전체 결과는 파일로 저장
    result_path = Path(output_path)
    result_path.parent.mkdir(parents=True, exist_ok=True)

    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(analysis_result, f, ensure_ascii=False, indent=2)

    print(
        f"[AI] 분석 완료: 이벤트 {len(risk_events)}건 {event_counts}"
    )

    # API 응답이 커지지 않도록 프레임별 상세는 빼고 반환
    return {
        key: value
        for key, value in analysis_result.items()
        if key != "frames"
    }
