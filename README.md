# SMART GARDENING – HỆ THỐNG CHĂM SÓC CÂY TRỒNG THÔNG MINH (NHÓM 05)

**Môn học:** IoT và ứng dụng (`172929`) – Trường CNTT&TT, Đại học Bách khoa Hà Nội  
**Giảng viên hướng dẫn:** ThS. Lê Bá Vui  
**Bo mạch mục tiêu:** Seeed Studio XIAO ESP32-C3 (Tương thích ngược với ESP32-WROOM-32)

---

## Phiên bản Mosquitto

**[Hướng dẫn TLS và Docker Compose](MOSQUITTO.md)**. MQTT qua TLS trên 8883, dashboard HTTPS trên 8000. Compose dùng PostgreSQL. Thay IP mẫu bằng IPv4 của máy chủ trước khi chạy.

```powershell
docker compose run --rm --build setup init --ip 192.168.1.20
docker compose up --build -d --wait
```

Nếu đã có bộ mật khẩu từ bản Mosquitto cũ, dùng `tls` thay `init`. Cần biên dịch và nạp lại firmware sau khi tạo chứng chỉ.

## 1. Cấu trúc thư mục dự án (Monorepo Structure)

```text
c:\IOT\
├── docs\
│   ├── PINOUT_MIGRATION_XIAO_ESP32C3.md   # Hướng dẫn chuyển đổi chân an toàn sang XIAO ESP32-C3
│   └── INTERFACE_SPEC.md                  # Đặc tả MQTT Topics, JSON Payloads, REST API & 7-Table DB
├── firmware\
│   ├── platformio.ini                     # Cấu hình biên dịch PlatformIO (Tùy chọn)
│   └── smart_gardening_firmware\          # Mở trực tiếp bằng Arduino IDE!
│       ├── smart_gardening_firmware.ino   # File chính mở trên Arduino IDE
│       └── pins_config.h                  # Định nghĩa chân phần cứng (hiển thị thành tab trên Arduino IDE)
├── backend\                               # FastAPI + Pydantic + SQLAlchemy (SQLite WAL / PostgreSQL)
├── frontend\                              # Web Dashboard (Real-time Monitoring, Charts, Remote Control)
├── infra\
│   └── mosquitto\                         # Cấu hình Mosquitto MQTT Broker, ACL và TLS
├── scripts\                               # Công cụ Simulator & Scripts đo kiểm N1, N2, N3, N4, N5
├── .env.example                           # Mẫu cấu hình biến môi trường
└── PhamQuangTrung.pdf                     # Tài liệu đề cương gốc của nhóm
```

---

## 2. Sơ đồ đấu nối nhanh trên Seeed Studio XIAO ESP32-C3 (Đếm hàng chân từ cổng USB-C xuống `1 → 7`)

| Thành phần | Chân trên XIAO | Vị trí lỗ chân vật lý (từ cổng USB-C xuống) | GPIO | Lưu ý an toàn bắt buộc |
|---|---|---|---|---|
| **Nguồn `3.3V` cảm biến** | **`3V3`** | **Hàng #3 bên Phải** | Power Out | Cấp cho `VCC` của Cảm biến độ ẩm đất. |
| **Mass chung (`GND`)** | **`GND`** | **Hàng #2 bên Phải** | Ground | Nối chung với `GND` mọi cảm biến và cực âm (`-`) nguồn `12V`. |
| **Cảm biến độ ẩm đất** (`AOUT`) | **`D1` (`A1`)** | **Hàng #2 bên Trái** | `GPIO3` (`ADC1_CH3`) | Cấp nguồn `VCC = 3.3V` (chân `3V3`), **không** cấp `5V`. |
| **Phao mực nước** (`Float Switch`) | **`D2` (`A2`)** + `GND` | **Hàng #3 bên Trái** + `GND` | `GPIO4` (`INPUT_PULLUP`) | Phao đóng (`LOW`) = Đủ nước; Phao mở/đứt dây (`HIGH`) = Cạn nước (Khóa bơm). |
| **MOSFET Máy bơm 12V** (`Gate`) | **`D10` (`MOSI`)** | **Hàng #4 bên Phải** | `GPIO10` (`OUTPUT`) | **Bắt buộc** có trở `10 kΩ` nối từ `D10` xuống `GND` chung + Diode `1N4007` trên bơm. |

---

## 3. Hướng dẫn chạy Bước 1 (Kiểm tra phần cứng & Hiệu chuẩn trên XIAO ESP32-C3)

1. Mở thư mục `c:\IOT\firmware` bằng **VS Code + PlatformIO** (hoặc mở `smart_gardening_firmware/smart_gardening_firmware.ino` bằng Arduino IDE, chọn board **Seeed XIAO ESP32C3**, bật `USB CDC On Boot: "Enabled"`).
2. Biên dịch và nạp code lên XIAO ESP32-C3:
   ```powershell
   pio run -t upload -t monitor
   ```
3. Mở Serial Monitor (`115200 baud`) và dùng các phím lệnh tương tác:
   - `H`: Xem hướng dẫn và trạng thái chân.
   - `D`: Lưu giá trị `mV` hiện tại của cảm biến đất làm mốc **KHÔ (`0%`)** vào bộ nhớ NVS.
   - `W`: Nhúng cảm biến vào đất ướt/nước và bấm `W` để lưu mốc **ƯỚT (`100%`)** vào bộ nhớ NVS.
   - `P`: Thử bật máy bơm `5 giây` rồi tự ngắt (chỉ cho phép khi phao báo đủ nước).
   - `T`: Thử bài test an toàn **N4** (yêu cầu bơm chạy 15s nhưng bộ định thời phần cứng độc lập tự cắt ở đúng `10.0s`).
   - `S`: **STOP khẩn cấp** – Ngắt bơm ngay lập tức.
