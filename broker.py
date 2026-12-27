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


def setup(action, ip):
    from certificates import issue
    from ipaddress import IPv4Address

    ip = str(IPv4Address(ip))
    env = ROOT / ".env"
    firmware = ROOT / "firmware/smart_gardening_firmware"
    header = firmware / "mqtt_local.h"
    trust = firmware / "mqtt_ca.h"
    passwd = CONFIG / "passwd"
    tls = CONFIG / "tls"
    if action == "init":
        for path in (env, header, passwd, trust, tls):
            if path.exists():
                raise SystemExit(f"Already exists: {path}. Use tls to upgrade an existing installation.")
    elif not all(p.is_file() for p in (env, header, passwd)):
        raise SystemExit("Existing .env, mqtt_local.h and passwd required. Use init for a new deployment.")
    with tempfile.TemporaryDirectory(dir=CONFIG) as tmp:
        temp = Path(tmp)
        ca = issue(temp / "tls", ip)
        if action == "init":
            api, device = secrets.token_hex(16), secrets.token_hex(16)
            provision(temp, api, device)
            content = (f"APP_HOST=127.0.0.1\nMQTT_BROKER_HOST=127.0.0.1\n"
                       f"MQTT_USERNAME=backend_service\nMQTT_PASSWORD={api}\n"
                       f"TELEMETRY_TOKEN={secrets.token_hex(24)}\n"
                       f"BASIC_AUTH_USERNAME=admin\nBASIC_AUTH_PASSWORD={secrets.token_hex(12)}\n")
            header.write_text(f'#pragma once\nconstexpr const char* MQTT_DEVICE_PASSWORD = "{device}";\n')
            (temp / "passwd").replace(passwd)
        else:
            content = env.read_text(encoding="utf-8-sig")
        lines = [line for line in content.splitlines() if line.partition("=")[0].strip() != "MQTT_BROKER_PORT"]
        lines.append("MQTT_BROKER_PORT=8883")
        for key in ("POSTGRES_PASSWORD", "POSTGRES_ADMIN_PASSWORD"):
            if not any(line.startswith(key + "=") for line in lines):
                lines.append(f"{key}={secrets.token_hex(24)}")
        tls.mkdir(exist_ok=True, mode=0o700)
        for item in (temp / "tls").iterdir():
            item.replace(tls / item.name)
        env.write_text("\n".join(lines) + "\n", encoding="utf-8")
        trust.write_text(f'#pragma once\n#define MQTT_TLS_HOST "{ip}"\n'
                         f'static const char MQTT_CA[] = R"PEM({ca})PEM";\n', encoding="ascii")
        for path in (env, header, passwd):
            path.chmod(0o600)
    print(f"TLS ready for {ip}. Rebuild firmware with mqtt_ca.h. Keep keys and passwords private.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["init", "tls", "start"])
    parser.add_argument("--ip", help="LAN IPv4 of the broker, or 127.0.0.1 for tests")
    args = parser.parse_args()
    if args.action != "start":
        if not args.ip:
            parser.error("--ip is required for certificates")
        os.umask(0o077)
        setup(args.action, args.ip)
    elif not (CONFIG / "tls/broker.key").exists() or not (CONFIG / "passwd").exists():
        parser.error("Run python broker.py init --ip LAN_IP (or tls for an upgrade)")
    else:
        try:
            raise SystemExit(subprocess.call([executable("mosquitto"), "-c", "mosquitto.conf"], cwd=CONFIG))
        except KeyboardInterrupt:
            pass
