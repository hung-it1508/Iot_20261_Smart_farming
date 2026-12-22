"""
SQLAlchemy ORM Models - Đối chiếu chính xác 7 bảng trong Lược đồ CSDL (Mục VI - Trang 7 Đề cương):
1. DEVICES
2. USERS
3. TELEMETRY       - Có UNIQUE(device_id, boot_id, seq) và INDEX(device_id, measured_at)
4. COMMANDS
5. PUMP_EVENTS
6. IRRIGATION_CONFIG
7. ALERTS
"""

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    BigInteger,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    JSON,
)
from sqlalchemy.orm import relationship
from .database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Store datetimes normalized to UTC and re-attach tzinfo=UTC on SQLite reads."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Device(Base):
    __tablename__ = "devices"

    id = Column(String(64), primary_key=True, index=True)
    name = Column(String(128), nullable=False)
    location = Column(String(256), nullable=True)
    online = Column(Boolean, nullable=False, default=False)
    current_boot_id = Column(Integer, nullable=True)
    last_seen_at = Column(UTCDateTime(), nullable=True)

    telemetry = relationship("Telemetry", back_populates="device", cascade="all, delete-orphan")
    commands = relationship("Command", back_populates="device", cascade="all, delete-orphan")
    pump_events = relationship("PumpEvent", back_populates="device", cascade="all, delete-orphan")
    alerts = relationship("Alert", back_populates="device", cascade="all, delete-orphan")
    irrigation_config = relationship(
        "IrrigationConfigModel",
        back_populates="device",
        uselist=False,
        cascade="all, delete-orphan",
    )


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), nullable=False, unique=True, index=True)
    role = Column(String(32), nullable=False, default="ADMIN")
    password_hash = Column(String(256), nullable=False)

    commands = relationship("Command", back_populates="user")


class Telemetry(Base):
    __tablename__ = "telemetry"

    # Sử dụng Integer primary_key cho tương thích tự tăng (AUTOINCREMENT) trên cả SQLite và PostgreSQL
    id = Column(Integer, primary_key=True, autoincrement=True)
    device_id = Column(String(64), ForeignKey("devices.id"), nullable=False)
    boot_id = Column(Integer, nullable=False)
    seq = Column(BigInteger, nullable=False)

    # Thời gian đo tại thiết bị (giữ nguyên khi gửi bù; có thể NULL nếu chưa có mốc NTP)
    measured_at = Column(UTCDateTime(), nullable=True)
    # Thời gian server nhận bản tin
    received_at = Column(UTCDateTime(), nullable=False, default=utc_now)

    uptime_ms = Column(BigInteger, nullable=False)
    clock_synced = Column(Boolean, nullable=False, default=False)
    # time_source: 'NTP' | 'INFERRED' | 'UNKNOWN'
    time_source = Column(String(16), nullable=False, default="UNKNOWN")
    # source: 'REAL' | 'SIMULATED'
    source = Column(String(16), nullable=False, default="REAL")

    # Dữ liệu cảm biến
    soil_raw = Column(Integer, nullable=True)
    soil_mv = Column(Integer, nullable=True)
    soil_moisture_index = Column(Float, nullable=True)
    tank_ok = Column(Boolean, nullable=False, default=True)
    pump_output_on = Column(Boolean, nullable=False, default=False)

    # Trạng thái điều khiển bổ sung phục vụ Dashboard & kiểm chứng F3, F5
    control_mode = Column(String(16), nullable=True, default="DISABLED")
    irrigation_state = Column(String(24), nullable=True, default="IDLE")
    cycle_pumped_ms = Column(Integer, nullable=True, default=0)
    safety_flags = Column(JSON, nullable=True)
    is_buffered_replay = Column(Boolean, nullable=False, default=False)

    device = relationship("Device", back_populates="telemetry")

    __table_args__ = (
        UniqueConstraint("device_id", "boot_id", "seq", name="uq_telemetry_device_boot_seq"),
        Index("idx_telemetry_device_measured_at", "device_id", "measured_at"),
    )


class Command(Base):
    __tablename__ = "commands"

    id = Column(String(64), primary_key=True)
    device_id = Column(String(64), ForeignKey("devices.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    type = Column(String(32), nullable=False)  # STOP, SET_MODE, PUMP_ON, PUMP_OFF, UPDATE_CONFIG
    payload = Column(JSON, nullable=True)
    # status: PENDING | ACCEPTED | COMPLETED | REJECTED | TIMEOUT
    status = Column(String(16), nullable=False, default="PENDING", index=True)

    target_boot_id = Column(Integer, nullable=True)
    expires_uptime_ms = Column(BigInteger, nullable=True)

    created_at = Column(UTCDateTime(), nullable=False, default=utc_now)
    acked_at = Column(UTCDateTime(), nullable=True)
    result = Column(Text, nullable=True)

    device = relationship("Device", back_populates="commands")
    user = relationship("User", back_populates="commands")


class PumpEvent(Base):
    __tablename__ = "pump_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    device_id = Column(String(64), ForeignKey("devices.id"), nullable=False, index=True)
    started_at = Column(UTCDateTime(), nullable=False)
    ended_at = Column(UTCDateTime(), nullable=True)
    mode = Column(String(16), nullable=False)
    stop_reason = Column(String(64), nullable=True)

    device = relationship("Device", back_populates="pump_events")


class IrrigationConfigModel(Base):
    __tablename__ = "irrigation_config"

    device_id = Column(String(64), ForeignKey("devices.id"), primary_key=True)
    thresholds = Column(JSON, nullable=False, default=lambda: {"start": 35.0, "stop": 55.0})
    pulse_ms = Column(Integer, nullable=False, default=5000)
    soak_ms = Column(Integer, nullable=False, default=60000)
    max_cycle_ms = Column(Integer, nullable=False, default=20000)
    max_continuous_ms = Column(Integer, nullable=False, default=10000)
    version = Column(Integer, nullable=False, default=1)

    device = relationship("Device", back_populates="irrigation_config")


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    device_id = Column(String(64), ForeignKey("devices.id"), nullable=False, index=True)
    code = Column(String(64), nullable=False, index=True)
    severity = Column(String(16), nullable=False, default="WARNING")  # INFO | WARNING | CRITICAL
    opened_at = Column(UTCDateTime(), nullable=False, default=utc_now)
    closed_at = Column(UTCDateTime(), nullable=True)

    device = relationship("Device", back_populates="alerts")
