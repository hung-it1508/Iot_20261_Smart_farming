"""Launch a loopback-only Mosquitto for standalone integration tests."""
from contextlib import contextmanager
import os
from pathlib import Path
from queue import Queue
import secrets
import socket
import ssl
from certificates import issue
import subprocess
import tempfile
import threading
import time

import paho.mqtt.client as mqtt
from broker import CONFIG, executable, provision


def wait_for(condition):
    end = time.monotonic() + 8
    while not condition():
        if time.monotonic() > end:
            raise TimeoutError("MQTT/SSE readiness timeout")
        time.sleep(0.02)


@contextmanager
def isolated_broker():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        password = secrets.token_hex(16)
        device_password = secrets.token_hex(16)
        provision(root, password, device_password)
        issue(root / "tls", "127.0.0.1")
        ca = str(root / "tls/ca.crt")
        config = (CONFIG / "mosquitto.conf").read_text()
        config = config.replace("listener 8883 0.0.0.0", f"listener {port} 127.0.0.1")
        assert "0.0.0.0" not in config
        (root / "mosquitto.conf").write_text(config)
        (root / "acl").write_bytes((CONFIG / "acl").read_bytes())
        os.environ.update(MQTT_BROKER_HOST="127.0.0.1", MQTT_BROKER_PORT=str(port),
                          MQTT_CA_FILE=ca, MQTT_USERNAME="backend_service", MQTT_PASSWORD=password,
                          BASIC_AUTH_USERNAME="admin", BASIC_AUTH_PASSWORD=secrets.token_hex(16),
                          DEFAULT_DEVICE_ID="esp32-01", TELEMETRY_TOKEN=secrets.token_hex(24),
                          DATABASE_URL=f"sqlite:///{root.as_posix()}/test.db")
        from backend.app.database import engine
        from backend.app.main import app
        from backend.app.services.mqtt_service import mqtt_service
        from fastapi.testclient import TestClient
        device = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        device.tls_set(ca_certs=ca)
        device.username_pw_set("esp32-01", device_password)
        commands = Queue()
        ready = threading.Event()
        device.on_subscribe = lambda *_: ready.set()
        device.on_message = lambda c, u, msg: commands.put(msg.payload)
        process = None
        try:
            with TestClient(app) as client:
                # Start the API first to exercise retry without an embedded fallback.
                time.sleep(0.2)
                assert not client.get("/api/v1/health").json()["mqtt_connected"]
                url = "/api/v1/devices/esp32-01"
                cmd = {"type": "STOP"}
                assert client.post(url + "/commands", json=cmd).status_code == 401
                auth = ("admin", os.environ["BASIC_AUTH_PASSWORD"])
                assert client.post(url + "/commands", json=cmd, auth=auth).status_code == 503
                sample = dict(device_id="esp32-01", boot_id=1, seq=1, uptime_ms=1, sensors={})
                assert client.post(url + "/telemetry", json=sample).status_code == 401
                token = {"X-Device-Token": os.environ["TELEMETRY_TOKEN"]}
                assert client.post("/api/v1/devices/other/telemetry", json=sample, headers=token).status_code == 403
                process = subprocess.Popen([executable("mosquitto"), "-c", "mosquitto.conf"], cwd=root)
                wait_for(lambda: mqtt_service.connected)
                # Verify that the test listener denies unauthenticated clients.
                denied = threading.Event()
                guest = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
                def check_guest(c, u, flags, reason, properties):
                    if reason.is_failure:
                        denied.set()
                guest.on_connect = check_guest
                guest.tls_set(ca_certs=ca)
                # A verified TLS handshake must reject a different hostname.
                with socket.create_connection(("127.0.0.1", port), timeout=3) as conn:
                    try:
                        ssl.create_default_context(cafile=ca).wrap_socket(conn, server_hostname="wrong.invalid")
                    except ssl.SSLCertVerificationError:
                        pass
                    else:
                        raise AssertionError("TLS hostname validation failed")
                guest.connect("127.0.0.1", port)
                guest.loop_start()
                try:
                    assert denied.wait(3), "Expected an anonymous login rejection"
                finally:
                    guest.disconnect()
                    guest.loop_stop()
                device.connect("127.0.0.1", port)
                device.subscribe("garden/esp32-01/command", qos=1)
                device.loop_start()
                assert ready.wait(3)
                # A device must not be able to inject its own command.
                device.publish("garden/esp32-01/command", "blocked", qos=1).wait_for_publish(2)
                time.sleep(0.1)
                assert commands.empty()
                yield client, device, commands
        finally:
            device.disconnect()
            device.loop_stop()
            if process:
                process.terminate()
                process.wait(timeout=5)
            engine.dispose()
