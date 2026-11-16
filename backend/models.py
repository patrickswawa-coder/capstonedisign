# RiskZero Database Models
# PostgreSQL + SQLAlchemy
#
# 최신 ERD 기준
#
# Tables
# 1. users
# 2. trips
# 3. videos
# 4. telemetry
# 5. risk_events

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base


# =========================================================
# User
# 사용자 정보
# =========================================================

class User(Base):

    __tablename__ = "users"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    trips: Mapped[list["Trip"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


# =========================================================
# Trip
# 하나의 주행 분석 단위
# =========================================================

class Trip(Base):

    __tablename__ = "trips"

    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "users.user_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    start_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    end_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    total_distance: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    analysis_mode: Mapped[Optional[str]] = mapped_column(
        String(50),
        nullable=True,
    )

    pipeline_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="created",
    )

    error: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    telemetry_result: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    fusion_result: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    score_result: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    safety_score: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(
            precision=5,
            scale=1,
        ),
        nullable=True,
    )

    coaching: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    user: Mapped["User"] = relationship(
        back_populates="trips",
    )

    videos: Mapped[list["Video"]] = relationship(
        back_populates="trip",
        cascade="all, delete-orphan",
    )

    telemetry: Mapped[list["Telemetry"]] = relationship(
        back_populates="trip",
        cascade="all, delete-orphan",
    )

    risk_events: Mapped[list["RiskEvent"]] = relationship(
        back_populates="trip",
        cascade="all, delete-orphan",
        foreign_keys="RiskEvent.trip_id",
    )


# =========================================================
# Video
# 블랙박스 영상 정보
# =========================================================

class Video(Base):

    __tablename__ = "videos"

    video_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "trips.trip_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    recorded_start_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    camera: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="front",
    )

    sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
    )

    file_path: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    duration: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    fps: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    resolution: Mapped[Optional[str]] = mapped_column(
        String(50),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="uploaded",
    )

    result: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    detail_path: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    trip: Mapped["Trip"] = relationship(
        back_populates="videos",
    )

    risk_events: Mapped[list["RiskEvent"]] = relationship(
        back_populates="video",
        foreign_keys="RiskEvent.video_id",
    )


# =========================================================
# Telemetry
# 블랙박스 GPS / G-Sensor 기반 주행 데이터
# =========================================================

class Telemetry(Base):

    __tablename__ = "telemetry"

    telemetry_id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )

    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "trips.trip_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    speed: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    latitude: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    longitude: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    heading: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    accel_x: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    accel_y: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    accel_z: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="dashcam",
    )

    trip: Mapped["Trip"] = relationship(
        back_populates="telemetry",
    )

    __table_args__ = (
        Index(
            "ix_telemetry_trip_id_timestamp",
            "trip_id",
            "timestamp",
        ),
    )


# =========================================================
# Risk Event
# 영상 / Telemetry / Fusion에서 발생한 위험 이벤트
# =========================================================

class RiskEvent(Base):

    __tablename__ = "risk_events"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    trip_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "trips.trip_id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )

    video_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "videos.video_id",
            ondelete="SET NULL",
        ),
        nullable=True,
    )

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    trip_offset_sec: Mapped[float] = mapped_column(
        Float,
        nullable=False,
    )

    event_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    origin: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    risk_score: Mapped[float] = mapped_column(
        Float,
        nullable=False,
    )

    speed_kmh: Mapped[Optional[float]] = mapped_column(
        Float,
        nullable=True,
    )

    evidence: Mapped[Optional[dict]] = mapped_column(
        JSONB,
        nullable=True,
    )

    matched_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "risk_events.event_id",
            ondelete="SET NULL",
        ),
        nullable=True,
    )

    trip: Mapped["Trip"] = relationship(
        back_populates="risk_events",
        foreign_keys=[trip_id],
    )

    video: Mapped[Optional["Video"]] = relationship(
        back_populates="risk_events",
        foreign_keys=[video_id],
    )

    matched_event: Mapped[Optional["RiskEvent"]] = relationship(
        remote_side=[event_id],
        foreign_keys=[matched_event_id],
        uselist=False,
    )