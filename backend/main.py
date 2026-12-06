from __future__ import annotations

import csv
import json
import os
import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import delete, func, select
from sqlalchemy.orm import selectinload

from ai_analyzer import analyze_video
from coaching_analyzer import generate_coaching
from database import SessionLocal
from fusion_analyzer import analyze_fusion
from models import RiskEvent, Telemetry, Trip, User, Video
from score_analyzer import calculate_safety_score
from sensor_analyzer import analyze_sensor

# 과속 판단 (표준노드링크). 라이브러리가 없으면 과속만 빼고 동작한다.
try:
    from speed_limit import analyze_speed
except ImportError:
    analyze_speed = None


# =========================================================
# FastAPI
# =========================================================

app = FastAPI(
    title="RiskZero Driving Risk AI API",
    version="2.0.2",
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


logger = logging.getLogger(__name__)


# =========================================================
# 기본 경로
# =========================================================

BASE_DIR = Path(__file__).resolve().parent

VIDEO_UPLOAD_DIR = BASE_DIR / "uploads"
TELEMETRY_UPLOAD_DIR = BASE_DIR / "telemetry_uploads"

VIDEO_RESULT_DIR = BASE_DIR / "results"
TELEMETRY_RESULT_DIR = BASE_DIR / "telemetry_results"
FUSION_RESULT_DIR = BASE_DIR / "fusion_results"
SCORE_RESULT_DIR = BASE_DIR / "score_results"
COACHING_RESULT_DIR = BASE_DIR / "coaching_results"


for directory in [
    VIDEO_UPLOAD_DIR,
    TELEMETRY_UPLOAD_DIR,
    VIDEO_RESULT_DIR,
    TELEMETRY_RESULT_DIR,
    FUSION_RESULT_DIR,
    SCORE_RESULT_DIR,
    COACHING_RESULT_DIR,
]:
    directory.mkdir(
        parents=True,
        exist_ok=True,
    )


# =========================================================
# 기본 설정
# =========================================================

DEMO_EMAIL = "demo@riskzero.local"


ALLOWED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
}


VALID_CAMERAS = {
    "front",
    "rear",
}


VALID_ANALYSIS_MODES = {
    "video_only",
    "video_gps",
    "video_gps_gsensor",
}


VALID_EVENT_TYPES = {
    "front_vehicle_risk",
    "pedestrian_risk",
    "lane_departure",
    "hard_acceleration",
    "hard_braking",
    "hard_cornering",
    "impact",
}


MAX_VIDEO_FILE_SIZE = (
    5
    * 1024
    * 1024
    * 1024
)


MAX_TELEMETRY_FILE_SIZE = (
    500
    * 1024
    * 1024
)


CHUNK_SIZE = (
    8
    * 1024
    * 1024
)


FUSION_MATCH_TOLERANCE_SECONDS = 1.0


# =========================================================
# Demo User 조회
# =========================================================

def get_demo_user(
    db,
) -> User:

    user = db.scalar(
        select(
            User
        ).where(
            User.email
            == DEMO_EMAIL
        )
    )

    if user is None:
        raise HTTPException(
            status_code=500,
            detail=(
                "시연용 사용자가 없습니다. "
                "python seed_user.py를 먼저 실행하세요."
            ),
        )

    return user


# =========================================================
# Trip 조회
# =========================================================

def get_trip_or_404(
    db,
    trip_id: uuid.UUID,
) -> Trip:

    trip = db.get(
        Trip,
        trip_id,
    )

    if trip is None:
        raise HTTPException(
            status_code=404,
            detail="주행 정보를 찾을 수 없습니다.",
        )

    return trip


# =========================================================
# ISO 시간 파싱
# =========================================================

def parse_iso_datetime(
    value: Optional[str],
) -> Optional[datetime]:

    if (
        value is None
        or not value.strip()
    ):
        return None

    value = value.strip()

    if value.endswith(
        "Z"
    ):
        value = (
            value[:-1]
            + "+00:00"
        )

    try:
        parsed = datetime.fromisoformat(
            value
        )

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=(
                "recorded_start_time은 "
                "ISO 8601 형식이어야 합니다."
            ),
        ) from error

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=timezone.utc
        )

    return parsed.astimezone(
        timezone.utc
    )


# =========================================================
# Telemetry Timestamp 파싱
# =========================================================

def parse_csv_timestamp(
    value: str,
) -> datetime:

    value = value.strip()

    if not value:
        raise ValueError(
            "timestamp 값이 비어 있습니다."
        )

    if value.endswith(
        "Z"
    ):
        value = (
            value[:-1]
            + "+00:00"
        )

    parsed = datetime.fromisoformat(
        value
    )

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=timezone.utc
        )

    return parsed.astimezone(
        timezone.utc
    )


# =========================================================
# Float 변환
# =========================================================

def parse_optional_float(
    value: Optional[str],
) -> Optional[float]:

    if value is None:
        return None

    value = value.strip()

    if not value:
        return None

    return float(
        value
    )


# =========================================================
# JSON 저장
# =========================================================

def save_json(
    path: Path,
    data: dict,
) -> None:

    with path.open(
        "w",
        encoding="utf-8",
    ) as file:

        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
        )


# =========================================================
# 업로드 파일 저장
# =========================================================

async def save_upload_file(
    file: UploadFile,
    destination: Path,
    max_size: int,
) -> int:

    total_size = 0

    try:
        with destination.open(
            "wb"
        ) as output:

            while True:

                chunk = await file.read(
                    CHUNK_SIZE
                )

                if not chunk:
                    break

                total_size += len(
                    chunk
                )

                if (
                    total_size
                    > max_size
                ):
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "업로드 파일 크기 제한을 "
                            "초과했습니다."
                        ),
                    )

                output.write(
                    chunk
                )

        return total_size

    except Exception:

        destination.unlink(
            missing_ok=True
        )

        raise

    finally:

        await file.close()


# =========================================================
# Telemetry 원본 파일 경로
# =========================================================

def telemetry_file_path(
    trip_id: uuid.UUID,
) -> Path:

    return (
        TELEMETRY_UPLOAD_DIR
        / f"{trip_id}.csv"
    )


# =========================================================
# 표준 Telemetry CSV → PostgreSQL
#
# 원본 CSV는 파일로 보관
# PostgreSQL에는 최대 10Hz로 저장
# =========================================================

def store_standard_telemetry(
    db,
    trip: Trip,
    csv_path: Path,
) -> dict:

    parsed_rows = []

    try:
        with csv_path.open(
            "r",
            encoding="utf-8-sig",
            newline="",
        ) as file:

            reader = csv.DictReader(
                file
            )

            if reader.fieldnames is None:
                raise ValueError(
                    "CSV 헤더가 없습니다."
                )

            if (
                "timestamp"
                not in reader.fieldnames
            ):
                raise ValueError(
                    "표준 Telemetry CSV에는 "
                    "timestamp 열이 필요합니다."
                )

            for row in reader:

                parsed_rows.append(
                    {
                        "timestamp":
                            parse_csv_timestamp(
                                row.get(
                                    "timestamp",
                                    "",
                                )
                            ),

                        "speed":
                            parse_optional_float(
                                row.get(
                                    "speed"
                                )
                            ),

                        "latitude":
                            parse_optional_float(
                                row.get(
                                    "latitude"
                                )
                            ),

                        "longitude":
                            parse_optional_float(
                                row.get(
                                    "longitude"
                                )
                            ),

                        "heading":
                            parse_optional_float(
                                row.get(
                                    "heading"
                                )
                            ),

                        "accel_x":
                            parse_optional_float(
                                row.get(
                                    "accel_x"
                                )
                            ),

                        "accel_y":
                            parse_optional_float(
                                row.get(
                                    "accel_y"
                                )
                            ),

                        "accel_z":
                            parse_optional_float(
                                row.get(
                                    "accel_z"
                                )
                            ),

                        "source":
                            (
                                row.get(
                                    "source"
                                )
                                or "dashcam"
                            ).strip()
                            or "dashcam",
                    }
                )

    except Exception as error:

        raise HTTPException(
            status_code=400,
            detail=(
                "Telemetry CSV 파싱 실패: "
                f"{error}"
            ),
        ) from error

    if not parsed_rows:
        raise HTTPException(
            status_code=400,
            detail=(
                "Telemetry CSV에 "
                "데이터가 없습니다."
            ),
        )

    parsed_rows.sort(
        key=lambda item:
            item[
                "timestamp"
            ]
    )

    db.execute(
        delete(
            Telemetry
        ).where(
            Telemetry.trip_id
            == trip.trip_id
        )
    )

    stored_rows = []

    last_saved_time = None

    for row in parsed_rows:

        timestamp = row[
            "timestamp"
        ]

        if (
            last_saved_time is None
            or (
                timestamp
                - last_saved_time
            ).total_seconds()
            >= 0.1
        ):
            stored_rows.append(
                row
            )

            last_saved_time = (
                timestamp
            )

    telemetry_objects = [

        Telemetry(
            trip_id=trip.trip_id,

            timestamp=row[
                "timestamp"
            ],

            speed=row[
                "speed"
            ],

            latitude=row[
                "latitude"
            ],

            longitude=row[
                "longitude"
            ],

            heading=row[
                "heading"
            ],

            accel_x=row[
                "accel_x"
            ],

            accel_y=row[
                "accel_y"
            ],

            accel_z=row[
                "accel_z"
            ],

            source=row[
                "source"
            ],
        )

        for row
        in stored_rows
    ]

    db.add_all(
        telemetry_objects
    )

    db.flush()

    first_time = (
        parsed_rows[
            0
        ][
            "timestamp"
        ]
    )

    last_time = (
        parsed_rows[
            -1
        ][
            "timestamp"
        ]
    )

    if (
        trip.start_time
        is None
        or first_time
        < trip.start_time
    ):
        trip.start_time = (
            first_time
        )

    if (
        trip.end_time
        is None
        or last_time
        > trip.end_time
    ):
        trip.end_time = (
            last_time
        )

    return {
        "raw_rows":
            len(
                parsed_rows
            ),

        "stored_rows":
            len(
                stored_rows
            ),

        "first_timestamp":
            first_time.isoformat(),

        "last_timestamp":
            last_time.isoformat(),
    }


# =========================================================
# 분석 모드 자동 결정
# =========================================================

def determine_analysis_mode(
    db,
    trip_id: uuid.UUID,
) -> str:

    rows = db.scalars(
        select(
            Telemetry
        ).where(
            Telemetry.trip_id
            == trip_id
        )
    ).all()

    total = len(
        rows
    )

    if total == 0:
        return "video_only"

    speed_count = sum(

        1

        for row
        in rows

        if row.speed
        is not None
    )

    location_count = sum(

        1

        for row
        in rows

        if (
            row.latitude
            is not None
            and
            row.longitude
            is not None
        )
    )

    accel_count = sum(

        1

        for row
        in rows

        if (
            row.accel_x
            is not None
            and
            row.accel_y
            is not None
            and
            row.accel_z
            is not None
        )
    )

    threshold = (
        total
        * 0.5
    )

    if (
        accel_count
        >= threshold
    ):
        return (
            "video_gps_gsensor"
        )

    if (
        speed_count
        >= threshold
        or
        location_count
        >= threshold
    ):
        return (
            "video_gps"
        )

    return "video_only"


# =========================================================
# 분석 모드 검증
# =========================================================

def validate_requested_mode(
    automatic_mode: str,
    requested_mode: Optional[str],
) -> str:

    if requested_mode is None:
        return automatic_mode

    if (
        requested_mode
        not in VALID_ANALYSIS_MODES
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "지원하지 않는 "
                "분석 모드입니다."
            ),
        )

    level = {
        "video_only": 0,
        "video_gps": 1,
        "video_gps_gsensor": 2,
    }

    if (
        level[
            requested_mode
        ]
        >
        level[
            automatic_mode
        ]
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "현재 입력 데이터로는 "
                "요청한 분석 모드를 사용할 수 없습니다."
            ),
        )

    return requested_mode


# =========================================================
# 분석 대상 전방 영상
# =========================================================

def get_primary_front_video(
    db,
    trip_id: uuid.UUID,
) -> Optional[Video]:

    return db.scalar(

        select(
            Video
        )

        .where(
            Video.trip_id
            == trip_id,

            Video.camera
            == "front",
        )

        .order_by(
            Video.sequence.asc()
        )
    )


# =========================================================
# 실제 영상 시작 시각 결정
# =========================================================

def get_video_start_time(
    db,
    trip: Trip,
    video: Video,
) -> datetime:

    if (
        video.recorded_start_time
        is not None
    ):
        return (
            video.recorded_start_time
        )

    telemetry_start = db.scalar(

        select(
            func.min(
                Telemetry.timestamp
            )
        )

        .where(
            Telemetry.trip_id
            == trip.trip_id
        )
    )

    if (
        telemetry_start
        is not None
    ):
        return telemetry_start

    if (
        trip.start_time
        is not None
    ):
        return (
            trip.start_time
        )

    return datetime.now(
        timezone.utc
    )


# =========================================================
# Risk Event 저장
# =========================================================

def add_risk_events(
    db,
    trip: Trip,
    origin: str,
    events: list,
    base_time: datetime,
    video_id: Optional[uuid.UUID] = None,
) -> None:

    for item in events:

        timestamp = float(
            item.get(
                "timestamp",
                0.0,
            )
        )

        occurred_at = (
            base_time
            + timedelta(
                seconds=timestamp
            )
        )

        trip_offset_sec = 0.0

        if (
            trip.start_time
            is not None
        ):
            trip_offset_sec = max(
                0.0,
                (
                    occurred_at
                    - trip.start_time
                ).total_seconds(),
            )

        evidence = item.get(
            "evidence"
        )

        if evidence is None:

            evidence = {

                key: value

                for key, value
                in item.items()

                if key
                not in {
                    "timestamp",
                    "event_type",
                    "risk_score",
                }
            }

        event_type = item.get(
            "event_type",
            "unknown",
        )

        risk_event = RiskEvent(

            trip_id=
                trip.trip_id,

            video_id=
                video_id,

            occurred_at=
                occurred_at,

            trip_offset_sec=
                trip_offset_sec,

            event_type=
                event_type,

            origin=
                origin,

            risk_score=
                float(
                    item.get(
                        "risk_score",
                        0.0,
                    )
                ),

            speed_kmh=
                None,

            evidence=
                evidence,

            matched_event_id=
                None,
        )

        db.add(
            risk_event
        )


# =========================================================
# 가장 가까운 기존 Risk Event 검색
# =========================================================

def find_nearest_risk_event(
    db,
    trip_id: uuid.UUID,
    origin: str,
    event_type: str,
    target_offset_sec: float,
    tolerance_sec: float = FUSION_MATCH_TOLERANCE_SECONDS,
) -> Optional[RiskEvent]:

    candidates = db.scalars(

        select(
            RiskEvent
        )

        .where(
            RiskEvent.trip_id
            == trip_id,

            RiskEvent.origin
            == origin,

            RiskEvent.event_type
            == event_type,
        )
    ).all()

    if not candidates:
        return None

    nearest_event = min(
        candidates,
        key=lambda event:
            abs(
                event.trip_offset_sec
                - target_offset_sec
            ),
    )

    difference = abs(
        nearest_event.trip_offset_sec
        - target_offset_sec
    )

    if (
        difference
        > tolerance_sec
    ):
        return None

    return nearest_event


# =========================================================
# Fusion RiskEvent 저장
#
# 1. Video 이벤트와 Telemetry 이벤트를 matched_event_id로 연결
# 2. origin="fusion" 이벤트를 별도로 한 줄 저장
# =========================================================

def save_fusion_risk_events(
    db,
    trip: Trip,
    fusion_result: dict,
) -> None:

    matched_events = fusion_result.get(
        "matched_events",
        [],
    )

    if not matched_events:
        return

    # add_risk_events()에서 추가된 Video / Telemetry 이벤트를
    # 실제 DB 조회에 사용할 수 있도록 flush
    db.flush()

    for matched in matched_events:

        video_timestamp = float(
            matched.get(
                "video_timestamp",
                0.0,
            )
        )

        telemetry_timestamp = float(
            matched.get(
                "sensor_timestamp",
                matched.get(
                    "telemetry_timestamp",
                    0.0,
                ),
            )
        )

        video_event_type = matched.get(
            "video_event_type",
            "front_vehicle_risk",
        )

        telemetry_event_type = matched.get(
            "sensor_event_type",
            matched.get(
                "telemetry_event_type",
                "hard_braking",
            ),
        )

        video_event = find_nearest_risk_event(
            db=db,
            trip_id=trip.trip_id,
            origin="video",
            event_type=video_event_type,
            target_offset_sec=video_timestamp,
        )

        telemetry_event = find_nearest_risk_event(
            db=db,
            trip_id=trip.trip_id,
            origin="telemetry",
            event_type=telemetry_event_type,
            target_offset_sec=telemetry_timestamp,
        )

        # -------------------------------------------------
        # 기존 두 이벤트 상호 연결
        # -------------------------------------------------

        if (
            video_event is not None
            and telemetry_event is not None
        ):

            video_event.matched_event_id = (
                telemetry_event.event_id
            )

            telemetry_event.matched_event_id = (
                video_event.event_id
            )

            fusion_occurred_at = (
                video_event.occurred_at
                + (
                    telemetry_event.occurred_at
                    - video_event.occurred_at
                )
                / 2
            )

            fusion_trip_offset_sec = (
                video_event.trip_offset_sec
                + telemetry_event.trip_offset_sec
            ) / 2

            fusion_video_id = (
                video_event.video_id
            )

        elif video_event is not None:

            fusion_occurred_at = (
                video_event.occurred_at
            )

            fusion_trip_offset_sec = (
                video_event.trip_offset_sec
            )

            fusion_video_id = (
                video_event.video_id
            )

        elif telemetry_event is not None:

            fusion_occurred_at = (
                telemetry_event.occurred_at
            )

            fusion_trip_offset_sec = (
                telemetry_event.trip_offset_sec
            )

            fusion_video_id = None

        else:

            if trip.start_time is None:
                fusion_occurred_at = (
                    datetime.now(
                        timezone.utc
                    )
                )

                fusion_trip_offset_sec = (
                    video_timestamp
                )

            else:

                fusion_trip_offset_sec = (
                    video_timestamp
                    + telemetry_timestamp
                ) / 2

                fusion_occurred_at = (
                    trip.start_time
                    + timedelta(
                        seconds=
                            fusion_trip_offset_sec
                    )
                )

            fusion_video_id = None

        fusion_risk_score = float(
            matched.get(
                "fusion_risk_score",
                (
                    float(
                        matched.get(
                            "video_risk_score",
                            0.0,
                        )
                    )
                    +
                    float(
                        matched.get(
                            "sensor_risk_score",
                            matched.get(
                                "telemetry_risk_score",
                                0.0,
                            ),
                        )
                    )
                )
                / 2,
            )
        )

        # 문서의 허용 event_type을 유지하기 위해
        # Fusion 이벤트는 영상 쪽 이벤트 타입을 대표값으로 사용
        fusion_event_type = (
            video_event_type
            if video_event_type
            in VALID_EVENT_TYPES
            else telemetry_event_type
        )

        evidence = {
            "video_event_type":
                video_event_type,

            "telemetry_event_type":
                telemetry_event_type,

            "video_risk_score":
                float(
                    matched.get(
                        "video_risk_score",
                        0.0,
                    )
                ),

            "telemetry_risk_score":
                float(
                    matched.get(
                        "sensor_risk_score",
                        matched.get(
                            "telemetry_risk_score",
                            0.0,
                        ),
                    )
                ),

            "fusion_risk_score":
                fusion_risk_score,

            "video_timestamp":
                video_timestamp,

            "telemetry_timestamp":
                telemetry_timestamp,

            "time_difference":
                float(
                    matched.get(
                        "time_difference",
                        abs(
                            video_timestamp
                            - telemetry_timestamp
                        ),
                    )
                ),

            "video_source_event_id":
                (
                    str(
                        video_event.event_id
                    )
                    if video_event is not None
                    else None
                ),

            "telemetry_source_event_id":
                (
                    str(
                        telemetry_event.event_id
                    )
                    if telemetry_event is not None
                    else None
                ),
        }

        fusion_event = RiskEvent(

            trip_id=
                trip.trip_id,

            video_id=
                fusion_video_id,

            occurred_at=
                fusion_occurred_at,

            trip_offset_sec=
                round(
                    fusion_trip_offset_sec,
                    3,
                ),

            event_type=
                fusion_event_type,

            origin=
                "fusion",

            risk_score=
                fusion_risk_score,

            speed_kmh=
                (
                    telemetry_event.speed_kmh
                    if telemetry_event is not None
                    else None
                ),

            evidence=
                evidence,

            matched_event_id=
                None,
        )

        db.add(
            fusion_event
        )


# =========================================================
# Video-only Fusion 결과
# =========================================================

def build_video_only_fusion_result(
    video_result: dict,
) -> dict:

    events = video_result.get(
        "risk_events",
        [],
    )

    scores = [

        float(
            event.get(
                "risk_score",
                0.0,
            )
        )

        for event
        in events
    ]

    if scores:
        overall_risk_score = (
            sum(
                scores
            )
            / len(
                scores
            )
        )

    else:
        overall_risk_score = (
            0.0
        )

    return {
        "matched_event_count": 0,

        "unmatched_video_event_count":
            len(
                events
            ),

        "unmatched_sensor_event_count": 0,

        "matched_events": [],

        "unmatched_video_events":
            events,

        "unmatched_sensor_events": [],

        "overall_risk_score":
            round(
                overall_risk_score,
                3,
            ),
    }


# =========================================================
# 전체 분석 Pipeline
# =========================================================

# =========================================================
# 과속 판단: GPS 위치를 표준노드링크 도로에 맞춰 제한속도와 비교
# MOCT_LINK 파일 위치: 환경변수 RISKZERO_LINK_DIR,
# 없으면 backend/nodelink, 바탕화면/블박영상 순서로 찾는다.
# =========================================================

def find_link_dir() -> Optional[Path]:

    candidates = []
    if os.environ.get("RISKZERO_LINK_DIR"):
        candidates.append(Path(os.environ["RISKZERO_LINK_DIR"]))
    candidates.append(BASE_DIR / "nodelink")
    candidates.append(Path.home() / "Desktop" / "블박영상")

    for folder in candidates:
        if any(folder.glob("MOCT_LINK*.shp")):
            return folder
    return None


def run_speed_check(
    telemetry_csv: Path,
    trip_uuid,
) -> Optional[dict]:

    if analyze_speed is None:
        logger.warning("pyshp/pyproj가 없어 과속 판단을 건너뜁니다.")
        return None

    link_dir = find_link_dir()
    if link_dir is None:
        logger.warning("표준노드링크 MOCT_LINK 파일이 없어 과속 판단을 건너뜁니다.")
        return None

    try:
        return analyze_speed(
            str(telemetry_csv),
            str(link_dir),
            str(TELEMETRY_RESULT_DIR / f"{trip_uuid}_speed.json"),
        )
    except Exception as error:
        # 위치 열이 없는 CSV(아이나비 등)는 과속만 빼고 계속 진행
        logger.warning(f"과속 판단 실패: {error}")
        return None


def run_trip_analysis(
    trip_id: str,
    selected_mode: str,
) -> None:

    db = SessionLocal()

    try:

        trip_uuid = uuid.UUID(
            trip_id
        )

        trip = db.get(
            Trip,
            trip_uuid,
        )

        if trip is None:
            return

        # -------------------------------------------------
        # 분석 상태 초기화
        # -------------------------------------------------

        trip.pipeline_status = (
            "running"
        )

        trip.error = None

        trip.analysis_mode = (
            selected_mode
        )

        trip.telemetry_result = None
        trip.fusion_result = None
        trip.score_result = None
        trip.safety_score = None
        trip.coaching = None

        db.execute(
            delete(
                RiskEvent
            ).where(
                RiskEvent.trip_id
                == trip_uuid
            )
        )

        db.commit()

        # -------------------------------------------------
        # 1. 영상 분석
        # -------------------------------------------------

        video = get_primary_front_video(
            db,
            trip_uuid,
        )

        if video is None:
            raise RuntimeError(
                "분석할 전방 영상이 없습니다."
            )

        video.status = (
            "analyzing"
        )

        db.commit()

        video_result_path = (
            VIDEO_RESULT_DIR
            / f"{video.video_id}.json"
        )

        video_result = analyze_video(
            input_path=
                video.file_path,

            output_path=
                str(
                    video_result_path
                ),
        )

        video.status = (
            "completed"
        )

        video.result = (
            video_result
        )

        video.detail_path = (
            str(
                video_result_path
            )
        )

        video_start_time = (
            get_video_start_time(
                db,
                trip,
                video,
            )
        )

        if (
            trip.start_time
            is None
        ):
            trip.start_time = (
                video_start_time
            )

        add_risk_events(
            db=db,
            trip=trip,
            origin="video",
            events=
                video_result.get(
                    "risk_events",
                    [],
                ),
            base_time=
                video_start_time,
            video_id=
                video.video_id,
        )

        # -------------------------------------------------
        # 2. Telemetry 분석
        # -------------------------------------------------

        telemetry_result = None
        speed_result = None

        if (
            selected_mode
            != "video_only"
        ):

            raw_path = telemetry_file_path(
                trip_uuid
            )

            if not raw_path.exists():
                raise RuntimeError(
                    "Telemetry 원본 CSV 파일을 "
                    "찾을 수 없습니다."
                )

            telemetry_result_path = (
                TELEMETRY_RESULT_DIR
                / f"{trip_uuid}.json"
            )

            telemetry_result = analyze_sensor(
                input_path=
                    str(
                        raw_path
                    ),
                output_path=
                    str(
                        telemetry_result_path
                    ),
            )

            trip.telemetry_result = (
                telemetry_result
            )

            speed_result = run_speed_check(
                raw_path,
                trip_uuid,
            )

            telemetry_start_time = db.scalar(

                select(
                    func.min(
                        Telemetry.timestamp
                    )
                )

                .where(
                    Telemetry.trip_id
                    == trip_uuid
                )
            )

            if (
                telemetry_start_time
                is None
            ):
                telemetry_start_time = (
                    video_start_time
                )

            add_risk_events(
                db=db,
                trip=trip,
                origin="telemetry",
                events=
                    telemetry_result.get(
                        "risk_events",
                        [],
                    ),
                base_time=
                    telemetry_start_time,
            )

            if speed_result is not None:

                trip.telemetry_result = {
                    **telemetry_result,
                    "speed_result": speed_result,
                }

                add_risk_events(
                    db=db,
                    trip=trip,
                    origin="speed",
                    events=
                        speed_result.get(
                            "risk_events",
                            [],
                        ),
                    base_time=
                        telemetry_start_time,
                )

        # Video / Telemetry RiskEvent INSERT 반영
        db.flush()

        # -------------------------------------------------
        # 3. Risk Fusion
        # -------------------------------------------------

        if (
            telemetry_result
            is not None
        ):

            fusion_result_path = (
                FUSION_RESULT_DIR
                / f"{trip_uuid}.json"
            )

            fusion_result = analyze_fusion(
                video_result=
                    video_result,

                sensor_result=
                    telemetry_result,

                output_path=
                    str(
                        fusion_result_path
                    ),
            )

        else:

            fusion_result = (
                build_video_only_fusion_result(
                    video_result
                )
            )

            save_json(
                FUSION_RESULT_DIR
                / f"{trip_uuid}.json",
                fusion_result,
            )

        trip.fusion_result = (
            fusion_result
        )

        # -------------------------------------------------
        # 4. Fusion RiskEvent 저장 및 Source Event 연결
        # -------------------------------------------------

        if (
            telemetry_result
            is not None
        ):

            save_fusion_risk_events(
                db=db,
                trip=trip,
                fusion_result=
                    fusion_result,
            )

        db.flush()

        # -------------------------------------------------
        # 5. Safety Score
        # -------------------------------------------------

        score_result = (
            calculate_safety_score(
                fusion_result,
                speed_result,
            )
        )

        trip.score_result = (
            score_result
        )

        trip.safety_score = (
            score_result.get(
                "safety_score"
            )
        )

        save_json(
            SCORE_RESULT_DIR
            / f"{trip_uuid}.json",
            score_result,
        )

        # -------------------------------------------------
        # 6. Coaching
        # -------------------------------------------------

        coaching_result = (
            generate_coaching(
                fusion_result=
                    fusion_result,
                score_result=
                    score_result,
            )
        )

        trip.coaching = (
            coaching_result
        )

        save_json(
            COACHING_RESULT_DIR
            / f"{trip_uuid}.json",
            coaching_result,
        )

        # -------------------------------------------------
        # 완료
        # -------------------------------------------------

        trip.pipeline_status = (
            "completed"
        )

        trip.error = None

        db.commit()

    except Exception as error:

        db.rollback()

        logger.exception(
            "Trip 분석 실패: trip_id=%s",
            trip_id,
        )

        try:

            trip_uuid = uuid.UUID(
                trip_id
            )

            trip = db.get(
                Trip,
                trip_uuid,
            )

            if trip is not None:

                trip.pipeline_status = (
                    "failed"
                )

                trip.error = (
                    str(
                        error
                    )
                )

                db.commit()

        except Exception:

            db.rollback()

            logger.exception(
                "분석 실패 상태 저장 실패"
            )

    finally:

        db.close()


# =========================================================
# Root
# =========================================================

@app.get("/")
def root():

    return {
        "message":
            "RiskZero Driving Risk AI API",

        "version":
            "2.0.2",
    }


# =========================================================
# Trip 생성
# =========================================================

@app.post("/trips")
def create_trip():

    db = SessionLocal()

    try:

        user = get_demo_user(
            db
        )

        trip = Trip(
            user_id=
                user.user_id,
            pipeline_status=
                "created",
        )

        db.add(
            trip
        )

        db.commit()

        db.refresh(
            trip
        )

        return {
            "message":
                "Trip Created",

            "trip_id":
                str(
                    trip.trip_id
                ),

            "user_id":
                str(
                    trip.user_id
                ),

            "pipeline_status":
                trip.pipeline_status,
        }

    except HTTPException:
        raise

    except Exception as error:

        db.rollback()

        logger.exception(
            "Trip 생성 실패"
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Trip 생성 중 오류가 발생했습니다."
            ),
        ) from error

    finally:

        db.close()


# =========================================================
# Trip 조회
# =========================================================

@app.get("/trips/{trip_id}")
def get_trip(
    trip_id: uuid.UUID,
):

    db = SessionLocal()

    try:

        trip = db.scalar(

            select(
                Trip
            )

            .options(
                selectinload(
                    Trip.videos
                )
            )

            .where(
                Trip.trip_id
                == trip_id
            )
        )

        if trip is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "주행 정보를 찾을 수 없습니다."
                ),
            )

        telemetry_count = db.scalar(

            select(
                func.count(
                    Telemetry.telemetry_id
                )
            )

            .where(
                Telemetry.trip_id
                == trip_id
            )
        )

        risk_event_count = db.scalar(

            select(
                func.count(
                    RiskEvent.event_id
                )
            )

            .where(
                RiskEvent.trip_id
                == trip_id
            )
        )

        return {
            "trip_id":
                str(
                    trip.trip_id
                ),

            "user_id":
                str(
                    trip.user_id
                ),

            "start_time":
                (
                    trip.start_time.isoformat()
                    if trip.start_time
                    else None
                ),

            "end_time":
                (
                    trip.end_time.isoformat()
                    if trip.end_time
                    else None
                ),

            "total_distance":
                trip.total_distance,

            "analysis_mode":
                trip.analysis_mode,

            "pipeline_status":
                trip.pipeline_status,

            "error":
                trip.error,

            "telemetry_result":
                trip.telemetry_result,

            "fusion_result":
                trip.fusion_result,

            "score_result":
                trip.score_result,

            "safety_score":
                (
                    float(
                        trip.safety_score
                    )
                    if (
                        trip.safety_score
                        is not None
                    )
                    else None
                ),

            "coaching":
                trip.coaching,

            "telemetry_count":
                int(
                    telemetry_count
                    or 0
                ),

            "risk_event_count":
                int(
                    risk_event_count
                    or 0
                ),

            "videos":
                [
                    {
                        "video_id":
                            str(
                                video.video_id
                            ),

                        "camera":
                            video.camera,

                        "sequence":
                            video.sequence,

                        "recorded_start_time":
                            (
                                video.recorded_start_time.isoformat()
                                if video.recorded_start_time
                                else None
                            ),

                        "status":
                            video.status,

                        "result":
                            video.result,

                        "detail_path":
                            video.detail_path,
                    }

                    for video
                    in trip.videos
                ],

            "created_at":
                trip.created_at.isoformat(),
        }

    finally:

        db.close()


# =========================================================
# 사용자별 Trip 목록
# =========================================================

@app.get("/users/{user_id}/trips")
def get_user_trips(
    user_id: uuid.UUID,
):

    db = SessionLocal()

    try:

        user = db.get(
            User,
            user_id,
        )

        if user is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "사용자를 찾을 수 없습니다."
                ),
            )

        trip_list = db.scalars(

            select(
                Trip
            )

            .where(
                Trip.user_id
                == user_id
            )

            .order_by(
                Trip.created_at.desc()
            )
        ).all()

        return {
            "user_id":
                str(
                    user_id
                ),

            "trips":
                [
                    {
                        "trip_id":
                            str(
                                trip.trip_id
                            ),

                        "analysis_mode":
                            trip.analysis_mode,

                        "pipeline_status":
                            trip.pipeline_status,

                        "safety_score":
                            (
                                float(
                                    trip.safety_score
                                )
                                if (
                                    trip.safety_score
                                    is not None
                                )
                                else None
                            ),

                        "created_at":
                            trip.created_at.isoformat(),
                    }

                    for trip
                    in trip_list
                ],
        }

    finally:

        db.close()


# =========================================================
# Video Upload
# =========================================================

@app.post("/trips/{trip_id}/video")
async def upload_video(

    trip_id: uuid.UUID,

    file: UploadFile = File(...),

    camera: str = Form(
        "front"
    ),

    sequence: Optional[int] = Form(
        None
    ),

    recorded_start_time: Optional[str] = Form(
        None
    ),
):

    camera = (
        camera.strip().lower()
    )

    if (
        camera
        not in VALID_CAMERAS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "camera는 front 또는 rear만 "
                "사용할 수 있습니다."
            ),
        )

    extension = Path(
        file.filename
        or ""
    ).suffix.lower()

    if (
        extension
        not in ALLOWED_VIDEO_EXTENSIONS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "mp4, avi, mov, mkv 영상만 "
                "업로드할 수 있습니다."
            ),
        )

    parsed_start_time = (
        parse_iso_datetime(
            recorded_start_time
        )
    )

    db = SessionLocal()

    saved_path = None

    try:

        trip = get_trip_or_404(
            db,
            trip_id,
        )

        if (
            sequence
            is None
        ):

            current_max = db.scalar(

                select(
                    func.max(
                        Video.sequence
                    )
                )

                .where(
                    Video.trip_id
                    == trip_id,

                    Video.camera
                    == camera,
                )
            )

            sequence = (
                int(
                    current_max
                    or 0
                )
                + 1
            )

        video_id = (
            uuid.uuid4()
        )

        saved_path = (
            VIDEO_UPLOAD_DIR
            / f"{video_id}{extension}"
        )

        file_size = (
            await save_upload_file(
                file=file,
                destination=
                    saved_path,
                max_size=
                    MAX_VIDEO_FILE_SIZE,
            )
        )

        video = Video(
            video_id=
                video_id,

            trip_id=
                trip.trip_id,

            recorded_start_time=
                parsed_start_time,

            camera=
                camera,

            sequence=
                sequence,

            file_path=
                str(
                    saved_path
                ),

            status=
                "uploaded",
        )

        db.add(
            video
        )

        if (
            parsed_start_time
            is not None

            and (
                trip.start_time
                is None

                or parsed_start_time
                < trip.start_time
            )
        ):
            trip.start_time = (
                parsed_start_time
            )

        db.commit()

        return {
            "message":
                "Video Upload Success",

            "trip_id":
                str(
                    trip_id
                ),

            "video_id":
                str(
                    video.video_id
                ),

            "camera":
                video.camera,

            "sequence":
                video.sequence,

            "recorded_start_time":
                (
                    video.recorded_start_time.isoformat()
                    if video.recorded_start_time
                    else None
                ),

            "size_mb":
                round(
                    file_size
                    / (
                        1024
                        * 1024
                    ),
                    2,
                ),

            "status":
                video.status,
        }

    except HTTPException:

        if (
            saved_path
            is not None
        ):
            saved_path.unlink(
                missing_ok=True
            )

        raise

    except Exception as error:

        db.rollback()

        if (
            saved_path
            is not None
        ):
            saved_path.unlink(
                missing_ok=True
            )

        logger.exception(
            "영상 업로드 실패"
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "영상 저장 중 오류가 발생했습니다."
            ),
        ) from error

    finally:

        db.close()


# =========================================================
# Telemetry Upload
# =========================================================

@app.post("/trips/{trip_id}/telemetry")
async def upload_telemetry(

    trip_id: uuid.UUID,

    file: UploadFile = File(...),
):

    extension = Path(
        file.filename
        or ""
    ).suffix.lower()

    if (
        extension
        != ".csv"
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "현재 Telemetry 업로드는 "
                "CSV만 지원합니다."
            ),
        )

    db = SessionLocal()

    raw_path = (
        telemetry_file_path(
            trip_id
        )
    )

    temp_path = (
        TELEMETRY_UPLOAD_DIR
        / f"{trip_id}.uploading"
    )

    try:

        trip = get_trip_or_404(
            db,
            trip_id,
        )

        file_size = (
            await save_upload_file(
                file=file,
                destination=
                    temp_path,
                max_size=
                    MAX_TELEMETRY_FILE_SIZE,
            )
        )

        if raw_path.exists():
            raw_path.unlink()

        shutil.move(
            str(
                temp_path
            ),
            str(
                raw_path
            ),
        )

        storage_result = (
            store_standard_telemetry(
                db=db,
                trip=trip,
                csv_path=
                    raw_path,
            )
        )

        trip.analysis_mode = (
            determine_analysis_mode(
                db,
                trip.trip_id,
            )
        )

        db.commit()

        return {
            "message":
                "Telemetry Upload Success",

            "trip_id":
                str(
                    trip_id
                ),

            "analysis_mode":
                trip.analysis_mode,

            "size_mb":
                round(
                    file_size
                    / (
                        1024
                        * 1024
                    ),
                    2,
                ),

            "storage":
                storage_result,
        }

    except HTTPException:

        db.rollback()

        temp_path.unlink(
            missing_ok=True
        )

        raise

    except Exception as error:

        db.rollback()

        temp_path.unlink(
            missing_ok=True
        )

        logger.exception(
            "Telemetry 업로드 실패"
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Telemetry 저장 중 오류가 발생했습니다."
            ),
        ) from error

    finally:

        db.close()


# =========================================================
# 기존 /sensor 호환 API
# =========================================================

@app.post("/trips/{trip_id}/sensor")
async def upload_sensor_compatibility(

    trip_id: uuid.UUID,

    file: UploadFile = File(...),
):

    return await upload_telemetry(
        trip_id=
            trip_id,
        file=
            file,
    )


# =========================================================
# 통합 분석 요청
# =========================================================

@app.post("/trips/{trip_id}/analyze")
def request_analysis(

    trip_id: uuid.UUID,

    background_tasks: BackgroundTasks,

    mode: Optional[str] = Query(
        default=None
    ),
):

    db = SessionLocal()

    try:

        trip = get_trip_or_404(
            db,
            trip_id,
        )

        if (
            trip.pipeline_status
            == "running"
        ):
            return {
                "message":
                    "Analysis Already Running",

                "trip_id":
                    str(
                        trip_id
                    ),

                "pipeline_status":
                    "running",
            }

        video = (
            get_primary_front_video(
                db,
                trip_id,
            )
        )

        if video is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "전방 영상이 업로드되지 않았습니다."
                ),
            )

        automatic_mode = (
            determine_analysis_mode(
                db,
                trip_id,
            )
        )

        selected_mode = (
            validate_requested_mode(
                automatic_mode=
                    automatic_mode,
                requested_mode=
                    mode,
            )
        )

        trip.analysis_mode = (
            selected_mode
        )

        trip.pipeline_status = (
            "running"
        )

        trip.error = None

        db.commit()

        background_tasks.add_task(
            run_trip_analysis,
            str(
                trip_id
            ),
            selected_mode,
        )

        return {
            "message":
                "Trip Analysis Started",

            "trip_id":
                str(
                    trip_id
                ),

            "analysis_mode":
                selected_mode,

            "pipeline_status":
                "running",
        }

    finally:

        db.close()


# =========================================================
# Risk Event Timeline
# =========================================================

@app.get("/trips/{trip_id}/events")
def get_trip_events(

    trip_id: uuid.UUID,

    origin: Optional[str] = Query(
        default=None
    ),

    type: Optional[str] = Query(
        default=None
    ),
):

    db = SessionLocal()

    try:

        get_trip_or_404(
            db,
            trip_id,
        )

        statement = (

            select(
                RiskEvent
            )

            .where(
                RiskEvent.trip_id
                == trip_id
            )

            .order_by(
                RiskEvent.occurred_at.asc()
            )
        )

        if (
            origin
            is not None
        ):
            statement = (
                statement.where(
                    RiskEvent.origin
                    == origin
                )
            )

        if (
            type
            is not None
        ):
            statement = (
                statement.where(
                    RiskEvent.event_type
                    == type
                )
            )

        events = db.scalars(
            statement
        ).all()

        return {
            "trip_id":
                str(
                    trip_id
                ),

            "count":
                len(
                    events
                ),

            "events":
                [
                    {
                        "event_id":
                            str(
                                event.event_id
                            ),

                        "video_id":
                            (
                                str(
                                    event.video_id
                                )
                                if (
                                    event.video_id
                                )
                                else None
                            ),

                        "matched_event_id":
                            (
                                str(
                                    event.matched_event_id
                                )
                                if (
                                    event.matched_event_id
                                )
                                else None
                            ),

                        "occurred_at":
                            event.occurred_at.isoformat(),

                        "trip_offset_sec":
                            event.trip_offset_sec,

                        "event_type":
                            event.event_type,

                        "origin":
                            event.origin,

                        "risk_score":
                            event.risk_score,

                        "speed_kmh":
                            event.speed_kmh,

                        "evidence":
                            event.evidence,
                    }

                    for event
                    in events
                ],
        }

    finally:

        db.close()