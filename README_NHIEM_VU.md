# HƯỚNG DẪN BÀN GIAO CODE – PHẠM QUANG TRUNG (MSSV: 20235445)

**Mảng phụ trách:** Phần cứng **Seeed Studio XIAO ESP32-C3**, Firmware nhúng, An toàn máy bơm, Mô phỏng mạch (Wokwi) & Cầu nối USB-Serial.

---

## 1. Danh mục file trong gói bàn giao (13 file kỹ thuật + hướng dẫn này)

| Đường dẫn | Vai trò |
|---|---|
| `firmware/platformio.ini` | Cấu hình biên dịch PlatformIO cho `seeed_xiao_esp32c3` |
| `firmware/smart_gardening_firmware/smart_gardening_firmware.ino` | Chương trình chính Arduino IDE, Watchdog 15s, điều phối Sensor/FSM/MQTT/Serial |
| `firmware/smart_gardening_firmware/pins_config.h` | Quy hoạch chân an toàn trên XIAO ESP32-C3 (`D1`, `D2`, `D10`) & chốt chặn `static_assert` |
| `firmware/smart_gardening_firmware/sensor_manager.h` | Đọc `ADC1` cảm biến đất (`D1`), phao fail-safe (`D2`), hiệu chuẩn lưu NVS & chế độ `SIMULATED` |
| `firmware/smart_gardening_firmware/pump_controller.h` | Máy trạng thái `DISABLED / AUTO / MANUAL`, xung tưới/chờ thấm & cắt cứng độc lập `10s` (`N4`) |
| `firmware/smart_gardening_firmware/offline_buffer.h` | Bộ đệm vòng `120` mẫu lưu dữ liệu khi mất Wi-Fi/MQTT (`F6`, `N2`) |
| `firmware/smart_gardening_firmware/network_mqtt_manager.h` | Kết nối Wi-Fi, đồng bộ NTP UTC, MQTT QoS 1 + LWT, xử lý Command/ACK & gửi bù |
| `docs/PINOUT_MIGRATION_XIAO_ESP32C3.md` | Tài liệu chuyển đổi chân an toàn sang XIAO ESP32-C3 & checklist 4 bước trước khi cấp điện |
| `docs/circuit_diagram.html` | Sơ đồ đấu nối mạch tương tác (mở trực tiếp bằng trình duyệt) |
| `docs/INTERFACE_SPEC.md` | **Hợp đồng giao tiếp dùng chung** (MQTT Topics, JSON Payloads, mã lỗi `ALERTS.code`) |
| `wokwi/diagram.json` & `wokwi/wokwi_simulation.ino` | Mô phỏng mạch & logic FSM trên Wokwi |
| `scripts/serial_to_backend_bridge.py` | Cầu nối USB-Serial từ XIAO ESP32-C3 sang Backend/MQTT khi test qua cáp USB |

---

## 2. Hướng dẫn chạy nhanh & kiểm thử độc lập

1. **Nạp Firmware bằng Arduino IDE (hoặc PlatformIO):**
   - Mở `firmware/smart_gardening_firmware/smart_gardening_firmware.ino` trong Arduino IDE.
   - Chọn board **Seeed XIAO ESP32C3** và bật **`USB CDC On Boot: "Enabled"`**.
   - Nếu dùng PlatformIO: chạy `pio run -t upload -t monitor` trong thư mục `firmware/`.
   - Mở Serial Monitor ở `115200 baud` để dùng các phím hiệu chuẩn/kiểm tra (`H`, `D`, `W`, `P`, `T`, `S`).
2. **Mô phỏng mạch nhanh trên Wokwi:**
   - Mở `wokwi/diagram.json` và `wokwi/wokwi_simulation.ino` trên Wokwi để kiểm tra logic đọc đất/phao và cắt cứng `10s`.
3. **Chạy cầu nối USB-Serial (khi cần test với Backend của Dân qua cáp USB):**
   - Cài thư viện Python: `pip install pyserial paho-mqtt`.
   - Chạy `python scripts/serial_to_backend_bridge.py` (tùy chọn đặt biến môi trường `SERIAL_PORT=COMx`).

---

## 3. Quy tắc hợp đồng giao tiếp (`docs/INTERFACE_SPEC.md`)

- Giữ nguyên cấu trúc topic (`garden/{device_id}/telemetry`, `command`, `ack`, `status`), các trường định danh (`device_id`, `boot_id`, `seq`, `uptime_ms`, `measured_at`, `time_source`) và danh sách lệnh (`STOP`, `SET_MODE`, `PUMP_ON`, `PUMP_OFF`, `UPDATE_CONFIG`).
- Nếu cần thêm trường mới (ví dụ dữ liệu `DHT22` / `BH1750`), **phải thống nhất và cập nhật `docs/INTERFACE_SPEC.md` cùng Trần Bá Dân và Dương Đình Hưng** trước khi đổi payload.

---

## 4. Đầu việc tiếp theo cần hoàn thiện

1. **Đấu nối & hiệu chuẩn mạch thật:** Thực hiện đầy đủ 4 bước trong `docs/PINOUT_MIGRATION_XIAO_ESP32C3.md` (trở pull-down `10 kΩ` ở `D10`, diode `1N4007` trên bơm, chung `GND`), hiệu chuẩn khô/ướt theo giá thể thật.
2. **Đo kiểm trên phần cứng thật:**
   - **N4:** Reset mạch 3 lần liên tiếp đảm bảo bơm đứng im (`OFF`) và chế độ mặc định `DISABLED`; kiểm tra cắt cứng đúng `10.0s`.
   - **N2:** Ngắt Wi-Fi `2 phút`, nối lại và đối chiếu `seq` gửi bù lên Backend để đảm bảo tỷ lệ lưu $\ge 99\%$, không trùng.
3. **Mở rộng cảm biến (nếu triển khai theo F1):** Tích hợp thêm `DHT22` / `BH1750` lên các chân dự phòng `D3–D5`.

---

## 5. Cách bàn giao lại code khi hoàn thành

- **Giữ nguyên cấu trúc thư mục tương đối** (`firmware/...`, `docs/...`, `wokwi/...`, `scripts/...`) để khi gom lại vào thư mục gốc `c:\IOT\` có thể chép đè trực tiếp mà không xung đột với file của Dân và Hưng.
- Nếu có chỉnh sửa `docs/INTERFACE_SPEC.md`, hãy ghi chú rõ phần thay đổi để hợp nhất thủ công.
