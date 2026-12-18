/**
 * @file pump_controller.h
 * @brief Máy trạng thái phân tầng (Hierarchical FSM) điều khiển tưới tự động (AUTO),
 *        tưới thủ công (MANUAL) và hệ thống bảo vệ an toàn đa tầng (Phase 1 - Yêu cầu F4, F5, N3, N4).
 *
 * Nguyên tắc an toàn bắt buộc (Part 4):
 * 1. Lệnh STOP có độ ưu tiên cao nhất -> Cắt bơm tức thì (<1ms) và đưa về MODE_DISABLED.
 * 2. Bình nước cạn (tank_ok == false) -> Khóa máy bơm ngay lập tức ở mọi chế độ.
 * 3. Cảm biến đất lỗi -> Khóa máy bơm và chặn chế độ AUTO.
 * 4. Khởi động lại (Reboot) -> Bơm mặc định OFF, chế độ mặc định DISABLED.
 * 5. Bộ định thời phần cứng độc lập `esp_timer` -> Cắt cưỡng bức chân GPIO ở <= 10.0 giây (N4).
 * 6. Giới hạn tổng thời gian bơm tối đa mỗi chu kỳ AUTO (20 giây) -> Chống bơm tràn nếu tuột ống nước.
 */

#ifndef SMART_GARDENING_PUMP_CONTROLLER_H
#define SMART_GARDENING_PUMP_CONTROLLER_H

#include <Arduino.h>
#include <Preferences.h>
#include <esp_timer.h>
#include "pins_config.h"
#include "sensor_manager.h"

// ============================================================================
// 1. KIỂU LIỆT KÊ CHẾ ĐỘ, TRẠNG THÁI & CỜ AN TOÀN
// ============================================================================
enum ControlMode : uint8_t {
    MODE_DISABLED = 0,  // Mặc định sau khi khởi động lại (N4)
    MODE_AUTO     = 1,  // Tưới tự động theo độ ẩm đất (F5)
    MODE_MANUAL   = 2   // Điều khiển bật/tắt thủ công từ người dùng (F4)
};

enum IrrigationState : uint8_t {
    STATE_IDLE          = 0,  // Đang nghỉ / chờ điều kiện tưới
    STATE_PUMPING       = 1,  // Đang chạy máy bơm (đợt 5s AUTO hoặc đợt MANUAL <= 10s)
    STATE_SOAKING       = 2,  // Đang chờ nước ngấm vào đất sau đợt bơm AUTO (60s)
    STATE_CYCLE_LOCKOUT = 3,  // Đã bơm đủ 20s trong chu kỳ nhưng đất vẫn chưa đạt 55% -> Khóa chống tràn
    STATE_FAULT_LOCKOUT = 4   // Đang bị khóa do lỗi phần cứng (Cạn nước / Lỗi cảm biến / Cắt cứng 10s)
};

enum SafetyFlagBits : uint8_t {
    SAFETY_NONE               = 0,
    SAFETY_LOW_WATER          = (1 << 0),  // Bình nước cạn hoặc đứt dây phao
    SAFETY_SOIL_SENSOR_ERROR  = (1 << 1),  // Cảm biến đất đứt dây hoặc chập GND
    SAFETY_MAX_CYCLE_EXCEEDED = (1 << 2),  // Đã bơm hết quota 20s/chu kỳ mà đất chưa ẩm
    SAFETY_HW_10S_CUTOFF      = (1 << 3)   // Bộ định thời phần cứng 10s vừa phải cắt cưỡng bức
};

struct IrrigationConfig {
    float    startThreshold;     // Mặc định: 35.0 (%)
    float    stopThreshold;      // Mặc định: 55.0 (%)
    uint32_t pulseMs;            // Mặc định: 5000 ms (5 giây mỗi đợt bơm)
    uint32_t soakMs;             // Mặc định: 60000 ms (60 giây chờ thấm)
    uint32_t maxCyclePumpMs;     // Mặc định: 20000 ms (20 giây tối đa mỗi chu kỳ)
    uint32_t maxContinuousMs;    // Mặc định: 10000 ms (10 giây liên tục tối đa - N4)
    uint32_t version;            // Phiên bản cấu hình
};

// ============================================================================
// 2. BIẾN TOÀN CỤC CHO CALLBACK PHẦN CỨNG ĐỘC LẬP (N4)
// ============================================================================
static volatile bool g_hwTimerCutTriggered = false;
static volatile bool g_hwPumpPinState      = false;

static void IRAM_ATTR onIndependentPumpCutoffISR(void* arg) {
    (void)arg;
    digitalWrite(PIN_PUMP_MOSFET, PUMP_GPIO_OFF_LEVEL);
    g_hwPumpPinState      = false;
    g_hwTimerCutTriggered = true;
}

// ============================================================================
// 3. LỚP ĐIỀU KHIỂN MÁY BƠM & MÁY TRẠNG THÁI (PUMP CONTROLLER)
// ============================================================================
class PumpController {
public:
    void begin(Preferences* prefs, SensorManager* sensors) {
        _prefs   = prefs;
        _sensors = sensors;

        // 1. Đảm bảo tuyệt đối khi khởi động: Bơm OFF, Chế độ DISABLED (Yêu cầu N4)
        _setPumpGpioOff();
        _mode            = MODE_DISABLED;
        _state           = STATE_IDLE;
        _safetyFlags     = SAFETY_NONE;
        _cyclePumpedMs   = 0;

        // 2. Đọc cấu hình ngưỡng tưới AUTO từ NVS (hoặc dùng chuẩn đề cương trang 6)
        _loadConfigFromNvs();

        // 3. Khởi tạo bộ định thời phần cứng độc lập 10.0s (N4)
        esp_timer_create_args_t timerArgs = {};
        timerArgs.callback        = &onIndependentPumpCutoffISR;
        timerArgs.arg             = nullptr;
        timerArgs.dispatch_method = ESP_TIMER_TASK;
        timerArgs.name            = "n4_pump_cutoff_10s";
        esp_timer_create(&timerArgs, &_cutoffTimer);
    }

    /**
     * @brief Lệnh STOP khẩn cấp (Ưu tiên số 1 - Part 4 Rule 1 & Yêu cầu N3).
     *        Ngắt bơm ngay lập tức, hủy mọi chu kỳ và đưa hệ thống về MODE_DISABLED.
     */
    void emergencyStop(const char* reason) {
        _stopPumpInternal(reason);
        _mode          = MODE_DISABLED;
        _state         = STATE_IDLE;
        _cyclePumpedMs = 0;
        // Xóa các cờ chốt chu kỳ khi người dùng chủ động bấm STOP
        _safetyFlags &= ~(SAFETY_MAX_CYCLE_EXCEEDED | SAFETY_HW_10S_CUTOFF);
        _notifyStateChanged("EMERGENCY_STOP");
    }

    /**
     * @brief Chuyển chế độ hoạt động: DISABLED / AUTO / MANUAL.
     */
    bool setMode(ControlMode newMode, const char*& outResultMsg) {
        if (newMode == MODE_DISABLED) {
            _stopPumpInternal("SWITCH_TO_DISABLED");
            _mode          = MODE_DISABLED;
            _state         = STATE_IDLE;
            _cyclePumpedMs = 0;
            _safetyFlags &= ~(SAFETY_MAX_CYCLE_EXCEEDED | SAFETY_HW_10S_CUTOFF);
            outResultMsg   = "MODE_SET_DISABLED";
            _notifyStateChanged("SET_MODE_DISABLED");
            return true;
        }

        // Nếu đang chuyển từ chế độ khác sang AUTO hoặc MANUAL -> Dừng bơm hiện tại để bắt đầu sạch
        if (_mode != newMode) {
            _stopPumpInternal("MODE_TRANSITION");
            _mode          = newMode;
            _state         = STATE_IDLE;
            _cyclePumpedMs = 0;
            _safetyFlags &= ~(SAFETY_MAX_CYCLE_EXCEEDED | SAFETY_HW_10S_CUTOFF);
        }

        if (newMode == MODE_AUTO) {
            outResultMsg = "MODE_SET_AUTO";
            _notifyStateChanged("SET_MODE_AUTO");
            return true;
        } else {
            outResultMsg = "MODE_SET_MANUAL";
            _notifyStateChanged("SET_MODE_MANUAL");
            return true;
        }
    }

    /**
     * @brief Bật máy bơm thủ công (Chỉ hợp lệ khi đang ở MODE_MANUAL).
     */
    bool startManualPump(uint32_t requestedDurationMs, const char*& outResultMsg) {
        if (_mode != MODE_MANUAL) {
            outResultMsg = "REJECTED_NOT_IN_MANUAL_MODE";
            return false;
        }
        if (!_sensors->readTankOkImmediate()) {
            const bool newFault = !(_safetyFlags & SAFETY_LOW_WATER) || _state != STATE_FAULT_LOCKOUT;
            _tankRecoverStartMs = 0;
            _tankRecovering = false;
            _safetyFlags |= SAFETY_LOW_WATER;
            _stopPumpInternal("LOW_WATER_INTERLOCK");
            _state       = STATE_FAULT_LOCKOUT;
            if (newFault) {
                _notifyStateChanged("FAULT_LOW_WATER");
            }
            outResultMsg = "REJECTED_LOW_WATER";
            return false;
        }
        // Chờ update() xác nhận phao ổn định trước khi cho phép bật bơm.
        if (_safetyFlags & SAFETY_LOW_WATER) {
            outResultMsg = "REJECTED_LOW_WATER";
            return false;
        }
        if (requestedDurationMs == 0) {
            outResultMsg = "REJECTED_ZERO_DURATION";
            return false;
        }

        // Lưu ý: Nếu người dùng yêu cầu > 10,000ms (ví dụ bài test N4 yêu cầu 15,000ms),
        // bộ định thời phần cứng độc lập sẽ tự động cắt ở đúng 10,000ms!
        _startPumpInternal(requestedDurationMs, "MANUAL_COMMAND");
        _state       = STATE_PUMPING;
        outResultMsg = "MANUAL_PUMP_STARTED";
        _notifyStateChanged("MANUAL_PUMP_ON");
        return true;
    }

    /**
     * @brief Tắt máy bơm thủ công trong chế độ MANUAL.
     */
    bool stopManualPump(const char*& outResultMsg) {
        _stopPumpInternal("MANUAL_PUMP_OFF_CMD");
        if (_mode == MODE_MANUAL) {
            _state = STATE_IDLE;
        }
        outResultMsg = "MANUAL_PUMP_STOPPED";
        _notifyStateChanged("MANUAL_PUMP_OFF");
        return true;
    }

    /**
     * @brief Hàm cập nhật máy trạng thái (Gọi liên tục trong loop() mỗi vài ms).
     *        Đảm bảo phản ứng tức thì (< 5ms) khi phao cạn hoặc hết thời gian bơm.
     */
    void update(SensorSnapshot& snap) {
        uint32_t now = millis();

        // 1. Kiểm tra xem bộ định thời phần cứng độc lập 10s có vừa cắt cưỡng bức không
        if (g_hwTimerCutTriggered) {
            g_hwTimerCutTriggered = false;
            _safetyFlags |= SAFETY_HW_10S_CUTOFF;
            uint32_t ranMs = now - _pumpStartedAtMs;
            if (_mode == MODE_AUTO) {
                _cyclePumpedMs += ranMs;
            }
            _state = STATE_FAULT_LOCKOUT;
            Serial.printf("\n[SAFETY-N4] >>> BO DINH THOI PHAN CUNG DOC LAP DA CAT CUONG BUC BOM O %lu ms! <<<\n",
                          (unsigned long)ranMs);
            _notifyStateChanged("HW_10S_CUTOFF_TRIGGERED");
        }

        // 2. Kiểm tra phao nước tức thì (Fast Interlock < 5ms ngay cả giữa 2 lần đọc cảm biến 2s)
        const bool rawTankOk = _sensors->readTankOkImmediate();
        if (!rawTankOk) {
            _tankRecoverStartMs = 0;
            _tankRecovering = false;
            snap.tankOk = false;
            if (isPumpOutputOn()) {
                _stopPumpInternal("LOW_WATER_EMERGENCY_CUT");
                if ((_safetyFlags & SAFETY_LOW_WATER) && !_stateChangedPending) {
                    _notifyStateChanged("FAULT_LOW_WATER");
                }
            }
            if (!(_safetyFlags & SAFETY_LOW_WATER)) {
                _safetyFlags |= SAFETY_LOW_WATER;
                Serial.println("\n[SAFETY-FAULT] >>> PHAT HIEN BINH CAN NUOC (LOW_WATER) -> KHOA MAY BOM! <<<");
                _notifyStateChanged("FAULT_LOW_WATER");
            }
            if (_mode != MODE_DISABLED) {
                _state = STATE_FAULT_LOCKOUT;
            }
        } else if (_safetyFlags & SAFETY_LOW_WATER) {
            // Chỉ trì hoãn hồi phục. Mỗi mẫu cạn sẽ hủy khoảng chờ hiện tại.
            const uint32_t sampleMs = millis();
            if (!_tankRecovering) {
                _tankRecoverStartMs = sampleMs;
                _tankRecovering = true;
            }
            if (_sensors->isSimulatedMode() || sampleMs - _tankRecoverStartMs >= 500U) {
                _tankRecovering = false;
                _safetyFlags &= ~SAFETY_LOW_WATER;
                snap.tankOk = true;
                Serial.println("\n[SAFETY-RECOVER] >>> Binh nuoc da DU NUOC tro lai (LOW_WATER cleared). <<<");
                if (_state == STATE_FAULT_LOCKOUT &&
                    !(_safetyFlags & (SAFETY_SOIL_SENSOR_ERROR | SAFETY_HW_10S_CUTOFF))) {
                    _state = STATE_IDLE;
                }
                _notifyStateChanged("RECOVER_LOW_WATER");
            } else {
                snap.tankOk = false;
            }
        } else {
            snap.tankOk = true;
        }
        const bool tankOkEffective = !(_safetyFlags & SAFETY_LOW_WATER);

        // 3. Kiểm tra lỗi phần cứng cảm biến đất (Chập GND hoặc Đứt dây)
        if (snap.soilSensorFault) {
            if (!(_safetyFlags & SAFETY_SOIL_SENSOR_ERROR)) {
                _safetyFlags |= SAFETY_SOIL_SENSOR_ERROR;
                Serial.printf("\n[SAFETY-FAULT] >>> LOI CAM BIEN DAT (%s) -> KHOA CHE DO AUTO! <<<\n",
                              snap.soilFaultReason);
                _notifyStateChanged("FAULT_SOIL_SENSOR");
            }
            if (_mode == MODE_AUTO) {
                if (isPumpOutputOn()) {
                    _stopPumpInternal("SOIL_SENSOR_FAULT_CUT");
                }
                _state = STATE_FAULT_LOCKOUT;
            }
        } else {
            if (_safetyFlags & SAFETY_SOIL_SENSOR_ERROR) {
                _safetyFlags &= ~SAFETY_SOIL_SENSOR_ERROR;
                Serial.println("\n[SAFETY-RECOVER] >>> Cam bien dat da hoat dong binh thuong tro lai. <<<");
                if (_state == STATE_FAULT_LOCKOUT && tankOkEffective && !(_safetyFlags & SAFETY_HW_10S_CUTOFF)) {
                    _state = STATE_IDLE;
                }
                _notifyStateChanged("RECOVER_SOIL_SENSOR");
            }
        }

        // 4. Xử lý theo từng chế độ vận hành
        if (_mode == MODE_DISABLED) {
            if (isPumpOutputOn()) {
                _stopPumpInternal("ENFORCE_DISABLED_OFF");
            }
            _state = STATE_IDLE;
            return;
        }

        if (_mode == MODE_MANUAL) {
            if (_state == STATE_PUMPING && isPumpOutputOn()) {
                if (now - _pumpStartedAtMs >= _plannedDurationMs) {
                    _stopPumpInternal("MANUAL_DURATION_DONE");
                    _state = STATE_IDLE;
                    _notifyStateChanged("MANUAL_PUMP_COMPLETED");
                }
            }
            return;
        }

        // 5. Xử lý máy trạng thái tưới tự động (MODE_AUTO - Yêu cầu F5)
        if (_mode == MODE_AUTO) {
            // Nếu đang có lỗi phần cứng (Cạn nước hoặc Lỗi cảm biến đất) -> Giữ khóa an toàn
            if (!tankOkEffective || snap.soilSensorFault || (_safetyFlags & SAFETY_HW_10S_CUTOFF)) {
                if (isPumpOutputOn()) {
                    _stopPumpInternal("AUTO_FAULT_INTERLOCK");
                }
                _state = STATE_FAULT_LOCKOUT;
                return;
            }

            switch (_state) {
                case STATE_IDLE:
                    // Nếu độ ẩm đất xuống dưới ngưỡng bắt đầu tưới (< 35.0%)
                    if (snap.soilMoistureIndex < _config.startThreshold) {
                        _cyclePumpedMs = 0;
                        uint32_t burstMs = min(_config.pulseMs, _config.maxContinuousMs);
                        Serial.printf("\n[AUTO-FSM] Do am dat (%.1f%%) < Nguong bat dau (%.1f%%) -> Bat dau chu ky tuoi (Dot 1: %lu ms)\n",
                                      snap.soilMoistureIndex, _config.startThreshold, (unsigned long)burstMs);
                        _startPumpInternal(burstMs, "AUTO_PULSE_START");
                        _state = STATE_PUMPING;
                        _notifyStateChanged("AUTO_START_PUMPING");
                    }
                    break;

                case STATE_PUMPING:
                    if (now - _pumpStartedAtMs >= _plannedDurationMs) {
                        uint32_t actualRanMs = now - _pumpStartedAtMs;
                        _stopPumpInternal("AUTO_PULSE_COMPLETED");
                        _cyclePumpedMs += actualRanMs;
                        _soakStartedAtMs = now;
                        _state           = STATE_SOAKING;
                        Serial.printf("[AUTO-FSM] Hoan thanh dot bom (%lu ms) | Tong da bom chu ky: %lu/%lu ms -> Cho tham %lu ms...\n",
                                      (unsigned long)actualRanMs,
                                      (unsigned long)_cyclePumpedMs,
                                      (unsigned long)_config.maxCyclePumpMs,
                                      (unsigned long)_config.soakMs);
                        _notifyStateChanged("AUTO_ENTER_SOAKING");
                    }
                    break;

                case STATE_SOAKING:
                    // Chờ đủ thời gian thấm nước (mặc định 60 giây)
                    if (now - _soakStartedAtMs >= _config.soakMs) {
                        // Sau khi chờ thấm xong, kiểm tra xem độ ẩm đất đã đạt ngưỡng dừng (>= 55%) chưa
                        if (snap.soilMoistureIndex >= _config.stopThreshold) {
                            Serial.printf("\n[AUTO-FSM] Do am dat sau khi tham (%.1f%%) >= Nguong ket thuc (%.1f%%) -> HOAN TAT CHU KY TUOI!\n",
                                          snap.soilMoistureIndex, _config.stopThreshold);
                            _cyclePumpedMs = 0;
                            _state         = STATE_IDLE;
                            _notifyStateChanged("AUTO_CYCLE_FINISHED");
                        } else if (_cyclePumpedMs >= _config.maxCyclePumpMs) {
                            // Đã bơm đủ tổng giới hạn 20s/chu kỳ nhưng đất vẫn chưa ẩm (>=55%) -> Khóa cảnh báo!
                            _safetyFlags |= SAFETY_MAX_CYCLE_EXCEEDED;
                            _state = STATE_CYCLE_LOCKOUT;
                            Serial.printf("\n[SAFETY-LOCKOUT] >>> DA BOM DU %lu ms TRONG CHU KY NHUNG DO AM (%.1f%%) VAN < %.1f%%! <<<\n",
                                          (unsigned long)_cyclePumpedMs, snap.soilMoistureIndex, _config.stopThreshold);
                            Serial.println("[SAFETY-LOCKOUT] >>> Khoa bom de chong tran (Kiem tra ong dan nuoc!). Go 'S' de reset. <<<");
                            _notifyStateChanged("AUTO_MAX_CYCLE_LOCKOUT");
                        } else {
                            // Bơm đợt tiếp theo trong cùng chu kỳ
                            uint32_t remainingQuotaMs = _config.maxCyclePumpMs - _cyclePumpedMs;
                            uint32_t nextBurstMs      = min(_config.pulseMs, remainingQuotaMs);
                            nextBurstMs               = min(nextBurstMs, _config.maxContinuousMs);
                            Serial.printf("\n[AUTO-FSM] Het thoi gian tham nhung do am (%.1f%%) < %.1f%% -> Bom dot tiep theo (%lu ms)...\n",
                                          snap.soilMoistureIndex, _config.stopThreshold, (unsigned long)nextBurstMs);
                            _startPumpInternal(nextBurstMs, "AUTO_NEXT_PULSE");
                            _state = STATE_PUMPING;
                            _notifyStateChanged("AUTO_NEXT_PULSE_PUMPING");
                        }
                    }
                    break;

                case STATE_CYCLE_LOCKOUT:
                    // Giữ khóa cho đến khi người dùng gửi STOP, đổi chế độ, hoặc đất tự ẩm vượt ngưỡng dừng
                    if (snap.soilMoistureIndex >= _config.stopThreshold) {
                        _safetyFlags &= ~SAFETY_MAX_CYCLE_EXCEEDED;
                        _cyclePumpedMs = 0;
                        _state         = STATE_IDLE;
                        _notifyStateChanged("AUTO_LOCKOUT_CLEARED_BY_MOISTURE");
                    }
                    break;

                case STATE_FAULT_LOCKOUT:
                    if (tankOkEffective && !snap.soilSensorFault && !(_safetyFlags & SAFETY_HW_10S_CUTOFF)) {
                        _state = STATE_IDLE;
                    }
                    break;
            }
        }
    }

    // --- Cấu hình thông số AUTO (Cho phép chỉnh nhanh thời gian chờ thấm khi demo/test) ---
    const IrrigationConfig& getConfig() const { return _config; }

    void setSoakTimeMs(uint32_t soakMs) {
        if (soakMs < 2000) soakMs = 2000;
        _config.soakMs = soakMs;
        if (_prefs) _prefs->putUInt("soak_ms", _config.soakMs);
    }

    void updateConfig(float startTh, float stopTh, uint32_t pulseMs, uint32_t soakMs, uint32_t maxCycleMs) {
        _config.startThreshold = startTh;
        _config.stopThreshold  = stopTh;
        _config.pulseMs        = pulseMs;
        _config.soakMs         = soakMs;
        _config.maxCyclePumpMs = maxCycleMs;
        _config.version++;
        _saveConfigToNvs();
    }

    // --- Các hàm truy vấn trạng thái ---
    ControlMode     getMode() const { return _mode; }
    IrrigationState getState() const { return _state; }
    bool            isPumpOutputOn() const { return g_hwPumpPinState; }
    uint32_t        getCyclePumpedMs() const { return _cyclePumpedMs; }
    uint8_t         getSafetyFlags() const { return _safetyFlags; }

    uint32_t getSoakRemainingMs() const {
        if (_state != STATE_SOAKING) return 0;
        uint32_t elapsed = millis() - _soakStartedAtMs;
        return (elapsed >= _config.soakMs) ? 0 : (_config.soakMs - elapsed);
    }

    bool consumeStateChangedEvent(const char*& outEventName) {
        if (!_stateChangedPending) return false;
        _stateChangedPending = false;
        outEventName         = _lastEventName;
        return true;
    }

    const char* getModeStr() const {
        switch (_mode) {
            case MODE_DISABLED: return "DISABLED";
            case MODE_AUTO:     return "AUTO";
            case MODE_MANUAL:   return "MANUAL";
            default:            return "UNKNOWN";
        }
    }

    const char* getStateStr() const {
        switch (_state) {
            case STATE_IDLE:          return "IDLE";
            case STATE_PUMPING:       return "PUMPING";
            case STATE_SOAKING:       return "SOAKING";
            case STATE_CYCLE_LOCKOUT: return "CYCLE_LOCKOUT";
            case STATE_FAULT_LOCKOUT: return "FAULT_LOCKOUT";
            default:                  return "UNKNOWN";
        }
    }

private:
    Preferences*       _prefs               = nullptr;
    SensorManager*     _sensors             = nullptr;
    esp_timer_handle_t _cutoffTimer         = nullptr;

    ControlMode        _mode                = MODE_DISABLED;
    IrrigationState    _state               = STATE_IDLE;
    uint8_t            _safetyFlags         = SAFETY_NONE;
    IrrigationConfig   _config              = {35.0f, 55.0f, 5000, 60000, 20000, 10000, 1};

    uint32_t           _pumpStartedAtMs     = 0;
    uint32_t           _plannedDurationMs   = 0;
    uint32_t           _soakStartedAtMs     = 0;
    uint32_t           _cyclePumpedMs       = 0;
    uint32_t           _tankRecoverStartMs  = 0;
    bool               _tankRecovering      = false;

    bool               _stateChangedPending = false;
    const char*        _lastEventName       = "";

    void _setPumpGpioOff() {
        digitalWrite(PIN_PUMP_MOSFET, PUMP_GPIO_OFF_LEVEL);
        g_hwPumpPinState = false;
    }

    void _startPumpInternal(uint32_t durationMs, const char* reason) {
        uint64_t cutoffUs = (uint64_t)_config.maxContinuousMs * 1000ULL;
        esp_timer_stop(_cutoffTimer);
        esp_timer_start_once(_cutoffTimer, cutoffUs);

        _pumpStartedAtMs      = millis();
        _plannedDurationMs    = durationMs;
        g_hwTimerCutTriggered = false;
        g_hwPumpPinState      = true;
        digitalWrite(PIN_PUMP_MOSFET, PUMP_GPIO_ON_LEVEL);

        Serial.printf("\n[PUMP-ON] >>> BAT BOM (%s) | Ke hoach: %lu ms (Timer cat cung N4: %lu ms) <<<\n",
                      reason, (unsigned long)durationMs, (unsigned long)_config.maxContinuousMs);
    }

    void _stopPumpInternal(const char* reason) {
        bool wasOn = g_hwPumpPinState;
        _setPumpGpioOff();
        if (_cutoffTimer != nullptr) {
            esp_timer_stop(_cutoffTimer);
        }
        if (wasOn) {
            uint32_t ranMs = millis() - _pumpStartedAtMs;
            Serial.printf("\n[PUMP-OFF] >>> TAT BOM (Da chay: %lu ms) | Ly do: %s <<<\n",
                          (unsigned long)ranMs, reason);
        }
    }

    void _notifyStateChanged(const char* eventName) {
        _stateChangedPending = true;
        _lastEventName       = eventName;
    }

    void _loadConfigFromNvs() {
        if (!_prefs) return;
        _config.startThreshold = _prefs->getFloat("start_th", 35.0f);
        _config.stopThreshold  = _prefs->getFloat("stop_th", 55.0f);
        _config.pulseMs        = _prefs->getUInt("pulse_ms", 5000);
        _config.soakMs         = _prefs->getUInt("soak_ms", 60000);
        _config.maxCyclePumpMs = _prefs->getUInt("max_cyc_ms", 20000);
        _config.maxContinuousMs = 10000; // Cố định 10s theo yêu cầu an toàn N4
        _config.version        = _prefs->getUInt("cfg_ver", 1);
    }

    void _saveConfigToNvs() {
        if (!_prefs) return;
        _prefs->putFloat("start_th", _config.startThreshold);
        _prefs->putFloat("stop_th", _config.stopThreshold);
        _prefs->putUInt("pulse_ms", _config.pulseMs);
        _prefs->putUInt("soak_ms", _config.soakMs);
        _prefs->putUInt("max_cyc_ms", _config.maxCyclePumpMs);
        _prefs->putUInt("cfg_ver", _config.version);
    }
};

#endif // SMART_GARDENING_PUMP_CONTROLLER_H
