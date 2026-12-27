# Smart Gardening với Mosquitto trên Windows

Bản này dựa trên commit f1007ea. FastAPI và Mosquitto chạy ở hai tiến trình riêng trên cùng máy Windows. ESP32-C3 kết nối qua Wi-Fi. Backend chỉ là máy khách MQTT. Khi broker dừng, API vẫn phục vụ lịch sử và tự thử kết nối lại. Lệnh trực tiếp khi mất MQTT trả HTTP 503. Nếu cấu hình hoặc hiệu chuẩn chỉ được lưu trên máy chủ, hãy gửi lại sau khi kết nối phục hồi.

## So với báo cáo Nhóm 05 tại f1007ea

| Mục báo cáo | Bản gốc | Nhánh mosquitto |
|---|---|---|
| 4.3.2 | Dùng broker ngoài khi cổng cục bộ đã có dịch vụ, tự mở broker nhúng khi trống | Chỉ kết nối Mosquitto ngoài, tự thử lại khi mất kết nối |
| 3.7, 3.8, A.5 | POST telemetry công khai, CORS mở, mật khẩu demo trong JavaScript | POST telemetry yêu cầu X-Device-Token, dashboard cùng nguồn, xác thực Basic bằng thông tin riêng |
| 6.3, 7.2 | MQTT ẩn danh, Wi-Fi mặc định trong firmware | Tài khoản riêng, ACL theo topic, bỏ thông tin Wi-Fi mặc định |
| 5.2 | Kiểm thử backend 5/6 do tiêu đề cũ | Sửa kiểm tra tiêu đề và kiểm tra lệnh qua máy khách thiết bị riêng |

Đây là phiên bản sau báo cáo. Chưa bật TLS, HTTPS, chưa bổ sung lưu đệm flash, chờ PUBACK chiều lên hay bộ đo SIL. Kết quả chạy thử phần mềm không thay thế kiểm thử phần cứng hoặc vận hành 7 ngày. Không dùng các số liệu cũ làm kết quả đo cho nhánh mới.

## 1. Chuẩn bị một lần

Dùng Python 3.11 và [Mosquitto cho Windows](https://mosquitto.org/download/). Đã thử với Mosquitto 2.0.22 x64. Cần cả mosquitto.exe và mosquitto_passwd.exe trong C:\Program Files\mosquitto hoặc PATH. Không cần chạy dịch vụ Windows song song. Mở PowerShell ở thư mục chứa broker.py.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
python broker.py init
```

Lệnh init tạo ba tệp riêng cho lần triển khai này. Không sao chép .env.example thành .env trước bước init.

- `.env` chứa thông tin MQTT của backend_service và mật khẩu dashboard BASIC_AUTH_PASSWORD và TELEMETRY_TOKEN cho cầu nối USB.
- `firmware/smart_gardening_firmware/mqtt_local.h` chứa mật khẩu MQTT của esp32-01.
- `infra/mosquitto/config/passwd` chứa mật khẩu đã băm bằng mosquitto_passwd.

Giữ kín cả ba tệp và bản firmware đã biên dịch. Init từ chối ghi đè. Nếu cần tạo lại, sao lưu và chuyển cả ba ra nơi riêng trước khi chạy init, rồi nạp lại firmware. Biến môi trường hệ thống được ưu tiên hơn .env.

Nếu chuyển từ bản cũ, dùng một thư mục mới để tránh ghi đè cấu hình. Thay mật khẩu Wi-Fi và mọi mật khẩu đã từng đưa lên GitHub nếu chúng vẫn được dùng. Lịch sử Git và NVS trên bo mạch vẫn có thể giữ thông tin cũ. Không đưa .env, mqtt_local.h, passwd hoặc firmware đã biên dịch vào commit.

## 2. Mỗi lần chạy

Ở cửa sổ PowerShell thứ nhất, chạy `python broker.py start`. Giữ cửa sổ này mở. Ở cửa sổ thứ hai, cùng thư mục, chạy `.\.venv\Scripts\python.exe run_backend.py`.

Mở [health](http://127.0.0.1:8000/api/v1/health). `mqtt_connected: true` cho biết backend đã kết nối broker. Mở [dashboard](http://127.0.0.1:8000/) để kiểm tra dữ liệu mới từ ESP32. Khi trình duyệt hỏi tài khoản điều khiển, dùng admin và BASIC_AUTH_PASSWORD trong .env. Dashboard mặc định chỉ mở trên máy này. Ctrl+C ở từng cửa sổ để dừng.

## 3. Nạp firmware

Cần nạp lại vì firmware cũ không gửi tên tài khoản và mật khẩu MQTT. Dùng Arduino IDE mở firmware/smart_gardening_firmware/smart_gardening_firmware.ino, chọn XIAO ESP32C3, bật USB CDC On Boot. Hoặc chạy `pio run -d firmware -t upload` với PlatformIO. Giữ DEVICE_ID là esp32-01.

Chạy `ipconfig` trên PC, lấy IPv4 của card Wi-Fi cùng mạng 2,4 GHz với ESP32. Trong Serial Monitor 115200 baud, chọn Newline, gửi từng dòng sau với giá trị thật. IP dưới đây chỉ là ví dụ.

```text
WIFISSID Ten WiFi
WIFIPASS MatKhauWiFi
BROKER 192.168.1.20
```

Địa chỉ lưu trong NVS. ESP32 dùng IP LAN của PC. Backend trên cùng PC dùng 127.0.0.1. Kiểm tra log kết nối MQTT trên Serial và số đo mới trên dashboard. Mở TCP 1883 trong firewall chỉ cho mạng riêng cần dùng. MQTT cổng 1883 chưa có TLS, chỉ dùng trên LAN tin cậy, không chuyển tiếp cổng ra Internet.

## 4. Chẩn đoán và kiểm thử

- Cổng 1883 bận khi start. Kiểm tra `Get-NetTCPConnection -LocalPort 1883 -State Listen` và `Get-Service mosquitto`. Chỉ dùng một broker với đúng cấu hình dự án. Bản backend cũ hoặc dịch vụ Windows mặc định có thể đã chiếm cổng.
- CONNACK 4/5. Kiểm tra đã nạp đúng firmware sau init và đang chạy cấu hình từ broker.py. Nếu chỉ ESP32 mất kết nối, kiểm tra IP, firewall và chế độ chặn các máy cùng Wi-Fi giao tiếp với nhau.
- Mosquitto cho phép esp32-01 ghi telemetry, status, ack và đọc command trong garden/esp32-01/. Backend có quyền chiều ngược lại. Giữ nguyên JSON, QoS 1 và LWT. Dữ liệu lâu dài nằm trong SQLite. Broker không ghi phiên xuống đĩa. Backend vẫn lọc dữ liệu SIMULATED như bản gốc.
- Để thử không cần mạch, chạy các lệnh dưới đây. Hai script tạo Mosquitto trên loopback cổng ngẫu nhiên với tài khoản và SQLite tạm. Lệnh STOP chỉ gửi đến máy khách thử nghiệm. Chúng kiểm tra kết nối khi broker mở sau backend, dữ liệu cảm biến, cảnh báo, lệnh, ACK và SSE.

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe scripts\test_step3_backend.py
.\.venv\Scripts\python.exe scripts\test_realtime_sse.py
```

## 5. Cầu nối USB và HTTP

Cài thêm thư viện bằng `python -m pip install -r scripts/requirements.txt` trong môi trường ảo. Chạy `python scripts/serial_to_backend_bridge.py`. Mặc định chỉ chuyển số đo REAL qua HTTP đến máy cục bộ. Script tự đọc TELEMETRY_TOKEN từ .env để gửi trong header X-Device-Token. Token chỉ áp dụng cho esp32-01. Các ứng dụng HTTP cũ cũng cần gửi header này và dùng device_id khớp URL.

Nếu dùng chuyển tiếp lệnh USB, đặt biến môi trường MQTT_DEVICE_PASSWORD bằng mật khẩu thiết bị trên máy thử. Tránh chạy đồng thời cầu nối hai chiều và ESP32 nối MQTT trực tiếp. Phản hồi từ cầu nối không xác nhận phần cứng đã thực thi. Ưu tiên ESP32 kết nối MQTT trực tiếp để kiểm tra ACK.

API đọc vẫn công khai trên địa chỉ bind. Giữ APP_HOST=127.0.0.1 khi chỉ dùng trên máy chủ. Nếu mạng không tin cậy, cần triển khai TLS cho cả broker và firmware, cùng HTTPS cho dashboard trước khi mở rộng truy cập.
