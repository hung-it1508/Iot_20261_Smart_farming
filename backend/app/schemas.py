"""
Pydantic v2 Schemas cho dự án Smart Gardening (Validate Telemetry, Command, ACK, Config, Alerts).
"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


class SensorReadingsPayload(BaseModel):
    soil_raw: Optional[int] = None
    soil_mv: Optional[int] = None
    soil_moisture_index: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    tank_ok: bool = True


class DeviceStatePayload(BaseModel):
    control_mode: Literal["DISABLED", "AUTO", "MANUAL"] = "DISABLED"
    irrigation_state: str = "IDLE"
    pump_output_on: bool = False
    cycle_pumped_ms: int = 0
    safety_flags: List[str] = Field(default_factory=list)


class TelemetryIngestPayload(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    boot_id: int = Field(..., ge=0)
    seq: int = Field(..., ge=0)
    uptime_ms: int = Field(..., ge=0)
    measured_at: Optional[datetime] = None
    clock_synced: bool = False
    time_source: Literal["NTP", "INFERRED", "UNKNOWN"] = "UNKNOWN"
    source: str = "REAL"
    is_buffered_replay: bool = False
    sensors: SensorReadingsPayload
    state: Optional[DeviceStatePayload] = None

    @field_validator("source")
    @classmethod
    def normalize_source(cls, v: str) -> str:
        val = (v or "REAL").strip().upper()
        # Chỉ chấp nhận dữ liệu thật từ phần cứng ("REAL" hoặc "EAL" theo đề cương)
        if val in ("REAL", "EAL"):
            return "REAL"
        raise ValueError("Chỉ chấp nhận dữ liệu thật từ thiết bị (source='REAL'). Dữ liệu mô phỏng bị từ chối.")


class CommandCreateRequest(BaseModel):
    type: Literal["STOP", "SET_MODE", "PUMP_ON", "PUMP_OFF", "UPDATE_CONFIG", "CALIBRATE_SOIL"]
    payload: Dict[str, Any] = Field(default_factory=dict)


class SoilCalibrationRequest(BaseModel):
    action: Literal["DRY", "WET", "CUSTOM", "RESET"] = "DRY"
    dry_mv: Optional[int] = Field(default=None, ge=100, le=3100)
    wet_mv: Optional[int] = Field(default=None, ge=100, le=3100)


class CommandAckPayload(BaseModel):
    cmd_id: str
    device_id: str
    boot_id: int
    uptime_ms: int
    acked_at: Optional[datetime] = None
    status: Literal["ACCEPTED", "COMPLETED", "REJECTED"]
    result: Optional[str] = None
    pump_output_on: Optional[bool] = None
    control_mode: Optional[str] = None


class IrrigationConfigUpdate(BaseModel):
    start_threshold: float = Field(default=35.0, ge=5.0, le=90.0)
    stop_threshold: float = Field(default=55.0, ge=10.0, le=95.0)
    pulse_ms: int = Field(default=5000, ge=1000, le=10000)
    soak_ms: int = Field(default=60000, ge=2000, le=600000)
    max_cycle_ms: int = Field(default=20000, ge=5000, le=60000)
    max_continuous_ms: int = Field(default=10000, ge=1000, le=10000)
