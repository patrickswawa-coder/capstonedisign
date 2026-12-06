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

from adapters import SOURCE_LABELS, extract_telemetry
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


# 분석 모드별로 필요한 데이터
#   video_gsensor : G센서만 있는 블랙박스 (아이나비 V3000K 등, GPS 없음)
ANALYSIS_MODE_NEEDS = {
    "video_only": set(),
    "video_gps": {"gps"},
    "video_gsensor": {"gsensor"},
    "video_gps_gsensor": {"gps", "gsensor"},
}

VALID_ANALYSIS_MODES = set(
    ANALYSIS_MODE_NEEDS
)


# 시간대가 없는 시각은 한국 시간으로 본다 (국내 블랙박스 기준)
KST = timezone(
    timedelta(hours=9)
)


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

    # integrated_api(POST /analysis)와 같게 한국 시간으로 본다
    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=KST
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
# CSV 없이 영상만 올린 경우: 영상 안의 GPS·G센서 기록 꺼내기
# =========================================================

def attach_video_telemetry(
    db,
    trip: Trip,
    video: Video,
) -> Optional[dict]:
    """
    블랙박스 원본 영상 안에 들어 있는 GPS·G센서 기록을 꺼내
    업로드된 CSV와 똑같이 Telemetry로 저장한다.
    (뷰게라: GPS+G센서, 아이나비: G센서. 카톡 등으로 다시 압축한 영상에는 없다)

    뷰게라 기록의 첫 시각은 영상이 실제로 시작한 시각이므로
    (파일 이름보다 약 2초 늦음) 영상 시작 시각도 그 값으로 맞춘다.

    꺼낼 기록이 없거나 저장하지 못하면 None을 돌려주고, 영상만 분석한다.
    """

    csv_path = telemetry_file_path(
        trip.trip_id
    )

    source = extract_telemetry(
        video.file_path,
        csv_path,
        start=video.recorded_start_time,
    )

    if source is None:
        return None

    try:
        # 저장 중 실패하면 이 부분만 되돌리고 영상 분석은 계속한다
        with db.begin_nested():
            storage = store_standard_telemetry(
                db=db,
                trip=trip,
                csv_path=csv_path,
            )
    except Exception as error:
        logger.warning(
            f"영상 안 기록을 저장하지 못했습니다: {getattr(error, 'detail', error)}"
        )
        csv_path.unlink(
            missing_ok=True
        )
        return None

    aligned = False
    first_text = storage.get(
        "first_timestamp"
    )

    if (
        source == "vugera_vg_eyeq"
        and first_text
    ):
        first_time = datetime.fromisoformat(
            first_text
        )
        if first_time.tzinfo is None:
            first_time = first_time.replace(
                tzinfo=timezone.utc
            )
        video.recorded_start_time = first_time
        trip.start_time = first_time
        aligned = True

    return {
        **storage,
        "source": source,
        "source_label": SOURCE_LABELS.get(
            source,
            source,
        ),
        "video_start_aligned": aligned,
    }


def trip_has_telemetry(
    db,
    trip_id,
) -> bool:

    return bool(
        db.scalar(
            select(
                func.count(
                    Telemetry.telemetry_id
                )
            ).where(
                Telemetry.trip_id
                == trip_id
            )
        )
    )


# =========================================================
# 분석 모드 자동 결정
# =========================================================

def determine_analysis_mode(
    db,
    trip_id: uuid.UUID,
) -> str:

    # 행을 모두 불러오지 않고 DB에서 개수만 센다
    total, speed_count, location_count, accel_count = db.execute(

        select(
            func.count(Telemetry.telemetry_id),
            func.count(Telemetry.speed),
            func.count(Telemetry.latitude).filter(
                Telemetry.longitude.is_not(None)
            ),
            func.count(Telemetry.accel_x).filter(
                Telemetry.accel_y.is_not(None),
                Telemetry.accel_z.is_not(None),
            ),
        )

        .where(
            Telemetry.trip_id
            == trip_id
        )
    ).one()

    if not total:
        return "video_only"

    threshold = (
        total
        * 0.5
    )

    has_gsensor = accel_count >= threshold
    has_gps = (
        speed_count >= threshold
        or location_count >= threshold
    )

    if has_gsensor and has_gps:
        return "video_gps_gsensor"

    if has_gsensor:
        return "video_gsensor"

    if has_gps:
        return "video_gps"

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
                "지원하지 않는 분석 모드입니다. "
                f"({', '.join(sorted(VALID_ANALYSIS_MODES))})"
            ),
        )

    # 요청한 모드에 필요한 데이터가 실제로 있어야 한다
    if not (
        ANALYSIS_MODE_NEEDS[requested_mode]
        <= ANALYSIS_MODE_NEEDS[automatic_mode]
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
) -> list[RiskEvent]:
    """
    분석 결과 이벤트를 RiskEvent로 추가한다.
    events의 timestamp는 base_time(각 데이터의 시작 시각)부터 초.
    돌려주는 목록은 events와 같은 순서다. (Fusion 연결에 쓴다)
    """

    created = []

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

        # 과속 이벤트는 최고 속도를 함께 저장
        speed_kmh = item.get(
            "max_speed_kmh"
        )

        risk_event = RiskEvent(

            trip_id=
                trip.trip_id,

            video_id=
                video_id,

            occurred_at=
                occurred_at,

            trip_offset_sec=
                round(trip_offset_sec, 3),

            event_type=
                item.get(
                    "event_type",
                    "unknown",
                ),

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
                (
                    float(speed_kmh)
                    if speed_kmh is not None
                    else None
                ),

            evidence=
                evidence,

            matched_event_id=
                None,
        )

        db.add(
            risk_event
        )

        created.append(
            risk_event
        )

    return created


# =========================================================
# Fusion RiskEvent 저장
#
# 1. Video 이벤트와 Telemetry 이벤트를 matched_event_id로 연결
# 2. origin="fusion" 이벤트를 별도로 한 줄 저장
#
# fusion_analyzer가 matched_events에 넣어 주는
# video_event_index / sensor_event_index로 원래 이벤트를 정확히 찾는다.
# =========================================================

def pick_event(
    events: list[RiskEvent],
    index,
) -> Optional[RiskEvent]:

    if (
        isinstance(index, int)
        and 0 <= index < len(events)
    ):
        return events[index]

    return None


def save_fusion_risk_events(
    db,
    trip: Trip,
    fusion_result: dict,
    video_events: list[RiskEvent],
    telemetry_events: list[RiskEvent],
) -> None:

    matched_events = fusion_result.get(
        "matched_events",
        [],
    )

    if not matched_events:
        return

    # event_id(UUID)를 받아 서로 연결할 수 있도록 flush
    db.flush()

    for matched in matched_events:

        video_event = pick_event(
            video_events,
            matched.get("video_event_index"),
        )

        telemetry_event = pick_event(
            telemetry_events,
            matched.get("sensor_event_index"),
        )

        if (
            video_event is None
            or telemetry_event is None
        ):
            logger.warning(
                "Fusion 이벤트의 원래 이벤트를 찾지 못해 건너뜁니다: %s",
                matched,
            )
            continue

        video_event.matched_event_id = (
            telemetry_event.event_id
        )

        telemetry_event.matched_event_id = (
            video_event.event_id
        )

        video_event_type = matched.get(
            "video_event_type",
            video_event.event_type,
        )

        telemetry_event_type = matched.get(
            "sensor_event_type",
            telemetry_event.event_type,
        )

        video_risk_score = float(
            matched.get(
                "video_risk_score",
                video_event.risk_score,
            )
        )

        telemetry_risk_score = float(
            matched.get(
                "sensor_risk_score",
                telemetry_event.risk_score,
            )
        )

        fusion_risk_score = float(
            matched.get(
                "fusion_risk_score",
                (video_risk_score + telemetry_risk_score) / 2,
            )
        )

        # 두 이벤트의 가운데 시각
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
                video_risk_score,

            "telemetry_risk_score":
                telemetry_risk_score,

            "fusion_risk_score":
                fusion_risk_score,

            "video_timestamp":
                float(matched.get("video_timestamp", 0.0)),

            "telemetry_timestamp":
                float(matched.get("sensor_timestamp", 0.0)),

            "time_difference":
                float(matched.get("time_difference", 0.0)),

            "video_source_event_id":
                str(video_event.event_id),

            "telemetry_source_event_id":
                str(telemetry_event.event_id),
        }

        db.add(
            RiskEvent(

                trip_id=
                    trip.trip_id,

                video_id=
                    video_event.video_id,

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
                    telemetry_event.speed_kmh,

                evidence=
                    evidence,

                matched_event_id=
                    None,
            )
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


def seconds_between(
    later: datetime,
    earlier: datetime,
) -> float:

    return (
        later
        - earlier
    ).total_seconds()


def run_trip_analysis(
    trip_id: str,
    selected_mode: str,
) -> None:
    """
    영상 → Telemetry(G센서·GPS) → 과속 → Fusion → 점수 → 코칭 순서로 분석한다.

    단계가 끝날 때마다 DB에 저장(commit)해서
    화면의 진행 상황이 실제 단계를 따라가게 한다.

    시간 기준
      영상 이벤트       : 영상 시작부터 초
      Telemetry·과속 이벤트 : Telemetry 첫 기록부터 초
      두 시작 시각의 차이(sensor_offset_sec)를 Fusion과 화면에 함께 넘긴다.
    """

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

        warnings: list[str] = []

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

        video_events = add_risk_events(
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

        db.commit()

        # -------------------------------------------------
        # 2. Telemetry 분석 (+ 과속)
        # -------------------------------------------------

        telemetry_result = None
        speed_result = None
        telemetry_events: list[RiskEvent] = []
        sensor_offset_sec = 0.0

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

            try:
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

            except ValueError as error:
                # 데이터가 너무 짧거나 열을 읽을 수 없는 CSV:
                # 영상 분석 결과는 살리고 영상만으로 마무리한다.
                logger.warning(
                    "Telemetry 분석을 건너뜁니다: %s",
                    error,
                )

                warnings.append(
                    f"G센서·GPS 기록을 분석하지 못해 영상만으로 평가했습니다. ({error})"
                )

                selected_mode = "video_only"
                trip.analysis_mode = selected_mode

        if telemetry_result is not None:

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

            # Telemetry 시간축 → 영상 시간축으로 옮길 때 더하는 값
            sensor_offset_sec = round(
                seconds_between(
                    telemetry_start_time,
                    video_start_time,
                ),
                3,
            )

            telemetry_events = add_risk_events(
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

            stored_result = {
                **telemetry_result,
                "video_offset_sec": sensor_offset_sec,
            }

            if speed_result is not None:

                stored_result[
                    "speed_result"
                ] = speed_result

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

            trip.telemetry_result = (
                stored_result
            )

            # 주행 거리: 도로망 매칭 결과가 있으면 그것을, 없으면 GPS 속도 적분
            distance_km = (
                (speed_result or {}).get("speed_summary") or {}
            ).get(
                "distance_km",
                telemetry_result.get("distance_km"),
            )

            if distance_km is not None:
                trip.total_distance = float(distance_km)

            db.commit()

        # -------------------------------------------------
        # 3. Risk Fusion
        # -------------------------------------------------

        fusion_result_path = (
            FUSION_RESULT_DIR
            / f"{trip_uuid}.json"
        )

        if (
            telemetry_result
            is not None
        ):

            fusion_result = analyze_fusion(
                video_result=
                    video_result,

                sensor_result=
                    telemetry_result,

                output_path=
                    str(
                        fusion_result_path
                    ),

                sensor_offset_sec=
                    sensor_offset_sec,
            )

            # Fusion RiskEvent 저장 및 Source Event 연결
            save_fusion_risk_events(
                db=db,
                trip=trip,
                fusion_result=
                    fusion_result,
                video_events=
                    video_events,
                telemetry_events=
                    telemetry_events,
            )

        else:

            fusion_result = (
                build_video_only_fusion_result(
                    video_result
                )
            )

        if warnings:
            fusion_result[
                "warnings"
            ] = warnings

        save_json(
            fusion_result_path,
            fusion_result,
        )

        trip.fusion_result = (
            fusion_result
        )

        db.commit()

        # -------------------------------------------------
        # 4. Safety Score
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
        # 5. Coaching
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

                for video in trip.videos:
                    if video.status == "analyzing":
                        video.status = "failed"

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

    # 새 파일로 바꾼 뒤 실패하면 그 파일도 지운다 (DB는 rollback되므로)
    replaced = False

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

        replaced = True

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

        if replaced:
            raw_path.unlink(
                missing_ok=True
            )

        raise

    except Exception as error:

        db.rollback()

        temp_path.unlink(
            missing_ok=True
        )

        if replaced:
            raw_path.unlink(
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

        video_telemetry = None

        if (
            mode != "video_only"
            and not trip_has_telemetry(
                db,
                trip_id,
            )
        ):
            video_telemetry = attach_video_telemetry(
                db,
                trip,
                video,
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

            "video_telemetry":
                video_telemetry,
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