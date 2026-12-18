# Nguồn và giới hạn của bằng chứng đo kiểm

## CSV kế thừa từ gói bàn giao

Hai CSV ở thư mục này được nhập từ `DuongDinhHung_20235340_Frontend_Demo_QA.zip`.
Chỉ chuẩn hóa xuống dòng LF và bỏ dòng trống do định dạng CRCRLF; tiêu đề, thứ tự và giá trị các ô được giữ nguyên.
Đây là kết quả kế thừa từ phép đo giả lập, chưa được chạy lại với backend/broker trong repo hiện tại.

| File | Số mẫu | Nhỏ nhất (ms) | Trung bình (ms) | p95 (ms) | Lớn nhất (ms) |
|---|---:|---:|---:|---:|---:|
| `evidence_n1_latency.csv` | 30 | 37,17 | 38,4053 | 39,37 | 39,89 |
| `evidence_n3_stop_latency.csv` | 20 | 17,42 | 18,5415 | 19,89 | 20,60 |

p95 dùng phương pháp nearest-rank: sắp xếp tăng dần, lấy phần tử thứ `ceil(0.95 × n)` (đếm từ 1).
Đây là thống kê tính lại từ CSV, không phải một lần đo mới.

### Những điều số liệu cũ chưa chứng minh

- N1: script cũ gửi MQTT, chờ cố định 30 ms rồi gọi API summary. Script không kiểm tra summary đã chứa đúng mẫu vừa gửi. Cột `web_rendered_at` thực chất là thời điểm sau khi HTTP trả về, không quan sát trình duyệt render. Các timestamp N1 trong CSV ghi ngày `2026-11-04`; chưa có thông tin cấu hình máy, mạng hoặc phiên bản backend đi kèm để tái lập phép đo cũ.
- N3: script cũ tự tạo ACK `COMPLETED` trong Python. Chuỗi kết quả nhắc tới GPIO trong script cũ không phải bằng chứng đã đo chân bơm. CSV này chỉ ghi vòng lệnh–ACK của phép đo giả lập.
- N2: gói bàn giao không có CSV hoặc log kết quả N2. Chưa có cơ sở công bố một kết quả N2 cụ thể.
- Các payload benchmark cũ gắn `source=REAL` dù do Python tạo; benchmark hiện tại đã đổi thành `SIMULATED`.
- Chưa có bằng chứng kiểm thử N4–N5 trong gói này.

Không dùng các số liệu trên để khẳng định hệ thống phần cứng đã đạt N1/N2/N3. Việc kiểm tra đúng đường đo phải được thực hiện trước khi so sánh với ngưỡng nghiệm thu.

## Kết quả của benchmark hiện tại

Chạy từ thư mục gốc sau khi đã ghép backend và bật broker:

```powershell
python -m pip install -r scripts/requirements.txt
python scripts/verify_n1_n2_n3_benchmarks.py --samples 100 --trials 20
```

Dừng simulator và mọi thiết bị khác dùng cùng `device_id` trước khi chạy. Benchmark tự tạo node MQTT để phản hồi STOP; chạy đồng thời có thể trộn telemetry và ACK của nhiều node.

Kết quả mới nằm trong `docs/benchmark_runs/<run_id>/`, không ghi đè hai CSV bàn giao:

| File | Phạm vi đo |
|---|---|
| `evidence_n1_latency.csv` | Từ lúc publish đến khi API summary trả đúng `boot_id` và `seq`; không bao gồm render trình duyệt |
| `evidence_n2_replay.csv` | Gửi 25 mẫu mang thời điểm đo quá khứ và lặp 5 mẫu; kiểm tra lưu đủ và loại trùng; không ngắt Wi-Fi thật |
| `evidence_n3_stop_latency.csv` | Từ POST STOP đến khi REST trả `COMPLETED` từ node giả lập; không đo GPIO |
| `summary.json` | Nguồn `SIMULATED`, môi trường kết nối, Python, Git revision, boot ID, phạm vi phép đo và kết quả PASS/FAIL/ERROR |

N1 mặc định 100 mẫu, mỗi mẫu phải xuất hiện trước hạn 5 giây và p95 < 5000 ms.
N2 yêu cầu 25 mẫu duy nhất, tỷ lệ lưu ≥ 99%, đã loại ít nhất 5 bản lặp và hoàn tất trong 60 giây.
N3 mặc định 20 lần, tất cả phải `COMPLETED` trước 3 giây và p95 < 3000 ms.
Đây là điều kiện của phép đo tích hợp giả lập hiện tại; nghiệm thu trên thiết bị thật vẫn là bước riêng.

Exit code: `0` = PASS, `1` = FAIL/ERROR, `2` = thiếu dependency hoặc tham số dòng lệnh không hợp lệ.
Nếu một bước lỗi, `summary.json` ghi ERROR và giữ các CSV của những bước đã hoàn tất. Nếu thiếu dependency, script dừng trước khi tạo thư mục kết quả.

Lần tích hợp mã nguồn này chỉ chạy kiểm tra ngoại tuyến bằng mock và kiểm tra cú pháp. Backend/broker không chạy và môi trường Python hiện tại chưa có `httpx`; không tạo CSV N2 hoặc kết quả live giả định.

## Dấu vết dữ liệu bàn giao

SHA-256 của CSV nguyên gốc trong ZIP:

```text
N1: ced81917922a6eee0518b12a0a54cb40cd84fd4305bb1e035999ded04ed0b8da
N3: e3e11703ea4fe89264c4361d6fc7b385142fe4d962557b3519e7ee5a61c23718
```

SHA-256 sau khi chuẩn hóa định dạng CSV trong repo:

```text
N1: 7ac725c8298f98d3804119107cfc7ef8ad52d33092f9e3f2d38c5f022611e28d
N3: dcdaf89376fa42f1027c02e4fe8d8ee424ca89f8369b9f1b81cac9e60400f718
```

Để nghiệm thu đầy đủ: bổ sung phép đo trình duyệt cho N1, ngắt mạng thật và đối chiếu khóa mẫu cho N2, đo GPIO hoặc tín hiệu điều khiển bơm cho N3; lưu kèm điều kiện mạng, phiên bản firmware/backend, số mẫu và log thô.
