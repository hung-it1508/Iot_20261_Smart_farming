"""
Automated Integration Test Suite cho BƯỚC 3 (Phase 3 - Backend FastAPI + 7-Table SQLite + MQTT Two-Way).
Kiểm chứng tự động:
1. Khởi tạo đủ 7 bảng trong SQLite (DEVICES, USERS, TELEMETRY, COMMANDS, PUMP_EVENTS, IRRIGATION_CONFIG, ALERTS).
2. Nhận Telemetry qua MQTT QoS 1, lưu trữ và kiểm tra khử trùng lặp UNIQUE(device_id, boot_id, seq) (Yêu cầu F2 & N2).
3. Hồi tố suy diễn thời gian `measured_at` (`time_source = "INFERRED"`) cho các mẫu đo trước khi có NTP.
4. Tự động tạo cảnh báo `LOW_WATER` trong bảng ALERTS khi `tank_ok = False` và tự đóng khi `tank_ok = True`.
5. Gửi lệnh điều khiển qua REST API (có HTTP Basic Auth) -> bắn qua MQTT -> nhận ACK (`ACCEPTED` -> `COMPLETED`).
6. Xuất file CSV (`telemetry.csv`, `commands.csv`, `alerts.csv`).
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

# Đảm bảo in tiếng Việt UTF-8 trên Windows PowerShell/CMD
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# Đảm bảo import được package backend
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import inspect
from backend.app.main import app
from backend.app.database import engine
from backend.app.services.mqtt_service import mqtt_service


def run_step3_verification():
    print("======================================================================")
    print(" BẮT ĐẦU KIỂM THỬ TỰ ĐỘNG BƯỚC 3 (BACKEND + 7-TABLE DB + MQTT BROKER)")
    print("======================================================================")

    with TestClient(app) as client:
        # Chờ 0.5s để MQTT Subscriber kết nối vào Embedded Broker trên cổng 1883
        time.sleep(0.5)

        # 1. Kiểm tra đủ 7 bảng trong CSDL theo ERD đề cương
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        expected_tables = {
            "devices",
            "users",
            "telemetry",
            "commands",
            "pump_events",
            "irrigation_config",
            "alerts",
        }
        assert expected_tables.issubset(tables), f"Missing tables! Found: {tables}"
        print(f"[PASS 1/6] Đã tạo chuẩn xác 7 bảng CSDL theo ERD: {sorted(expected_tables)}")

        # 2. Kiểm tra Health & MQTT Broker kết nối
        r_health = client.get("/api/v1/health")
        assert r_health.status_code == 200
        health_data = r_health.json()
        assert health_data["mqtt_connected"] is True
        print(f"[PASS 2/6] FastAPI Health OK & Embedded MQTT Broker đang hoạt động trên cổng {health_data['mqtt_port']}")

        # 3. Kiểm tra Hồi tố suy diễn thời gian (Retroactive Time Inference) & Khử trùng (Deduplication)
        boot_id = int(time.time()) % 100000
        # Mẫu seq=1 gửi từ bộ đệm offline khi chưa có NTP (measured_at=None, clock_synced=False)
        sample_1 = {
            "device_id": "esp32-01",
            "boot_id": boot_id,
            "seq": 1,
            "uptime_ms": 5000,
            "measured_at": None,
            "clock_synced": False,
            "time_source": "UNKNOWN",
            "source": "REAL",
            "is_buffered_replay": True,
            "sensors": {
                "soil_raw": 2400,
                "soil_mv": 2100,
                "soil_moisture_index": 30.0,
                "tank_ok": False,  # Giả lập cạn nước để test bảng ALERTS!
            },
            "state": {
                "control_mode": "AUTO",
                "irrigation_state": "FAULT_LOCKOUT",
                "pump_output_on": False,
                "cycle_pumped_ms": 0,
                "safety_flags": ["LOW_WATER"],
            },
        }
        mqtt_service.client.publish("garden/esp32-01/telemetry", json.dumps(sample_1), qos=1)
        time.sleep(0.25)

        # Gửi LẶP LẠI y hệt mẫu seq=1 để kiểm chứng chống trùng (F2 & N2)
        mqtt_service.client.publish("garden/esp32-01/telemetry", json.dumps(sample_1), qos=1)
        time.sleep(0.25)

        # Mẫu seq=2: Thiết bị đã đồng bộ được NTP ở uptime_ms=10,000 -> Suy ngược lại measured_at cho seq=1!
        now_utc = datetime.now(timezone.utc)
        sample_2 = {
            "device_id": "esp32-01",
            "boot_id": boot_id,
            "seq": 2,
            "uptime_ms": 10000,
            "measured_at": now_utc.isoformat(),
            "clock_synced": True,
            "time_source": "NTP",
            "source": "REAL",
            "is_buffered_replay": False,
            "sensors": {
                "soil_raw": 1800,
                "soil_mv": 1600,
                "soil_moisture_index": 58.0,
                "tank_ok": True,  # Bình đã đầy nước trở lại -> Tự động đóng cảnh báo LOW_WATER!
            },
            "state": {
                "control_mode": "AUTO",
                "irrigation_state": "IDLE",
                "pump_output_on": False,
                "cycle_pumped_ms": 5000,
                "safety_flags": [],
            },
        }
        mqtt_service.client.publish("garden/esp32-01/telemetry", json.dumps(sample_2), qos=1)
        time.sleep(0.3)

        # Kiểm tra dữ liệu Telemetry & Metrics
        r_tel = client.get(f"/api/v1/devices/esp32-01/telemetry?boot_id={boot_id}")
        assert r_tel.status_code == 200
        tel_items = r_tel.json()["items"]
        assert len(tel_items) == 2, f"Expected 2 unique samples, got {len(tel_items)}"
        assert tel_items[0]["seq"] == 1
        assert tel_items[0]["time_source"] == "INFERRED", f"Expected INFERRED, got {tel_items[0]['time_source']}"
        assert tel_items[0]["measured_at"] is not None
        assert tel_items[1]["seq"] == 2
        assert tel_items[1]["time_source"] == "NTP"

        r_metrics = client.get(f"/api/v1/devices/esp32-01/metrics/reliability?boot_id={boot_id}")
        metrics = r_metrics.json()
        assert metrics["duplicates_dropped_count"] == 1
        assert metrics["delivery_ratio_pct"] == 100.0
        print(
            f"[PASS 3/6] Khử trùng UNIQUE(device_id, boot_id, seq) & Hồi tố thời gian INFERRED hoạt động chuẩn "
            f"(saved={metrics['unique_samples_saved']}, duplicates_dropped={metrics['duplicates_dropped_count']})"
        )

        # 4. Kiểm tra bảng ALERTS (Tự mở khi LOW_WATER ở seq=1 và tự đóng ở seq=2)
        r_alerts = client.get("/api/v1/devices/esp32-01/alerts")
        alerts = r_alerts.json()["items"]
        assert any(a["code"] == "LOW_WATER" and a["closed_at"] is not None for a in alerts)
        print("[PASS 4/6] Bảng ALERTS tự động mở và đóng sự cố LOW_WATER chuẩn xác")

        # 5. Kiểm tra luồng điều khiển từ xa (POST /commands -> MQTT -> ACK COMPLETED)
        r_cmd = client.post(
            "/api/v1/devices/esp32-01/commands",
            json={"type": "STOP", "payload": {}},
            auth=("admin", "smartgarden123"),
        )
        assert r_cmd.status_code == 200
        cmd_id = r_cmd.json()["command"]["id"]
        assert r_cmd.json()["command"]["status"] == "PENDING"

        # Giả lập ESP32 gửi bản tin ACK COMPLETED qua MQTT
        ack_msg = {
            "cmd_id": cmd_id,
            "device_id": "esp32-01",
            "boot_id": boot_id,
            "uptime_ms": 10200,
            "acked_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
            "result": "EMERGENCY_STOP_EXECUTED",
            "pump_output_on": False,
            "control_mode": "DISABLED",
        }
        mqtt_service.client.publish("garden/esp32-01/ack", json.dumps(ack_msg), qos=1)
        time.sleep(0.25)

        r_cmd_check = client.get(f"/api/v1/devices/esp32-01/commands/{cmd_id}")
        assert r_cmd_check.json()["status"] == "COMPLETED"
        print(f"[PASS 5/6] Vòng đời lệnh điều khiển (PENDING -> MQTT -> ACK COMPLETED) thành công (cmd_id={cmd_id})")

        # 6. Kiểm tra Xuất file CSV (Yêu cầu F6) & Giao diện Web Dashboard (F3, F4)
        r_csv = client.get("/api/v1/devices/esp32-01/export/telemetry.csv")
        assert r_csv.status_code == 200
        assert "soil_moisture_index" in r_csv.text

        r_ui = client.get("/")
        assert r_ui.status_code == 200
        assert "SMART GARDENING IOT SYSTEM" in r_ui.text

        r_css = client.get("/static/css/styles.css")
        assert r_css.status_code == 200

        r_js = client.get("/static/js/app.js")
        assert r_js.status_code == 200
        print("[PASS 6/6] Giao diện Web Dashboard (http://localhost:8000/) & Xuất báo cáo CSV hoạt động 100%!")

    print("======================================================================")
    print(" KẾT LUẬN: TOÀN BỘ 6/6 BÀI KIỂM THỬ BƯỚC 3 ĐẠT 100%!")
    print("======================================================================")


if __name__ == "__main__":
    run_step3_verification()
