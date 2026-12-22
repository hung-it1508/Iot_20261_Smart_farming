"""
FastAPI Main Application - Smart Gardening Backend (Bước 3 / Phase 3).
Tích hợp:
- 7 bảng CSDL chuẩn ERD (SQLite WAL mode / PostgreSQL).
- Embedded MQTT v3.1.1 Broker (tự động chạy trên cổng 1883 nếu chưa bật Mosquitto ngoài).
- MQTT Subscriber/Publisher (Telemetry, Command, ACK, Status LWT).
- Khử trùng lặp UNIQUE(device_id, boot_id, seq) và suy diễn thời gian measured_at (INFERRED).
- REST API cho Dashboard, Quản lý lệnh, Cảnh báo, Thống kê N1-N5 và Xuất file CSV (F6).
"""

import asyncio
import csv
import io
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from pathlib import Path
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import verify_operator_auth
from .database import Base, SessionLocal, engine, get_db
from .models import Alert, Command, Device, IrrigationConfigModel, PumpEvent, Telemetry, utc_now
from .schemas import (
    CommandAckPayload,
    CommandCreateRequest,
    IrrigationConfigUpdate,
    SoilCalibrationRequest,
    TelemetryIngestPayload,
)
from .services.embedded_mqtt_broker import EmbeddedMqttBroker
from .services.ingestion_service import (
    build_device_summary_dict,
    compute_reliability_metrics,
    create_command_record,
    emit_device_realtime_update,
    ensure_default_records,
    expire_timed_out_commands,
    ingest_telemetry,
    process_command_ack,
    serialize_command,
    serialize_telemetry,
)
from .services.mqtt_service import mqtt_service
from .services.realtime_hub import realtime_hub

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("smart_gardening_api")

DEFAULT_DEVICE_ID = os.getenv("DEFAULT_DEVICE_ID", "esp32-01")
COMMAND_ACK_TIMEOUT_SEC = float(os.getenv("COMMAND_ACK_TIMEOUT_SEC", "5.0"))
DEVICE_OFFLINE_THRESHOLD_SEC = float(os.getenv("DEVICE_OFFLINE_THRESHOLD_SEC", "15.0"))
VN_TZ = timezone(timedelta(hours=7))


def _format_vn_iso(dt: Optional[datetime]) -> str:
    """Format a UTC or naive datetime into Vietnam timezone (+07:00) ISO-8601 string."""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN_TZ).isoformat()

embedded_broker = EmbeddedMqttBroker(
    host="0.0.0.0",
    port=int(os.getenv("MQTT_BROKER_PORT", "1883")),
)


async def _device_and_command_worker(stop_event: asyncio.Event):
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                timed_out_count = expire_timed_out_commands(db, timeout_sec=COMMAND_ACK_TIMEOUT_SEC)
                now_utc = utc_now()
                offline_ids: List[str] = []
                active_devices = db.scalars(select(Device).where(Device.online.is_(True))).all()
                for d in active_devices:
                    last_seen = d.last_seen_at
                    if last_seen is not None and last_seen.tzinfo is None:
                        last_seen = last_seen.replace(tzinfo=timezone.utc)
                    if not last_seen or (now_utc - last_seen).total_seconds() > DEVICE_OFFLINE_THRESHOLD_SEC:
                        d.online = False
                        offline_ids.append(d.id)
                        logger.info("Thiết bị %s quá hạn %.0fs không có tín hiệu thật -> CHƯA KẾT NỐI", d.id, DEVICE_OFFLINE_THRESHOLD_SEC)
                db.commit()
                if offline_ids or timed_out_count > 0:
                    notify_ids = set(offline_ids)
                    if timed_out_count > 0:
                        notify_ids.add(DEFAULT_DEVICE_ID)
                    for dev_id in notify_ids:
                        emit_device_realtime_update(db, dev_id, "status")
        except Exception as exc:
            logger.debug("Worker loop error: %s", exc)
        await asyncio.sleep(2.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Tạo toàn bộ 7 bảng CSDL theo ERD
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        dev = ensure_default_records(db, DEFAULT_DEVICE_ID)
        # Mặc định khởi động: thiết bị chưa kết nối cho đến khi nhận được dữ liệu thực tế
        dev.online = False
        db.commit()

    # 2. Gắn event loop cho RealtimeHub để đẩy SSE tức thì
    realtime_hub.bind_loop(asyncio.get_running_loop())

    # 3. Khởi chạy Embedded MQTT Broker trên cổng 1883 nếu máy chưa bật Mosquitto
    await embedded_broker.start_if_needed()

    # 4. Kết nối MQTT Subscriber/Publisher của Backend
    mqtt_service.start()

    # 5. Khởi chạy worker quét lệnh quá hạn và kiểm tra trạng thái thiết bị thời gian thực
    stop_event = asyncio.Event()
    worker_task = asyncio.create_task(_device_and_command_worker(stop_event))

    yield

    stop_event.set()
    realtime_hub.shutdown()
    worker_task.cancel()
    mqtt_service.stop()
    await embedded_broker.stop()


app = FastAPI(
    title="Smart Gardening IoT Backend API",
    description="Backend FastAPI + SQLite/PostgreSQL 7 bảng + MQTT cho dự án Smart Gardening (Nhóm 05 - ĐHBK Hà Nội)",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
DOCS_DIR = Path(__file__).resolve().parent.parent.parent / "docs"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_dashboard():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "Smart Gardening Backend Running. Open /docs for Swagger UI."}


@app.get("/diagram", include_in_schema=False)
def serve_circuit_diagram():
    diag_file = DOCS_DIR / "circuit_diagram.html"
    if diag_file.exists():
        return FileResponse(str(diag_file))
    raise HTTPException(status_code=404, detail="Sơ đồ mạch circuit_diagram.html không tìm thấy")


# ============================================================================
# 1. HEALTH & SYSTEM OVERVIEW
# ============================================================================
@app.get("/api/v1/health", tags=["System"])
def health_check():
    return {
        "status": "ok",
        "mqtt_connected": mqtt_service.connected,
        "mqtt_port": embedded_broker.port,
        "default_device_id": DEFAULT_DEVICE_ID,
    }


@app.get("/api/v1/devices/{device_id}/summary", tags=["Monitoring (F1, F3)"])
def get_device_summary(device_id: str, db: Session = Depends(get_db)):
    return build_device_summary_dict(db, device_id, DEVICE_OFFLINE_THRESHOLD_SEC)


@app.get("/api/v1/devices/{device_id}/stream", tags=["Monitoring (F1, F3)"])
async def stream_device_events(
    device_id: str,
    request: Request,
    max_events: Optional[int] = Query(default=None, ge=1, le=100),
):
    """Stream real-time device summary, telemetry, ACK, and status events via SSE."""
    queue = realtime_hub.subscribe(device_id)

    async def event_generator():
        sent_count = 0
        try:
            with SessionLocal() as db:
                init_summary = build_device_summary_dict(db, device_id, DEVICE_OFFLINE_THRESHOLD_SEC)
            init_payload = jsonable_encoder(
                {
                    "event": "snapshot",
                    "device_id": device_id,
                    "sent_at": utc_now().isoformat(),
                    "summary": init_summary,
                }
            )
            yield f"data: {json.dumps(init_payload)}\n\n"
            sent_count += 1
            if max_events is not None and sent_count >= max_events:
                return

            while not realtime_hub.is_closing:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"
                sent_count += 1
                if max_events is not None and sent_count >= max_events:
                    break
        finally:
            realtime_hub.unsubscribe(device_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============================================================================
# 2. TELEMETRY HISTORY & INGESTION (F1, F2, F3)
# ============================================================================
@app.get("/api/v1/devices/{device_id}/telemetry", tags=["Monitoring (F1, F3)"])
def get_telemetry_history(
    device_id: str,
    limit: int = Query(default=100, ge=1, le=2000),
    boot_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """
    Lấy lịch sử chuỗi thời gian phục vụ vẽ biểu đồ theo `measured_at` (chỉ lấy dữ liệu thật source='REAL').
    """
    stmt = select(Telemetry).where(
        Telemetry.device_id == device_id,
        Telemetry.source == "REAL",
    )
    if boot_id is not None:
        stmt = stmt.where(Telemetry.boot_id == boot_id)
    rows = db.scalars(stmt.order_by(Telemetry.id.desc()).limit(limit)).all()
    # Đảo lại theo thứ tự thời gian tăng dần để vẽ biểu đồ
    rows.reverse()
    return {
        "device_id": device_id,
        "count": len(rows),
        "items": [_serialize_telemetry(r) for r in rows],
    }


@app.post("/api/v1/devices/{device_id}/telemetry", tags=["Monitoring (F1, F3)"])
def post_telemetry_http(
    device_id: str,
    payload: TelemetryIngestPayload,
    db: Session = Depends(get_db),
):
    """Endpoint hỗ trợ nạp Telemetry qua HTTP từ phần cứng hoặc USB-Serial Bridge (chỉ nhận source='REAL')."""
    if payload.source and payload.source != "REAL":
        raise HTTPException(
            status_code=400,
            detail="Hệ thống chỉ nhận dữ liệu thật từ thiết bị (source='REAL'). Các kịch bản giả lập bị từ chối."
        )
    payload.device_id = device_id
    payload.source = "REAL"
    row, is_dup = ingest_telemetry(db, payload)
    return {
        "status": "duplicate_ignored" if is_dup else "stored",
        "is_duplicate": is_dup,
        "telemetry": _serialize_telemetry(row) if row else None,
    }


# ============================================================================
# 3. REMOTE CONTROL COMMANDS & ACK LIFECYCLE (F4, N3)
# ============================================================================
@app.post("/api/v1/devices/{device_id}/commands", tags=["Remote Control (F4)"])
def send_device_command(
    device_id: str,
    req: CommandCreateRequest,
    username: str = Depends(verify_operator_auth),
    db: Session = Depends(get_db),
):
    """
    Gửi lệnh điều khiển xuống ESP32 qua MQTT (`STOP`, `SET_MODE`, `PUMP_ON`, `PUMP_OFF`, `UPDATE_CONFIG`).
    Chỉ thiết bị phần cứng thật mới tiếp nhận và phản hồi ACK. Không dùng ACK giả lập.
    Yêu cầu xác thực HTTP Basic (Mặc định: `admin` / `smartgarden123`).
    """
    dev = db.get(Device, device_id)
    cmd, mqtt_dict = create_command_record(db, device_id, req, username=username)
    published = mqtt_service.publish_command(device_id, mqtt_dict)
    emit_device_realtime_update(db, device_id, "command")

    is_online = bool(dev.online) if dev else False
    return {
        "command": _serialize_command(cmd),
        "mqtt_published": published,
        "device_connected": is_online,
        "note": "Lệnh đã được phát qua MQTT. Đang chờ phản hồi ACK từ phần cứng ESP32."
        if is_online
        else "Thiết bị chưa được kết nối! Lệnh đang chờ trong hàng đợi và sẽ tự động timeout nếu không có thiết bị thật nhận.",
    }


@app.get("/api/v1/devices/{device_id}/commands", tags=["Remote Control (F4)"])
def list_device_commands(
    device_id: str,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    expire_timed_out_commands(db, timeout_sec=COMMAND_ACK_TIMEOUT_SEC)
    rows = db.scalars(
        select(Command)
        .where(Command.device_id == device_id)
        .order_by(Command.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "device_id": device_id,
        "count": len(rows),
        "items": [_serialize_command(c) for c in rows],
    }


@app.get("/api/v1/devices/{device_id}/commands/{cmd_id}", tags=["Remote Control (F4)"])
def get_command_status(device_id: str, cmd_id: str, db: Session = Depends(get_db)):
    expire_timed_out_commands(db, timeout_sec=COMMAND_ACK_TIMEOUT_SEC)
    cmd = db.get(Command, cmd_id)
    if cmd is None or cmd.device_id != device_id:
        raise HTTPException(status_code=404, detail="Command not found")
    return _serialize_command(cmd)


# ============================================================================
# 4. IRRIGATION CONFIGURATION & ALERTS (F3, F5)
# ============================================================================
@app.put("/api/v1/devices/{device_id}/config", tags=["Configuration (F5)"])
def update_irrigation_config(
    device_id: str,
    cfg_in: IrrigationConfigUpdate,
    username: str = Depends(verify_operator_auth),
    db: Session = Depends(get_db),
):
    if cfg_in.stop_threshold <= cfg_in.start_threshold + 5.0:
        raise HTTPException(
            status_code=400,
            detail="stop_threshold must be at least 5% higher than start_threshold",
        )

    ensure_default_records(db, device_id)
    cfg = db.get(IrrigationConfigModel, device_id)
    merged_th = dict(cfg.thresholds or {})
    merged_th["start"] = cfg_in.start_threshold
    merged_th["stop"] = cfg_in.stop_threshold
    cfg.thresholds = merged_th
    cfg.pulse_ms = cfg_in.pulse_ms
    cfg.soak_ms = cfg_in.soak_ms
    cfg.max_cycle_ms = cfg_in.max_cycle_ms
    cfg.max_continuous_ms = min(cfg_in.max_continuous_ms, 10000)
    cfg.version += 1
    db.commit()
    db.refresh(cfg)

    # Tự động phát lệnh UPDATE_CONFIG xuống ESP32 qua MQTT
    cmd_req = CommandCreateRequest(
        type="UPDATE_CONFIG",
        payload={
            "start_threshold": cfg_in.start_threshold,
            "stop_threshold": cfg_in.stop_threshold,
            "pulse_ms": cfg.pulse_ms,
            "soak_ms": cfg_in.soak_ms,
            "max_cycle_ms": cfg.max_cycle_ms,
            "version": cfg.version,
        },
    )
    cmd, mqtt_dict = create_command_record(db, device_id, cmd_req, username=username)
    mqtt_service.publish_command(device_id, mqtt_dict)
    emit_device_realtime_update(db, device_id, "config")

    return {
        "config": {
            "device_id": cfg.device_id,
            "thresholds": cfg.thresholds,
            "soil_calibration": {
                "dry_mv": int(cfg.thresholds.get("soil_dry_mv", 2450)),
                "wet_mv": int(cfg.thresholds.get("soil_wet_mv", 1250)),
            },
            "pulse_ms": cfg.pulse_ms,
            "soak_ms": cfg.soak_ms,
            "max_cycle_ms": cfg.max_cycle_ms,
            "max_continuous_ms": cfg.max_continuous_ms,
            "version": cfg.version,
        },
        "sync_command": _serialize_command(cmd),
    }


@app.post("/api/v1/devices/{device_id}/calibrate-soil", tags=["Configuration (F5)"])
def calibrate_soil_sensor(
    device_id: str,
    req: SoilCalibrationRequest,
    username: str = Depends(verify_operator_auth),
    db: Session = Depends(get_db),
):
    """
    Hiệu chuẩn mốc điện áp cảm biến độ ẩm đất trực tiếp từ Web Dashboard (thay thế lệnh 'D'/'W' trên Serial Monitor):
    - `DRY`   : Lấy giá trị `soil_mv` hiện tại làm mốc đất khô (0%).
    - `WET`   : Lấy giá trị `soil_mv` hiện tại làm mốc đất ướt / ngập nước (100%).
    - `CUSTOM`: Nhập trực tiếp `dry_mv` và `wet_mv`.
    - `RESET` : Khôi phục mốc mặc định (`dry_mv = 2450 mV`, `wet_mv = 1250 mV`).
    Đồng thời phát lệnh `CALIBRATE_SOIL` qua MQTT xuống ESP32 để lưu vào Flash NVS.
    """
    ensure_default_records(db, device_id)
    cfg = db.get(IrrigationConfigModel, device_id)
    merged_th = dict(cfg.thresholds or {"start": 35.0, "stop": 55.0})

    cur_dry = int(merged_th.get("soil_dry_mv", 2450))
    cur_wet = int(merged_th.get("soil_wet_mv", 1250))

    latest_tel = db.scalar(
        select(Telemetry)
        .where(Telemetry.device_id == device_id, Telemetry.source == "REAL")
        .order_by(Telemetry.id.desc())
        .limit(1)
    )
    live_mv = latest_tel.soil_mv if latest_tel is not None else None

    action = req.action.upper()
    if action == "RESET":
        new_dry = 2450
        new_wet = 1250
        merged_th["soil_calibrated"] = True
    elif action == "DRY":
        target_dry = req.dry_mv if req.dry_mv is not None else live_mv
        if target_dry is None:
            raise HTTPException(
                status_code=400,
                detail="Chưa có số đo điện áp (mV) từ cảm biến để lấy mốc KHÔ.",
            )
        if target_dry < 100 or target_dry > 3100:
            raise HTTPException(
                status_code=400,
                detail=f"Điện áp hiện tại ({target_dry} mV) nằm ngoài vùng hợp lệ (100–3100 mV).",
            )
        new_dry = int(target_dry)
        new_wet = cur_wet
        if new_dry <= new_wet + 100:
            raise HTTPException(
                status_code=400,
                detail=f"Điện áp mốc KHÔ ({new_dry} mV) phải lớn hơn mốc ƯỚT hiện tại ({new_wet} mV) ít nhất 100 mV.",
            )
        merged_th["soil_calibrated"] = True
    elif action == "WET":
        target_wet = req.wet_mv if req.wet_mv is not None else live_mv
        if target_wet is None:
            raise HTTPException(
                status_code=400,
                detail="Chưa có số đo điện áp (mV) từ cảm biến để lấy mốc ƯỚT.",
            )
        if target_wet < 100 or target_wet > 3100:
            raise HTTPException(
                status_code=400,
                detail=f"Điện áp hiện tại ({target_wet} mV) nằm ngoài vùng hợp lệ (100–3100 mV).",
            )
        new_dry = cur_dry
        new_wet = int(target_wet)
        if new_wet >= new_dry - 100:
            raise HTTPException(
                status_code=400,
                detail=f"Điện áp mốc ƯỚT ({new_wet} mV) phải nhỏ hơn mốc KHÔ hiện tại ({new_dry} mV) ít nhất 100 mV.",
            )
        merged_th["soil_calibrated"] = True
    else:  # CUSTOM
        new_dry = int(req.dry_mv if req.dry_mv is not None else cur_dry)
        new_wet = int(req.wet_mv if req.wet_mv is not None else cur_wet)
        if new_dry <= new_wet + 100:
            raise HTTPException(
                status_code=400,
                detail=f"Điện áp mốc KHÔ ({new_dry} mV) phải lớn hơn mốc ƯỚT ({new_wet} mV) ít nhất 100 mV.",
            )
        merged_th["soil_calibrated"] = True

    merged_th["soil_dry_mv"] = new_dry
    merged_th["soil_wet_mv"] = new_wet
    cfg.thresholds = merged_th
    cfg.version += 1

    # Cập nhật tức thì chỉ số % trên bản ghi Telemetry gần nhất để Dashboard hiển thị ngay
    if (
        latest_tel is not None
        and latest_tel.soil_mv is not None
        and 100 <= latest_tel.soil_mv <= 3100
        and new_dry > new_wet + 100
    ):
        pct = (new_dry - latest_tel.soil_mv) * 100.0 / float(new_dry - new_wet)
        latest_tel.soil_moisture_index = round(max(0.0, min(100.0, pct)), 1)

    db.commit()
    db.refresh(cfg)

    # Phát lệnh CALIBRATE_SOIL qua MQTT xuống ESP32 (hoặc USB Serial Bridge) để lưu vào NVS phần cứng
    cmd_req = CommandCreateRequest(
        type="CALIBRATE_SOIL",
        payload={
            "action": action,
            "dry_mv": new_dry,
            "wet_mv": new_wet,
        },
    )
    cmd, mqtt_dict = create_command_record(db, device_id, cmd_req, username=username)
    mqtt_service.publish_command(device_id, mqtt_dict)
    emit_device_realtime_update(db, device_id, "config")

    return {
        "status": "calibrated",
        "action": action,
        "soil_calibration": {
            "dry_mv": new_dry,
            "wet_mv": new_wet,
        },
        "updated_moisture_pct": latest_tel.soil_moisture_index if latest_tel is not None else None,
        "sync_command": _serialize_command(cmd),
    }


@app.get("/api/v1/devices/{device_id}/alerts", tags=["Alerts & Logs (F3, F6)"])
def list_device_alerts(
    device_id: str,
    active_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    stmt = select(Alert).where(Alert.device_id == device_id)
    if active_only:
        stmt = stmt.where(Alert.closed_at.is_(None))
    rows = db.scalars(stmt.order_by(Alert.opened_at.desc()).limit(limit)).all()
    return {
        "device_id": device_id,
        "count": len(rows),
        "items": [
            {
                "id": a.id,
                "device_id": a.device_id,
                "code": a.code,
                "severity": a.severity,
                "opened_at": a.opened_at,
                "closed_at": a.closed_at,
            }
            for a in rows
        ],
    }


@app.get("/api/v1/devices/{device_id}/pump-events", tags=["Alerts & Logs (F3, F6)"])
def list_pump_events(
    device_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(PumpEvent)
        .where(PumpEvent.device_id == device_id)
        .order_by(PumpEvent.id.desc())
        .limit(limit)
    ).all()
    return {
        "device_id": device_id,
        "count": len(rows),
        "items": [
            {
                "id": p.id,
                "device_id": p.device_id,
                "started_at": p.started_at,
                "ended_at": p.ended_at,
                "mode": p.mode,
                "stop_reason": p.stop_reason,
            }
            for p in rows
        ],
    }


# ============================================================================
# 5. RELIABILITY METRICS (N1, N2, N3, N5) & CSV EXPORT (F6)
# ============================================================================
@app.get("/api/v1/devices/{device_id}/metrics/reliability", tags=["Evaluation (N1-N5)"])
def get_reliability_metrics(
    device_id: str,
    boot_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    return compute_reliability_metrics(db, device_id=device_id, boot_id=boot_id)


@app.get("/api/v1/devices/{device_id}/export/{data_type}.csv", tags=["Alerts & Logs (F3, F6)"])
def export_csv_data(
    device_id: str,
    data_type: str,
    limit: int = Query(default=5000, ge=1, le=200000),
    db: Session = Depends(get_db),
):
    """
    Xuất dữ liệu ra file CSV chuẩn (Yêu cầu F6 & N5):
    - `telemetry.csv` : Toàn bộ chuỗi thời gian cảm biến và trạng thái.
    - `commands.csv`  : Nhật ký lệnh điều khiển và kết quả ACK.
    - `alerts.csv`    : Nhật ký cảnh báo và sự cố.
    - `pump_events.csv`: Nhật ký các đợt chạy bơm.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)

    if data_type == "telemetry":
        writer.writerow([
            "id", "device_id", "boot_id", "seq", "measured_at", "received_at",
            "uptime_ms", "clock_synced", "time_source", "source", "is_buffered_replay",
            "soil_raw", "soil_mv", "soil_moisture_index",
            "tank_ok", "pump_output_on", "control_mode", "irrigation_state", "cycle_pumped_ms"
        ])
        rows = db.scalars(
            select(Telemetry)
            .where(Telemetry.device_id == device_id, Telemetry.source == "REAL")
            .order_by(Telemetry.id.asc())
            .limit(limit)
        ).all()
        for r in rows:
            writer.writerow([
                r.id, r.device_id, r.boot_id, r.seq,
                _format_vn_iso(r.measured_at),
                _format_vn_iso(r.received_at),
                r.uptime_ms, r.clock_synced, r.time_source, r.source, r.is_buffered_replay,
                r.soil_raw, r.soil_mv, r.soil_moisture_index,
                r.tank_ok, r.pump_output_on, r.control_mode, r.irrigation_state, r.cycle_pumped_ms
            ])

    elif data_type == "commands":
        writer.writerow([
            "id", "device_id", "type", "payload", "status",
            "target_boot_id", "expires_uptime_ms", "created_at", "acked_at", "result"
        ])
        rows = db.scalars(
            select(Command)
            .where(Command.device_id == device_id)
            .order_by(Command.created_at.desc())
            .limit(limit)
        ).all()
        for c in rows:
            writer.writerow([
                c.id, c.device_id, c.type, c.payload, c.status,
                c.target_boot_id, c.expires_uptime_ms,
                _format_vn_iso(c.created_at),
                _format_vn_iso(c.acked_at),
                c.result or ""
            ])

    elif data_type == "alerts":
        writer.writerow(["id", "device_id", "code", "severity", "opened_at", "closed_at"])
        rows = db.scalars(
            select(Alert)
            .where(Alert.device_id == device_id)
            .order_by(Alert.opened_at.desc())
            .limit(limit)
        ).all()
        for a in rows:
            writer.writerow([
                a.id, a.device_id, a.code, a.severity,
                _format_vn_iso(a.opened_at),
                _format_vn_iso(a.closed_at),
            ])

    elif data_type == "pump_events":
        writer.writerow(["id", "device_id", "started_at", "ended_at", "mode", "stop_reason"])
        rows = db.scalars(
            select(PumpEvent)
            .where(PumpEvent.device_id == device_id)
            .order_by(PumpEvent.id.desc())
            .limit(limit)
        ).all()
        for p in rows:
            writer.writerow([
                p.id, p.device_id,
                _format_vn_iso(p.started_at),
                _format_vn_iso(p.ended_at),
                p.mode, p.stop_reason or ""
            ])
    else:
        raise HTTPException(
            status_code=400,
            detail="data_type must be one of: telemetry, commands, alerts, pump_events",
        )

    buf.seek(0)
    filename = f"{device_id}_{data_type}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============================================================================
# HELPER SERIALIZERS
# ============================================================================
_serialize_telemetry = serialize_telemetry
_serialize_command = serialize_command
