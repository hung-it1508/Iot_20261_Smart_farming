"""Provision local Mosquitto accounts and run a standalone broker."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "infra/mosquitto/config"


def executable(name):
    result = shutil.which(name)
    if result:
        return result
    path = Path(os.getenv("ProgramFiles", "C:/Program Files")) / "mosquitto" / (name + ".exe")
    if path.is_file():
        return str(path)
    raise SystemExit(f"Install Mosquitto and add {name} to PATH.")


def provision(directory, api, device):
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / "passwd"
        path.write_bytes(f"backend_service:{api}\nesp32-01:{device}\n".encode())
        subprocess.run([executable("mosquitto_passwd"), "-U", str(path)], check=True)
        path.rename(directory / "passwd")


def init():
    env = ROOT / ".env"
    header = ROOT / "firmware/smart_gardening_firmware/mqtt_local.h"
    for path in (env, header, CONFIG / "passwd"):
        if path.exists():
            raise SystemExit(f"Already exists: {path}. Back up local configuration before reinitializing.")
    api, device = secrets.token_hex(16), secrets.token_hex(16)
    provision(CONFIG, api, device)
    env.write_text(f"APP_HOST=127.0.0.1\nMQTT_BROKER_HOST=127.0.0.1\nMQTT_BROKER_PORT=1883\n"
                   f"MQTT_USERNAME=backend_service\nMQTT_PASSWORD={api}\n"
                   f"TELEMETRY_TOKEN={secrets.token_hex(24)}\n"
                   f"BASIC_AUTH_USERNAME=admin\nBASIC_AUTH_PASSWORD={secrets.token_hex(12)}\n")
    header.write_text(f'#pragma once\nconstexpr const char* MQTT_DEVICE_PASSWORD = "{device}";\n')
    print("Created .env, mqtt_local.h and Mosquitto passwd. Keep them private.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "start"])
    if parser.parse_args().action == "init":
        init()
    elif not (CONFIG / "passwd").exists():
        parser.error("Run python broker.py init first")
    else:
        try:
            raise SystemExit(subprocess.call([executable("mosquitto"), "-c", "mosquitto.conf"], cwd=CONFIG))
        except KeyboardInterrupt:
            pass
