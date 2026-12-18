# ĐẶC TẢ GIAO TIẾP HỆ THỐNG (INTERFACE & PROTOCOL SPECIFICATION)

Tài liệu này là hợp đồng kỹ thuật (Interface Contract) thống nhất giữa **Firmware ESP32**, **Mosquitto MQTT Broker**, **Backend FastAPI**, và **Web Dashboard** của dự án Smart Gardening.

---

## 1. Cấu trúc MQTT Topics

| Chiều truyền | Topic Pattern | QoS | Retain | Mô tả |
|---|---|:---:|:---:|---|
| ESP32 $\rightarrow$ Broker | `garden/{device_id}/telemetry` | `1` | `false` | Dữ liệu cảm biến định kỳ (5s), khi đổi trạng thái, hoặc gửi bù từ bộ đệm |
| Backend $\rightarrow$ ESP32 | `garden/{device_id}/command` | `1` | `false` | Lệnh điều khiển từ người dùng (`STOP`, `SET_MODE`, `PUMP_ON`, `PUMP_OFF`, `UPDATE_CONFIG`) |
| ESP32 $\rightarrow$ Broker | `garden/{device_id}/ack` | `1` | `false` | Phản hồi trạng thái thực thi lệnh (`ACCEPTED`, `COMPLETED`, `REJECTED`) |
| ESP32 $\rightarrow$ Broker | `garden/{device_id}/status` | `1` | `true` | Trạng thái kết nối thiết bị (`ONLINE` / `OFFLINE` qua cơ chế MQTT LWT) |

---

## 2. Định dạng JSON Payload qua MQTT

### 2.1. Bản tin Telemetry (`garden/{device_id}/telemetry`)
```json
{
  "device_id": "esp32-01",
  "boot_id": 1,
  "seq": 42,
  "uptime_ms": 210050,
  "measured_at": "2026-11-04T04:30:00.000Z",
  "clock_synced": true,
  "time_source": "NTP",
  "source": "REAL",
  "is_buffered_replay": false,
  "sensors": {
    "soil_raw": 2150,
    "soil_mv": 1820,
    "soil_moisture_index": 47.5,
    "tank_ok": true
  },
  "state": {
    "control_mode": "AUTO",
    "irrigation_state": "IDLE",
    "pump_output_on": false,
    "cycle_pumped_ms": 0,
    "safety_flags": []
  }
}
```

**Quy tắc xử lý thời gian & khử trùng (Yêu cầu F2 & N2):**
- Khóa chống trùng duy nhất: `(device_id, boot_id, seq)`.
- Nếu thiết bị chưa đồng bộ được NTP lúc đo: `"measured_at": null`, `"clock_synced": false`, `"time_source": "UNKNOWN"`.
- Khi thiết bị đồng bộ được NTP trong cùng `boot_id`, thiết bị (hoặc Backend) tính suy ngược thời điểm đo:
  $$\text{measured\_at} = \text{boot\_epoch\_utc} + \text{uptime\_ms}$$
  và đánh dấu `"time_source": "INFERRED"`.

### 2.2. Bản tin Lệnh điều khiển (`garden/{device_id}/command`)
```json
{
  "cmd_id": "cmd-550e8400-e29b-41d4-a716-446655440000",
  "device_id": "esp32-01",
  "target_boot_id": 1,
  "type": "STOP",
  "payload": {},
  "issued_at": "2026-11-04T04:31:00.000Z",
  "expires_uptime_ms": 270000
}
```

**Danh mục lệnh (`type`):**
1. `"STOP"`: Ngắt bơm tức thì, hủy mọi timer đang chạy, chuyển `control_mode` về `"DISABLED"`. Luôn được ưu tiên thực thi bất kể `target_boot_id` hay `expires_uptime_ms`.
2. `"SET_MODE"`: `payload: {"mode": "DISABLED" | "AUTO" | "MANUAL"}`.
3. `"PUMP_ON"`: `payload: {"duration_ms": 5000}` (Giới hạn `1000..10000 ms`, chỉ chấp nhận khi đang ở chế độ `"MANUAL"` và `tank_ok == true`).
4. `"PUMP_OFF"`: `payload: {}` (Tắt bơm ngay lập tức trong chế độ `"MANUAL"`).
5. `"UPDATE_CONFIG"`: `payload: {"start_threshold": 35, "stop_threshold": 55, "pulse_ms": 5000, "soak_ms": 60000, "max_cycle_ms": 20000, "version": 2}`.

### 2.3. Bản tin Phản hồi Lệnh (`garden/{device_id}/ack`)
```json
{
  "cmd_id": "cmd-550e8400-e29b-41d4-a716-446655440000",
  "device_id": "esp32-01",
  "boot_id": 1,
  "uptime_ms": 210120,
  "acked_at": "2026-11-04T04:31:00.150Z",
  "status": "COMPLETED",
  "result": "EMERGENCY_STOP_EXECUTED",
  "pump_output_on": false,
  "control_mode": "DISABLED"
}
```
- Các trạng thái lệnh trên hệ thống (F4): `PENDING` (Backend vừa tạo) $\rightarrow$ `ACCEPTED` (ESP32 đã nhận và bắt đầu chạy bơm) $\rightarrow$ `COMPLETED` (Hoàn tất) / `REJECTED` (Từ chối do bình cạn, sai chế độ, lệch `boot_id`) / `TIMEOUT` (Quá hạn không nhận được phản hồi).

---

## 3. Danh mục Mã Cảnh Báo (`ALERTS.code`)

| Mã cảnh báo (`code`) | Mức độ (`severity`) | Điều kiện kích hoạt | Điều kiện tự động đóng (`closed_at`) |
|---|---|---|---|
| `LOW_WATER` | `CRITICAL` | `tank_ok == false` (Phao mở hoặc đứt dây) | `tank_ok == true` |
| `SOIL_SENSOR_ERROR` | `CRITICAL` | Điện áp ADC đất `< 100 mV` hoặc `> 3100 mV` | Điện áp ADC trở lại dải hợp lệ |
| `MAX_CYCLE_EXCEEDED` | `WARNING` | Đã bơm đủ `20s` trong 1 chu kỳ `AUTO` nhưng độ ẩm đất vẫn `< 55` | Người dùng gửi `STOP` hoặc chuyển chế độ |
| `MAX_CONTINUOUS_CUTOFF` | `WARNING` | Timer bảo vệ độc lập phải cắt cưỡng bức máy bơm ở mốc `10s` | Khi chu kỳ bơm mới hoạt động bình thường |
| `DEVICE_OFFLINE` | `WARNING` | Nhận LWT `offline` hoặc quá `15s` không có telemetry | Thiết bị gửi telemetry/status trở lại |
