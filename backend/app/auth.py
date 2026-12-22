"""
Authentication module (Hỗ trợ HTTP Basic Auth chuẩn bản mẫu & Sẵn sàng mở rộng JWT ở Phase 6).
"""

import os
import secrets
from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from dotenv import load_dotenv

load_dotenv()

security_basic = HTTPBasic(auto_error=False)

BASIC_AUTH_USERNAME = os.getenv("BASIC_AUTH_USERNAME", "admin")
BASIC_AUTH_PASSWORD = os.getenv("BASIC_AUTH_PASSWORD", "smartgarden123")


def verify_operator_auth(
    credentials: Optional[HTTPBasicCredentials] = Depends(security_basic),
) -> str:
    """
    Xác thực HTTP Basic cho các thao tác điều khiển (F4).
    Tài khoản mặc định: admin / smartgarden123 (hoặc cấu hình trong .env).
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required (Default: admin / smartgarden123)",
            headers={"WWW-Authenticate": "Basic"},
        )

    ok_user = secrets.compare_digest(credentials.username, BASIC_AUTH_USERNAME)
    ok_pass = secrets.compare_digest(credentials.password, BASIC_AUTH_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username
