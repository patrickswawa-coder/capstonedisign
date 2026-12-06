"""
정확도 평가

사람이 영상을 보고 표시한 정답(evaluation/labels/*.json)과 분석 결과를 비교해
이벤트 종류별로 얼마나 맞혔는지(정밀도·재현율·F1)를 계산한다.

  정답 표시 : 웹 화면 오른쪽 위 "정확도 평가" → 영상을 보며 숫자 키로 표시
  평가 실행 : 같은 화면의 "평가 실행" 버튼, 또는
              python evaluation.py [--videos 영상폴더 ...] [--tolerance 2] [--fresh]
  결과      : evaluation/report.md, evaluation/report.json (웹 화면에도 표시)

맞힘 판정
  - 정답과 탐지의 종류가 같고 시각 차이가 tolerance(기본 2초) 안이면 맞힌 것.
  - 정답 하나에는 탐지 하나만 짝짓는다 (시각이 가까운 쌍부터).
  - 과속처럼 길게 이어지는 탐지는 그 구간(앞뒤 tolerance 포함) 안에 정답이 있으면 맞힌 것.
  - "끝까지 봤음"으로 저장한 영상만 평가한다. 빠진 정답이 없어야 오탐(정답 없는 탐지)을 셀 수 있다.
  - G센서·GPS가 없는 영상은 그 종류 평가에서 뺀다 (입력이 없으면 탐지할 수 없으므로).

영상 분석(YOLO)은 느려서 evaluation/cache 에 영상별로 저장해 두고,
영상 파일이나 ai_analyzer.py 가 바뀌었을 때만 다시 돌린다.
G센서 기준값은 금방 다시 계산할 수 있어서 여러 값으로 바꿔 보며 가장 잘 맞는 값을 찾는다.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import math
import os
import re
import sys
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import sensor_analyzer
from adapters import extract_telemetry
from adapters.inavi_v3000k import recorded_at

try:
    from speed_limit import analyze_speed
except ImportError:  # pyshp/pyproj가 없으면 과속은 평가하지 않는다
    analyze_speed = None


BACKEND_DIR = Path(__file__).resolve().parent
EVAL_DIR = BACKEND_DIR.parent / "evaluation"
LABEL_DIR = EVAL_DIR / "labels"
CACHE_DIR = EVAL_DIR / "cache"
REPORT_JSON = EVAL_DIR / "report.json"
REPORT_MD = EVAL_DIR / "report.md"
PROGRESS_JSON = CACHE_DIR / "progress.json"

DEFAULT_TOLERANCE_SEC = 2.0
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
VIDEO_NAME = re.compile(r"^[^\\/:*?\"<>|]{1,200}\.(mp4|mov|avi|mkv)$", re.IGNORECASE)
GRAVITY = 9.80665

# 정답 종류 (웹 화면의 버튼도 이 목록을 그대로 쓴다)
#   source: video = 영상만 있으면 평가, sensor = G센서 필요, gps = GPS와 도로망 필요
CATEGORIES = [
    {
        "key": "front_vehicle",
        "label": "앞차 급접근",
        "source": "video",
        "types": ["front_vehicle_risk"],
        "hint": "앞차와 거리가 빠르게 줄어 몇 초 안에 부딪힐 수 있던 순간",
    },
    {
        "key": "pedestrian",
        "label": "보행자 근접",
        "source": "video",
        "types": ["pedestrian_risk"],
        "hint": "진행 방향 가까이에 보행자가 있던 순간",
    },
    {
        "key": "lane_departure",
        "label": "차선 이탈",
        "source": "video",
        "types": ["lane_departure"],
        "hint": "바퀴가 차선을 밟거나 넘어간 순간 (차선 변경 포함)",
    },
    {
        "key": "side_vehicle",
        "label": "측면 접근",
        "source": "video",
        "types": ["side_vehicle_risk"],
        "hint": "옆 차가 내 차로로 바짝 끼어든 순간",
    },
    {
        "key": "braking",
        "label": "급제동·급감속",
        "source": "sensor",
        "types": ["hard_braking", "hard_deceleration"],
        "hint": "몸이 앞으로 쏠릴 만큼 세게 브레이크를 밟은 순간",
    },
    {
        "key": "acceleration",
        "label": "급가속",
        "source": "sensor",
        "types": ["hard_acceleration"],
        "hint": "몸이 뒤로 젖혀질 만큼 세게 가속한 순간",
    },
    {
        "key": "cornering",
        "label": "급회전",
        "source": "sensor",
        "types": ["hard_cornering"],
        "hint": "몸이 옆으로 쏠릴 만큼 급하게 돈 순간",
    },
    {
        "key": "overspeed",
        "label": "과속",
        "source": "gps",
        "types": ["overspeed", "long_overspeed"],
        "hint": "제한속도보다 20km/h 넘게 3초 이상 달리기 시작한 순간",
    },
]
CATEGORY_BY_KEY = {c["key"]: c for c in CATEGORIES}
TYPE_TO_CATEGORY = {t: c["key"] for c in CATEGORIES for t in c["types"]}

# G센서 기준값 바꿔 보기 (단위 g)
SWEEP_VALUES = [round(0.10 + 0.025 * i, 3) for i in range(13)]  # 0.10 ~ 0.40
SWEEPS = [
    {"category": "braking", "setting": "HARD_DECEL_THRESHOLD", "label": "급제동·급감속을 잡는 감속 크기"},
    {"category": "acceleration", "setting": "HARD_ACCEL_THRESHOLD", "label": "급가속을 잡는 가속 크기"},
    {"category": "cornering", "setting": "HARD_CORNER_THRESHOLD", "label": "급회전을 잡는 좌우 가속 크기"},
]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# =========================================================
# 정답 파일
# =========================================================

def label_path(video_name: str) -> Path:
    name = str(video_name)
    if Path(name).name != name or ".." in name or not VIDEO_NAME.match(name):
        raise ValueError("영상 파일 이름이 올바르지 않습니다.")
    return LABEL_DIR / f"{name}.json"


def load_label(video_name: str):
    path = label_path(video_name)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_label(video_name: str, data: dict) -> dict:
    path = label_path(video_name)

    events = []
    for item in data.get("events") or []:
        category = item.get("category")
        if category not in CATEGORY_BY_KEY:
            raise ValueError(f"알 수 없는 종류입니다: {category}")
        try:
            moment = float(item.get("time"))
        except (TypeError, ValueError):
            raise ValueError("정답 시각이 숫자가 아닙니다.") from None
        if not math.isfinite(moment) or moment < 0:
            raise ValueError("정답 시각이 올바르지 않습니다.")
        events.append({
            "time": round(moment, 2),
            "category": category,
            "note": str(item.get("note") or "")[:200],
        })
    events.sort(key=lambda e: e["time"])

    duration = data.get("duration_sec")
    label = {
        "video": video_name,
        "duration_sec": round(float(duration), 2) if duration else None,
        "complete": bool(data.get("complete")),
        "events": events,
        "updated_at": now_iso(),
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(label, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    return label


def list_labels() -> list:
    items = []
    for path in sorted(LABEL_DIR.glob("*.json")):
        try:
            label = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items.append({
            "video": label.get("video"),
            "complete": bool(label.get("complete")),
            "count": len(label.get("events") or []),
            "updated_at": label.get("updated_at"),
        })
    return items


def load_report():
    if not REPORT_JSON.exists():
        return None
    return json.loads(REPORT_JSON.read_text(encoding="utf-8"))


def load_progress():
    if not PROGRESS_JSON.exists():
        return None
    try:
        return json.loads(PROGRESS_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_progress(state, step=0, total=0, message=""):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    PROGRESS_JSON.write_text(json.dumps({
        "state": state,
        "step": step,
        "total": total,
        "message": message,
        "updated_at": now_iso(),
    }, ensure_ascii=False), encoding="utf-8")


# =========================================================
# 영상 찾기
# =========================================================

def default_video_roots() -> list:
    env = os.environ.get("RISKZERO_EVAL_VIDEOS")
    if env:
        return [Path(p) for p in env.split(os.pathsep) if p.strip()]
    default = Path.home() / "Desktop" / "블박영상"
    return [default] if default.exists() else []


def index_videos(roots) -> dict:
    found = {}
    for root in roots:
        root = Path(root)
        if root.is_file():
            found.setdefault(root.name.lower(), root)
            continue
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix.lower() in VIDEO_EXTENSIONS and path.is_file():
                found.setdefault(path.name.lower(), path)
    return found


# =========================================================
# 영상 하나 분석 (영상 AI 결과는 저장해 두고 다시 씀)
# =========================================================

def file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:12]


def video_duration(path: Path) -> float:
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        cap.release()
        return frames / fps if fps else 0.0
    except Exception:
        return 0.0


def read_csv_overview(csv_path: Path) -> dict:
    """첫 기록 시각과 GPS·G센서가 들어 있는지."""
    first, gps, accel = None, 0, 0
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if first is None and row.get("timestamp"):
                first = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            gps += bool(row.get("latitude") and row.get("longitude"))
            accel += bool(row.get("accel_x"))
    return {"first": first, "gps_rows": gps, "accel_rows": accel}


def analyze_clip(video: Path, fresh=False, log=print) -> dict:
    work = CACHE_DIR / video.name
    work.mkdir(parents=True, exist_ok=True)

    stat = video.stat()
    key = {
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "ai_analyzer": file_hash(BACKEND_DIR / "ai_analyzer.py"),
    }
    video_json, key_json = work / "video.json", work / "video_key.json"
    cached = (
        not fresh
        and video_json.exists()
        and key_json.exists()
        and json.loads(key_json.read_text(encoding="utf-8")) == key
    )
    if cached:
        video_result = json.loads(video_json.read_text(encoding="utf-8"))
    else:
        log(f"영상 AI 분석: {video.name}")
        from ai_analyzer import analyze_video  # YOLO는 필요할 때만 불러온다
        video_result = analyze_video(str(video), str(video_json))
        key_json.write_text(json.dumps(key), encoding="utf-8")

    # 영상 안의 GPS·G센서 (서버와 같은 변환기)
    start = recorded_at(video)
    csv_path = work / "telemetry.csv"
    source = extract_telemetry(video, csv_path, start=start)
    overview = read_csv_overview(csv_path) if source else {"first": None, "gps_rows": 0, "accel_rows": 0}

    # 센서 시각(첫 기록부터 초) + offset = 영상 시각
    # 뷰게라는 첫 기록이 곧 영상 시작, 아이나비는 파일 이름 시각이 영상 시작
    offset = 0.0
    if source and source != "vugera_vg_eyeq" and start is not None and overview["first"] is not None:
        offset = (overview["first"] - start).total_seconds()

    info = video_result.get("analysis_info") or {}
    duration = video_duration(video) or float(info.get("analysis_window_sec") or 0)

    return {
        "video": video.name,
        "path": str(video),
        "duration": round(duration, 2),
        "video_window": round(float(info.get("analysis_window_sec") or duration), 2),
        "telemetry": source,
        "csv": str(csv_path) if source else None,
        "has_gps": overview["gps_rows"] >= 2,
        "has_accel": overview["accel_rows"] >= sensor_analyzer.MIN_ROWS,
        "offset": round(offset, 3),
        "video_events": [
            {"time": round(e["timestamp"], 2), "type": e["event_type"], "score": e.get("risk_score")}
            for e in video_result.get("risk_events", [])
        ],
    }


@contextlib.contextmanager
def sensor_settings(overrides):
    """sensor_analyzer 기준값을 잠깐 바꾼다 (평가는 따로 실행되는 프로세스라 서버에 영향 없음)."""
    old = {name: getattr(sensor_analyzer, name) for name in overrides}
    for name, value in overrides.items():
        setattr(sensor_analyzer, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(sensor_analyzer, name, value)


def sensor_predictions(clip, overrides=None) -> list:
    if not clip["has_accel"]:
        return []
    with sensor_settings(overrides or {}):
        try:
            result = sensor_analyzer.analyze_sensor(clip["csv"], str(Path(clip["csv"]).with_name("sensor.json")))
        except ValueError:
            return []
    return [
        {"time": round(e["timestamp"] + clip["offset"], 2), "type": e["event_type"], "score": e.get("risk_score")}
        for e in result.get("risk_events", [])
    ]


def speed_predictions(clip, link_dir) -> list:
    if not (clip["has_gps"] and analyze_speed and link_dir):
        return []
    result = analyze_speed(clip["csv"], str(link_dir), str(Path(clip["csv"]).with_name("speed.json")))
    return [
        {
            "time": round(e["timestamp"] + clip["offset"], 2),
            "length": float(e.get("duration_sec") or 0),
            "type": e["event_type"],
            "score": e.get("risk_score"),
            "detail": f"{e.get('road_name') or ''} 제한 {e.get('speed_limit_kmh')} · 최고 {e.get('max_speed_kmh')} km/h".strip(),
        }
        for e in result.get("risk_events", [])
    ]


def find_link_dir():
    candidates = []
    if os.environ.get("RISKZERO_LINK_DIR"):
        candidates.append(Path(os.environ["RISKZERO_LINK_DIR"]))
    candidates += [BACKEND_DIR / "nodelink", Path.home() / "Desktop" / "블박영상"]
    for folder in candidates:
        if any(folder.glob("MOCT_LINK*.shp")):
            return folder
    return None


# =========================================================
# 정답과 탐지 짝짓기
# =========================================================

def match(truth, preds, tolerance):
    """(짝지은 쌍, 놓친 정답, 오탐) - 시각이 가까운 쌍부터 하나씩 짝짓는다."""
    pairs = []
    for i, t in enumerate(truth):
        for j, p in enumerate(preds):
            start = p["time"]
            end = start + p.get("length", 0.0)
            gap = start - t["time"] if t["time"] < start else max(0.0, t["time"] - end)
            if gap <= tolerance:
                pairs.append((gap, abs(t["time"] - start), i, j))
    pairs.sort()

    used_truth, used_pred, matched = set(), set(), []
    for _, _, i, j in pairs:
        if i in used_truth or j in used_pred:
            continue
        used_truth.add(i)
        used_pred.add(j)
        matched.append((truth[i], preds[j]))

    missed = [t for i, t in enumerate(truth) if i not in used_truth]
    false_alarms = [p for j, p in enumerate(preds) if j not in used_pred]
    return matched, missed, false_alarms


def scores(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and precision + recall
        else (0.0 if precision is not None and recall is not None else None)
    )
    return {
        "precision": round(precision, 3) if precision is not None else None,
        "recall": round(recall, 3) if recall is not None else None,
        "f1": round(f1, 3) if f1 is not None else None,
    }


def applicable(category, clip, link_dir) -> bool:
    source = CATEGORY_BY_KEY[category]["source"]
    if source == "sensor":
        return clip["has_accel"]
    if source == "gps":
        return clip["has_gps"] and analyze_speed is not None and link_dir is not None
    return True


def truth_in_range(label, category, clip, tolerance):
    """영상 AI는 앞 video_window 초만 보므로 그 뒤의 영상 정답은 뺀다."""
    limit = clip["video_window"] + tolerance if CATEGORY_BY_KEY[category]["source"] == "video" else float("inf")
    return [e for e in label["events"] if e["category"] == category and e["time"] <= limit]


def by_category(preds):
    grouped = defaultdict(list)
    for p in preds:
        category = TYPE_TO_CATEGORY.get(p["type"])
        if category:
            grouped[category].append(p)
    return grouped


# =========================================================
# 전체 평가
# =========================================================

def run_evaluation(roots, tolerance=DEFAULT_TOLERANCE_SEC, fresh=False, log=print) -> dict:
    roots = [Path(r) for r in roots]
    videos = index_videos(roots)
    link_dir = find_link_dir()

    labels, skipped = [], []
    for path in sorted(LABEL_DIR.glob("*.json")):
        label = json.loads(path.read_text(encoding="utf-8"))
        if not label.get("complete"):
            skipped.append({"video": label.get("video"), "reason": "끝까지 봤음 표시가 없음"})
        elif str(label.get("video", "")).lower() not in videos:
            skipped.append({"video": label.get("video"), "reason": "영상 파일을 찾지 못함 (영상 폴더 확인)"})
        else:
            labels.append(label)

    total = len(labels)
    write_progress("running", 0, total, "평가 준비 중")
    contexts = []
    for index, label in enumerate(labels, start=1):
        video = videos[label["video"].lower()]
        write_progress("running", index - 1, total, f"{index}/{total} {video.name} 분석 중")
        try:
            clip = analyze_clip(video, fresh=fresh, log=log)
            sensor = sensor_predictions(clip)
            speed = speed_predictions(clip, link_dir)
        except Exception as error:
            log(f"분석 실패: {video.name}: {error}")
            traceback.print_exc()
            skipped.append({"video": label["video"], "reason": f"분석 실패: {error}"})
            continue
        contexts.append({"label": label, "clip": clip, "preds": clip["video_events"] + sensor + speed})

    write_progress("running", total, total, "결과 계산 중")
    report = build_report(contexts, skipped, tolerance, link_dir, roots)
    report["sweeps"] = run_sweeps(contexts, tolerance, link_dir)

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT_MD.write_text(report_markdown(report), encoding="utf-8")
    write_progress("done", total, total, f"평가 완료: 영상 {len(contexts)}개")
    return report


def build_report(contexts, skipped, tolerance, link_dir, roots) -> dict:
    totals = {c["key"]: {"tp": 0, "fp": 0, "fn": 0, "errors": [], "clips": 0} for c in CATEGORIES}
    overall = {"tp": 0, "fp": 0, "fn": 0}
    clips = []

    for ctx in contexts:
        label, clip = ctx["label"], ctx["clip"]
        grouped = by_category(ctx["preds"])
        clip_rows, all_truth, all_preds = [], [], []

        for category in CATEGORIES:
            key = category["key"]
            if not applicable(key, clip, link_dir):
                continue
            truth = truth_in_range(label, key, clip, tolerance)
            preds = grouped.get(key, [])
            matched, missed, false_alarms = match(truth, preds, tolerance)

            total = totals[key]
            total["tp"] += len(matched)
            total["fp"] += len(false_alarms)
            total["fn"] += len(missed)
            total["clips"] += 1
            total["errors"] += [p["time"] - t["time"] for t, p in matched]

            for t, p in matched:
                clip_rows.append({"kind": "hit", "category": key, "time": t["time"], "detected_at": p["time"]})
            for t in missed:
                clip_rows.append({"kind": "missed", "category": key, "time": t["time"]})
            for p in false_alarms:
                clip_rows.append({"kind": "false_alarm", "category": key, "time": p["time"], "detail": p.get("detail")})

            all_truth += truth
            all_preds += preds

        # 종류와 상관없이 "위험한 순간"을 잡았는가
        matched, missed, false_alarms = match(all_truth, all_preds, tolerance)
        overall["tp"] += len(matched)
        overall["fp"] += len(false_alarms)
        overall["fn"] += len(missed)

        clips.append({
            "video": clip["video"],
            "duration": clip["duration"],
            "video_window": clip["video_window"],
            "telemetry": clip["telemetry"],
            "has_gps": clip["has_gps"],
            "truth": len(label["events"]),
            "detected": len(ctx["preds"]),
            "rows": sorted(clip_rows, key=lambda r: r["time"]),
        })

    categories = []
    for category in CATEGORIES:
        total = totals[category["key"]]
        errors = total.pop("errors")
        categories.append({
            "key": category["key"],
            "label": category["label"],
            "source": category["source"],
            "clips": total["clips"],
            "truth": total["tp"] + total["fn"],
            "detected": total["tp"] + total["fp"],
            "tp": total["tp"],
            "fp": total["fp"],
            "fn": total["fn"],
            **scores(total["tp"], total["fp"], total["fn"]),
            "mean_abs_time_error": round(sum(abs(e) for e in errors) / len(errors), 2) if errors else None,
        })

    return {
        "generated_at": now_iso(),
        "tolerance_sec": tolerance,
        "video_roots": [str(r) for r in roots],
        "link_dir_found": link_dir is not None,
        "evaluated_videos": len(contexts),
        "total_duration_sec": round(sum(c["clip"]["duration"] for c in contexts), 1),
        "skipped": skipped,
        "overall": {**overall, **scores(overall["tp"], overall["fp"], overall["fn"])},
        "categories": categories,
        "clips": clips,
    }


def run_sweeps(contexts, tolerance, link_dir) -> list:
    sweeps = []
    for sweep in SWEEPS:
        key, setting = sweep["category"], sweep["setting"]
        current = round(getattr(sensor_analyzer, setting) / GRAVITY, 3)
        usable = [c for c in contexts if applicable(key, c["clip"], link_dir)]
        truth_count = sum(len(truth_in_range(c["label"], key, c["clip"], tolerance)) for c in usable)

        rows = []
        for value in SWEEP_VALUES:
            overrides = {setting: value * GRAVITY}
            if setting == "HARD_DECEL_THRESHOLD":
                # 급제동(더 센 감속) 기준은 이 값보다 낮아질 수 없다
                overrides["HARD_BRAKE_THRESHOLD"] = max(value, sensor_analyzer.HARD_BRAKE_THRESHOLD / GRAVITY) * GRAVITY
            tp = fp = fn = 0
            for ctx in usable:
                preds = by_category(sensor_predictions(ctx["clip"], overrides)).get(key, [])
                truth = truth_in_range(ctx["label"], key, ctx["clip"], tolerance)
                matched, missed, false_alarms = match(truth, preds, tolerance)
                tp, fp, fn = tp + len(matched), fp + len(false_alarms), fn + len(missed)
            rows.append({"value": value, "tp": tp, "fp": fp, "fn": fn, **scores(tp, fp, fn)})

        best = None
        if truth_count and any(r["f1"] for r in rows):
            # F1이 가장 높은 값, 같으면 지금 값에 가까운 쪽 (어느 값으로도 못 잡으면 추천하지 않음)
            best = max(rows, key=lambda r: (r["f1"] or 0, -abs(r["value"] - current)))["value"]
        sweeps.append({
            "category": key,
            "label": sweep["label"],
            "setting": setting,
            "current": current,
            "best": best,
            "truth": truth_count,
            "rows": rows,
        })
    return sweeps


# =========================================================
# 보고서 (Markdown)
# =========================================================

def pct(value):
    return "-" if value is None else f"{value * 100:.0f}%"


def report_markdown(report) -> str:
    lines = [
        "# RiskZero 정확도 평가",
        "",
        f"- 평가 시각: {report['generated_at']}",
        f"- 평가한 영상: {report['evaluated_videos']}개, 총 {report['total_duration_sec'] / 60:.1f}분",
        f"- 맞힘 기준: 종류가 같고 시각 차이 {report['tolerance_sec']:g}초 이내",
        "",
        "## 종류별 결과",
        "",
        "| 종류 | 평가 영상 | 정답 | 탐지 | 맞힘 | 놓침 | 오탐 | 정밀도 | 재현율 | F1 | 평균 시각 차이 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in report["categories"]:
        error = "-" if c["mean_abs_time_error"] is None else f"{c['mean_abs_time_error']:.1f}초"
        lines.append(
            f"| {c['label']} | {c['clips']} | {c['truth']} | {c['detected']} | {c['tp']} | {c['fn']} | {c['fp']} | "
            f"{pct(c['precision'])} | {pct(c['recall'])} | {pct(c['f1'])} | {error} |"
        )
    o = report["overall"]
    lines += [
        "",
        f"**종류 상관없이 위험한 순간 잡기**: 정밀도 {pct(o['precision'])}, 재현율 {pct(o['recall'])}, F1 {pct(o['f1'])} "
        f"(맞힘 {o['tp']}, 놓침 {o['fn']}, 오탐 {o['fp']})",
        "",
        "- 정밀도: 탐지한 것 중 실제로 맞은 비율 (낮으면 오탐이 많음)",
        "- 재현율: 실제 위험 중 탐지한 비율 (낮으면 놓친 게 많음)",
        "",
        "## G센서 기준값 바꿔 보기",
        "",
    ]
    for sweep in report.get("sweeps", []):
        if not sweep["truth"]:
            lines.append(f"- {sweep['label']}: 정답이 없어 판단할 수 없음 (지금 {sweep['current']:g}g)")
            continue
        if sweep["best"] is None:
            lines.append(f"- {sweep['label']}: 어느 값으로도 정답을 잡지 못함 (지금 {sweep['current']:g}g, 정답 {sweep['truth']}개)")
            continue
        lines.append(f"- {sweep['label']}: 지금 {sweep['current']:g}g → 가장 잘 맞는 값 {sweep['best']:g}g (정답 {sweep['truth']}개)")
    lines += ["", "## 영상별로 볼 장면", ""]
    names = {c["key"]: c["label"] for c in CATEGORIES}
    kinds = {"hit": "맞힘", "missed": "놓침", "false_alarm": "오탐"}
    for clip in report["clips"]:
        rows = [r for r in clip["rows"] if r["kind"] != "hit"]
        if not rows:
            continue
        lines.append(f"### {clip['video']}")
        for r in rows:
            detail = f" ({r['detail']})" if r.get("detail") else ""
            lines.append(f"- {r['time']:.1f}초 {names[r['category']]} {kinds[r['kind']]}{detail}")
        lines.append("")
    if report["skipped"]:
        lines += ["## 평가에서 뺀 영상", ""]
        lines += [f"- {s['video']}: {s['reason']}" for s in report["skipped"]]
        lines.append("")
    return "\n".join(lines)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="RiskZero 정확도 평가")
    parser.add_argument("--videos", action="append",
                        help="영상이 들어 있는 폴더 (여러 번 줄 수 있음). 기본: RISKZERO_EVAL_VIDEOS 또는 바탕화면\\블박영상")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE_SEC, help="맞힘으로 볼 시각 차이(초)")
    parser.add_argument("--fresh", action="store_true", help="저장해 둔 영상 AI 결과를 쓰지 않고 다시 분석")
    args = parser.parse_args()

    roots = [Path(p) for p in args.videos] if args.videos else default_video_roots()
    try:
        report = run_evaluation(roots, args.tolerance, args.fresh)
    except Exception as error:
        write_progress("failed", message=f"평가 실패: {error}")
        raise

    print(f"\n평가한 영상 {report['evaluated_videos']}개")
    for c in report["categories"]:
        print(f"  {c['label']:8s} 정답 {c['truth']:3d}  탐지 {c['detected']:3d}  "
              f"정밀도 {pct(c['precision']):>4s}  재현율 {pct(c['recall']):>4s}")
    print(f"보고서: {REPORT_MD}")


if __name__ == "__main__":
    main()
