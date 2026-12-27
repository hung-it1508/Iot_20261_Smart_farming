"""
HTTP Basic for operators and a separate device token for the USB bridge.
"""

import os
import secrets
from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader, HTTPBasic, HTTPBasicCredentials
from dotenv import load_dotenv

load_dotenv()

security_basic = HTTPBasic(auto_error=False)

BASIC_AUTH_USERNAME = os.getenv("BASIC_AUTH_USERNAME", "admin")
BASIC_AUTH_PASSWORD = os.getenv("BASIC_AUTH_PASSWORD", "")
TELEMETRY_TOKEN = os.getenv("TELEMETRY_TOKEN", "")
device_key = APIKeyHeader(name="X-Device-Token", auto_error=False)


def validate_configuration():
    values = {
        "BASIC_AUTH_PASSWORD": BASIC_AUTH_PASSWORD,
        "TELEMETRY_TOKEN": TELEMETRY_TOKEN,
        "MQTT_PASSWORD": os.getenv("MQTT_PASSWORD", ""),
    }
    for key, value in values.items():
        if len(value.strip()) < 16 or value.startswith("change_me"):
            raise RuntimeError(f"Missing or weak {key}. Run python broker.py init or configure .env.")
    if not os.getenv("MQTT_USERNAME", "").strip() or not BASIC_AUTH_USERNAME.strip():
        raise RuntimeError("MQTT_USERNAME and BASIC_AUTH_USERNAME are required")
    if len(set(values.values())) != len(values):
        raise RuntimeError("Use different secrets for MQTT, dashboard and USB bridge")


def verify_device_token(device_id: str, token: Optional[str] = Depends(device_key)):
    if not token or not TELEMETRY_TOKEN or not secrets.compare_digest(token.encode(), TELEMETRY_TOKEN.encode()):
        raise HTTPException(401, "Invalid device token")
    if device_id != os.getenv("DEFAULT_DEVICE_ID", "esp32-01"):
        raise HTTPException(403, "Device not authorized")


def verify_operator_auth(
    credentials: Optional[HTTPBasicCredentials] = Depends(security_basic),
) -> str:
    """
    Xác thực HTTP Basic cho các thao tác điều khiển (F4).
    """
    if credentials is None or not BASIC_AUTH_PASSWORD:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )

    ok_user = secrets.compare_digest(credentials.username.encode(), BASIC_AUTH_USERNAME.encode())
    ok_pass = secrets.compare_digest(credentials.password.encode(), BASIC_AUTH_PASSWORD.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username
