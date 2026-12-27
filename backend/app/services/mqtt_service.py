"""
MQTT Client Service (paho-mqtt) tích hợp vào FastAPI Backend.
- Lắng nghe:
  + garden/+/telemetry (QoS 1)
  + garden/+/ack       (QoS 1)
  + garden/+/status    (QoS 1, LWT Online/Offline)
- Phát lệnh:
  + garden/{device_id}/command (QoS 1)
"""

import json
import logging
import os
from pathlib import Path
import ssl
from typing import Any, Dict, Optional
import paho.mqtt.client as mqtt
from sqlalchemy import select

from ..database import SessionLocal
from ..models import Alert, Device, utc_now
from ..schemas import CommandAckPayload, TelemetryIngestPayload
from .ingestion_service import emit_device_realtime_update, ingest_telemetry, process_command_ack

logger = logging.getLogger("mqtt_service")


class MqttService:
    def __init__(self):
        self.host = os.getenv("MQTT_BROKER_HOST", "127.0.0.1")
        self.port = int(os.getenv("MQTT_BROKER_PORT", "8883"))
        self.username = os.getenv("MQTT_USERNAME", "")
        self.password = os.getenv("MQTT_PASSWORD", "")
        self.connected = False

        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="smart_gardening_backend_service",
        )
        if self.username:
            self.client.username_pw_set(self.username, self.password)

        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def start(self):
        if not getattr(self, "_tls_ready", False):
            ca = Path(__file__).resolve().parents[3] / "infra/mosquitto/config/tls/ca.crt"
            ctx = ssl.create_default_context(cafile=os.getenv("MQTT_CA_FILE", str(ca)))
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self.client.tls_set_context(ctx)
            self._tls_ready = True
        try:
            self.client.reconnect_delay_set(min_delay=1, max_delay=15)
            self.client.connect_async(self.host, self.port, keepalive=30)
            self.client.loop_start()
            logger.info("MQTT Backend client connecting to %s:%d...", self.host, self.port)
        except Exception as exc:
            logger.error("Failed to connect MQTT Backend client: %s", exc)

    def stop(self):
        try:
            self.client.disconnect()
            self.client.loop_stop()
            self.connected = False
        except Exception:
            pass

    def publish_command(self, device_id: str, command_dict: Dict[str, Any]) -> bool:
        if not self.connected:
            return False
        topic = f"garden/{device_id}/command"
        payload_str = json.dumps(command_dict)
        info = self.client.publish(topic, payload=payload_str, qos=1, retain=False)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code != 0:
            self.connected = False
            logger.error("Mosquitto rejected connection: %s", reason_code)
            return
        self.connected = True
        logger.info("MQTT Backend client connected (rc=%s). Subscribing to garden/+/#", reason_code)
        client.subscribe("garden/+/telemetry", qos=1)
        client.subscribe("garden/+/ack", qos=1)
        client.subscribe("garden/+/status", qos=1)

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties=None):
        self.connected = False
        logger.warning("MQTT Backend client disconnected (rc=%s)", reason_code)

    def _on_message(self, client, userdata, msg: mqtt.MQTTMessage):
        topic = msg.topic
        raw_text = msg.payload.decode("utf-8", errors="replace")
        parts = topic.split("/")
        if len(parts) != 3 or parts[0] != "garden":
            return

        device_id = parts[1]
        channel = parts[2]

        try:
            data = json.loads(raw_text)
        except Exception as exc:
            logger.warning("Invalid JSON on topic %s: %s", topic, exc)
            return

        if not isinstance(data, dict) or data.get("device_id", device_id) != device_id:
            logger.warning("Invalid payload or device mismatch on %s", topic)
            return

        with SessionLocal() as db:
            try:
                if channel == "telemetry":
                    if "device_id" not in data:
                        data["device_id"] = device_id
                    # Chỉ chấp nhận dữ liệu thật từ phần cứng
                    if data.get("source") and data.get("source") != "REAL":
                        logger.warning("Bỏ qua bản tin MQTT giả lập từ %s (source=%s)", device_id, data.get("source"))
                        return
                    data["source"] = "REAL"
                    validated = TelemetryIngestPayload.model_validate(data)
                    ingest_telemetry(db, validated)

                elif channel == "ack":
                    if "device_id" not in data:
                        data["device_id"] = device_id
                    ack_obj = CommandAckPayload.model_validate(data)
                    process_command_ack(db, ack_obj)

                elif channel == "status":
                    self._handle_device_status(db, device_id, data)
            except Exception as exc:
                logger.error("Error processing MQTT message on %s: %s", topic, exc)

    @staticmethod
    def _handle_device_status(db, device_id: str, data: Dict[str, Any]):
        online = bool(data.get("online", False))
        now_utc = utc_now()
        dev = db.get(Device, device_id)
        if dev is not None:
            dev.online = online
            if online:
                dev.last_seen_at = now_utc

        open_alert = db.scalar(
            select(Alert).where(
                Alert.device_id == device_id,
                Alert.code == "DEVICE_OFFLINE",
                Alert.closed_at.is_(None),
            )
        )
        if not online and open_alert is None:
            db.add(
                Alert(
                    device_id=device_id,
                    code="DEVICE_OFFLINE",
                    severity="WARNING",
                    opened_at=now_utc,
                    closed_at=None,
                )
            )
        elif online and open_alert is not None:
            open_alert.closed_at = now_utc

        db.commit()
        emit_device_realtime_update(db, device_id, "status")


mqtt_service = MqttService()
