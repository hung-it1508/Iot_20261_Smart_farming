/**
 * @file offline_buffer.h
 * @brief Bộ đệm vòng Store-and-Forward khi mất mạng (Phase 2 & Phase 5 - Yêu cầu F2, F6, N2).
 *
 * Đặc điểm kỹ thuật:
 * - Dung lượng: 120 mẫu (tương đương 10 phút telemetry định kỳ 5s, gấp đôi bản mẫu 60 mẫu trong đề cương
 *   và dư sức vượt qua bài kiểm thử mất Wi-Fi 2 phút của chỉ tiêu N2).
 * - Kích thước mỗi bản ghi nén: ~36 bytes -> Tổng RAM tiêu thụ chỉ ~4.3 KB (cực nhẹ cho ESP32-C3).
 * - Giữ nguyên `seq`, `uptime_ms` và thời điểm đo ban đầu (`measured_at`).
 * - Nếu mẫu được đo lúc chưa có NTP (`epochSec == 0`), ngay khi có NTP trong cùng `boot_id`,
 *   hệ thống tự động suy ngược thời điểm đo (`time_source = "INFERRED"`) trước khi gửi bù.
 * - Chỉ xóa mẫu khỏi bộ đệm sau khi gửi MQTT thành công (đảm bảo tỷ lệ >= 99% của N2).
 */

#ifndef SMART_GARDENING_OFFLINE_BUFFER_H
#define SMART_GARDENING_OFFLINE_BUFFER_H

#include <Arduino.h>
#include "sensor_manager.h"
#include "pump_controller.h"

constexpr size_t OFFLINE_BUFFER_CAPACITY = 120; // 120 mẫu (~10 phút offline)

struct BufferedTelemetrySample {
    uint32_t bootId;
    uint32_t seq;
    uint32_t uptimeMs;
    int64_t  measuredEpochMs;   // 0 nếu lúc đo chưa đồng bộ được NTP
    bool     clockSyncedAtMeasure;
    bool     isSimulated;

    // Dữ liệu cảm biến
    uint16_t soilRaw;
    uint16_t soilMv;
    float    soilMoistureIndex;
    bool     tankOk;

    // Trạng thái máy bơm & FSM lúc đo
    uint8_t  controlMode;
    uint8_t  irrigationState;
    bool     pumpOutputOn;
    uint32_t cyclePumpedMs;
    uint8_t  safetyFlags;
};

class OfflineRingBuffer {
public:
    void clear() {
        _head         = 0;
        _tail         = 0;
        _count        = 0;
        _droppedCount = 0;
    }

    bool isEmpty() const { return _count == 0; }
    bool isFull() const { return _count >= OFFLINE_BUFFER_CAPACITY; }
    size_t count() const { return _count; }
    size_t capacity() const { return OFFLINE_BUFFER_CAPACITY; }
    uint32_t droppedOverflowCount() const { return _droppedCount; }

    /**
     * @brief Đẩy một mẫu đo vào bộ đệm. Nếu bộ đệm đầy (quá 120 mẫu), ghi đè mẫu cũ nhất
     *        và tăng biến đếm `_droppedCount` để thống kê minh bạch theo yêu cầu N2.
     */
    void push(const BufferedTelemetrySample& sample) {
        if (isFull()) {
            // Bỏ mẫu cũ nhất
            _tail = (_tail + 1) % OFFLINE_BUFFER_CAPACITY;
            _count--;
            _droppedCount++;
        }
        _ring[_head] = sample;
        _head        = (_head + 1) % OFFLINE_BUFFER_CAPACITY;
        _count++;
    }

    /**
     * @brief Xem mẫu cũ nhất đang chờ gửi bù (chưa xóa khỏi bộ đệm).
     */
    bool peekOldest(BufferedTelemetrySample& outSample) const {
        if (isEmpty()) return false;
        outSample = _ring[_tail];
        return true;
    }

    /**
     * @brief Xóa mẫu cũ nhất sau khi đã gửi bù thành công qua MQTT.
     */
    void popOldest() {
        if (isEmpty()) return;
        _tail = (_tail + 1) % OFFLINE_BUFFER_CAPACITY;
        _count--;
    }

private:
    BufferedTelemetrySample _ring[OFFLINE_BUFFER_CAPACITY];
    size_t                  _head         = 0;
    size_t                  _tail         = 0;
    size_t                  _count        = 0;
    uint32_t                _droppedCount = 0;
};

#endif // SMART_GARDENING_OFFLINE_BUFFER_H
