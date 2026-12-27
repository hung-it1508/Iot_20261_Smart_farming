"""
Telemetry Ingestion, Retroactive Time Inference (INFERRED), Deduplication,
Alert Rule Engine, and Command ACK Lifecycle Manager.
"""

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import (
    Alert,
    Command,
    Device,
    IrrigationConfigModel,
    PumpEvent,
    Telemetry,
    User,
    utc_now,
)
from ..schemas import CommandAckPayload, CommandCreateRequest, TelemetryIngestPayload
from .realtime_hub import realtime_hub

logger = logging.getLogger("ingestion_service")
DEFAULT_OFFLINE_THRESHOLD_SEC = float(os.getenv("DEVICE_OFFLINE_THRESHOLD_SEC", "15.0"))


class ReliabilityTracker:
    """
    Bộ đếm thống kê độ tin cậy trong bộ nhớ kết hợp truy vấn CSDL để phục vụ chấm điểm N1, N2, N3, N5.
    """

    def __init__(self):
        # Khóa: (device_id, boot_id) -> số bản tin trùng đã bị loại bỏ
        self.duplicates_dropped: Dict[Tuple[str, int], int] = {}
        # Khóa: (device_id, boot_id) -> mốc thời gian khởi động UTC (boot_epoch_utc)
        self.boot_epoch_utc: Dict[Tuple[str, int], datetime] = {}

    def record_duplicate(self, device_id: str, boot_id: int):
        key = (device_id, boot_id)
        self.duplicates_dropped[key] = self.duplicates_dropped.get(key, 0) + 1

    def get_duplicates_for_device(self, device_id: str, boot_id: Optional[int] = None) -> int:
        if boot_id is not None:
            return self.duplicates_dropped.get((device_id, boot_id), 0)
        return sum(cnt for (dev, _), cnt in self.duplicates_dropped.items() if dev == device_id)


reliability_tracker = ReliabilityTracker()


def ensure_default_records(db: Session, default_device_id: str = "esp32-01") -> Device:
    """Khởi tạo sẵn bản ghi thiết bị mặc định, cấu hình tưới AUTO mặc định và tài khoản admin."""
    dev = db.get(Device, default_device_id)
    if dev is None:
        dev = Device(
            id=default_device_id,
            name="Smart Garden Node 01 (XIAO ESP32-C3)",
            location="Khu vực thực nghiệm Nhóm 05 - ĐHBK Hà Nội",
            online=False,
            current_boot_id=None,
        )
        db.add(dev)
        db.flush()

    cfg = db.get(IrrigationConfigModel, default_device_id)
    if cfg is None:
        cfg = IrrigationConfigModel(
            device_id=default_device_id,
            thresholds={"start": 35.0, "stop": 55.0},
            pulse_ms=5000,
            soak_ms=60000,
            max_cycle_ms=20000,
            max_continuous_ms=10000,
            version=1,
        )
        db.add(cfg)

    admin_user = db.scalar(select(User).where(User.username == "admin"))
    if admin_user is None:
        admin_user = User(
            username="admin",
            role="ADMIN",
            password_hash="basic_auth_managed",
        )
        db.add(admin_user)

    db.commit()
    db.refresh(dev)
    return dev


def ingest_telemetry(db: Session, payload: TelemetryIngestPayload) -> Tuple[Optional[Telemetry], bool]:
    """
    Xử lý bản tin Telemetry từ ESP32 (hoặc Simulator):
    1. Đảm bảo thiết bị tồn tại trong bảng DEVICES.
    2. Kiểm tra chống trùng theo UNIQUE(device_id, boot_id, seq) (Yêu cầu F2 & N2).
    3. Xử lý thời gian đo `measured_at` và suy diễn ngược `INFERRED` từ `uptime_ms` nếu mẫu đo trước khi có NTP.
    4. Cập nhật trạng thái PUMP_EVENTS và ALERTS.
    Trả về: (Bản ghi Telemetry, is_duplicate)
    """
    now_utc = utc_now()
    # 0. Chỉ chấp nhận dữ liệu THẬT từ thiết bị
    if payload.source and payload.source != "REAL":
        logger.warning(
            "Bỏ qua bản tin vì source='%s' không phải 'REAL'. Hệ thống chỉ nhận dữ liệu thật từ thiết bị.",
            payload.source,
        )
        return None, False

    dev = db.get(Device, payload.device_id)
    if dev is None:
        dev = ensure_default_records(db, payload.device_id)

    # 1. Kiểm tra trùng lặp (device_id, boot_id, seq)
    existing = db.scalar(
        select(Telemetry).where(
            Telemetry.device_id == payload.device_id,
            Telemetry.boot_id == payload.boot_id,
            Telemetry.seq == payload.seq,
        )
    )
    if existing is not None:
        reliability_tracker.record_duplicate(payload.device_id, payload.boot_id)
        logger.info(
            "Duplicate telemetry ignored: device=%s boot_id=%d seq=%d",
            payload.device_id,
            payload.boot_id,
            payload.seq,
        )
        return existing, True

    # 2. Xác định measured_at & time_source (Theo đúng Mục V & VI của Đề cương)
    boot_key = (payload.device_id, payload.boot_id)
    measured_at: Optional[datetime] = payload.measured_at
    if measured_at is not None:
        if measured_at.tzinfo is None:
            measured_at = measured_at.replace(tzinfo=timezone.utc)
        else:
            measured_at = measured_at.astimezone(timezone.utc)

    time_source = payload.time_source
    clock_synced = payload.clock_synced

    if clock_synced and measured_at is not None:
        # Thiết bị đã có NTP chuẩn -> Tính mốc khởi động boot_epoch_utc = measured_at - uptime_ms
        boot_epoch = measured_at - timedelta(milliseconds=payload.uptime_ms)
        reliability_tracker.boot_epoch_utc[boot_key] = boot_epoch
        time_source = "NTP"

        # Hồi tố (Retroactive Inference) cho các mẫu trước đó trong cùng boot_id chưa có measured_at!
        _backfill_inferred_timestamps(db, payload.device_id, payload.boot_id, boot_epoch)
    else:
        # Mẫu chưa được đồng bộ NTP trên ESP32
        if boot_key in reliability_tracker.boot_epoch_utc:
            # Suy diễn từ mốc boot_epoch_utc đã biết của cùng phiên khởi động
            measured_at = reliability_tracker.boot_epoch_utc[boot_key] + timedelta(
                milliseconds=payload.uptime_ms
            )
            time_source = "INFERRED"
        elif measured_at is not None:
            time_source = "INFERRED"
        elif not payload.is_buffered_replay:
            # Nếu là mẫu trực tuyến vừa gửi tức thì mà ESP32 chưa có NTP (ví dụ Bước 2 chạy offline/LAN):
            # tạo mốc boot_epoch tạm từ thời điểm server nhận để suy diễn cho cả phiên boot_id
            boot_epoch = now_utc - timedelta(milliseconds=payload.uptime_ms)
            reliability_tracker.boot_epoch_utc[boot_key] = boot_epoch
            measured_at = now_utc
            time_source = "INFERRED"
            _backfill_inferred_timestamps(db, payload.device_id, payload.boot_id, boot_epoch)
        else:
            time_source = "UNKNOWN"

    state = payload.state
    control_mode = state.control_mode if state else "DISABLED"
    irrigation_state = state.irrigation_state if state else "IDLE"
    pump_on = state.pump_output_on if state else False
    cycle_pumped_ms = state.cycle_pumped_ms if state else 0
    safety_flags = state.safety_flags if state else []

    # 3. Theo dõi sự kiện bật/tắt máy bơm (Bảng PUMP_EVENTS)
    _update_pump_events(
        db=db,
        device_id=payload.device_id,
        pump_on=pump_on,
        control_mode=control_mode,
        safety_flags=safety_flags,
        event_time=measured_at or now_utc,
    )

    # 4. Áp dụng hiệu chuẩn cảm biến đất (nếu người dùng đã hiệu chuẩn trên Dashboard) & lưu TELEMETRY
    soil_mv = payload.sensors.soil_mv
    soil_moisture_index = payload.sensors.soil_moisture_index
    cfg = db.get(IrrigationConfigModel, payload.device_id)
    if (
        cfg is not None
        and isinstance(cfg.thresholds, dict)
        and cfg.thresholds.get("soil_calibrated")
        and soil_mv is not None
        and 100 <= soil_mv <= 3100
        and "SOIL_SENSOR_ERROR" not in safety_flags
    ):
        dry_mv = int(cfg.thresholds.get("soil_dry_mv", 2450))
        wet_mv = int(cfg.thresholds.get("soil_wet_mv", 1250))
        if dry_mv > wet_mv + 100:
            pct = (dry_mv - soil_mv) * 100.0 / float(dry_mv - wet_mv)
            soil_moisture_index = round(max(0.0, min(100.0, pct)), 1)

    effective_tank_ok = bool(payload.sensors.tank_ok) and ("LOW_WATER" not in safety_flags)

    row = Telemetry(
        device_id=payload.device_id,
        boot_id=payload.boot_id,
        seq=payload.seq,
        measured_at=measured_at,
        received_at=now_utc,
        uptime_ms=payload.uptime_ms,
        clock_synced=clock_synced,
        time_source=time_source,
        source="REAL",
        soil_raw=payload.sensors.soil_raw,
        soil_mv=soil_mv,
        soil_moisture_index=soil_moisture_index,
        tank_ok=effective_tank_ok,
        pump_output_on=pump_on,
        control_mode=control_mode,
        irrigation_state=irrigation_state,
        cycle_pumped_ms=cycle_pumped_ms,
        safety_flags=safety_flags,
        is_buffered_replay=payload.is_buffered_replay,
    )
    db.add(row)

    # 5. Cập nhật trạng thái thiết bị (DEVICES)
    dev.online = True
    dev.current_boot_id = payload.boot_id
    dev.last_seen_at = now_utc

    # 6. Đánh giá quy tắc cảnh báo tự động (Bảng ALERTS)
    _evaluate_alert_rules(
        db=db,
        device_id=payload.device_id,
        tank_ok=effective_tank_ok,
        safety_flags=safety_flags,
        now_utc=now_utc,
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        reliability_tracker.record_duplicate(payload.device_id, payload.boot_id)
        logger.info(
            "Concurrent duplicate telemetry ignored: device=%s boot_id=%d seq=%d",
            payload.device_id,
            payload.boot_id,
            payload.seq,
        )
        existing_row = db.scalar(
            select(Telemetry).where(
                Telemetry.device_id == payload.device_id,
                Telemetry.boot_id == payload.boot_id,
                Telemetry.seq == payload.seq,
            )
        )
        return existing_row, True

    db.refresh(row)
    emit_device_realtime_update(
        db,
        payload.device_id,
        "telemetry",
        {"telemetry": serialize_telemetry(row)},
    )
    return row, False


def _backfill_inferred_timestamps(
    db: Session, device_id: str, boot_id: int, boot_epoch: datetime
):
    """Điền thời gian suy diễn (INFERRED) cho các bản ghi trước đó trong cùng boot_id có measured_at = NULL."""
    null_rows = db.scalars(
        select(Telemetry).where(
            Telemetry.device_id == device_id,
            Telemetry.boot_id == boot_id,
            Telemetry.measured_at.is_(None),
        )
    ).all()
    for r in null_rows:
        r.measured_at = boot_epoch + timedelta(milliseconds=r.uptime_ms)
        r.time_source = "INFERRED"


def _update_pump_events(
    db: Session,
    device_id: str,
    pump_on: bool,
    control_mode: str,
    safety_flags: List[str],
    event_time: datetime,
):
    open_evt = db.scalar(
        select(PumpEvent)
        .where(PumpEvent.device_id == device_id, PumpEvent.ended_at.is_(None))
        .order_by(PumpEvent.id.desc())
    )
    if pump_on and open_evt is None:
        db.add(
            PumpEvent(
                device_id=device_id,
                started_at=event_time,
                ended_at=None,
                mode=control_mode,
                stop_reason=None,
            )
        )
    elif not pump_on and open_evt is not None:
        open_evt.ended_at = event_time
        if "LOW_WATER" in safety_flags:
            open_evt.stop_reason = "LOW_WATER_INTERLOCK"
        elif "HW_10S_CUTOFF" in safety_flags:
            open_evt.stop_reason = "MAX_CONTINUOUS_10S_CUTOFF"
        elif control_mode == "DISABLED":
            open_evt.stop_reason = "STOP_OR_DISABLED"
        else:
            open_evt.stop_reason = "PULSE_COMPLETED"


def _evaluate_alert_rules(
    db: Session,
    device_id: str,
    tank_ok: bool,
    safety_flags: List[str],
    now_utc: datetime,
):
    active_Flags = set(safety_flags or [])
    if not tank_ok:
        active_Flags.add("LOW_WATER")

    rules = [
        ("LOW_WATER", "CRITICAL", "LOW_WATER" in active_Flags),
        ("SOIL_SENSOR_ERROR", "CRITICAL", "SOIL_SENSOR_ERROR" in active_Flags),
        ("MAX_CYCLE_EXCEEDED", "WARNING", "MAX_CYCLE_EXCEEDED" in active_Flags),
        ("HW_10S_CUTOFF", "WARNING", "HW_10S_CUTOFF" in active_Flags),
    ]

    for code, severity, is_active in rules:
        open_alert = db.scalar(
            select(Alert).where(
                Alert.device_id == device_id,
                Alert.code == code,
                Alert.closed_at.is_(None),
            )
        )
        if is_active and open_alert is None:
            db.add(
                Alert(
                    device_id=device_id,
                    code=code,
                    severity=severity,
                    opened_at=now_utc,
                    closed_at=None,
                )
            )
        elif not is_active and open_alert is not None:
            open_alert.closed_at = now_utc

    # Nếu thiết bị vừa gửi telemetry nghĩa là thiết bị đang ONLINE -> đóng cảnh báo DEVICE_OFFLINE nếu có
    offline_alert = db.scalar(
        select(Alert).where(
            Alert.device_id == device_id,
            Alert.code == "DEVICE_OFFLINE",
            Alert.closed_at.is_(None),
        )
    )
    if offline_alert is not None:
        offline_alert.closed_at = now_utc


def create_command_record(
    db: Session,
    device_id: str,
    req: CommandCreateRequest,
    username: str = "admin",
) -> Tuple[Command, Dict[str, Any]]:
    """Tạo bản ghi lệnh ở trạng thái PENDING và trả về gói tin JSON chuẩn để bắn qua MQTT."""
    dev = db.get(Device, device_id)
    if dev is None:
        dev = ensure_default_records(db, device_id)

    user = db.scalar(select(User).where(User.username == username))
    latest_tel = db.scalar(
        select(Telemetry)
        .where(Telemetry.device_id == device_id)
        .order_by(Telemetry.id.desc())
        .limit(1)
    )

    target_boot_id = dev.current_boot_id
    # Hạn dùng của lệnh tính theo uptime_ms (hiện tại + 60,000 ms)
    expires_uptime_ms = (latest_tel.uptime_ms + 60000) if latest_tel is not None else None

    cmd_id = f"cmd-{uuid.uuid4().hex[:12]}"
    now_utc = utc_now()

    cmd = Command(
        id=cmd_id,
        device_id=device_id,
        user_id=user.id if user else None,
        type=req.type,
        payload=req.payload,
        status="PENDING",
        target_boot_id=target_boot_id,
        expires_uptime_ms=expires_uptime_ms,
        created_at=now_utc,
        acked_at=None,
        result=None,
    )
    db.add(cmd)
    db.commit()
    db.refresh(cmd)

    mqtt_dict = {
        "cmd_id": cmd.id,
        "device_id": cmd.device_id,
        "target_boot_id": cmd.target_boot_id,
        "type": cmd.type,
        "payload": cmd.payload or {},
        "issued_at": now_utc.isoformat(),
        "expires_uptime_ms": cmd.expires_uptime_ms,
    }
    return cmd, mqtt_dict


def process_command_ack(db: Session, ack: CommandAckPayload) -> Optional[Command]:
    """Cập nhật trạng thái lệnh khi nhận bản tin ACK từ ESP32 (ACCEPTED / COMPLETED / REJECTED)."""
    cmd = db.get(Command, ack.cmd_id)
    if cmd is None:
        logger.warning("Received ACK for unknown cmd_id=%s", ack.cmd_id)
        return None

    if ack.device_id != cmd.device_id:
        logger.warning("Ignoring ACK from a different device")
        return None
    if cmd.type != "STOP" and cmd.target_boot_id is not None and ack.boot_id != cmd.target_boot_id:
        logger.warning("Ignoring ACK from a different boot")
        return None
    if cmd.status in ("COMPLETED", "REJECTED"):
        return cmd

    cmd.status = ack.status
    cmd.acked_at = utc_now()
    cmd.result = ack.result
    db.commit()
    db.refresh(cmd)
    emit_device_realtime_update(
        db,
        ack.device_id,
        "ack",
        {"ack": ack.model_dump(mode="json")},
    )
    return cmd


def expire_timed_out_commands(db: Session, timeout_sec: float = 5.0) -> int:
    """Chuyển các lệnh PENDING quá hạn sang trạng thái TIMEOUT (Yêu cầu F4)."""
    now_utc = utc_now()
    cutoff_pending = now_utc - timedelta(seconds=timeout_sec)
    # Với lệnh đã ACCEPTED (ví dụ đang chạy bơm 5s-10s), hạn chờ COMPLETED là 15 giây
    cutoff_accepted = now_utc - timedelta(seconds=max(timeout_sec, 15.0))

    pending_cmds = db.scalars(
        select(Command).where(Command.status == "PENDING", Command.created_at < cutoff_pending)
    ).all()
    accepted_cmds = db.scalars(
        select(Command).where(Command.status == "ACCEPTED", Command.created_at < cutoff_accepted)
    ).all()

    count = 0
    for c in pending_cmds + accepted_cmds:
        c.status = "TIMEOUT"
        c.result = "COMMAND_ACK_TIMEOUT"
        count += 1

    if count > 0:
        db.commit()
    return count


def compute_reliability_metrics(db: Session, device_id: str, boot_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Tính toán bộ chỉ số thực nghiệm cho N1, N2, N3, N5:
    - Tổng số mẫu đã lưu, số mẫu gửi bù (replay), số bản tin trùng đã loại bỏ.
    - Phát hiện các số thứ tự `seq` bị thiếu (missing sequences) trong phiên `boot_id`.
    - Phân vị thứ 95 (p95) của độ trễ Telemetry (received_at - measured_at) và độ trễ lệnh STOP.
    """
    dev = db.get(Device, device_id)
    target_boot = boot_id if boot_id is not None else (dev.current_boot_id if dev else None)

    query = select(Telemetry).where(
        Telemetry.device_id == device_id,
        Telemetry.source == "REAL",
    )
    if target_boot is not None:
        query = query.where(Telemetry.boot_id == target_boot)
    rows = db.scalars(query.order_by(Telemetry.seq.asc())).all()

    seqs = [int(r.seq) for r in rows]
    missing_seqs: List[int] = []
    if len(seqs) >= 2:
        seq_set = set(seqs)
        min_s, max_s = seqs[0], seqs[-1]
        for s in range(min_s, max_s + 1):
            if s not in seq_set:
                missing_seqs.append(s)

    expected_count = (seqs[-1] - seqs[0] + 1) if seqs else 0
    unique_saved = len(seqs)
    delivery_ratio_pct = (unique_saved / expected_count * 100.0) if expected_count > 0 else 100.0

    # Tính độ trễ N1 trên các mẫu trực tuyến (is_buffered_replay == False và có measured_at)
    online_latencies_ms: List[float] = []
    for r in rows[-100:]:
        if not r.is_buffered_replay and r.measured_at is not None and r.received_at is not None:
            m_at = r.measured_at if r.measured_at.tzinfo else r.measured_at.replace(tzinfo=timezone.utc)
            r_at = r.received_at if r.received_at.tzinfo else r.received_at.replace(tzinfo=timezone.utc)
            lat_ms = max(0.0, (r_at - m_at).total_seconds() * 1000.0)
            online_latencies_ms.append(lat_ms)

    p95_telemetry_ms = _percentile(online_latencies_ms, 95) if online_latencies_ms else None

    # Tính độ trễ lệnh STOP (N3)
    stop_cmds = db.scalars(
        select(Command)
        .where(
            Command.device_id == device_id,
            Command.type == "STOP",
            Command.status == "COMPLETED",
            Command.acked_at.is_not(None),
        )
        .order_by(Command.created_at.desc())
        .limit(50)
    ).all()
    stop_latencies_ms: List[float] = []
    for c in stop_cmds:
        c_at = c.created_at if c.created_at.tzinfo else c.created_at.replace(tzinfo=timezone.utc)
        a_at = c.acked_at if c.acked_at.tzinfo else c.acked_at.replace(tzinfo=timezone.utc)
        stop_latencies_ms.append(max(0.0, (a_at - c_at).total_seconds() * 1000.0))

    p95_stop_ms = _percentile(stop_latencies_ms, 95) if stop_latencies_ms else None

    return {
        "device_id": device_id,
        "boot_id": target_boot,
        "unique_samples_saved": unique_saved,
        "expected_samples_in_seq_range": expected_count,
        "delivery_ratio_pct": round(delivery_ratio_pct, 2),
        "missing_seq_count": len(missing_seqs),
        "missing_seq_list": missing_seqs[:50],
        "duplicates_dropped_count": reliability_tracker.get_duplicates_for_device(device_id, target_boot),
        "buffered_replay_samples_count": sum(1 for r in rows if r.is_buffered_replay),
        "n1_online_telemetry_p95_ms": round(p95_telemetry_ms, 2) if p95_telemetry_ms is not None else None,
        "n1_sample_size": len(online_latencies_ms),
        "n3_stop_command_p95_ms": round(p95_stop_ms, 2) if p95_stop_ms is not None else None,
        "n3_sample_size": len(stop_latencies_ms),
    }


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = int(round((pct / 100.0) * (len(sorted_vals) - 1)))
    idx = max(0, min(len(sorted_vals) - 1, idx))
    return sorted_vals[idx]


def serialize_telemetry(r: Telemetry) -> Dict[str, Any]:
    """Serialize a Telemetry ORM record into the Dashboard/API dict format."""
    return {
        "id": r.id,
        "device_id": r.device_id,
        "boot_id": r.boot_id,
        "seq": r.seq,
        "measured_at": r.measured_at,
        "received_at": r.received_at,
        "uptime_ms": r.uptime_ms,
        "clock_synced": r.clock_synced,
        "time_source": r.time_source,
        "source": r.source,
        "is_buffered_replay": r.is_buffered_replay,
        "sensors": {
            "soil_raw": r.soil_raw,
            "soil_mv": r.soil_mv,
            "soil_moisture_index": r.soil_moisture_index,
            "tank_ok": r.tank_ok,
        },
        "state": {
            "control_mode": r.control_mode,
            "irrigation_state": r.irrigation_state,
            "pump_output_on": r.pump_output_on,
            "cycle_pumped_ms": r.cycle_pumped_ms,
            "safety_flags": r.safety_flags or [],
        },
    }


def serialize_command(c: Command) -> Dict[str, Any]:
    """Serialize a Command ORM record into the Dashboard/API dict format."""
    return {
        "id": c.id,
        "device_id": c.device_id,
        "type": c.type,
        "payload": c.payload or {},
        "status": c.status,
        "target_boot_id": c.target_boot_id,
        "expires_uptime_ms": c.expires_uptime_ms,
        "created_at": c.created_at,
        "acked_at": c.acked_at,
        "result": c.result,
    }


def build_device_summary_dict(
    db: Session,
    device_id: str,
    offline_threshold_sec: float = DEFAULT_OFFLINE_THRESHOLD_SEC,
) -> Dict[str, Any]:
    """Build the device summary payload shared between GET /summary and SSE updates."""
    dev = db.get(Device, device_id)
    if dev is None:
        dev = ensure_default_records(db, device_id)

    now_utc = utc_now()
    last_seen = dev.last_seen_at
    if last_seen is not None and last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    if not last_seen or (now_utc - last_seen).total_seconds() > offline_threshold_sec:
        if dev.online:
            dev.online = False
            db.commit()

    latest_tel = db.scalar(
        select(Telemetry)
        .where(Telemetry.device_id == device_id, Telemetry.source == "REAL")
        .order_by(Telemetry.id.desc())
        .limit(1)
    )
    cfg = db.get(IrrigationConfigModel, device_id)
    open_alerts = db.scalars(
        select(Alert)
        .where(Alert.device_id == device_id, Alert.closed_at.is_(None))
        .order_by(Alert.opened_at.desc())
    ).all()
    recent_commands = db.scalars(
        select(Command)
        .where(Command.device_id == device_id)
        .order_by(Command.created_at.desc())
        .limit(5)
    ).all()

    return {
        "device": {
            "id": dev.id,
            "name": dev.name,
            "location": dev.location,
            "online": dev.online,
            "connected": dev.online,
            "status_text": "ĐÃ KẾT NỐI (ONLINE)" if dev.online else "THIẾT BỊ CHƯA ĐƯỢC KẾT NỐI",
            "current_boot_id": dev.current_boot_id,
            "last_seen_at": dev.last_seen_at,
        },
        "latest_telemetry": serialize_telemetry(latest_tel) if latest_tel else None,
        "config": {
            "thresholds": cfg.thresholds if cfg else {"start": 35.0, "stop": 55.0},
            "soil_calibration": {
                "dry_mv": int((cfg.thresholds or {}).get("soil_dry_mv", 2450)) if cfg else 2450,
                "wet_mv": int((cfg.thresholds or {}).get("soil_wet_mv", 1250)) if cfg else 1250,
            },
            "pulse_ms": cfg.pulse_ms if cfg else 5000,
            "soak_ms": cfg.soak_ms if cfg else 60000,
            "max_cycle_ms": cfg.max_cycle_ms if cfg else 20000,
            "max_continuous_ms": cfg.max_continuous_ms if cfg else 10000,
            "version": cfg.version if cfg else 1,
        },
        "open_alerts": [
            {
                "id": a.id,
                "code": a.code,
                "severity": a.severity,
                "opened_at": a.opened_at,
            }
            for a in open_alerts
        ],
        "recent_commands": [serialize_command(c) for c in recent_commands],
    }


def emit_device_realtime_update(
    db: Session,
    device_id: str,
    event_type: str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Publish a real-time summary snapshot to SSE subscribers when any are active."""
    if not realtime_hub.has_subscribers(device_id):
        return
    summary = build_device_summary_dict(db, device_id)
    realtime_hub.publish(device_id, event_type, {"summary": summary, **(extra or {})})
