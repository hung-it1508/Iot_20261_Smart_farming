# HƯỚNG DẪN BÀN GIAO CODE – DƯƠNG ĐÌNH HƯNG (MSSV: 20235340)

**Mảng phụ trách:** **Web Dashboard** (HTML/CSS/JS), Biểu đồ & Điều khiển thời gian thực, **MQTT Simulator**, Bộ **đo kiểm N1–N3**, Tài liệu & Báo cáo tổng hợp.

---

## 1. Danh mục file trong gói bàn giao (9 file kỹ thuật + hướng dẫn này)

| Đường dẫn | Vai trò |
|---|---|
| `frontend/index.html` | Giao diện Web Dashboard (thông số tức thì, nút điều khiển, 3 modal Thống kê/Lệnh/Cảnh báo) |
| `frontend/css/styles.css` | Giao diện responsive, hiệu ứng chuyển động & trạng thái trực quan |
| `frontend/js/app.js` | Kết nối REST API & SSE (`EventSource`), biểu đồ theo `measured_at`, gửi lệnh `STOP`/`SET_MODE`/`PUMP_ON`/`PUMP_OFF`, theo dõi ACK, cấu hình tưới & xuất CSV |
| `scripts/mqtt_simulator.py` | Thiết bị giả lập MQTT hai chiều (`source = SIMULATED`) hỗ trợ test & demo độc lập |
| `scripts/verify_n1_n2_n3_benchmarks.py` | Script đo kiểm tự động chỉ tiêu N1, N2, N3 và xuất bằng chứng CSV |
| `docs/evidence_n1_latency.csv` | Số liệu giả lập N1 kế thừa từ gói bàn giao; chưa đo thời điểm trình duyệt render |
| `docs/evidence_n3_stop_latency.csv` | Số liệu vòng lệnh–ACK giả lập N3 kế thừa từ gói bàn giao; chưa đo GPIO/bơm thật |
| `docs/INTERFACE_SPEC.md` | **Hợp đồng giao tiếp dùng chung** (MQTT Topics, JSON Payloads, REST & `ALERTS.code`) |
| `README.md` | Tài liệu tổng quan dự án, cấu trúc thư mục & hướng dẫn sử dụng |

---

## 2. Hướng dẫn chạy nhanh & kiểm thử độc lập

1. **Chạy Web Dashboard ghép với Backend:**
   - Gói này chứa toàn bộ mã nguồn `frontend/`. Để xem Dashboard hoạt động trực tiếp, cần kết nối tới Backend FastAPI của **Trần Bá Dân** đang chạy tại `http://127.0.0.1:8000` (hoặc đặt thư mục `frontend/` cùng cấp với `backend/` trong dự án gốc `c:\IOT\` và chạy `python run_backend.py`, sau đó mở `http://127.0.0.1:8000/`).
   - Nếu chỉnh sửa giao diện độc lập, lưu ý đồng bộ các route `/api/v1/...` và các trường JSON theo `backend/app/main.py` / `docs/INTERFACE_SPEC.md`.
2. **Chạy Simulator & Bộ đo kiểm N1–N3 (cần Backend + Broker đang chạy ở `127.0.0.1:8000` và `1883`):**
   - Cài thư viện Python cần thiết:
     ```powershell
     python -m pip install "httpx>=0.27,<1" "paho-mqtt>=2,<3"
     ```
   - Chạy thiết bị giả lập liên tục:
     ```powershell
     python scripts/mqtt_simulator.py
     ```
   - Chạy đo kiểm tích hợp giả lập N1, N2, N3; kết quả mới được lưu riêng theo từng lần chạy dưới `docs/benchmark_runs/`:
     ```powershell
     python scripts/verify_n1_n2_n3_benchmarks.py
     ```
   - N1 kiểm tra đúng mẫu xuất hiện qua REST API; N2 mô phỏng gửi bù, không ngắt Wi-Fi thật; N3 đo vòng lệnh–ACK giả lập. Chưa thể dùng các phép đo này để kết luận đạt chỉ tiêu trên phần cứng thật.

---

## 3. Quy tắc hợp đồng giao tiếp (`docs/INTERFACE_SPEC.md`)

- Giữ đồng bộ các payload điều khiển (`STOP`, `SET_MODE`, `PUMP_ON`, `PUMP_OFF`, `UPDATE_CONFIG`), trạng thái ACK (`PENDING`, `ACCEPTED`, `COMPLETED`, `REJECTED`, `TIMEOUT`) và mã cảnh báo `ALERTS.code`.
- Nếu cần hiển thị thêm trường dữ liệu mới trên Dashboard (như nhiệt độ, độ ẩm không khí, ánh sáng), thống nhất trước với **Trần Bá Dân** và **Phạm Quang Trung** qua `docs/INTERFACE_SPEC.md`.

---

## 4. Đầu việc tiếp theo cần hoàn thiện

1. **Đo kiểm trên thiết bị thật:** Chạy lại bài đo **N1** (đủ 100 mẫu từ ESP32 thật trong mạng LAN, `p95 < 5s`) và **N3** (độ trễ lệnh `STOP` tới chân bơm thật, `p95 < 3s`) để thay thế bằng chứng giả lập bằng số liệu thực nghiệm.
2. **Đánh giá lợi ích thực nghiệm (Mục II đề cương):** Ghi nhận lượng nước tiêu thụ và thời gian chăm sóc thực tế khi tưới `AUTO` để thay thế bảng giả định ban đầu.
3. **Kịch bản demo & Báo cáo cuối kỳ:** Hoàn thiện kịch bản demo trực tiếp (cảm biến thật -> MQTT -> Backend -> Dashboard + test mất mạng/bình cạn/STOP khẩn cấp), biên tập báo cáo tổng hợp và slide bảo vệ nhóm.

---

## 5. Cách bàn giao lại code khi hoàn thành

- **Giữ nguyên cấu trúc thư mục tương đối** (`frontend/...`, `scripts/...`, `docs/...`, `README.md`) để khi ghép vào `c:\IOT\` không ảnh hưởng đến phần code của Trung và Dân.
- Nếu cập nhật `docs/INTERFACE_SPEC.md`, ghi chú rõ để cả nhóm hợp nhất.
