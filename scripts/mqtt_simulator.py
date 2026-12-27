"""
MQTT Device Simulator (`source = "SIMULATED"`) cho dự án Smart Gardening.
Giúp kiểm thử toàn bộ luồng MQTT Two-Way (Telemetry + Command + ACK + LWT) với Backend và Dashboard
ngay trên máy tính hoặc song song với mạch XIAO ESP32-C3.

Cách chạy liên tục:
    python scripts/mqtt_simulator.py
"""

import argparse
import os
from pathlib import Path
import json
import sys
import time
import uuid
from datetime import datetime, timezone
import paho.mqtt.client as mqtt

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


class SmartGardenSimulator:
    def __init__(self, host: str = "127.0.0.1", port: int = 8883, device_id: str = "esp32-01", boot_id: int | None = None):
        self.host = host
        self.port = port
        self.device_id = device_id
        self.boot_id = boot_id if boot_id is not None else uuid.uuid4().int & 0x7fffffff
        self.seq = 0
        self.start_monotonic = time.monotonic()

        self.control_mode = "AUTO"
        self.irrigation_state = "IDLE"
        self.pump_on = False
        self.tank_ok = True
        self.soil_moisture = 42.0
        self.cycle_pumped_ms = 0
        self.pending_pump_cmd = None
        self.pump_deadline = None
        self.config = {}

        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"sim_{device_id}",
        )
        # Thiết lập Last Will & Testament (LWT)
        self.client.will_set(
            f"garden/{self.device_id}/status",
            payload=json.dumps({"online": False}),
            qos=1,
            retain=True,
        )
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message

    def _uptime_ms(self) -> int:
        return int((time.monotonic() - self.start_monotonic) * 1000)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        print(f"[SIM] Connected to MQTT Broker {self.host}:{self.port} (rc={reason_code})")
        client.publish(
            f"garden/{self.device_id}/status",
            payload=json.dumps({"online": True}),
            qos=1,
            retain=True,
        )
        client.subscribe(f"garden/{self.device_id}/command", qos=1)

    def _on_message(self, client, userdata, msg: mqtt.MQTTMessage):
        try:
            cmd = json.loads(msg.payload.decode("utf-8"))
        except Exception as exc:
            print(f"[SIM] Invalid command JSON: {exc}")
            return

        cmd_id = cmd.get("cmd_id", "unknown")
        cmd_type = cmd.get("type", "")
        payload = cmd.get("payload") or {}
        print(f"[SIM] <<< Received COMMAND: id={cmd_id} type={cmd_type} payload={payload}")

        # 1. Lệnh STOP luôn được ưu tiên cao nhất
        if cmd_type == "STOP":
            self._stop_manual_pump("INTERRUPTED_BY_STOP")
            self.control_mode = "DISABLED"
            self.irrigation_state = "IDLE"
            self._send_ack(cmd_id, "COMPLETED", "EMERGENCY_STOP_EXECUTED")
            self.publish_telemetry_once()
            return

        # 2. Kiểm tra target_boot_id nếu có
        target_boot = cmd.get("target_boot_id")
        if target_boot is not None and target_boot != self.boot_id:
            self._send_ack(cmd_id, "REJECTED", f"STALE_BOOT_ID (expected {self.boot_id})")
            return

        expires = cmd.get("expires_uptime_ms")
        if expires is not None and self._uptime_ms() >= expires:
            self._send_ack(cmd_id, "REJECTED", "COMMAND_EXPIRED")
            return

        if cmd_type == "SET_MODE":
            new_mode = payload.get("mode", "DISABLED")
            if new_mode not in {"DISABLED", "AUTO", "MANUAL"}:
                self._send_ack(cmd_id, "REJECTED", "INVALID_MODE")
                return
            if new_mode != self.control_mode:
                self._stop_manual_pump("INTERRUPTED_BY_MODE_CHANGE")
            self.control_mode = new_mode
            if new_mode == "DISABLED":
                self.pump_on = False
                self.irrigation_state = "IDLE"
            self._send_ack(cmd_id, "COMPLETED", f"MODE_SET_{new_mode}")
            self.publish_telemetry_once()

        elif cmd_type == "PUMP_ON":
            if self.control_mode != "MANUAL":
                self._send_ack(cmd_id, "REJECTED", "REJECTED_NOT_IN_MANUAL_MODE")
                return
            if not self.tank_ok:
                self._send_ack(cmd_id, "REJECTED", "REJECTED_LOW_WATER")
                return
            duration_ms = payload.get("duration_ms", 5000)
            if type(duration_ms) is not int or not 1000 <= duration_ms <= 10000:
                self._send_ack(cmd_id, "REJECTED", "INVALID_DURATION")
                return
            if self.pending_pump_cmd:
                self._send_ack(cmd_id, "REJECTED", "PUMP_ALREADY_RUNNING")
                return
            self.pending_pump_cmd = cmd_id
            self.pump_deadline = time.monotonic() + duration_ms / 1000.0
            self.pump_on = True
            self.irrigation_state = "PUMPING"
            self._send_ack(cmd_id, "ACCEPTED", f"PUMP_STARTED_{duration_ms}MS")
            self.publish_telemetry_once()

            # Không sleep trong callback: vòng lặp MQTT vẫn phải nhận STOP.

        elif cmd_type == "PUMP_OFF":
            self._stop_manual_pump("INTERRUPTED_BY_PUMP_OFF")
            self._send_ack(cmd_id, "COMPLETED", "PUMP_STOPPED")
            self.publish_telemetry_once()

        elif cmd_type == "UPDATE_CONFIG":
            self.config.update(payload)
            self._send_ack(cmd_id, "COMPLETED", "SIMULATED_CONFIG_STORED_IN_MEMORY")
        else:
            self._send_ack(cmd_id, "REJECTED", "UNSUPPORTED_COMMAND")

    def _stop_manual_pump(self, result):
        self.pump_on = False
        self.irrigation_state = "IDLE"
        pending = self.pending_pump_cmd
        self.pending_pump_cmd = None
        self.pump_deadline = None
        if pending:
            self._send_ack(pending, "COMPLETED", result)

    def _finish_manual_pump_if_due(self):
        if self.pump_deadline is not None and time.monotonic() >= self.pump_deadline:
            self._stop_manual_pump("MANUAL_PUMP_COMPLETED")
            self.publish_telemetry_once()

    def _send_ack(self, cmd_id: str, status: str, result: str):
        ack_payload = {
            "cmd_id": cmd_id,
            "device_id": self.device_id,
            "boot_id": self.boot_id,
            "uptime_ms": self._uptime_ms(),
            "acked_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "result": result,
            "pump_output_on": self.pump_on,
            "control_mode": self.control_mode,
        }
        self.client.publish(
            f"garden/{self.device_id}/ack",
            payload=json.dumps(ack_payload),
            qos=1,
            retain=False,
        )
        print(f"[SIM] >>> Sent ACK: cmd_id={cmd_id} status={status} result={result}")

    def publish_telemetry_once(self):
        self.seq += 1
        # Dao động nhẹ độ ẩm đất để biểu đồ sinh động
        if self.pump_on:
            self.soil_moisture = min(85.0, self.soil_moisture + 4.5)
        else:
            self.soil_moisture = max(25.0, self.soil_moisture - 0.4)

        soil_mv = int(2450 - (self.soil_moisture / 100.0) * (2450 - 1250))
        payload = {
            "device_id": self.device_id,
            "boot_id": self.boot_id,
            "seq": self.seq,
            "uptime_ms": self._uptime_ms(),
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "clock_synced": True,
            "time_source": "NTP",
            "source": "SIMULATED",
            "is_buffered_replay": False,
            "sensors": {
                "soil_raw": int(soil_mv * 4095 / 3300),
                "soil_mv": soil_mv,
                "soil_moisture_index": round(self.soil_moisture, 1),
                "tank_ok": self.tank_ok,
            },
            "state": {
                "control_mode": self.control_mode,
                "irrigation_state": self.irrigation_state,
                "pump_output_on": self.pump_on,
                "cycle_pumped_ms": self.cycle_pumped_ms,
                "safety_flags": [] if self.tank_ok else ["LOW_WATER"],
            },
        }
        self.client.publish(
            f"garden/{self.device_id}/telemetry",
            payload=json.dumps(payload),
            qos=1,
            retain=False,
        )
        print(
            f"[SIM] Published Telemetry #{self.seq} | Mode={self.control_mode} | "
            f"Soil={payload['sensors']['soil_moisture_index']}% | Pump={self.pump_on}"
        )

    def run_forever(self, interval_sec: float = 5.0):
        if interval_sec <= 0:
            raise ValueError("Telemetry interval must be positive")
        ca = Path(__file__).resolve().parents[1] / "infra/mosquitto/config/tls/ca.crt"
        self.client.tls_set(ca_certs=os.getenv("MQTT_CA_FILE", str(ca)))
        self.client.connect(self.host, self.port, keepalive=30)
        next_telemetry = time.monotonic()
        try:
            while True:
                rc = self.client.loop(timeout=0.05)
                if rc != mqtt.MQTT_ERR_SUCCESS:
                    raise ConnectionError(f"MQTT loop stopped (rc={rc}); restart simulator after reconnecting")
                self._finish_manual_pump_if_due()
                if time.monotonic() >= next_telemetry:
                    self.publish_telemetry_once()
                    next_telemetry = time.monotonic() + interval_sec
        except KeyboardInterrupt:
            print("\n[SIM] Stopping simulator...")
        finally:
            self.client.publish(f"garden/{self.device_id}/status", json.dumps({"online": False}), qos=1, retain=True)
            self.client.loop(timeout=0.1)
            self.client.disconnect()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Smart Gardening MQTT Device Simulator")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8883)
    parser.add_argument("--device-id", default="esp32-01")
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args()

    sim = SmartGardenSimulator(host=args.host, port=args.port, device_id=args.device_id)
    if os.getenv("MQTT_DEVICE_PASSWORD"):
        sim.client.username_pw_set(args.device_id, os.environ["MQTT_DEVICE_PASSWORD"])
    sim.run_forever(interval_sec=args.interval)
