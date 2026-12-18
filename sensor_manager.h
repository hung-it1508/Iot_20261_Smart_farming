/**
 * @file sensor_manager.h
 * @brief Module quản lý đọc cảm biến, lọc nhiễu, hiệu chuẩn và giả lập thử nghiệm (Phase 1)
 *        Tương thích trực tiếp với Arduino IDE (Không phụ thuộc thư viện ngoài khó cài).
 *
 * Hỗ trợ:
 * 1. Cảm biến độ ẩm đất điện dung (D1 / GPIO3 - ADC1_CH3): Lọc trung bình 8 mẫu + Moving Average,
 *    phát hiện lỗi phần cứng (<100mV chập GND hoặc >3100mV đứt dây).
 * 2. Công tắc phao mực nước (D2 / GPIO4 - INPUT_PULLUP): Chống nhiễu (debounce).
 * 3. Chế độ giả lập (SIMULATED mode - Yêu cầu F2): Cho phép nạp giá trị độ ẩm đất và trạng thái phao
 *    qua Serial Monitor để kiểm thử toàn bộ chu trình tưới AUTO ngay trên bo mạch trần!
 */

#ifndef SMART_GARDENING_SENSOR_MANAGER_H
#define SMART_GARDENING_SENSOR_MANAGER_H

#include <Arduino.h>
#include <Preferences.h>
#include "pins_config.h"

struct SensorSnapshot {
    // 1. Độ ẩm đất
    uint16_t    soilRawAdc;
    uint16_t    soilVoltageMv;
    float       soilMoistureIndex;   // 0.0 .. 100.0 (Chỉ số ẩm tương đối sau hiệu chuẩn)
    bool        soilSensorFault;
    const char* soilFaultReason;

    // 2. Bình nước (Phao)
    bool        tankOk;              // true = Đủ nước (LOW), false = Cạn/Đứt dây (HIGH)

    // 3. Nguồn dữ liệu (Yêu cầu F2: "REAL" hoặc "SIMULATED")
    bool        isSimulated;
    const char* sourceStr;           // "REAL" | "SIMULATED"
};

class SensorManager {
public:
    void begin(Preferences* prefs) {
        _prefs = prefs;
        _calibDryMv = _prefs->getUShort("dry_mv", SOIL_DEFAULT_DRY_MV);
        _calibWetMv = _prefs->getUShort("wet_mv", SOIL_DEFAULT_WET_MV);
    }

    /**
     * @brief Đọc toàn bộ cảm biến (Gọi định kỳ mỗi 2 giây theo đề cương).
     */
    SensorSnapshot readAll() {
        SensorSnapshot snap = {};

        if (_simEnabled) {
            snap.isSimulated       = true;
            snap.sourceStr         = "SIMULATED";
            snap.soilRawAdc        = 2000;
            snap.soilVoltageMv     = 1800;
            snap.soilMoistureIndex = _simSoilMoisture;
            snap.soilSensorFault   = _simSoilFault;
            snap.soilFaultReason   = _simSoilFault ? "SIMULATED_SENSOR_FAULT" : "OK (SIM)";
            snap.tankOk            = _simTankOk;
            _lastSnapshot          = snap;
            return snap;
        }

        snap.isSimulated = false;
        snap.sourceStr   = "REAL";

        // 1. Đọc cảm biến đất trên ADC1
        _readSoilHardware(snap);

        // 2. Đọc phao nước
        snap.tankOk = readTankOkImmediate();

        _lastSnapshot = snap;
        return snap;
    }

    /**
     * @brief Đọc nhanh trạng thái phao nước (dùng trong vòng lặp cắt bơm tức thì < 5ms).
     */
    bool readTankOkImmediate() const {
        if (_simEnabled) {
            return _simTankOk;
        }
        uint8_t okCount = 0;
        for (int i = 0; i < 3; ++i) {
            if (digitalRead(PIN_WATER_FLOAT_SW) == FLOAT_TANK_OK_LEVEL) {
                okCount++;
            }
            delayMicroseconds(1000);
        }
        return (okCount >= 2);
    }

    const SensorSnapshot& getLastSnapshot() const { return _lastSnapshot; }

    // --- Hiệu chuẩn cảm biến đất ---
    uint16_t getCalibDryMv() const { return _calibDryMv; }
    uint16_t getCalibWetMv() const { return _calibWetMv; }

    bool calibrateDryCurrent(uint16_t& outSavedMv, const char*& outErr) {
        SensorSnapshot s = {};
        _readSoilHardware(s);
        if (s.soilSensorFault) {
            outErr = s.soilFaultReason;
            return false;
        }
        if (s.soilVoltageMv <= _calibWetMv + 100) {
            outErr = "Dien ap KHO phai lon hon dien ap UOT it nhat 100 mV";
            outSavedMv = s.soilVoltageMv;
            return false;
        }
        _calibDryMv = s.soilVoltageMv;
        if (_prefs) _prefs->putUShort("dry_mv", _calibDryMv);
        outSavedMv = _calibDryMv;
        return true;
    }

    bool calibrateWetCurrent(uint16_t& outSavedMv, const char*& outErr) {
        SensorSnapshot s = {};
        _readSoilHardware(s);
        if (s.soilSensorFault) {
            outErr = s.soilFaultReason;
            return false;
        }
        if (s.soilVoltageMv >= _calibDryMv - 100) {
            outErr = "Dien ap UOT phai nho hon dien ap KHO it nhat 100 mV";
            outSavedMv = s.soilVoltageMv;
            return false;
        }
        _calibWetMv = s.soilVoltageMv;
        if (_prefs) _prefs->putUShort("wet_mv", _calibWetMv);
        outSavedMv = _calibWetMv;
        return true;
    }

    void resetCalibrationDefaults() {
        _calibDryMv = SOIL_DEFAULT_DRY_MV;
        _calibWetMv = SOIL_DEFAULT_WET_MV;
        if (_prefs) {
            _prefs->putUShort("dry_mv", _calibDryMv);
            _prefs->putUShort("wet_mv", _calibWetMv);
        }
    }

    bool setCalibrationMv(uint16_t dryMv, uint16_t wetMv, const char*& outErr) {
        if (dryMv < SOIL_FAULT_MIN_MV || dryMv > SOIL_FAULT_MAX_MV ||
            wetMv < SOIL_FAULT_MIN_MV || wetMv > SOIL_FAULT_MAX_MV) {
            outErr = "OUT_OF_VALID_MV_RANGE";
            return false;
        }
        if (dryMv <= wetMv + 100) {
            outErr = "DRY_MUST_EXCEED_WET_BY_100MV";
            return false;
        }
        _calibDryMv = dryMv;
        _calibWetMv = wetMv;
        if (_prefs) {
            _prefs->putUShort("dry_mv", _calibDryMv);
            _prefs->putUShort("wet_mv", _calibWetMv);
        }
        outErr = "SOIL_CALIBRATED_NVS";
        return true;
    }

    // --- Chế độ Giả lập (SIMULATED) để test logic AUTO trên bo mạch trần ---
    void setSimulatedMode(bool enabled) { _simEnabled = enabled; }
    bool isSimulatedMode() const { return _simEnabled; }

    void setSimulatedSoilMoisture(float pct) {
        if (pct < 0.0f) pct = 0.0f;
        if (pct > 100.0f) pct = 100.0f;
        _simSoilMoisture = pct;
        _simEnabled      = true;
    }

    void setSimulatedTankOk(bool ok) {
        _simTankOk  = ok;
        _simEnabled = true;
    }

    void setSimulatedSoilFault(bool fault) {
        _simSoilFault = fault;
        _simEnabled   = true;
    }

private:
    Preferences*   _prefs            = nullptr;
    uint16_t       _calibDryMv       = SOIL_DEFAULT_DRY_MV;
    uint16_t       _calibWetMv       = SOIL_DEFAULT_WET_MV;
    SensorSnapshot _lastSnapshot     = {};
    bool           _hasFilterHistory = false;
    float          _filteredMv       = 0.0f;
    uint8_t        _faultStreak      = 0;

    // Biến trạng thái SIMULATED
    bool           _simEnabled       = false;
    float          _simSoilMoisture  = 45.0f;
    bool           _simTankOk        = true;
    bool           _simSoilFault     = false;

    void _readSoilHardware(SensorSnapshot& snap) {
        uint32_t sumRaw = 0;
        uint32_t sumMv  = 0;
        constexpr int SAMPLES = 8;

        for (int i = 0; i < SAMPLES; ++i) {
            sumRaw += analogRead(PIN_SOIL_MOISTURE_ADC);
            sumMv  += analogReadMilliVolts(PIN_SOIL_MOISTURE_ADC);
            delayMicroseconds(400);
        }

        snap.soilRawAdc    = (uint16_t)(sumRaw / SAMPLES);
        uint16_t currentMv = (uint16_t)(sumMv / SAMPLES);

        // Kiểm tra ngưỡng lỗi vật lý (<100mV chập GND hoặc >3100mV đứt dây)
        if (currentMv < SOIL_FAULT_MIN_MV || currentMv > SOIL_FAULT_MAX_MV) {
            if (_faultStreak < 10) _faultStreak++;
        } else {
            _faultStreak = 0;
        }

        // Nếu liên tiếp >= 2 lần đọc ngoài ngưỡng vật lý -> Báo lỗi cảm biến đất (F5)
        if (_faultStreak >= 2 || currentMv < SOIL_FAULT_MIN_MV || currentMv > SOIL_FAULT_MAX_MV) {
            snap.soilVoltageMv     = currentMv;
            snap.soilSensorFault   = true;
            snap.soilFaultReason   = (currentMv < SOIL_FAULT_MIN_MV)
                                         ? "SHORT_TO_GND (<100mV)"
                                         : "OPEN_WIRE (>3100mV)";
            snap.soilMoistureIndex = 0.0f;
            return;
        }

        // Lọc EMA (Exponential Moving Average) làm mượt số đo
        if (!_hasFilterHistory) {
            _filteredMv       = (float)currentMv;
            _hasFilterHistory = true;
        } else {
            _filteredMv = 0.7f * _filteredMv + 0.3f * (float)currentMv;
        }

        snap.soilVoltageMv   = (uint16_t)(_filteredMv + 0.5f);
        snap.soilSensorFault = false;
        snap.soilFaultReason = "OK";

        if (_calibDryMv <= _calibWetMv + 100) {
            snap.soilMoistureIndex = 0.0f;
            return;
        }

        float pct = (float)((int32_t)_calibDryMv - (int32_t)snap.soilVoltageMv) * 100.0f /
                    (float)((int32_t)_calibDryMv - (int32_t)_calibWetMv);
        if (pct < 0.0f)   pct = 0.0f;
        if (pct > 100.0f) pct = 100.0f;
        snap.soilMoistureIndex = pct;
    }
};

#endif // SMART_GARDENING_SENSOR_MANAGER_H
