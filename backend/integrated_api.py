from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import (
    BackgroundTasks,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse
from sqlalchemy import select

from main import (
    ALLOWED_VIDEO_EXTENSIONS,
    MAX_TELEMETRY_FILE_SIZE,
    MAX_VIDEO_FILE_SIZE,
    SessionLocal,
    TELEMETRY_UPLOAD_DIR,
    VIDEO_UPLOAD_DIR,
    Trip,
    Video,
    app,
    attach_video_telemetry,
    determine_analysis_mode,
    get_demo_user,
    get_trip,
    get_trip_events,
    run_trip_analysis,
    save_upload_file,
    store_standard_telemetry,
    telemetry_file_path,
)


KST = timezone(timedelta(hours=9))
MIN_SENSOR_ANALYSIS_ROWS = 10
TELEMETRY_START_MATCH_SEC = 10.0

# 블랙박스 파일 이름의 녹화 시작 시각
#   뷰게라 VG-EyeQ : MDR_20261201_085740F.mp4  (YYYYMMDD_HHMMSS)
#   아이나비 V3000K : EVT_2026_11_14_09_29_09_F.mp4  (YYYY_MM_DD_HH_MM_SS)
FILENAME_TIME_PATTERN = re.compile(
    r"(?<!\d)(\d{4})[_-]?(\d{2})[_-]?(\d{2})[_-](\d{2})[_-]?(\d{2})[_-]?(\d{2})(?!\d)"
)


def infer_recorded_start_time_from_filename(
    filename: Optional[str],
) -> Optional[datetime]:
    """
    블랙박스 파일명 예:
        MDR_20261201_085740F.mp4        (뷰게라 VG-EyeQ)
        EVT_2026_11_14_09_29_09_F.mp4   (아이나비 V3000K)

    파일명의 날짜·시각을 한국시간(KST) 촬영 시작 시각으로 해석한 뒤
    UTC datetime으로 변환한다.

    패턴을 찾지 못하면 None을 반환한다.
    """

    if not filename:
        return None

    match = FILENAME_TIME_PATTERN.search(
        filename
    )

    if match is None:
        return None

    try:
        local_time = datetime(
            *(int(value) for value in match.groups()),
            tzinfo=KST,
        )

    except ValueError:
        return None

    return local_time.astimezone(
        timezone.utc
    )


def parse_optional_recorded_start_time(
    value: Optional[str],
) -> Optional[datetime]:
    """
    사용자가 직접 입력한 ISO 8601 시각을 UTC로 정규화한다.

    예:
        2026-11-30T23:57:40Z
        2026-12-01T08:57:40+09:00
    """

    if value is None:
        return None

    value = value.strip()

    if not value:
        return None

    if value.endswith("Z"):
        value = value[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(
            value
        )

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=(
                "recorded_start_time은 ISO 8601 형식이어야 합니다. "
                "예: 2026-11-30T23:57:40Z"
            ),
        ) from error

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=KST
        )

    return parsed.astimezone(
        timezone.utc
    )


def get_latest_trip_id() -> uuid.UUID:
    """
    현재 데모 사용자의 가장 최근 Trip ID를 반환한다.

    최종 React에서는 POST /analysis 응답의 trip_id를 내부 상태로 보관하지만,
    Swagger 개발 테스트에서는 UUID를 매번 복사하지 않도록 latest API에서 사용한다.
    """

    db = SessionLocal()

    try:
        user = get_demo_user(
            db
        )

        latest_trip_id = db.scalar(
            select(
                Trip.trip_id
            )
            .where(
                Trip.user_id
                == user.user_id
            )
            .order_by(
                Trip.created_at.desc()
            )
            .limit(1)
        )

        if latest_trip_id is None:
            raise HTTPException(
                status_code=404,
                detail="아직 생성된 분석 기록이 없습니다.",
            )

        return latest_trip_id

    finally:
        db.close()


@app.post(
    "/analysis",
    tags=["User Analysis"],
    summary="영상 + 선택적 Telemetry 업로드 후 분석 자동 시작",
)
async def create_analysis(
    background_tasks: BackgroundTasks,
    video: UploadFile = File(...),
    telemetry: Optional[UploadFile] = File(
        default=None
    ),
    recorded_start_time: Optional[str] = Form(
        default=None
    ),
):
    """
    최종 사용자용 통합 API.

    사용자는 trip_id를 직접 만들거나 입력할 필요가 없다.

    처리 순서:
    1. Trip 자동 생성
    2. 영상 자동 저장
    3. Telemetry CSV가 있으면 자동 저장
    4. 데이터에 따라 분석 모드 자동 결정
    5. 분석 자동 시작
    6. 응답으로 trip_id 반환

    Telemetry를 넣지 않으면 블랙박스 원본 영상 안의 GPS·G센서 기록
    (뷰게라 VG-EyeQ, 아이나비 V3000K)을 자동으로 꺼내 쓰고,
    영상 안에도 기록이 없을 때만 video_only로 분석한다.

    현재 sensor_analyzer.py는 최소 10행을 요구하므로,
    Telemetry가 10행 미만이면 데이터는 DB에 보관하되
    이번 분석 실행은 자동으로 video_only로 안전하게 낮춘다.
    """

    video_filename = (
        video.filename
        or "uploaded_video.mp4"
    )

    video_extension = Path(
        video_filename
    ).suffix.lower()

    if (
        video_extension
        not in ALLOWED_VIDEO_EXTENSIONS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "지원하지 않는 영상 형식입니다. "
                "mp4, avi, mov, mkv 파일을 사용하세요."
            ),
        )

    if telemetry is not None:
        telemetry_filename = (
            telemetry.filename
            or ""
        )

        telemetry_extension = Path(
            telemetry_filename
        ).suffix.lower()

        if telemetry_extension != ".csv":
            raise HTTPException(
                status_code=400,
                detail=(
                    "Telemetry는 현재 CSV 파일만 지원합니다."
                ),
            )

    manually_supplied_start_time = (
        parse_optional_recorded_start_time(
            recorded_start_time
        )
    )

    inferred_start_time = (
        infer_recorded_start_time_from_filename(
            video_filename
        )
    )

    final_recorded_start_time = (
        manually_supplied_start_time
        or inferred_start_time
    )

    if manually_supplied_start_time is not None:
        recorded_start_time_source = (
            "user_input"
        )

    elif inferred_start_time is not None:
        recorded_start_time_source = (
            "filename"
        )

    else:
        recorded_start_time_source = (
            "fallback"
        )

    db = SessionLocal()

    video_path: Optional[Path] = None
    telemetry_temp_path: Optional[Path] = None
    telemetry_raw_path: Optional[Path] = None

    try:
        user = get_demo_user(
            db
        )

        trip = Trip(
            user_id=user.user_id,
            pipeline_status="created",
        )

        db.add(
            trip
        )

        db.flush()

        trip_id = trip.trip_id

        video_id = uuid.uuid4()

        video_path = (
            VIDEO_UPLOAD_DIR
            / f"{video_id}{video_extension}"
        )

        video_size = await save_upload_file(
            file=video,
            destination=video_path,
            max_size=MAX_VIDEO_FILE_SIZE,
        )

        video_row = Video(
            video_id=video_id,
            trip_id=trip_id,
            recorded_start_time=final_recorded_start_time,
            camera="front",
            sequence=1,
            file_path=str(video_path),
            status="uploaded",
        )

        db.add(
            video_row
        )

        if final_recorded_start_time is not None:
            trip.start_time = (
                final_recorded_start_time
            )

        telemetry_storage = None
        telemetry_size = None
        telemetry_original_filename = None

        if telemetry is not None:
            telemetry_original_filename = (
                telemetry.filename
            )

            telemetry_temp_path = (
                TELEMETRY_UPLOAD_DIR
                / f"{trip_id}.uploading"
            )

            telemetry_raw_path = (
                telemetry_file_path(
                    trip_id
                )
            )

            telemetry_size = (
                await save_upload_file(
                    file=telemetry,
                    destination=telemetry_temp_path,
                    max_size=MAX_TELEMETRY_FILE_SIZE,
                )
            )

            if telemetry_raw_path.exists():
                telemetry_raw_path.unlink()

            telemetry_temp_path.replace(
                telemetry_raw_path
            )

            telemetry_storage = (
                store_standard_telemetry(
                    db=db,
                    trip=trip,
                    csv_path=telemetry_raw_path,
                )
            )

            # 블랙박스(뷰게라 등)는 실제 첫 기록이 파일 이름 시각보다 몇 초 늦다.
            # Telemetry가 영상 파일 안에서 나온 경우 그 첫 시각이 더 정확하므로,
            # 파일 이름 시각과 10초 안으로 가까우면 Telemetry 시각을 쓴다.
            first_text = telemetry_storage.get("first_timestamp") if telemetry_storage else None
            if (
                first_text
                and recorded_start_time_source == "filename"
                and video_row.recorded_start_time is not None
            ):
                telemetry_first = datetime.fromisoformat(first_text)
                if telemetry_first.tzinfo is None:
                    telemetry_first = telemetry_first.replace(tzinfo=timezone.utc)
                gap = abs((telemetry_first - video_row.recorded_start_time).total_seconds())
                if gap <= TELEMETRY_START_MATCH_SEC:
                    video_row.recorded_start_time = telemetry_first
                    trip.start_time = telemetry_first
                    recorded_start_time_source = "telemetry"

            if (
                video_row.recorded_start_time
                is None
                and trip.start_time
                is not None
            ):
                video_row.recorded_start_time = (
                    trip.start_time
                )

                recorded_start_time_source = (
                    "telemetry_fallback"
                )

        notices: list[str] = []
        telemetry_from_video = None

        if telemetry is None:
            # CSV 없이 영상만 올린 경우: 원본 영상 안의 GPS·G센서 기록을 꺼내 쓴다
            telemetry_from_video = attach_video_telemetry(
                db,
                trip,
                video_row,
            )

            if telemetry_from_video is not None:
                telemetry_raw_path = telemetry_file_path(
                    trip_id
                )
                telemetry_storage = telemetry_from_video
                telemetry_original_filename = (
                    f"영상 안 기록 ({telemetry_from_video['source_label']})"
                )

                if telemetry_from_video["video_start_aligned"]:
                    recorded_start_time_source = "video_telemetry"

                notices.append(
                    f"CSV 대신 영상 안에 들어 있는 {telemetry_from_video['source_label']} 기록을 꺼내 함께 분석합니다."
                )

            else:
                notices.append(
                    "영상 안에 GPS·G센서 기록이 없어 영상만 분석합니다. "
                    "카톡 등으로 다시 압축한 영상은 기록이 빠지므로 블랙박스 원본 파일을 올려 주세요."
                )

        detected_mode = (
            determine_analysis_mode(
                db,
                trip_id,
            )
        )

        selected_mode = detected_mode

        warnings: list[str] = []

        telemetry_count = 0

        if telemetry_storage is not None:
            telemetry_count = int(
                telemetry_storage.get(
                    "stored_rows",
                    0,
                )
            )

            if (
                selected_mode != "video_only"
                and telemetry_count
                < MIN_SENSOR_ANALYSIS_ROWS
            ):
                selected_mode = (
                    "video_only"
                )

                warnings.append(
                    (
                        "Telemetry는 정상 저장됐지만 "
                        f"현재 센서 분석기가 최소 {MIN_SENSOR_ANALYSIS_ROWS}행을 요구합니다. "
                        f"현재 데이터는 {telemetry_count}행이므로 "
                        "이번 분석은 video_only로 자동 실행합니다. "
                        "Telemetry 원본과 DB 데이터는 그대로 보존됩니다."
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
            "message": "Analysis Started",
            "trip_id": str(
                trip_id
            ),
            "video_id": str(
                video_id
            ),
            "detected_mode": detected_mode,
            "analysis_mode": selected_mode,
            "pipeline_status": "running",
            "recorded_start_time": (
                video_row.recorded_start_time.isoformat()
                if video_row.recorded_start_time
                is not None
                else None
            ),
            "recorded_start_time_source":
                recorded_start_time_source,
            "video": {
                "filename":
                    video_filename,
                "camera":
                    "front",
                "sequence":
                    1,
                "size_mb":
                    round(
                        video_size
                        / (
                            1024
                            * 1024
                        ),
                        2,
                    ),
            },
            "telemetry": (
                {
                    "filename":
                        telemetry_original_filename,
                    "size_mb":
                        round(
                            telemetry_size
                            / (
                                1024
                                * 1024
                            ),
                            2,
                        )
                        if telemetry_size
                        is not None
                        else 0.0,
                    "stored_rows":
                        telemetry_count,
                    "storage":
                        telemetry_storage,
                    "source": (
                        "video"
                        if telemetry_from_video
                        is not None
                        else "upload"
                    ),
                }
                if telemetry_storage
                is not None
                else None
            ),
            "warnings": warnings,
            "notices": notices,
            "result_endpoint":
                f"/trips/{trip_id}",
            "events_endpoint":
                f"/trips/{trip_id}/events",
            "latest_result_endpoint":
                "/analysis/latest",
            "latest_events_endpoint":
                "/analysis/latest/events",
        }

    except HTTPException:
        db.rollback()

        # 이번 요청에서 만든 파일은 모두 지운다 (Trip도 rollback되므로)
        for path in (
            telemetry_temp_path,
            telemetry_raw_path,
        ):
            if path is not None:
                path.unlink(
                    missing_ok=True
                )

        if (
            video_path
            is not None
        ):
            video_path.unlink(
                missing_ok=True
            )

        raise

    except Exception as error:
        db.rollback()

        # 이번 요청에서 만든 파일은 모두 지운다 (Trip도 rollback되므로)
        for path in (
            telemetry_temp_path,
            telemetry_raw_path,
        ):
            if path is not None:
                path.unlink(
                    missing_ok=True
                )

        if (
            video_path
            is not None
        ):
            video_path.unlink(
                missing_ok=True
            )

        raise HTTPException(
            status_code=500,
            detail=(
                "통합 분석 요청 처리 중 오류가 발생했습니다: "
                f"{error}"
            ),
        ) from error

    finally:
        db.close()


@app.get(
    "/analysis/latest",
    tags=["User Analysis"],
    summary="가장 최근 분석 결과 조회 - Trip ID 입력 불필요",
)
def get_latest_analysis():
    """
    가장 최근에 생성된 분석 결과를 반환한다.

    분석 중이면 pipeline_status=running,
    완료되면 pipeline_status=completed,
    실패하면 pipeline_status=failed 상태로 확인할 수 있다.

    Swagger에서 trip_id를 직접 복사할 필요가 없다.
    """

    latest_trip_id = (
        get_latest_trip_id()
    )

    return get_trip(
        latest_trip_id
    )


@app.get(
    "/analysis/latest/events",
    tags=["User Analysis"],
    summary="가장 최근 분석의 위험 이벤트 조회 - Trip ID 입력 불필요",
)
def get_latest_analysis_events(
    origin: Optional[str] = Query(
        default=None
    ),
    type: Optional[str] = Query(
        default=None
    ),
):
    """
    가장 최근 Trip의 RiskEvent 타임라인을 반환한다.

    origin:
        video
        telemetry
        speed
        fusion

    type:
        front_vehicle_risk
        pedestrian_risk
        lane_departure
        hard_acceleration
        hard_braking
        hard_cornering
        impact
        등
    """

    latest_trip_id = (
        get_latest_trip_id()
    )

    return get_trip_events(
        trip_id=latest_trip_id,
        origin=origin,
        type=type,
    )



VIDEO_MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
}


@app.get(
    "/analysis/history",
    tags=["User Analysis"],
    summary="최근 분석 기록 목록 - 화면의 '최근 분석'에서 사용",
)
def get_analysis_history(
    limit: int = Query(
        default=20,
        ge=1,
        le=100,
    ),
):
    """
    데모 사용자의 최근 주행 분석 목록 (최신순).
    결과 화면을 다시 열 때 쓴다. (영상을 다시 올리지 않아도 됨)
    """

    db = SessionLocal()

    try:
        user = get_demo_user(
            db
        )

        trips = db.scalars(
            select(
                Trip
            )
            .where(
                Trip.user_id
                == user.user_id
            )
            .order_by(
                Trip.created_at.desc()
            )
            .limit(limit)
        ).all()

        return {
            "trips": [
                {
                    "trip_id": str(trip.trip_id),
                    "start_time": (
                        trip.start_time.isoformat()
                        if trip.start_time
                        else None
                    ),
                    "analysis_mode": trip.analysis_mode,
                    "pipeline_status": trip.pipeline_status,
                    "safety_score": (
                        float(trip.safety_score)
                        if trip.safety_score is not None
                        else None
                    ),
                    "grade": (trip.score_result or {}).get("grade"),
                    "total_distance": trip.total_distance,
                    "created_at": trip.created_at.isoformat(),
                }
                for trip in trips
            ],
        }

    finally:
        db.close()


@app.get(
    "/videos/{video_id}/file",
    tags=["User Analysis"],
    summary="업로드한 영상 재생 (결과 화면을 다시 열 때)",
)
def get_video_file(
    video_id: uuid.UUID,
):
    """
    서버에 저장된 원본 영상을 돌려준다.
    Range 요청을 지원하므로 브라우저에서 바로 재생·이동할 수 있다.
    """

    db = SessionLocal()

    try:
        video = db.get(
            Video,
            video_id,
        )

        if video is None:
            raise HTTPException(
                status_code=404,
                detail="영상을 찾을 수 없습니다.",
            )

        path = Path(
            video.file_path
        )

    finally:
        db.close()

    # 업로드 폴더 안의 파일만 내보낸다
    try:
        path.resolve().relative_to(
            VIDEO_UPLOAD_DIR.resolve()
        )
    except ValueError:
        raise HTTPException(
            status_code=403,
            detail="이 영상은 내려받을 수 없습니다.",
        )

    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="영상 파일이 서버에 없습니다.",
        )

    return FileResponse(
        path,
        media_type=VIDEO_MEDIA_TYPES.get(
            path.suffix.lower(),
            "application/octet-stream",
        ),
    )
