# Smart Gardening với Mosquitto TLS, HTTPS và Docker Compose

Nhánh `mosquitto` dùng Mosquitto độc lập qua TLS, tên người dùng, mật khẩu và ACL. ESP32-C3 và backend kiểm tra chứng chỉ broker. Dashboard và API dùng HTTPS. Không có listener MQTT 1883 hoặc HTTP dự phòng.

| Thành phần | Địa chỉ | Phạm vi |
|---|---|---|
| ESP32 → Mosquitto | IP LAN của máy chủ, TCP 8883 | Mạng LAN dành cho thiết bị |
| Backend → Mosquitto | `broker:8883` trong Compose, `127.0.0.1:8883` trên máy | MQTT qua TLS |
| Dashboard, API và SSE | `https://localhost:8000` | Chỉ máy chủ theo mặc định |
| PostgreSQL 16 | `db:5432` | Nội bộ Compose, volume pgdata |

## 1. Chạy trên Docker Desktop

Dùng Docker Desktop chế độ Linux containers với Compose v2. Mở PowerShell tại thư mục chứa `compose.yaml`. Dùng `ipconfig` để tìm địa chỉ IPv4 của máy trên cùng mạng với ESP32. Thay `192.168.1.20` bằng địa chỉ đó. Nếu chỉ thử trên PC, có thể dùng `127.0.0.1` và cấp lại chứng chỉ trước khi dùng ESP32.

**Lần đầu**, chạy một lần để tạo tài khoản, mật khẩu, chứng chỉ và hai tệp cấu hình firmware. Dịch vụ setup tạo các tệp trên máy, không cần cài Python hay Mosquitto riêng.

```powershell
docker compose run --rm --build setup init --ip 192.168.1.20
```

Trên Linux, thêm `--user "$(id -u):$(id -g)"` trước `setup` để tệp thuộc về người dùng hiện tại. Nếu đã dùng bản cũ, xem mục 2 và bỏ qua init.

**Khởi động và kiểm tra**

```powershell
docker compose up --build -d --wait
docker compose ps
curl.exe --cacert infra/mosquitto/config/tls/ca.crt https://localhost:8000/api/v1/health
```

Chờ ba dịch vụ healthy. Kết quả health cần có `mqtt_connected=true`, `mqtt_tls=true` và `mqtt_port=8883`. Health phản ánh kết nối backend đến broker. Kiểm tra số đo mới trên dashboard để xác nhận thiết bị hoạt động.

Mở [dashboard](https://localhost:8000/) hoặc [Swagger UI](https://localhost:8000/docs). Chứng chỉ do CA riêng của lần triển khai ký. Để trình duyệt tin cậy, chỉ dùng `infra/mosquitto/config/tls/ca.crt` do chính bạn vừa tạo, sau khi kiểm tra nguồn gốc. Nếu chưa cấu hình tin cậy trong trình duyệt, kiểm tra bằng curl với `--cacert`. Không bỏ qua cảnh báo chứng chỉ. Tài khoản điều khiển là `BASIC_AUTH_USERNAME` và `BASIC_AUTH_PASSWORD` trong .env.

```powershell
docker compose logs --tail 80 backend broker db
docker compose down
```

`down` giữ volume PostgreSQL. Không thêm `-v` nếu muốn giữ dữ liệu. Không chạy Mosquitto và backend bản trực tiếp cùng lúc với Compose trên cùng cổng.

## 2. Nâng cấp bản cũ, đổi IP hoặc gia hạn

Bản trước TLS đã tạo `.env`, `firmware/smart_gardening_firmware/mqtt_local.h` và `infra/mosquitto/config/passwd`. Sao lưu chúng và dữ liệu trước khi chuyển. Chạy lệnh sau tại thư mục có ba tệp đó. Với bản đang chạy, dừng dịch vụ trước khi thay chứng chỉ.

```powershell
docker compose down
docker compose run --rm --build setup tls --ip 192.168.1.20
docker compose up --build -d --wait
```

Lệnh `tls` giữ các mật khẩu hiện tại, thêm mật khẩu PostgreSQL nếu thiếu, đặt cổng 8883 và tạo CA, chứng chỉ cùng `mqtt_ca.h` mới. Khóa ký CA không lưu trên đĩa. Chứng chỉ máy chủ có hạn 365 ngày. Mỗi lần cấp lại phải cập nhật CA phía máy khách, biên dịch và nạp lại ESP32. Nên cố định IP máy chủ trong DHCP.

Compose dùng PostgreSQL với tài khoản ứng dụng riêng. CSDL SQLite cũ không tự chuyển sang PostgreSQL. Muốn dùng tiếp dữ liệu SQLite, chọn mục 4 và chạy từ thư mục chứa CSDL cũ. Hai mật khẩu PostgreSQL trong .env phải khớp volume đã khởi tạo, thay .env không đổi mật khẩu trong PostgreSQL.

## 3. ESP32-C3

Mở `firmware/smart_gardening_firmware/smart_gardening_firmware.ino` trong Arduino IDE với board XIAO ESP32C3, bật USB CDC On Boot. Hoặc dùng `pio run -d firmware -t upload`. Biên dịch sau khi setup đã tạo `mqtt_local.h` và `mqtt_ca.h`. Firmware bản cũ chỉ dùng TCP nên cần nạp lại.

Serial Monitor 115200 baud, Newline. Thay tên Wi-Fi, mật khẩu và IP mẫu.

```text
WIFISSID Ten WiFi
WIFIPASS MatKhauWiFi
BROKER 192.168.1.20
NETINFO
```

NVS có thể giữ địa chỉ IP cũ. Lệnh BROKER phải khớp IP trên chứng chỉ. Firmware luôn dùng cổng 8883 và chờ đồng bộ giờ NTP trước khi thực hiện TLS. Nếu NTP chưa đồng bộ, kiểm tra DNS và kết nối tới máy chủ NTP, đặc biệt khi demo bằng điểm phát không có Internet. Nếu TLS thất bại, kiểm tra IP, CA, ngày giờ máy chủ và cổng TCP 8883 trên mạng riêng. Không dùng `setInsecure`.

## 4. Chạy trực tiếp trên Windows với SQLite

Cài Python 3.11 và [Mosquitto](https://mosquitto.org/download/) gồm mosquitto.exe và mosquitto_passwd.exe trong PATH hoặc C:\Program Files\mosquitto. Dùng thư mục gốc của dự án.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe broker.py init --ip 192.168.1.20
.\.venv\Scripts\python.exe broker.py start
```

Thay `init` bằng `tls` khi chuyển từ bản cũ. Nếu đã tạo cấu hình bằng Docker thì bỏ qua bước tạo lại. Mở cửa sổ PowerShell thứ hai và chạy `.\.venv\Scripts\python.exe run_backend.py`. Kiểm tra HTTPS như mục 1. Dùng Ctrl+C ở mỗi cửa sổ để dừng.

Cầu nối Serial tùy chọn cần `pip install -r scripts/requirements.txt` trong môi trường ảo. Chạy `python scripts/serial_to_backend_bridge.py` để chuyển số đo REAL qua HTTPS với X-Device-Token từ .env. Mặc định cầu nối không chuyển lệnh. Không chạy song song hai máy khách đóng vai cùng một ESP32.

## 5. Kiểm thử và phạm vi

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
node --test tests/dashboard.test.cjs
.\.venv\Scripts\python.exe scripts/test_step3_backend.py
.\.venv\Scripts\python.exe scripts/test_realtime_sse.py
```

Hai script tạo Mosquitto TLS trên loopback, dùng chứng chỉ và SQLite tạm. Chúng kiểm tra sai tên máy chủ, đăng nhập ẩn danh, ACL, telemetry, lệnh STOP, ACK và SSE. GitHub Actions kiểm tra Compose trên Ubuntu, xác thực HTTPS, kết nối MQTT của backend và bản ghi thiết bị trong PostgreSQL.

So với báo cáo tại f1007ea, nhánh này bổ sung TLS, HTTPS, ACL, token nạp số đo, PostgreSQL và Compose. Xác thực MQTT dùng mật khẩu qua TLS một chiều, chưa dùng mTLS. PostgreSQL chỉ mở trong mạng nội bộ Compose, chưa bật TLS cho kết nối CSDL. Chưa thay đổi cơ chế chờ PUBACK, lưu đệm flash hay kiểm thử vận hành 7 ngày. Cần đo lại trên mạch thật.

Giữ kín .env, passwd, khóa máy chủ, mqtt_local.h và firmware đã biên dịch. Không chia sẻ đầu ra đầy đủ của `docker compose config` vì có thể chứa mật khẩu. Git bỏ qua các tệp tạo riêng. Nếu mật khẩu cũ từng được đưa lên GitHub, hãy thay chúng trước khi triển khai.
