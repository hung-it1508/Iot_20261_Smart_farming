# Hướng dẫn hiểu code Dashboard, Simulator và Benchmark

Tài liệu dành cho Dương Đình Hưng, MSSV 20235340. Đọc cùng mã nguồn; tìm tên hàm bằng Ctrl+F hoặc `rg -n "tên_hàm" frontend/js/app.js scripts` để tới đúng vị trí.

## 1. Phần của bạn nằm ở đâu trong hệ thống?

Bạn xây dựng giao diện giám sát/điều khiển, một node giả lập phục vụ tích hợp, công cụ đo và tài liệu. Firmware thực thi điều khiển vật lý; backend lưu dữ liệu, cung cấp API/SSE và chuyển tiếp lệnh qua MQTT.

```mermaid
flowchart LR
    D[ESP32 thật hoặc Simulator] -->|MQTT telemetry / status / ACK| M[MQTT broker]
    M --> B[Backend và cơ sở dữ liệu]
    B -->|REST ban đầu và SSE cập nhật| W[Web Dashboard]
    W -->|REST gửi lệnh / cấu hình| B
    B -->|MQTT command qua broker| D
```

Trình duyệt hiện không kết nối trực tiếp MQTT. Nó dùng HTTP REST và SSE với backend. Simulator dùng MQTT hai chiều. Benchmark dùng cả REST và MQTT để phát dữ liệu, gửi lệnh và quan sát kết quả.

Ví dụ đất khô: ESP32 đọc ADC → gửi telemetry → backend lưu → Dashboard nhận SSE → cập nhật độ ẩm. Quyết định bật bơm AUTO và bảo vệ bơm phải nằm ở firmware theo thiết kế nhóm; JavaScript không phải bộ điều khiển an toàn độc lập.

Phao chỉ trả trạng thái đủ/cạn. Không thể suy ra mức nước cm/lít từ một biến `tank_ok`.

## 2. Các dữ liệu phải nắm chắc

| Trường | Ý nghĩa | Tác dụng trong phần của bạn |
|---|---|---|
| `device_id` | ID của thiết bị | Chọn API, MQTT topic và phân biệt node |
| `boot_id` | ID phiên khởi động | Phân biệt mẫu/lệnh giữa các lần reboot |
| `seq` | Số thứ tự mẫu trong phiên | Nhận diện mẫu trùng và mẫu thiếu |
| `uptime_ms` | Thời gian từ khởi động theo đồng hồ đơn điệu | Kiểm tra hạn lệnh, hỗ trợ suy thời gian đo |
| `measured_at` | Thời điểm đo tại nguồn | Sắp xếp biểu đồ theo lúc đo |
| `received_at` | Thời điểm backend nhận | Hiển thị dự phòng khi chưa có thời gian đo |
| `source` | `REAL` hoặc `SIMULATED` | Phân biệt số liệu thật/giả lập khi demo và báo cáo |
| `is_buffered_replay` | Mẫu gửi bù sau gián đoạn | Gắn nhãn “Bù” trên biểu đồ |
| `cmd_id` | ID một lệnh | Ghép ACK với đúng yêu cầu điều khiển |

Khóa duy nhất của mẫu theo đặc tả là `(device_id, boot_id, seq)`. MQTT QoS 1 có thể gửi lặp; cơ chế chống trùng của backend vẫn cần thiết. Frontend cũng upsert theo khóa này để một mẫu không tạo hai điểm trong lịch sử đang xem.

Ví dụ: mẫu đo lúc 10:00:05 đến sau mẫu 10:00:10. Điểm gửi bù phải nằm trước điểm 10:00:10. Sắp xếp theo thời điểm nhận sẽ làm sai thứ tự diễn biến độ ẩm.

## 3. `frontend/index.html`: bộ khung giao diện

HTML khai báo cấu trúc và các vị trí JavaScript cập nhật bằng `id`. Nó không đọc cảm biến hay xử lý MQTT.

| Khối | ID/chi tiết cần tìm | Luồng sử dụng |
|---|---|---|
| Thanh đầu trang | `hdr-online-text`, `hdr-boot-id`, `hdr-seq`, `hdr-source` | Hiện kết nối và nguồn dữ liệu |
| Cảnh báo | `device-disconnected-banner`, `critical-alert-banner` | Phân biệt mất kết nối với cảnh báo thiết bị |
| Độ ẩm đất | `val-soil-pct`, `bar-soil-pct`, `val-soil-mv` | Hiện chỉ số %, điện áp và ngưỡng |
| Bình nước | `tank-badge`, `tank-visual`, `val-tank-interlock` | Hiện đủ/cạn và trạng thái khóa bơm |
| Bơm | `pump-badge`, `pump-rotor`, `val-mode-state` | Hiện ON/OFF, chế độ và trạng thái tưới |
| Điều khiển | `onclick="sendEmergencyStop()"`, `sendSetMode(...)`, `sendManualPumpOn(...)` | Gọi các hàm JS toàn cục |
| ACK | `ack-status-pill`, `ack-cmd-id`, `ack-cmd-result` | Theo dõi lệnh gần nhất |
| Cấu hình | các input `cfg-*` | Nhập ngưỡng và thời gian AUTO |
| Biểu đồ | `<canvas id="soilChart">` | Chart.js vẽ lịch sử |
| Menu và popup | `section-modal-backdrop`, các `data-modal-panel` | Một vỏ modal dùng chung cho ba panel Thống kê/Lệnh/Cảnh báo |
| Toast | `toast-container`, `aria-live="polite"` | Hiện thông báo ngắn |

Ba mục popup không phải ba trang web độc lập. `openSectionModal(sectionKey)` chọn panel tương ứng trong cùng một overlay. Khi đổi một ID HTML, phải tìm toàn bộ chỗ JS/CSS dùng ID đó.

Các thẻ `<a>` tải CSV gọi thẳng endpoint backend. Frontend không tự xuất dữ liệu MQTT thành file. Nếu backend yêu cầu Authorization header riêng cho tải CSV, cần kiểm tra cơ chế tải/xác thực khi ghép; thẻ `<a>` không dùng `BASIC_AUTH_HEADER` của `fetch`.

## 4. `frontend/css/styles.css`: cách biểu diễn trạng thái

File CSS được chia theo phần bằng comment lớn; không cần học thuộc từng dòng.

| Nhóm CSS | Nên hiểu |
|---|---|
| Biến màu và kiểu chữ đầu file | Các biến `--...` giúp đổi theme và dùng cùng màu trạng thái |
| Navbar, badge và dot | Màu/trạng thái online, offline, cảnh báo |
| Main layout, grid, banner | Bố trí cảm biến, điều khiển, biểu đồ |
| Interactive cards | Ánh sáng theo con trỏ, độ nghiêng; JS truyền CSS custom properties |
| Sensor metrics và visualizers | Thanh độ ẩm, bình nước SVG, rotor bơm |
| Buttons và control panel | STOP nổi bật, nút mode, hộp ACK, form cấu hình |
| Chart, metrics, tables | Khu biểu đồ, bảng số liệu, lệnh và cảnh báo |
| Modal và toast | Lớp phủ, panel được mở, thông báo tự đóng |
| Media queries | Đổi bố cục tại 1180 px, 720 px; hỗ trợ giảm chuyển động |

JS thường đổi `className`, `classList` hoặc `style.width`; CSS quyết định hình thức tương ứng. Rotor quay chỉ phản ánh trạng thái dữ liệu nhận được, không phải phép đo cơ khí xác nhận bơm đang quay.

## 5. `app.js`: thứ tự hoạt động khi mở trang

Điểm bắt đầu là listener `DOMContentLoaded` ở cuối file:

```text
initMenuAndModals()
initInteractiveMotion()
initCharts()
refreshDashboard()          lấy trạng thái và lịch sử ban đầu
connectRealtimeStream()    mở luồng SSE
setInterval(...)           kiểm tra điều kiện đồng bộ mỗi giây
```

`refreshDashboard()` và kết nối SSE được khởi động mà không chờ nhau hoàn tất. SSE đem thay đổi mới, còn REST cho ảnh chụp trạng thái/lịch sử. Mỗi 1 giây, code chỉ gọi refresh nếu SSE mất kết nối hoặc lần đồng bộ đầy đủ đã cách ít nhất 10 giây. Do đó có SSE vẫn đồng bộ REST định kỳ; không phải cứ mỗi giây luôn gọi mọi API.

### Các biến trạng thái

| Biến | Vai trò |
|---|---|
| `DEVICE_ID` | Hiện cố định `esp32-01`; khi đổi cần đồng bộ cả link CSV trong HTML |
| `BASIC_AUTH_HEADER` | Header xác thực demo cho thao tác ghi; `btoa` chỉ mã hóa Base64, không mã hóa bảo mật |
| `soilChart` | Đối tượng Chart.js đang vẽ |
| `telemetryHistory` | Cửa sổ tối đa 40 mẫu được sắp xếp theo thời gian |
| `isDeviceOnline` | Backend báo thiết bị online hay không |
| `sseSource`, `isSseConnected` | Luồng HTTP SSE có hoạt động không; khác với thiết bị online |
| `configLoadedOnce` | Tránh ghi đè form người dùng đang sửa sau mỗi telemetry |
| `secondaryRefreshTimer` | Gộp nhiều sự kiện gần nhau thành lần tải dữ liệu phụ |
| `lastFullSyncAtMs` | Thời điểm bắt đầu lần đồng bộ REST đầy đủ gần nhất |

Trình duyệt có thể vẫn nối SSE trong khi ESP32 mất mạng: kết nối trình duyệt–backend và kết nối thiết bị–broker là hai đường riêng.

### Bản đồ toàn bộ nhóm hàm

| Hàm | Đầu vào / nhiệm vụ |
|---|---|
| `showToast` | Tạo thông báo theo loại, tự ẩn sau thời lượng |
| `openSectionModal`, `closeSectionModal`, `initMenuAndModals` | Chọn panel, đóng overlay, xử lý click ngoài và Escape |
| `initInteractiveMotion` | Gắn chuyển động con trỏ và animation frame; tôn trọng reduced motion |
| `initCharts` | Tạo biểu đồ ba đường: độ ẩm, ngưỡng bật, ngưỡng dừng |
| `refreshDashboard` | `Promise.all` tải summary, telemetry, alerts, reliability rồi render |
| `refreshSecondaryData` | Chỉ tải cảnh báo và độ tin cậy |
| `scheduleSecondaryRefresh` | Debounce dữ liệu phụ; mặc định đợi 150 ms |
| `sortedTelemetry` | Sắp xếp bản sao theo `measured_at`, dự phòng `received_at` |
| `upsertTelemetryPoint` | Thay mẫu cùng khóa hoặc thêm mẫu mới, sắp xếp rồi giữ 40 mẫu mới nhất |
| `connectRealtimeStream` | Mở EventSource, parse JSON, nhận summary/telemetry/ACK và xử lý lỗi SSE |
| `renderSummary` | Đổi dữ liệu summary thành DOM cho cảm biến, bình, bơm, mode, cấu hình và lệnh |
| `highlightModeButtons` | Tô sáng chế độ mà dữ liệu thiết bị xác nhận |
| `updateAckBox` | Hiện ID, loại, trạng thái, kết quả của lệnh |
| `renderCharts` | Tạo nhãn giờ và dữ liệu ba đường; thêm “Bù” cho replay |
| `postCommand` | Gửi JSON lệnh bằng POST, hiện lỗi, cập nhật ACK ban đầu |
| `sendEmergencyStop`, `sendSetMode`, `sendManualPumpOn`, `sendManualPumpOff` | Các wrapper tạo đúng loại lệnh/payload |
| `saveIrrigationConfig` | Đọc input, kiểm tra giá trị, PUT cấu hình |
| `calibrateSoilSensor` | POST `DRY`, `WET` hoặc `RESET`, hiện mốc và theo dõi sync command nếu có |
| `renderCommandsTable` | Vẽ bảng lệnh và số lượng ở menu |
| `renderAlertsTable` | Vẽ cảnh báo, đếm cảnh báo mở và bật chấm cảnh báo |
| `renderReliabilityMetrics` | Hiện chỉ số backend cung cấp; thiếu thì báo chưa có số liệu |
| `parseUtcDate`, `formatShortTime` | Chuẩn hóa timestamp thiếu timezone thành UTC và hiển thị giờ Việt Nam |

### Luồng SSE và lịch sử gửi bù

`EventSource('/api/v1/devices/esp32-01/stream')` là luồng một chiều backend → trình duyệt. Gửi lệnh ngược lại dùng `fetch`, không dùng SSE. EventSource có cơ chế kết nối lại của trình duyệt; code đổi `isSseConnected` khi mở/lỗi và dùng REST dự phòng.

Trong `onmessage`, code `JSON.parse(evt.data)`. Nếu có `msg.summary` thì cập nhật tổng quan; nếu có telemetry thì upsert; nếu là ACK của lệnh đang hiển thị thì cập nhật hộp ACK ngay. Với sự kiện khác snapshot, dữ liệu phụ được tải lại qua debounce.

Ví dụ upsert: nhận `(boot=7, seq=12)` hai lần, lần sau có thời điểm suy luận chính xác hơn → thay điểm cũ. Nhận một mẫu cũ mới gửi bù → chèn theo thời gian; nếu nó nằm ngoài cửa sổ 40 mẫu thì không đẩy mất mẫu mới nhất.

Biểu đồ hiện dùng nhãn thời gian dạng chuỗi trên trục category. Các điểm có thứ tự thời gian đúng nhưng cách đều nhau theo mẫu; khoảng trống 5 giây và 5 phút chưa được vẽ theo tỷ lệ thời gian thực. Khi cần biểu diễn độ dài gián đoạn, phải chuyển sang trục thời gian/linear và tọa độ timestamp. Cửa sổ 40 điểm là giới hạn hiển thị, không phải giới hạn lưu trữ backend.

## 6. Luồng lệnh và ACK

```mermaid
sequenceDiagram
    participant U as Người dùng
    participant W as Dashboard
    participant B as Backend
    participant D as Thiết bị qua MQTT
    U->>W: Bơm 5 giây trong MANUAL
    W->>B: POST commands: PUMP_ON + duration_ms
    B-->>W: command.id và trạng thái ban đầu
    B->>D: MQTT command có cmd_id
    D-->>B: ACK ACCEPTED
    B-->>W: SSE summary/ack
    D-->>B: ACK COMPLETED sau khi kết thúc
    B-->>W: SSE cập nhật ACK và trạng thái bơm
```

Các trạng thái phải phân biệt:

| Trạng thái | Cách giải thích khi demo |
|---|---|
| `PENDING` | Backend đã tạo lệnh, chưa có xác nhận thực thi |
| `ACCEPTED` | Thiết bị chấp nhận và bắt đầu xử lý |
| `COMPLETED` | Thiết bị báo xử lý hoàn tất; đọc thêm `result` để biết hoàn tất bình thường hay bị ngắt |
| `REJECTED` | Thiết bị/backend từ chối do điều kiện không hợp lệ |
| `TIMEOUT` | Hết thời hạn mà chưa có phản hồi cần thiết |

HTTP 200 không tự chứng minh bơm đã chạy/dừng. Bấm nút chỉ khởi tạo yêu cầu. Xác nhận ứng dụng dựa trên ACK và telemetry; nghiệm thu vật lý còn cần quan sát tín hiệu/bơm thật.

STOP gửi `{type:'STOP', payload:{}}`; simulator xử lý trước kiểm tra boot ID/hạn lệnh, tắt bơm và về `DISABLED`. `PUMP_OFF` chỉ yêu cầu tắt bơm; không có bước đổi chế độ như STOP. Khi thiết bị offline, cảnh báo trên web không bảo đảm MQTT sẽ giao lệnh lúc node quay lại; còn phụ thuộc session, TTL và backend.

`PUMP_ON` chỉ hợp lệ theo thiết kế khi `MANUAL`, bình đủ nước và thời lượng trong 1000–10000 ms. Kiểm tra frontend hỗ trợ UX; backend/firmware vẫn phải tự kiểm tra. Không thể dựa vào việc nút đã bị ẩn hoặc giao diện báo khóa để thay thế khóa bơm ở thiết bị.

## 7. Cấu hình, hiệu chuẩn và CSV

`saveIrrigationConfig()` đọc bốn input. Ngưỡng bật phải nhỏ hơn ngưỡng dừng để tạo vùng trễ, giảm bật/tắt liên tục quanh một mốc. `pulse_ms` là mỗi đợt bơm; `soak_ms` là thời gian đợi nước thấm. Code gửi thêm `max_cycle_ms=20000`, `max_continuous_ms=10000` làm giới hạn cấu hình.

Một ví dụ AUTO theo thiết kế hệ thống: độ ẩm dưới 35% → bơm theo đợt → chờ thấm → đo lại → đạt 55% thì dừng; firmware chịu trách nhiệm triển khai và bảo vệ. Simulator hiện chưa thực hiện vòng AUTO đó.

`calibrateSoilSensor(action)` gọi backend để lưu mốc khô/ướt hoặc reset; backend trả mốc mới, độ ẩm tính lại và có thể trả `sync_command`. Nếu có lệnh đồng bộ, UI đưa vào hộp ACK. Thành công lưu trên server và thành công lưu trên thiết bị là hai mốc cần phân biệt.

Nguyên lý chỉ số độ ẩm theo hai mốc: `index = (dry_mv - soil_mv) / (dry_mv - wet_mv) × 100`, giới hạn 0–100. Frontend nhận `soil_moisture_index` để hiển thị; công thức nghịch xuất hiện trong simulator để tạo điện áp từ chỉ số. Đây là chỉ số tương đối sau hiệu chuẩn, không mặc nhiên là phần trăm nước thể tích thực.

### API mà frontend hiện gọi

Đặt `base=/api/v1/devices/{DEVICE_ID}`. Bảng này mô tả client hiện có, chưa xác nhận thực tế với backend trong repo này.

| Method | Đường dẫn sau `base` | Vai trò |
|---|---|---|
| GET | `/summary` | `device`, `latest_telemetry`, `config`, `open_alerts`, `recent_commands` |
| GET | `/telemetry?limit=40` | Lịch sử trong `items` |
| GET | `/alerts?limit=20` | Cảnh báo trong `items` |
| GET | `/metrics/reliability` | Chỉ số N1–N3, trùng, replay, tổng mẫu |
| GET | `/stream` | SSE với dữ liệu JSON trong message |
| POST | `/commands` | Tạo lệnh; mong có `command` trong response |
| PUT | `/config` | Lưu cấu hình AUTO |
| POST | `/calibrate-soil` | Hiệu chuẩn từ xa |
| GET | `/export/telemetry.csv`, `/export/commands.csv`, `/export/alerts.csv`, `/export/pump_events.csv` | Backend tạo và trả CSV |

Benchmark gọi thêm GET `/commands/{cmd_id}` và `/metrics/reliability?boot_id=...`.
SSE client đang dùng `onmessage`; backend cần phát message mặc định hoặc hình thức tương thích. Nếu backend chỉ phát named events bằng trường SSE `event:`, phải đăng ký listener tương ứng khi tích hợp.

## 8. `scripts/mqtt_simulator.py`: node MQTT giả lập

| Hàm/phần | Vai trò |
|---|---|
| `__init__` | Khởi tạo trạng thái, boot ID ngẫu nhiên nếu không truyền, MQTT client và LWT |
| `_uptime_ms` | Tính uptime bằng `time.monotonic()` để không bị đổi giờ hệ thống |
| `_on_connect` | Publish online retained và subscribe command |
| `_on_message` | Đọc JSON, ưu tiên STOP, kiểm tra boot/hạn lệnh, xử lý từng loại command |
| `_stop_manual_pump` | Tắt bơm, xóa deadline và kết thúc lệnh bơm đang treo nếu có |
| `_finish_manual_pump_if_due` | Hoàn thành bơm khi đạt deadline |
| `_send_ack` | Publish phản hồi theo `cmd_id`, có trạng thái bơm và mode |
| `publish_telemetry_once` | Tăng seq, tạo dữ liệu cảm biến/trạng thái, publish source SIMULATED |
| `run_forever` | Poll MQTT với timeout 50 ms, kiểm tra deadline và gửi telemetry theo chu kỳ |
| Khối `__main__` | Đọc `--host`, `--port`, `--device-id`, `--interval` rồi chạy |

Các topic đều là `garden/{device_id}/...`: `telemetry`, `command`, `ack`, `status`. Telemetry/ACK dùng QoS 1, không retained. Status có retained để subscriber mới nhận được trạng thái gần nhất. LWT do broker phát khi mất kết nối bất thường; Ctrl+C là dừng chủ động, simulator tự publish offline.

Độ ẩm giả tăng khi bơm ON và giảm khi OFF, có giới hạn giá trị. Đây là dữ liệu minh họa, không phải mô hình vật lý đất/nước. Các lần publish ngoài chu kỳ, ví dụ sau lệnh, cũng làm thay đổi chỉ số giả lập.

Điểm cần hiểu nhất: callback `PUMP_ON` không sleep chờ tưới xong. Nó đặt `pump_deadline` và trả quyền cho vòng MQTT để vẫn nhận STOP. Vòng lặp so thời gian hiện tại với deadline; STOP xóa deadline nên không phát sinh hoàn tất giả sau khi đã hủy tưới.

Khi STOP ngắt một lệnh PUMP_ON, simulator gửi `COMPLETED` cho lệnh bơm kèm `INTERRUPTED_BY_STOP`, rồi gửi ACK STOP. Vì vậy không được diễn giải mọi `COMPLETED` là đã tưới đủ thời lượng.

Giới hạn hiện tại: khởi tạo ở `AUTO` để demo nhưng không có thuật toán AUTO; `cycle_pumped_ms` chưa tính tổng; cấu hình chỉ lưu RAM, không NVS; chưa mô phỏng đầy đủ hiệu chuẩn và chống lặp command QoS 1; không tự reconnect sau khi vòng MQTT lỗi. CLI cũng chưa có tùy chọn thay phao hoặc mô phỏng đệm mất mạng. Đo N2 do script benchmark riêng thực hiện. Với firmware thật, chế độ sau khởi động cần theo quy định an toàn của nhóm.

## 9. `verify_n1_n2_n3_benchmarks.py`: hiểu phép đo

Script tạo node MQTT riêng, tự phản hồi STOP, đồng thời dùng HTTP quan sát backend. Nó không điều khiển thiết bị ESP32 để đo GPIO. Dừng node khác cùng ID trước khi chạy để tránh nhận nhầm ACK/telemetry.

| Hàm | Nhiệm vụ và lý do |
|---|---|
| `percentile` | Tính p95 nearest-rank; dữ liệu rỗng là lỗi, không trả độ trễ 0 |
| `request_json` | Gửi HTTP, gọi `raise_for_status`, đọc JSON |
| `wait_for` | Poll có deadline, điều kiện thành công và điều kiện lỗi cuối cùng |
| `matching_sample` | Kiểm tra đúng device/boot/seq; tránh dùng summary cũ làm kết quả N1 |
| `replay_complete` | Chỉ đạt khi đủ mẫu duy nhất, tỷ lệ và đếm trùng |
| `make_sample` | Tạo payload thống nhất source SIMULATED |
| `write_csv` | Ghi tiêu đề và các hàng bằng thư viện CSV |
| `measure_n2` | 25 mẫu quá khứ + 5 lặp, đợi backend lưu/loại trùng |
| `measure_n1` | Publish từng mẫu rồi đợi đúng mẫu hiện ở summary |
| `measure_n3` | POST STOP, lấy ID rồi poll đúng command đến COMPLETED/REJECTED/TIMEOUT |
| `run_benchmarks` | Chuẩn bị MQTT/HTTP, chờ SUBACK, chạy N2→N1→N3, xuất metadata và đóng tài nguyên |
| `parse_args` | Đọc môi trường chạy, số mẫu/lượt, thư mục xuất và xác thực |

N2 chạy trước nên sử dụng seq 1–25; N1 tiếp tục từ seq 26. Boot ID mới mỗi phiên giúp tách số liệu các lần chạy. SUBACK xác nhận broker đã đăng ký command subscription trước khi gửi bài đo STOP.

Hai loại đồng hồ có nhiệm vụ khác nhau: UTC cung cấp timestamp có thể đọc/đối chiếu; `perf_counter()` đo khoảng thời gian trong cùng tiến trình, tránh ảnh hưởng khi giờ hệ thống bị điều chỉnh. Các payload giả lập coi đồng hồ máy chủ đã đồng bộ và dùng trường `time_source=NTP` theo định dạng bàn giao; script không tự kiểm chứng NTP thật.

N1 hiện đo publish → API quan sát, chưa đo SSE → DOM render. N2 chỉ tạo lịch sử 25 mẫu cách nhau 5 giây rồi gửi bù, không ngắt Wi-Fi 2 phút thực tế. N3 đo REST → MQTT → ACK giả lập → REST, gồm cả thời gian polling HTTP, chưa đo thiết bị vật lý. Đây là các phép đo proxy phục vụ kiểm tra tích hợp; phạm vi nghiệm thu phải nêu riêng.

Script không in “đạt” vô điều kiện. FAIL là chưa đáp ứng tiêu chí; ERROR là lỗi chạy/HTTP/MQTT. Mỗi lần chạy có thư mục riêng và `summary.json` kèm Git revision. Tham số mật khẩu không được đưa vào metadata.

p95 trả lời “mốc độ trễ mà khoảng 95% mẫu không vượt quá”, khác trung bình. Với 20 giá trị đã sắp xếp, nearest-rank p95 lấy phần tử thứ 19. p95 tốt không tự chứng minh mọi mẫu đạt, nên script còn kiểm tra từng mẫu/lượt và trạng thái ACK.

## 10. Các kiểm tra hiện có và cách đọc kết quả

Chạy lệnh trong [README](../README.md). JavaScript có 5 ca: thứ tự replay và thay mẫu trùng, cửa sổ lịch sử, số liệu bị thiếu, ACK SSE và chặn cấu hình sai. Python có 5 ca simulator, 10 ca benchmark, tập trung STOP, thời lượng, bình cạn, mẫu cũ, chống trùng, timeout và báo lỗi đúng.

Các ca dùng mock để cô lập logic. “20 tests passed” có nghĩa những trường hợp logic đó đạt, không có nghĩa Dashboard đã chạy qua backend thật hoặc p95 đo trên ESP32 đã đạt.

Hai CSV có sẵn cần đọc cùng [EVIDENCE.md](EVIDENCE.md). Chúng được kế thừa; script mới dùng tên cột/phương pháp đo khác và lưu thư mục riêng. Không lấy CSV cũ làm đầu ra của phiên bản benchmark hiện tại.

## 11. Tự lần theo ba tình huống để hiểu chắc

**Mẫu gửi bù:** tạo mẫu có `measured_at` cũ, cùng boot và seq chưa có → `onmessage` → `upsertTelemetryPoint` → `sortedTelemetry` → `renderCharts`. Nếu gửi lại cùng khóa với giá trị sửa, số điểm phải giữ nguyên. Kiểm tra case đầu trong `tests/dashboard.test.cjs`.

**STOP giữa lúc bơm:** web gọi `sendEmergencyStop` → `postCommand` → backend/MQTT → simulator `_on_message` nhánh STOP → `_stop_manual_pump` xóa deadline → ACK → SSE → hộp ACK và trạng thái bơm. Xem `test_stop_interrupts_pumping_without_waiting_for_duration` để thấy STOP bỏ qua boot/hạn cũ.

**Benchmark nhận dữ liệu cũ:** publish mẫu boot 42, seq 26 nhưng API vẫn trả boot 1 → `matching_sample` false → `wait_for` tiếp tục → hết hạn thì FAIL, không ghi kết quả thành công dù HTTP trả 200. Xem hai ca N1 trong `tests/test_benchmarks.py`.

Khi cần debug, lần theo đúng đường đi: kiểm tra Network REST/SSE trên trình duyệt → xem payload/source/boot/seq → log backend → topic MQTT → log simulator/serial. Phân biệt lỗi không tải CSS (`/static`), lỗi không gọi được API, SSE không có message, node offline và command bị từ chối; mỗi lỗi ở một lớp khác nhau.

## 12. Những câu nên trả lời được khi bảo vệ

1. **Vì sao chọn SSE?** Client chủ yếu cần backend đẩy trạng thái theo một chiều; SSE chạy trên HTTP, EventSource có kết nối lại; chiều điều khiển đã có REST. Không cần duy trì MQTT trong trình duyệt cho thiết kế này.
2. **Vì sao vừa SSE vừa REST?** REST tải ảnh chụp/lịch sử ban đầu và đồng bộ lại; SSE giảm chờ giữa các lần cập nhật. REST cũng là dự phòng khi stream lỗi.
3. **Vì sao cần boot ID ngoài seq?** Seq có thể quay lại sau reboot; cùng seq ở hai boot là hai mẫu khác nhau.
4. **Chống trùng ở frontend có đủ không?** Chưa; frontend chỉ tránh lặp trên màn hình. Backend phải ràng buộc khóa mẫu để bảo vệ dữ liệu lưu.
5. **Đóng tab thì AUTO có dừng không?** Theo kiến trúc, firmware đảm nhiệm AUTO và an toàn nên không phụ thuộc tab. Cần kiểm chứng triển khai firmware khi demo thật.
6. **Bấm STOP mà không có ACK thì kết luận gì?** Chưa xác nhận thiết bị đã thực thi; kiểm tra kết nối và trạng thái cuối, không kết luận bơm đã dừng chỉ từ HTTP.
7. **Mốc khô/ướt là gì?** Hai điểm ánh xạ điện áp cảm biến thành chỉ số tương đối; không thay thế hiệu chuẩn khoa học cho từng loại đất.
8. **Simulator chứng minh được gì?** Kiểm tra đường truyền và trạng thái ứng dụng trong phạm vi mô phỏng. Không chứng minh độ tin cậy phần cứng hoặc khả năng chống nhiễu cảm biến/bơm.
9. **39,37 ms và 19,89 ms là gì?** p95 tính lại từ CSV giả lập bàn giao; N1 cũ chưa kiểm tra đúng mẫu/render, N3 chưa đo GPIO. Không phải kết quả chạy mới của phiên bản hiện tại.
10. **Phần nào cần hoàn thiện để nghiệm thu?** Ghép backend và kiểm tra giao diện thật; đo N1 đến trình duyệt, N2 mất mạng thật, N3 GPIO/bơm, bổ sung bằng chứng N4–N5; mô tả điều kiện và số mẫu.

## 13. Cách giới thiệu phần việc trong khoảng một phút

“Em phụ trách Dashboard, node MQTT giả lập và công cụ đo kiểm. Dashboard lấy trạng thái ban đầu qua REST rồi nhận SSE để cập nhật cảm biến, bơm và ACK. Lịch sử nhận diện mẫu bằng device ID, boot ID và seq, sắp xếp theo thời gian đo để xử lý gửi bù. Các thao tác STOP, chuyển mode, tưới thủ công, cấu hình và hiệu chuẩn đi qua backend; giao diện theo dõi ACK thay vì coi gửi HTTP thành công là thiết bị đã thực thi. Simulator tạo telemetry, nhận lệnh và phản hồi ACK để tích hợp khi chưa có phần cứng. Benchmark kiểm tra N1–N3 trong phạm vi giả lập và xuất dữ liệu có nguồn gốc; số liệu phần cứng cần đo bổ sung theo đúng đường đo.”
