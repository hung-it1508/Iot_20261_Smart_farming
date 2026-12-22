"""
Isolated Automated Test Suite for Real-Time SSE Streaming & Stale tank_ok Normalization.
Uses an ephemeral MQTT port and temporary SQLite database so it never conflicts with
a live `run_backend.py` process running on port 1883.

Verifies:
1. Initial SSE snapshot (`GET /api/v1/devices/esp32-01/stream?max_events=1`).
2. End-to-end MQTT -> SSE low-water push (< 500 ms) with stale `tank_ok=True` normalization.
3. End-to-end HTTP Bridge POST -> SSE recovery push (< 500 ms) closing `LOW_WATER`.
4. Clean lifespan shutdown and temporary directory cleanup.
"""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_TEST_MQTT_PORT = _find_free_port()
_TMP_DIR = tempfile.mkdtemp(prefix="sg_sse_test_")
_TEST_DB_PATH = os.path.join(_TMP_DIR, "test_sse.db")

# Configure isolated broker & DB before importing backend modules
os.environ["MQTT_BROKER_PORT"] = str(_TEST_MQTT_PORT)
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH}"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from backend.app.database import engine
from backend.app.main import app
from backend.app.services.mqtt_service import mqtt_service
from backend.app.services.realtime_hub import realtime_hub


def _iter_sse_events(resp):
    """Yield parsed JSON objects from SSE `data: ...` lines."""
    for line in resp.iter_lines():
        if not line:
            continue
        if line.startswith("data: "):
            yield json.loads(line[6:])


def run_sse_verification():
    print("======================================================================")
    print(f" ISOLATED REAL-TIME SSE VERIFICATION (MQTT port={_TEST_MQTT_PORT})")
    print("======================================================================")

    watchdog = threading.Timer(8.0, realtime_hub.shutdown)
    watchdog.daemon = True
    watchdog.start()

    try:
        t_enter = time.perf_counter()
        with TestClient(app) as client:
            time.sleep(0.4)

            # Check 1: Initial SSE snapshot
            r_snap = client.get("/api/v1/devices/esp32-01/stream?max_events=1")
            assert r_snap.status_code == 200, f"Unexpected status: {r_snap.status_code}"
            content_type = r_snap.headers.get("content-type", "")
            assert "text/event-stream" in content_type, f"Unexpected content-type: {content_type}"

            data_lines = [ln for ln in r_snap.text.splitlines() if ln.startswith("data: ")]
            assert len(data_lines) == 1, f"Expected 1 SSE event, got {len(data_lines)}"
            snap_evt = json.loads(data_lines[0][6:])
            assert snap_evt["event"] == "snapshot"
            assert snap_evt["device_id"] == "esp32-01"
            assert "summary" in snap_evt
            print("[PASS 1/4] Initial SSE snapshot returned HTTP 200 text/event-stream with valid summary")

            # Check 2: MQTT -> SSE Low-Water Push & Stale tank_ok Normalization
            boot_id = (int(time.time()) % 100000) + 101
            mqtt_timing = {}
            snap_ready_2 = threading.Event()

            def _publish_low_water_mqtt():
                assert snap_ready_2.wait(timeout=3.0), "Timed out waiting for Check 2 SSE snapshot"
                time.sleep(0.05)
                payload = {
                    "device_id": "esp32-01",
                    "boot_id": boot_id,
                    "seq": 1,
                    "uptime_ms": 12345,
                    "measured_at": datetime.now(timezone.utc).isoformat(),
                    "clock_synced": True,
                    "time_source": "NTP",
                    "source": "REAL",
                    "is_buffered_replay": False,
                    "sensors": {
                        "soil_raw": 2400,
                        "soil_mv": 2150,
                        "soil_moisture_index": 25.0,
                        "tank_ok": True,  # Intentionally stale!
                    },
                    "state": {
                        "control_mode": "AUTO",
                        "irrigation_state": "FAULT_LOCKOUT",
                        "pump_output_on": False,
                        "cycle_pumped_ms": 2500,
                        "safety_flags": ["LOW_WATER"],
                    },
                }
                mqtt_timing["t0"] = time.perf_counter()
                mqtt_service.client.publish("garden/esp32-01/telemetry", json.dumps(payload), qos=1)

            pub_thread = threading.Thread(target=_publish_low_water_mqtt, daemon=True)
            pub_thread.start()

            events_2 = []
            with client.stream("GET", "/api/v1/devices/esp32-01/stream?max_events=2") as stream_resp:
                assert stream_resp.status_code == 200
                for evt in _iter_sse_events(stream_resp):
                    events_2.append(evt)
                    if len(events_2) == 1:
                        assert evt["event"] == "snapshot"
                        snap_ready_2.set()
                    elif len(events_2) == 2:
                        mqtt_timing["t1"] = time.perf_counter()
                        break

            pub_thread.join(timeout=3.0)
            assert len(events_2) == 2, f"Expected 2 SSE events in Check 2, got {len(events_2)}"

            tel_evt = events_2[1]
            mqtt_latency_ms = (mqtt_timing["t1"] - mqtt_timing["t0"]) * 1000.0
            assert tel_evt["event"] == "telemetry", f"Expected telemetry event, got {tel_evt['event']}"
            latest_tel = tel_evt["summary"]["latest_telemetry"]
            assert latest_tel is not None
            assert latest_tel["sensors"]["tank_ok"] is False, (
                f"Expected stale tank_ok=True normalized to False, got {latest_tel['sensors']['tank_ok']}"
            )
            open_codes_2 = [a["code"] for a in tel_evt["summary"]["open_alerts"]]
            assert "LOW_WATER" in open_codes_2, f"LOW_WATER missing in open_alerts: {open_codes_2}"
            assert mqtt_latency_ms < 500.0, f"MQTT -> SSE latency too high: {mqtt_latency_ms:.2f} ms"
            print(
                f"[PASS 2/4] MQTT -> SSE low-water push delivered in {mqtt_latency_ms:.2f} ms "
                f"(stale tank_ok normalized to False, LOW_WATER alert open)"
            )

            # Check 3: HTTP Bridge POST -> SSE Recovery Push
            http_timing = {}
            snap_ready_3 = threading.Event()
            post_errors = []

            def _post_recovery_http():
                try:
                    assert snap_ready_3.wait(timeout=3.0), "Timed out waiting for Check 3 SSE snapshot"
                    time.sleep(0.05)
                    recovery_payload = {
                        "device_id": "esp32-01",
                        "boot_id": boot_id,
                        "seq": 2,
                        "uptime_ms": 14000,
                        "measured_at": datetime.now(timezone.utc).isoformat(),
                        "clock_synced": True,
                        "time_source": "NTP",
                        "source": "REAL",
                        "is_buffered_replay": False,
                        "sensors": {
                            "soil_raw": 2200,
                            "soil_mv": 1950,
                            "soil_moisture_index": 38.0,
                            "tank_ok": True,
                        },
                        "state": {
                            "control_mode": "AUTO",
                            "irrigation_state": "IDLE",
                            "pump_output_on": False,
                            "cycle_pumped_ms": 2500,
                            "safety_flags": [],
                        },
                    }
                    http_timing["t0"] = time.perf_counter()
                    res = client.post("/api/v1/devices/esp32-01/telemetry", json=recovery_payload)
                    assert res.status_code == 200, f"HTTP POST failed: {res.status_code} {res.text}"
                except Exception as exc:
                    post_errors.append(exc)

            post_thread = threading.Thread(target=_post_recovery_http, daemon=True)
            post_thread.start()

            events_3 = []
            with client.stream("GET", "/api/v1/devices/esp32-01/stream?max_events=2") as stream_resp:
                assert stream_resp.status_code == 200
                for evt in _iter_sse_events(stream_resp):
                    events_3.append(evt)
                    if len(events_3) == 1:
                        assert evt["event"] == "snapshot"
                        snap_ready_3.set()
                    elif len(events_3) == 2:
                        http_timing["t1"] = time.perf_counter()
                        break

            post_thread.join(timeout=3.0)
            assert not post_errors, f"HTTP POST thread raised: {post_errors[0]}"
            assert len(events_3) == 2, f"Expected 2 SSE events in Check 3, got {len(events_3)}"

            rec_evt = events_3[1]
            http_latency_ms = (http_timing["t1"] - http_timing["t0"]) * 1000.0
            assert rec_evt["event"] == "telemetry"
            rec_tel = rec_evt["summary"]["latest_telemetry"]
            assert rec_tel is not None
            assert rec_tel["sensors"]["tank_ok"] is True
            open_codes_3 = [a["code"] for a in rec_evt["summary"]["open_alerts"]]
            assert "LOW_WATER" not in open_codes_3, f"LOW_WATER should be closed: {open_codes_3}"
            assert http_latency_ms < 500.0, f"HTTP -> SSE latency too high: {http_latency_ms:.2f} ms"
            print(
                f"[PASS 3/4] HTTP Bridge -> SSE recovery push delivered in {http_latency_ms:.2f} ms "
                f"(tank_ok=True, LOW_WATER closed)"
            )

        t_exit = time.perf_counter()
        assert (t_exit - t_enter) < 10.0, "Lifespan teardown took too long"
        print("[PASS 4/4] Clean TestClient/lifespan shutdown completed without hanging")
        print("======================================================================")
        print(" RESULT: ALL 4/4 REAL-TIME SSE TESTS PASSED!")
        print("======================================================================")
    finally:
        watchdog.cancel()
        engine.dispose()
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


if __name__ == "__main__":
    run_sse_verification()
