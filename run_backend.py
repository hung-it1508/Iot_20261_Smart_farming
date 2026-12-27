"""
Script khởi động nhanh toàn bộ Backend FastAPI + SQLite (7 bảng) + Mosquitto bên ngoài.

Cách chạy từ thư mục C:\\IOT:
    python run_backend.py
Sau đó mở trình duyệt tại:
    http://localhost:8000/docs
"""

import os
import uvicorn
from dotenv import load_dotenv

load_dotenv()

if __name__ == "__main__":
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    print("======================================================================")
    print(f" SMART GARDENING BACKEND STARTING ON http://localhost:{port}")
    print(f" Swagger UI (API Docs): http://localhost:{port}/docs")
    print(f" Mosquitto (external) : {os.getenv('MQTT_BROKER_HOST', '127.0.0.1')}:{os.getenv('MQTT_BROKER_PORT', '1883')}")
    print("======================================================================")
    uvicorn.run("backend.app.main:app", host=host, port=port, reload=False)
