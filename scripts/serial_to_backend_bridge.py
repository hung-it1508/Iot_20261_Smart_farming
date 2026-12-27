"""
Cầu nối USB-Serial Bridge giữa Seeed Studio XIAO ESP32-C3 và FastAPI Backend / MQTT Broker.
Cho phép kiểm thử toàn bộ hệ thống (Web Dashboard, F1-F6, N1-N5) qua cáp USB ngay lập tức
mà không bị phụ thuộc vào sóng Wi-Fi hay ăng-ten rời.
"""

import json
import os
import sys
import time
import urllib.request
import ssl
from pathlib import Path
from dotenv import load_dotenv
import serial
import serial.tools.list_ports
import paho.mqtt.client as mqtt

# Đảm bảo in console tiếng Việt không bị lỗi encoding trên Windows
sys.stdout.reconfigure(encoding="utf-8")

def find_esp32_port() -> str:
    specified = os.getenv("SERIAL_PORT")
    if specified:
        return specified
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        # 0x303A là VID của Espressif (XIAO ESP32-C3)
        if (p.vid == 0x303A) or ("USB Serial" in p.description) or ("CH340" in p.description) or ("CP210" in p.description):
            return p.device
    return "COM8"


load_dotenv()
CA = os.getenv("MQTT_CA_FILE", str(Path(__file__).resolve().parents[1] / "infra/mosquitto/config/tls/ca.crt"))
COM_PORT = find_esp32_port()
BAUD_RATE = 115200
BACKEND_HTTP_URL = "https://127.0.0.1:8000/api/v1/devices/esp32-01/telemetry"
MQTT_BROKER_HOST = os.getenv("MQTT_BROKER_HOST", "127.0.0.1")
MQTT_BROKER_PORT = int(os.getenv("MQTT_BROKER_PORT", "8883"))

active_serial = None
latest_boot_id = 1
latest_uptime_ms = 0


def _handle_mqtt_command(client, userdata, msg):
    global active_serial, latest_boot_id, latest_uptime_ms
    try:
        cmd = json.loads(msg.payload.decode("utf-8", errors="replace"))
        cmd_id = cmd.get("cmd_id", "cmd-unknown")
        device_id = cmd.get("device_id", "esp32-01")
        cmd_type = cmd.get("type", "")
        payload = cmd.get("payload") or {}

        serial_cmd = None
        ack_result = "BRIDGE_FORWARDED"

        if cmd_type == "STOP":
            serial_cmd = "S\n"
            ack_result = "EMERGENCY_STOP_VIA_SERIAL"
        elif cmd_type == "SET_MODE":
            mode = payload.get("mode", "DISABLED")
            serial_cmd = "A\n" if mode == "AUTO" else ("M\n" if mode == "MANUAL" else "0\n")
            ack_result = f"MODE_SET_{mode}_VIA_SERIAL"
        elif cmd_type == "PUMP_ON":
            serial_cmd = "P\n"
            ack_result = "MANUAL_PUMP_VIA_SERIAL"
        elif cmd_type == "PUMP_OFF":
            serial_cmd = "S\n"
            ack_result = "PUMP_STOP_VIA_SERIAL"
        elif cmd_type == "CALIBRATE_SOIL":
            action = str(payload.get("action", "DRY")).upper()
            dry_mv = payload.get("dry_mv")
            wet_mv = payload.get("wet_mv")
            if action == "DRY":
                serial_cmd = "D\n"
                ack_result = f"SOIL_DRY_CALIBRATED ({dry_mv} mV)"
            elif action == "WET":
                serial_cmd = "W\n"
                ack_result = f"SOIL_WET_CALIBRATED ({wet_mv} mV)"
            elif action == "RESET":
                serial_cmd = "CALIBRESET\n"
                ack_result = "SOIL_CALIB_RESET_DEFAULT (2450/1250 mV)"
            elif dry_mv and wet_mv:
                serial_cmd = f"CALIB {int(dry_mv)} {int(wet_mv)}\n"
                ack_result = f"SOIL_CUSTOM_CALIBRATED ({dry_mv}/{wet_mv} mV)"
        elif cmd_type == "UPDATE_CONFIG":
            ack_result = "CONFIG_SAVED_BACKEND_DB"

        if serial_cmd and active_serial and active_serial.is_open:
            active_serial.write(serial_cmd.encode("utf-8"))
            active_serial.flush()
            print(f"[BRIDGE-CMD] Da gui lenh '{serial_cmd.strip()}' xuong ESP32 ({cmd_type})", flush=True)

        ack_payload = {
            "cmd_id": cmd_id,
            "device_id": device_id,
            "boot_id": latest_boot_id,
            "uptime_ms": latest_uptime_ms,
            "status": "COMPLETED",
            "result": ack_result,
        }
        client.publish(f"garden/{device_id}/ack", json.dumps(ack_payload), qos=1)
    except Exception as exc:
        print(f"[BRIDGE-CMD-ERR] Loi xu ly lenh MQTT: {exc}", flush=True)


def connect_mqtt():
    password = os.getenv("MQTT_DEVICE_PASSWORD")
    if not password:
        print("[BRIDGE] HTTP telemetry only. MQTT command forwarding disabled.")
        return None
    try:
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="serial_bridge_agent"
        )
        client.tls_set(ca_certs=CA)
        client.username_pw_set("esp32-01", password)
        def on_connect(c, userdata, flags, reason, properties):
            if reason.is_failure:
                print("[BRIDGE] MQTT login rejected")
                return
            c.subscribe("garden/esp32-01/command", qos=1)
        client.on_connect = on_connect
        client.on_message = _handle_mqtt_command
        client.connect(MQTT_BROKER_HOST, MQTT_BROKER_PORT, keepalive=30)
        client.loop_start()
        print(f"[BRIDGE] Da ket noi MQTT Broker noi bo {MQTT_BROKER_HOST}:{MQTT_BROKER_PORT} (Ho tro 2 chieu)", flush=True)
        return client
    except Exception as exc:
        print(f"[BRIDGE-WARN] Khong the ket noi MQTT ({exc}), se dung truc tiep HTTP POST.", flush=True)
        return None


def main():
    global active_serial, latest_boot_id, latest_uptime_ms
    print("=" * 70)
    print(" SMART GARDENING - USB SERIAL TO BACKEND/MQTT BRIDGE")
    print(f" Cổng kết nối : {COM_PORT} @ {BAUD_RATE} baud")
    print(f" Đích đến     : {BACKEND_HTTP_URL} & MQTT:{MQTT_BROKER_PORT}")
    print("=" * 70)

    if not os.getenv("TELEMETRY_TOKEN"):
        raise SystemExit("Missing TELEMETRY_TOKEN in .env")
    https = ssl.create_default_context(cafile=CA)
    mqtt_client = connect_mqtt()

    while True:
        try:
            print(f"\n[BRIDGE] Dang mo cong {COM_PORT}...")
            with serial.Serial(COM_PORT, BAUD_RATE, timeout=2.0) as ser:
                active_serial = ser
                print(f"[BRIDGE] >>> KET NOI THANH CONG VOI {COM_PORT}! Dang lang nghe du lieu ESP32...\n", flush=True)
                while True:
                    line_raw = ser.readline()
                    if not line_raw:
                        continue
                    try:
                        line = line_raw.decode("utf-8", errors="replace").strip()
                    except Exception:
                        continue

                    # Nếu là dòng tóm tắt hoặc phản hồi hiệu chuẩn
                    if line.startswith("[TELEMETRY") or line.startswith("[CALIB"):
                        print(f"  {line}", flush=True)

                    # Nếu là dòng JSON chuẩn từ firmware
                    if "-> JSON: " in line:
                        json_str = line.split("-> JSON: ", 1)[1].strip()
                        try:
                            payload = json.loads(json_str)
                            latest_boot_id = int(payload.get("boot_id", 1))
                            latest_uptime_ms = int(payload.get("uptime_ms", 0))
                            # Bổ sung timestamp thực nếu ESP32 chưa sync NTP
                            if payload.get("measured_at") is None:
                                payload["measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
                            if payload.get("source") != "REAL":
                                continue

                            # 1. Day qua HTTP REST API vao Database
                            data_bytes = json.dumps(payload).encode("utf-8")
                            req = urllib.request.Request(
                                BACKEND_HTTP_URL,
                                data=data_bytes,
                                headers={"Content-Type": "application/json", "X-Device-Token": os.environ["TELEMETRY_TOKEN"]}
                            )
                            resp_soil_pct = None
                            with urllib.request.urlopen(req, timeout=2.0, context=https) as resp:
                                resp_body = json.loads(resp.read().decode("utf-8", errors="replace"))
                                tel_obj = resp_body.get("telemetry") or {}
                                resp_soil_pct = (tel_obj.get("sensors") or {}).get("soil_moisture_index")

                            sensors = payload.get("sensors", {})
                            soil_pct = resp_soil_pct if resp_soil_pct is not None else sensors.get("soil_moisture_index", 0.0)
                            tank_ok = sensors.get("tank_ok", False)
                            print(f"[DA DAY LEN WEB] Seq #{payload.get('seq')}: "
                                  f"Do am dat = {soil_pct:.1f}% ({sensors.get('soil_mv')} mV) | "
                                  f"Bon nuoc = {'DU NUOC (OK)' if tank_ok else 'CAN NUOC! (EMPTY)'}", flush=True)

                        except Exception as e:
                            print(f"[BRIDGE-ERR] Loi xu ly JSON: {e}", flush=True)

        except serial.SerialException as exc:
            print(f"[BRIDGE-BUSY] Khong the mo {COM_PORT}: {exc}", flush=True)
            print(">>> HAY DONG CUA SO SERIAL MONITOR TRONG ARDUINO IDE DE BRIDGE CO THE DOC CONG COM8!", flush=True)
            time.sleep(3.0)
        except KeyboardInterrupt:
            print("\n[BRIDGE] Da dung cau noi.", flush=True)
            break


if __name__ == "__main__":
    main()
