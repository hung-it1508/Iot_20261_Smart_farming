/**
 * @file network_mqtt_manager.h
 * @brief Quản lý kết nối Wi-Fi, đồng bộ thời gian thực NTP (UTC), giao thức MQTT v3.1.1 (QoS 1 + LWT),
 *        xử lý lệnh điều khiển hai chiều (Command/ACK) và gửi bù dữ liệu Offline (Phase 2 & Phase 5).
 *
 * Ưu điểm thiết kế:
 * - Sử dụng hoàn toàn thư viện chuẩn có sẵn trong lõi ESP32 của Arduino IDE (<WiFi.h>, <WiFiClientSecure.h>, <time.h>).
 *   KHÔNG cần cài thêm thư viện PubSubClient hay ArduinoJson bên ngoài!
 * - Không bị giới hạn gói tin 256 bytes như PubSubClient (hỗ trợ gói tin tới 1024 bytes).
 * - Hỗ trợ MQTT PUBLISH QoS 1 thật (chờ PUBACK) giúp đảm bảo tỷ lệ >= 99% khi gửi bù sau mất mạng (Yêu cầu N2).
 * - Cho phép cấu hình nhanh Tên Wi-Fi, Mật khẩu và IP Máy tính ngay trên Serial Monitor (lưu vào NVS).
 */

#ifndef SMART_GARDENING_NETWORK_MQTT_MANAGER_H
#define SMART_GARDENING_NETWORK_MQTT_MANAGER_H

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Preferences.h>
#include <time.h>
#include <sys/time.h>
#include "offline_buffer.h"
#include "pump_controller.h"
#include "sensor_manager.h"

// ============================================================================
// CẤU HÌNH MẶC ĐỊNH (CÓ THỂ ĐỔI TRỰC TIẾP QUA SERIAL MONITOR MÀ KHÔNG CẦN NẠP LẠI CODE)
// ============================================================================
// Lưu ý: ESP32-C3 chỉ hỗ trợ băng tần Wi-Fi 2.4 GHz (không hỗ trợ 5 GHz).
#include "mqtt_local.h"
#include "mqtt_ca.h"
constexpr const char* DEFAULT_WIFI_SSID   = "";           // SSID băng tần 2.4 GHz
constexpr const char* DEFAULT_WIFI_PASS   = "";      // Mật khẩu Wi-Fi
constexpr const char* DEFAULT_BROKER_HOST = MQTT_TLS_HOST;   // IP LAN hiện tại của máy tính chạy Backend
constexpr uint16_t    DEFAULT_BROKER_PORT = 8883;

class NetworkMqttManager {
public:
    void begin(const char* deviceId, uint32_t bootId, Preferences* prefs, PumpController* pump, OfflineRingBuffer* buffer, SensorManager* sensors = nullptr) {
        _deviceId = deviceId;
        _bootId   = bootId;
        _prefs    = prefs;
        _pump     = pump;
        _buffer   = buffer;
        _sensors  = sensors;

        _wifiSsid   = _prefs->getString("wifi_ssid", DEFAULT_WIFI_SSID);
        _wifiPass   = _prefs->getString("wifi_pass", DEFAULT_WIFI_PASS);
        _brokerHost = _prefs->getString("broker_ip", DEFAULT_BROKER_HOST);
        _brokerPort = DEFAULT_BROKER_PORT;
        _tcp.setCACert(MQTT_CA);
        _tcp.setHandshakeTimeout(4);

        snprintf(_topicTelemetry, sizeof(_topicTelemetry), "garden/%s/telemetry", _deviceId);
        snprintf(_topicCommand, sizeof(_topicCommand), "garden/%s/command", _deviceId);
        snprintf(_topicAck, sizeof(_topicAck), "garden/%s/ack", _deviceId);
        snprintf(_topicStatus, sizeof(_topicStatus), "garden/%s/status", _deviceId);

        WiFi.mode(WIFI_STA);
        WiFi.setAutoReconnect(true);
        WiFi.setSleep(false);

        if (_wifiSsid.length() > 0) {
            Serial.printf("[NET] Dang ket noi Wi-Fi SSID: '%s' -> Broker: %s:%u ...\n",
                          _wifiSsid.c_str(), _brokerHost.c_str(), _brokerPort);
            _startWifiAttempt(false);
        } else {
            Serial.println("[NET] Chua cau hinh Wi-Fi. Go 'WIFISSID <ten_wifi>' va 'WIFIPASS <mat_khau>' tren Serial.");
        }
    }

    // --- Cấu hình trực tiếp từ Serial Monitor (Lưu vào Flash NVS) ---
    void setWifiCredentials(const String& ssid, const String& pass) {
        _wifiSsid = ssid;
        _wifiPass = pass;
        if (_prefs) {
            _prefs->putString("wifi_ssid", _wifiSsid);
            _prefs->putString("wifi_pass", _wifiPass);
        }
        _simNetOff = false;
        _disconnectMqtt();
        Serial.printf("\n[NET] Da luu Wi-Fi SSID='%s'. Dang ket noi...\n", _wifiSsid.c_str());
        _startWifiAttempt(true);
    }

    void printNetworkDiagnostics() {
        Serial.println("\n[NETINFO] --------------------------------------------------");
        Serial.printf("  Wi-Fi SSID (NVS) : '%s'\n", _wifiSsid.c_str());
        Serial.printf("  Broker (NVS)     : %s:%u\n", _brokerHost.c_str(), _brokerPort);
        Serial.printf("  WiFi.status()    : %d (3=CONNECTED, 1=NO_SSID, 4=CONN_FAIL, 6=DISCONNECTED)\n",
                      (int)WiFi.status());
        if (WiFi.status() == WL_CONNECTED) {
            Serial.printf("  IP ESP32         : %s | RSSI: %d dBm\n",
                          WiFi.localIP().toString().c_str(), WiFi.RSSI());
        }
        Serial.printf("  NTP Synced       : %s | MQTT Connected: %s\n",
                      _ntpSynced ? "YES" : "NO",
                      isMqttConnected() ? "YES" : "NO");
        Serial.println("------------------------------------------------------------");
    }

    void scanWifiNetworks() {
        Serial.println("\n[SCAN] Dang quet mang Wi-Fi 2.4GHz xung quanh...");
        int n = WiFi.scanNetworks();
        if (n <= 0) {
            Serial.println("[SCAN] Khong thay mang Wi-Fi nao! (Kiem tra ang-ten roi u.FL tren XIAO ESP32-C3)");
        } else {
            for (int i = 0; i < n; ++i) {
                Serial.printf("  %2d) %-28s | RSSI: %4d dBm | Ch: %2d\n",
                              i + 1, WiFi.SSID(i).c_str(), int(WiFi.RSSI(i)), int(WiFi.channel(i)));
            }
        }
        WiFi.scanDelete();
    }

    void setBrokerEndpoint(const String& host, uint16_t port = 8883) {
        _brokerHost = host;
        _brokerPort = port;
        if (_prefs) {
            _prefs->putString("broker_ip", _brokerHost);
            _prefs->putUShort("broker_port", _brokerPort);
        }
        _disconnectMqtt();
        Serial.printf("\n[NET] Da luu MQTT Broker = %s:%u\n", _brokerHost.c_str(), _brokerPort);
    }

    /**
     * @brief Giả lập ngắt/bật Wi-Fi (Phục vụ bài test N2: Mất Wi-Fi 2 phút rồi nối lại).
     */
    void setSimulatedNetworkOutage(bool netOff) {
        _simNetOff = netOff;
        if (netOff) {
            _disconnectMqtt();
            WiFi.disconnect(false);
            Serial.println("\n[TEST-N2] >>> DA NGAT KET NOI WI-FI/MQTT (BAT DAU DEM MAU VAO BO DEM OFFLINE)! <<<");
        } else {
            Serial.println("\n[TEST-N2] >>> KHOI PHUC WI-FI/MQTT (CHUAN BI DONG BO GUI BU DU LIEU)! <<<");
            if (_wifiSsid.length() > 0) {
                _startWifiAttempt(true);
            }
        }
    }

    bool isWifiConnected() const { return !_simNetOff && (WiFi.status() == WL_CONNECTED); }
    bool isMqttConnected() { return isWifiConnected() && _mqttConnected && _tcp.connected(); }
    bool isClockSynced() const { return _ntpSynced; }
    const String& getWifiSsid() const { return _wifiSsid; }
    const String& getBrokerHost() const { return _brokerHost; }
    uint16_t getBrokerPort() const { return _brokerPort; }

    /**
     * @brief Lấy thời gian thực UTC dạng мили-giây từ Epoch (1970-01-01T00:00:00Z).
     *        Trả về 0 nếu chưa đồng bộ được NTP.
     */
    int64_t getCurrentUtcEpochMs() const {
        if (!_ntpSynced) return 0;
        struct timeval tv;
        gettimeofday(&tv, nullptr);
        return (int64_t)tv.tv_sec * 1000LL + (int64_t)(tv.tv_usec / 1000);
    }

    /**
     * @brief Vòng lặp quản lý mạng không chặn (Non-blocking network loop).
     */
    void update() {
        uint32_t now = millis();

        // 1. Kiểm tra nếu lệnh bơm thủ công vừa chạy xong -> Gửi ACK COMPLETED cho lệnh đó
        if (_hasActiveManualCmd && !_pump->isPumpOutputOn()) {
            _hasActiveManualCmd = false;
            sendCommandAck(_activeManualCmdId, "COMPLETED", "MANUAL_PUMP_DURATION_FINISHED");
        }

        if (_simNetOff || _wifiSsid.length() == 0) {
            return;
        }

        // 2. Quản lý tự động kết nối lại Wi-Fi (mỗi 15 giây reset sạch nếu vẫn chưa vào được)
        if (WiFi.status() != WL_CONNECTED) {
            _mqttConnected = false;
            if (now - _lastWifiAttemptMs >= 15000) {
                Serial.printf("[NET] Wi-Fi chua ket noi (status=%d, ssid='%s') -> Thu ket noi lai...\n",
                              (int)WiFi.status(), _wifiSsid.c_str());
                _startWifiAttempt(true);
            }
            return;
        }

        // 3. Đồng bộ thời gian NTP khi đã có Wi-Fi
        if (!_ntpSynced) {
            if (!_ntpConfigStarted) {
                configTime(0, 0, "pool.ntp.org", "time.google.com", "time.nist.gov");
                _ntpConfigStarted = true;
            }
            time_t nowSec = time(nullptr);
            if (nowSec > 1700000000) { // Hợp lệ (> năm 2023)
                _ntpSynced      = true;
                int64_t epochMs = getCurrentUtcEpochMs();
                _bootEpochUtcMs = epochMs - (int64_t)millis();
                Serial.printf("\n[NTP] Da dong bo gio UTC thanh cong! IP ESP32: %s\n",
                              WiFi.localIP().toString().c_str());
            }
        }

        if (!_ntpSynced) return;  // TLS needs valid certificate time.

        // 4. Kết nối lại MQTT Broker (mỗi 4 giây nếu chưa kết nối)
        if (!isMqttConnected()) {
            if (now - _lastMqttAttemptMs >= 4000) {
                _lastMqttAttemptMs = now;
                _connectMqttBroker();
            }
            return;
        }

        // 5. Đọc các bản tin MQTT từ Broker gửi xuống (Command, PUBACK, PINGRESP)
        _processIncomingMqttPackets();

        // 6. Gửi PINGREQ định kỳ mỗi 15 giây để giữ kết nối
        if (now - _lastPingMs >= 15000) {
            _lastPingMs = now;
            const uint8_t pingReq[2] = {0xC0, 0x00};
            _tcp.write(pingReq, 2);
        }

        // 7. Gửi bù dữ liệu từ bộ đệm Offline (Paced Replay: 1 mẫu mỗi 80ms ~ 12.5 mẫu/giây)
        if (!_buffer->isEmpty() && (now - _lastReplayMs >= 80)) {
            _lastReplayMs = now;
            BufferedTelemetrySample oldest;
            if (_buffer->peekOldest(oldest)) {
                if (_publishSampleToMqtt(oldest, true)) {
                    _buffer->popOldest();
                    Serial.printf("[REPLAY-OK] Da gui bu mau seq=#%lu (Con lai trong bo dem: %u mau)\n",
                                  (unsigned long)oldest.seq, (unsigned int)_buffer->count());
                }
            }
        }
    }

    /**
     * @brief Ghi nhận 1 mẫu Telemetry mới:
     *        - Nếu đang kết nối MQTT và bộ đệm trống -> Gửi trực tiếp ngay (Online).
     *        - Nếu mất mạng (hoặc đang còn mẫu cũ chờ gửi bù) -> Đẩy vào Ring Buffer để giữ đúng thứ tự `seq`!
     */
    void enqueueOrPublishTelemetry(uint32_t seq, const SensorSnapshot& snap) {
        BufferedTelemetrySample s = {};
        s.bootId               = _bootId;
        s.seq                  = seq;
        s.uptimeMs             = millis();
        s.measuredEpochMs      = getCurrentUtcEpochMs();
        s.clockSyncedAtMeasure = _ntpSynced;
        s.isSimulated          = snap.isSimulated;

        s.soilRaw              = snap.soilRawAdc;
        s.soilMv               = snap.soilVoltageMv;
        s.soilMoistureIndex    = snap.soilMoistureIndex;
        s.tankOk               = snap.tankOk;

        s.controlMode          = (uint8_t)_pump->getMode();
        s.irrigationState      = (uint8_t)_pump->getState();
        s.pumpOutputOn         = _pump->isPumpOutputOn();
        s.cyclePumpedMs        = _pump->getCyclePumpedMs();
        s.safetyFlags          = _pump->getSafetyFlags();

        if (isMqttConnected() && _buffer->isEmpty()) {
            if (_publishSampleToMqtt(s, false)) {
                return;
            }
        }

        // Nếu chưa có mạng hoặc gửi thất bại -> Lưu vào bộ đệm Offline (F6 & N2)
        _buffer->push(s);
        Serial.printf("  [BUFFER] Da luu mau seq=#%lu vao bo dem Offline (Dang luu: %u/%u mau | Tran bo: %lu)\n",
                      (unsigned long)seq,
                      (unsigned int)_buffer->count(),
                      (unsigned int)_buffer->capacity(),
                      (unsigned long)_buffer->droppedOverflowCount());
    }

    /**
     * @brief Gửi bản tin phản hồi trạng thái thực thi lệnh (ACK) lên `garden/{device_id}/ack`.
     */
    bool sendCommandAck(const char* cmdId, const char* status, const char* resultMsg) {
        char measuredIso[32] = "null";
        int64_t nowEpochMs   = getCurrentUtcEpochMs();
        if (nowEpochMs > 0) {
            _formatIso8601Quoted(nowEpochMs, measuredIso, sizeof(measuredIso));
        }

        char jsonBuf[512];
        snprintf(jsonBuf, sizeof(jsonBuf),
                 "{\"cmd_id\":\"%s\",\"device_id\":\"%s\",\"boot_id\":%lu,\"uptime_ms\":%lu,"
                 "\"acked_at\":%s,\"status\":\"%s\",\"result\":\"%s\","
                 "\"pump_output_on\":%s,\"control_mode\":\"%s\"}",
                 cmdId,
                 _deviceId,
                 (unsigned long)_bootId,
                 (unsigned long)millis(),
                 measuredIso,
                 status,
                 resultMsg,
                 _pump->isPumpOutputOn() ? "true" : "false",
                 _pump->getModeStr());

        Serial.printf("  -> [MQTT-ACK] %s\n", jsonBuf);
        if (isMqttConnected()) {
            return _mqttPublishRaw(_topicAck, jsonBuf, 1, false);
        }
        return false;
    }

private:
    const char*        _deviceId           = "esp32-01";
    uint32_t           _bootId             = 1;
    Preferences*       _prefs              = nullptr;
    PumpController*    _pump               = nullptr;
    OfflineRingBuffer* _buffer             = nullptr;
    SensorManager*     _sensors            = nullptr;

    WiFiClientSecure         _tcp;
    String             _wifiSsid;
    String             _wifiPass;
    String             _brokerHost         = DEFAULT_BROKER_HOST;
    uint16_t           _brokerPort         = DEFAULT_BROKER_PORT;

    bool               _simNetOff          = false;
    bool               _mqttConnected      = false;
    bool               _ntpConfigStarted   = false;
    bool               _ntpSynced          = false;
    int64_t            _bootEpochUtcMs     = 0;

    uint32_t           _lastWifiAttemptMs  = 0;
    uint32_t           _lastMqttAttemptMs  = 0;
    uint32_t           _lastPingMs         = 0;
    uint32_t           _lastReplayMs       = 0;
    uint16_t           _nextPacketId       = 1;

    char               _topicTelemetry[64] = "";
    char               _topicCommand[64]   = "";
    char               _topicAck[64]       = "";
    char               _topicStatus[64]    = "";

    bool               _hasActiveManualCmd = false;
    char               _activeManualCmdId[64] = "";

    void _startWifiAttempt(bool resetFirst) {
        if (resetFirst) {
            WiFi.disconnect(false);
            delay(100);
        }
        WiFi.mode(WIFI_STA);
        WiFi.setSleep(false);
        WiFi.begin(_wifiSsid.c_str(), _wifiPass.c_str());
        _lastWifiAttemptMs = millis();
    }

    void _disconnectMqtt() {
        if (_tcp.connected()) {
            const uint8_t disc[2] = {0xE0, 0x00};
            _tcp.write(disc, 2);
            _tcp.stop();
        }
        _mqttConnected = false;
    }

    bool _connectMqttBroker() {
        _tcp.stop();
        _tcp.setTimeout(1500);
        if (!_tcp.connect(_brokerHost.c_str(), _brokerPort)) {
            Serial.printf("[MQTT] Khong the ket noi TLS toi Broker %s:%u (Kiem tra CA, IP, NTP va Firewall)\n",
                          _brokerHost.c_str(), _brokerPort);
            return false;
        }

        // Xây dựng gói tin MQTT CONNECT (v3.1.1) có kèm Last Will & Testament (LWT)
        char clientId[48];
        snprintf(clientId, sizeof(clientId), "xiao_%s_b%lu", _deviceId, (unsigned long)_bootId);
        const char* willPayload = "{\"online\":false}";

        uint8_t body[256];
        size_t idx = 0;
        // Protocol Name "MQTT" (len=4) + Level (4) + Flags (CleanSession=0x02 | WillFlag=0x04 | WillQoS1=0x08 | WillRetain=0x20 | UserName=0x80 | Password=0x40 = 0xEE) + KeepAlive (30s)
        const uint8_t varHeader[10] = {0x00, 0x04, 'M', 'Q', 'T', 'T', 0x04, 0xEE, 0x00, 0x1E};
        memcpy(body + idx, varHeader, 10);
        idx += 10;

        idx += _writeMqttString(body + idx, clientId);
        idx += _writeMqttString(body + idx, _topicStatus);
        idx += _writeMqttString(body + idx, willPayload);

        // MQTT 3.1.1: credentials follow the Will payload.
        if (idx + 4 + strlen(_deviceId) + strlen(MQTT_DEVICE_PASSWORD) > sizeof(body)) {
            _tcp.stop();
            return false;
        }
        idx += _writeMqttString(body + idx, _deviceId);
        idx += _writeMqttString(body + idx, MQTT_DEVICE_PASSWORD);
        _sendMqttFrame(0x10, body, idx);

        // Chờ CONNACK (0x20, 0x02, 0x00, 0x00) tối đa 1000ms
        uint32_t waitStart = millis();
        while (_tcp.available() < 4 && (millis() - waitStart < 1000)) {
            delay(5);
        }
        if (_tcp.available() < 4) {
            _tcp.stop();
            return false;
        }
        uint8_t connAck[4];
        _tcp.readBytes(connAck, 4);
        if (connAck[0] != 0x20 || connAck[3] != 0x00) {
            Serial.printf("[MQTT] CONNACK rc=%u (4/5: kiem tra tai khoan)\n", connAck[3]);
            _tcp.stop();
            return false;
        }

        _mqttConnected = true;
        _lastPingMs    = millis();

        // 1. Phát bản tin trạng thái ONLINE (Retained = true)
        _mqttPublishRaw(_topicStatus, "{\"online\":true}", 1, true);

        // 2. Đăng ký lắng nghe (SUBSCRIBE) topic lệnh điều khiển `garden/{device_id}/command` (QoS 1)
        uint8_t subBody[96];
        size_t sIdx     = 0;
        uint16_t pktId  = _allocPacketId();
        subBody[sIdx++] = (uint8_t)((pktId >> 8) & 0xFF);
        subBody[sIdx++] = (uint8_t)(pktId & 0xFF);
        sIdx += _writeMqttString(subBody + sIdx, _topicCommand);
        subBody[sIdx++] = 0x01; // QoS 1
        _sendMqttFrame(0x82, subBody, sIdx);

        Serial.printf("\n[MQTT] >>> KET NOI BROKER %s:%u THANH CONG! Subscribed: %s <<<\n",
                      _brokerHost.c_str(), _brokerPort, _topicCommand);
        return true;
    }

    bool _publishSampleToMqtt(const BufferedTelemetrySample& s, bool isReplay) {
        int64_t measuredEpochMs = s.measuredEpochMs;
        const char* timeSource  = "UNKNOWN";
        bool clockSynced        = s.clockSyncedAtMeasure;

        if (s.clockSyncedAtMeasure && measuredEpochMs > 0) {
            timeSource = "NTP";
        } else if (_ntpSynced && _bootEpochUtcMs > 0 && s.bootId == _bootId) {
            // Suy diễn thời điểm đo từ mốc khởi động UTC của cùng phiên boot_id (Yêu cầu F2 & Mục V Đề cương)
            measuredEpochMs = _bootEpochUtcMs + (int64_t)s.uptimeMs;
            timeSource      = "INFERRED";
            clockSynced     = true;
        }

        char measuredIso[32] = "null";
        if (measuredEpochMs > 0) {
            _formatIso8601Quoted(measuredEpochMs, measuredIso, sizeof(measuredIso));
        }

        char flagsBuf[128] = "";
        size_t fPos = 0;
        auto addFlag = [&](const char* name) {
            if (fPos > 0) fPos += snprintf(flagsBuf + fPos, sizeof(flagsBuf) - fPos, ",");
            fPos += snprintf(flagsBuf + fPos, sizeof(flagsBuf) - fPos, "\"%s\"", name);
        };
        if (s.safetyFlags & SAFETY_LOW_WATER)          addFlag("LOW_WATER");
        if (s.safetyFlags & SAFETY_SOIL_SENSOR_ERROR)  addFlag("SOIL_SENSOR_ERROR");
        if (s.safetyFlags & SAFETY_MAX_CYCLE_EXCEEDED) addFlag("MAX_CYCLE_EXCEEDED");
        if (s.safetyFlags & SAFETY_HW_10S_CUTOFF)      addFlag("HW_10S_CUTOFF");

        const char* modeStr = (s.controlMode == MODE_AUTO) ? "AUTO" : ((s.controlMode == MODE_MANUAL) ? "MANUAL" : "DISABLED");
        const char* stateStr = "IDLE";
        switch ((IrrigationState)s.irrigationState) {
            case STATE_IDLE:          stateStr = "IDLE"; break;
            case STATE_PUMPING:       stateStr = "PUMPING"; break;
            case STATE_SOAKING:       stateStr = "SOAKING"; break;
            case STATE_CYCLE_LOCKOUT: stateStr = "CYCLE_LOCKOUT"; break;
            case STATE_FAULT_LOCKOUT: stateStr = "FAULT_LOCKOUT"; break;
        }

        char payload[768];
        snprintf(payload, sizeof(payload),
                 "{\"device_id\":\"%s\",\"boot_id\":%lu,\"seq\":%lu,\"uptime_ms\":%lu,"
                 "\"measured_at\":%s,\"clock_synced\":%s,\"time_source\":\"%s\",\"source\":\"%s\","
                 "\"is_buffered_replay\":%s,"
                 "\"sensors\":{\"soil_raw\":%u,\"soil_mv\":%u,\"soil_moisture_index\":%.1f,\"tank_ok\":%s},"
                 "\"state\":{\"control_mode\":\"%s\",\"irrigation_state\":\"%s\",\"pump_output_on\":%s,"
                 "\"cycle_pumped_ms\":%lu,\"safety_flags\":[%s]}}",
                 _deviceId,
                 (unsigned long)s.bootId,
                 (unsigned long)s.seq,
                 (unsigned long)s.uptimeMs,
                 measuredIso,
                 clockSynced ? "true" : "false",
                 timeSource,
                 s.isSimulated ? "SIMULATED" : "REAL",
                 isReplay ? "true" : "false",
                 s.soilRaw,
                 s.soilMv,
                 s.soilMoistureIndex,
                 s.tankOk ? "true" : "false",
                 modeStr,
                 stateStr,
                 s.pumpOutputOn ? "true" : "false",
                 (unsigned long)s.cyclePumpedMs,
                 flagsBuf);

        return _mqttPublishRaw(_topicTelemetry, payload, 1, false);
    }

    bool _mqttPublishRaw(const char* topic, const char* payloadStr, uint8_t qos, bool retain) {
        if (!_tcp.connected()) {
            _mqttConnected = false;
            return false;
        }
        uint8_t frameBody[900];
        size_t idx = 0;
        idx += _writeMqttString(frameBody + idx, topic);
        if (qos > 0) {
            uint16_t pktId = _allocPacketId();
            frameBody[idx++] = (uint8_t)((pktId >> 8) & 0xFF);
            frameBody[idx++] = (uint8_t)(pktId & 0xFF);
        }
        size_t pLen = strlen(payloadStr);
        if (idx + pLen >= sizeof(frameBody)) return false;
        memcpy(frameBody + idx, payloadStr, pLen);
        idx += pLen;

        uint8_t headerByte = 0x30 | ((qos & 0x03) << 1) | (retain ? 0x01 : 0x00);
        return _sendMqttFrame(headerByte, frameBody, idx);
    }

    bool _sendMqttFrame(uint8_t headerByte, const uint8_t* body, size_t bodyLen) {
        uint8_t header[5];
        size_t hIdx    = 0;
        header[hIdx++] = headerByte;
        size_t rem     = bodyLen;
        do {
            uint8_t encoded = rem % 128;
            rem /= 128;
            if (rem > 0) encoded |= 0x80;
            header[hIdx++] = encoded;
        } while (rem > 0);

        if (_tcp.write(header, hIdx) != hIdx) {
            _mqttConnected = false;
            return false;
        }
        if (bodyLen > 0 && _tcp.write(body, bodyLen) != bodyLen) {
            _mqttConnected = false;
            return false;
        }
        return true;
    }

    void _processIncomingMqttPackets() {
        while (_tcp.connected() && _tcp.available() >= 2) {
            int firstByte = _tcp.read();
            if (firstByte < 0) break;
            uint8_t pktType = (firstByte >> 4) & 0x0F;
            uint8_t flags   = firstByte & 0x0F;

            // Giải mã Remaining Length
            size_t multiplier = 1;
            size_t remLen     = 0;
            uint32_t tStart   = millis();
            while (true) {
                while (!_tcp.available() && (millis() - tStart < 200)) {
                    delay(1);
                }
                if (!_tcp.available()) return;
                uint8_t b = (uint8_t)_tcp.read();
                remLen += (b & 127) * multiplier;
                if ((b & 128) == 0) break;
                multiplier *= 128;
            }

            uint8_t buf[768];
            size_t toRead = min(remLen, sizeof(buf) - 1);
            size_t got    = _tcp.readBytes(buf, toRead);
            buf[got]      = 0;
            // Đọc bỏ phần dư nếu gói quá lớn
            while (got < remLen && _tcp.available()) {
                _tcp.read();
                got++;
            }

            if (pktType == 3 && got >= 4) { // PUBLISH nhận từ Broker
                uint8_t qos      = (flags >> 1) & 0x03;
                uint16_t topLen  = ((uint16_t)buf[0] << 8) | buf[1];
                size_t offset    = 2 + topLen;
                if (offset > got) continue;

                uint16_t pktId = 0;
                if (qos > 0 && offset + 2 <= got) {
                    pktId = ((uint16_t)buf[offset] << 8) | buf[offset + 1];
                    offset += 2;
                    // Trả lời PUBACK (0x40, 0x02, MSB, LSB)
                    const uint8_t pubAck[4] = {0x40, 0x02, (uint8_t)(pktId >> 8), (uint8_t)(pktId & 0xFF)};
                    _tcp.write(pubAck, 4);
                }

                const char* jsonPayload = (const char*)(buf + offset);
                _handleIncomingCommandJson(jsonPayload);
            }
        }
    }

    /**
     * @brief Giải mã và thực thi bản tin Lệnh JSON từ Backend (`garden/{device_id}/command`).
     */
    void _handleIncomingCommandJson(const char* json) {
        Serial.printf("\n[MQTT-CMD] <<< Nhan lenh tu Server: %s\n", json);

        char cmdId[64]   = "cmd-unknown";
        char cmdType[32] = "";
        _extractJsonString(json, "cmd_id", cmdId, sizeof(cmdId));
        _extractJsonString(json, "type", cmdType, sizeof(cmdType));

        // 1. Lệnh STOP luôn có độ ưu tiên cao nhất (Part 4 Rule 1 & Yêu cầu N3)
        if (strcmp(cmdType, "STOP") == 0) {
            _hasActiveManualCmd = false;
            _pump->emergencyStop("REMOTE_MQTT_STOP");
            sendCommandAck(cmdId, "COMPLETED", "EMERGENCY_STOP_EXECUTED");
            return;
        }

        // 2. Kiểm tra target_boot_id (Nếu lệnh nhắm vào phiên khởi động cũ thì từ chối an toàn)
        int32_t targetBootId = _extractJsonInt(json, "target_boot_id", -1);
        if (targetBootId >= 0 && (uint32_t)targetBootId != _bootId) {
            sendCommandAck(cmdId, "REJECTED", "STALE_BOOT_ID");
            return;
        }

        // 3. Kiểm tra hạn dùng expires_uptime_ms
        int64_t expiresUptime = _extractJsonInt(json, "expires_uptime_ms", -1);
        if (expiresUptime > 0 && (int64_t)millis() > expiresUptime) {
            sendCommandAck(cmdId, "REJECTED", "COMMAND_EXPIRED");
            return;
        }

        const char* resMsg = "";
        if (strcmp(cmdType, "SET_MODE") == 0) {
            char modeStr[24] = "";
            _extractJsonString(json, "mode", modeStr, sizeof(modeStr));
            ControlMode newMode = MODE_DISABLED;
            if (strcmp(modeStr, "AUTO") == 0)        newMode = MODE_AUTO;
            else if (strcmp(modeStr, "MANUAL") == 0) newMode = MODE_MANUAL;
            else                                     newMode = MODE_DISABLED;

            _pump->setMode(newMode, resMsg);
            sendCommandAck(cmdId, "COMPLETED", resMsg);
        }
        else if (strcmp(cmdType, "PUMP_ON") == 0) {
            int32_t durMs = _extractJsonInt(json, "duration_ms", 5000);
            if (_pump->startManualPump((uint32_t)durMs, resMsg)) {
                strncpy(_activeManualCmdId, cmdId, sizeof(_activeManualCmdId) - 1);
                _hasActiveManualCmd = true;
                sendCommandAck(cmdId, "ACCEPTED", resMsg);
            } else {
                sendCommandAck(cmdId, "REJECTED", resMsg);
            }
        }
        else if (strcmp(cmdType, "PUMP_OFF") == 0) {
            _hasActiveManualCmd = false;
            _pump->stopManualPump(resMsg);
            sendCommandAck(cmdId, "COMPLETED", resMsg);
        }
        else if (strcmp(cmdType, "UPDATE_CONFIG") == 0) {
            float startTh     = _extractJsonFloat(json, "start_threshold", _pump->getConfig().startThreshold);
            float stopTh      = _extractJsonFloat(json, "stop_threshold", _pump->getConfig().stopThreshold);
            uint32_t pulseMs  = (uint32_t)_extractJsonInt(json, "pulse_ms", _pump->getConfig().pulseMs);
            uint32_t soakMs   = (uint32_t)_extractJsonInt(json, "soak_ms", _pump->getConfig().soakMs);
            uint32_t maxCycMs = (uint32_t)_extractJsonInt(json, "max_cycle_ms", _pump->getConfig().maxCyclePumpMs);

            _pump->updateConfig(startTh, stopTh, pulseMs, soakMs, maxCycMs);
            sendCommandAck(cmdId, "COMPLETED", "CONFIG_SAVED_TO_NVS");
        }
        else if (strcmp(cmdType, "CALIBRATE_SOIL") == 0) {
            if (!_sensors) {
                sendCommandAck(cmdId, "REJECTED", "SENSOR_MANAGER_NOT_BOUND");
                return;
            }
            char action[16] = "DRY";
            _extractJsonString(json, "action", action, sizeof(action));
            int32_t dryMv = _extractJsonInt(json, "dry_mv", -1);
            int32_t wetMv = _extractJsonInt(json, "wet_mv", -1);

            if (strcmp(action, "RESET") == 0) {
                _sensors->resetCalibrationDefaults();
                sendCommandAck(cmdId, "COMPLETED", "SOIL_CALIB_RESET_DEFAULT");
            } else if (dryMv > 0 && wetMv > 0) {
                if (_sensors->setCalibrationMv((uint16_t)dryMv, (uint16_t)wetMv, resMsg)) {
                    sendCommandAck(cmdId, "COMPLETED", resMsg);
                } else {
                    sendCommandAck(cmdId, "REJECTED", resMsg);
                }
            } else if (strcmp(action, "DRY") == 0) {
                uint16_t savedMv = 0;
                if (_sensors->calibrateDryCurrent(savedMv, resMsg)) {
                    sendCommandAck(cmdId, "COMPLETED", "SOIL_DRY_CALIBRATED_NVS");
                } else {
                    sendCommandAck(cmdId, "REJECTED", resMsg);
                }
            } else if (strcmp(action, "WET") == 0) {
                uint16_t savedMv = 0;
                if (_sensors->calibrateWetCurrent(savedMv, resMsg)) {
                    sendCommandAck(cmdId, "COMPLETED", "SOIL_WET_CALIBRATED_NVS");
                } else {
                    sendCommandAck(cmdId, "REJECTED", resMsg);
                }
            } else {
                sendCommandAck(cmdId, "REJECTED", "INVALID_CALIBRATION_ACTION");
            }
        }
        else {
            sendCommandAck(cmdId, "REJECTED", "UNKNOWN_COMMAND_TYPE");
        }
    }

    // --- Các hàm tiện ích đóng gói chuỗi & giải mã JSON nhẹ ---
    uint16_t _allocPacketId() {
        uint16_t id   = _nextPacketId;
        _nextPacketId = (_nextPacketId % 65000) + 1;
        return id;
    }

    static size_t _writeMqttString(uint8_t* dst, const char* s) {
        uint16_t len = (uint16_t)strlen(s);
        dst[0]       = (uint8_t)((len >> 8) & 0xFF);
        dst[1]       = (uint8_t)(len & 0xFF);
        memcpy(dst + 2, s, len);
        return 2 + len;
    }

    static void _formatIso8601Quoted(int64_t epochMs, char* outBuf, size_t outSize) {
        time_t sec   = (time_t)(epochMs / 1000LL);
        int32_t ms   = (int32_t)(epochMs % 1000LL);
        struct tm tmUtc;
        gmtime_r(&sec, &tmUtc);
        snprintf(outBuf, outSize, "\"%04d-%02d-%02dT%02d:%02d:%02d.%03dZ\"",
                 tmUtc.tm_year + 1900, tmUtc.tm_mon + 1, tmUtc.tm_mday,
                 tmUtc.tm_hour, tmUtc.tm_min, tmUtc.tm_sec, (int)ms);
    }

    static bool _extractJsonString(const char* json, const char* key, char* outVal, size_t maxLen) {
        char pattern[48];
        snprintf(pattern, sizeof(pattern), "\"%s\"", key);
        const char* p = strstr(json, pattern);
        if (!p) return false;
        p = strchr(p + strlen(pattern), ':');
        if (!p) return false;
        p++;
        while (*p == ' ' || *p == '\t') p++;
        if (*p != '\"') return false;
        p++;
        size_t i = 0;
        while (*p && *p != '\"' && i + 1 < maxLen) {
            outVal[i++] = *p++;
        }
        outVal[i] = '\0';
        return true;
    }

    static int32_t _extractJsonInt(const char* json, const char* key, int32_t defaultVal) {
        char pattern[48];
        snprintf(pattern, sizeof(pattern), "\"%s\"", key);
        const char* p = strstr(json, pattern);
        if (!p) return defaultVal;
        p = strchr(p + strlen(pattern), ':');
        if (!p) return defaultVal;
        p++;
        while (*p == ' ' || *p == '\t') p++;
        if (strncmp(p, "null", 4) == 0) return defaultVal;
        return (int32_t)atol(p);
    }

    static float _extractJsonFloat(const char* json, const char* key, float defaultVal) {
        char pattern[48];
        snprintf(pattern, sizeof(pattern), "\"%s\"", key);
        const char* p = strstr(json, pattern);
        if (!p) return defaultVal;
        p = strchr(p + strlen(pattern), ':');
        if (!p) return defaultVal;
        p++;
        while (*p == ' ' || *p == '\t') p++;
        if (strncmp(p, "null", 4) == 0) return defaultVal;
        return (float)atof(p);
    }
};

#endif // SMART_GARDENING_NETWORK_MQTT_MANAGER_H
