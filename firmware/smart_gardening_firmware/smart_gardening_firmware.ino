/**
 * @file smart_gardening_firmware.ino
 * @brief BƯỚC 4 & BƯỚC 6 (PHASE 2 & PHASE 5): FIRMWARE HOÀN CHỈNH TÍCH HỢP WI-FI, NTP,
 *        MQTT HAI CHIỀU (QoS 1 + LWT) VÀ BỘ ĐỆM OFFLINE 120 MẪU (STORE-AND-FORWARD).
 *        Bo mạch: Seeed Studio XIAO ESP32-C3 (Mở và nạp trực tiếp bằng Arduino IDE)
 *
 * Danh sách 6 Tab trong Arduino IDE:
 * 1. smart_gardening_firmware.ino : Chương trình chính, Watchdog, điều phối Sensor/FSM/MQTT/Serial
 * 2. pins_config.h                : Sơ đồ chân an toàn XIAO ESP32-C3 & chốt chặn static_assert
 * 3. sensor_manager.h             : Đọc ADC1 đất (D1), Phao (D2) & SIMULATED mode
 * 4. pump_controller.h            : Máy trạng thái DISABLED/AUTO/MANUAL & bảo vệ cắt cứng 10s (N4)
 * 5. offline_buffer.h             : Bộ đệm vòng 120 mẫu lưu dữ liệu khi mất mạng (F6 & N2)
 * 6. network_mqtt_manager.h       : Kết nối Wi-Fi, đồng bộ NTP UTC, MQTT QoS 1, Command/ACK & Gửi bù
 */

#include <Arduino.h>
#include <Preferences.h>
#include <esp_task_wdt.h>
#include <esp_idf_version.h>
#include "pins_config.h"
#include "sensor_manager.h"
#include "pump_controller.h"
#include "offline_buffer.h"
#include "network_mqtt_manager.h"

// ============================================================================
// 1. ĐỐI TƯỢNG TOÀN CỤC & CHU KỲ ĐỊNH THỜI
// ============================================================================
Preferences        g_nvs;
SensorManager      g_sensors;
PumpController     g_pump;
OfflineRingBuffer  g_offlineBuffer;
NetworkMqttManager g_net;

constexpr const char* DEVICE_ID                 = "esp32-01";
constexpr uint32_t    SENSOR_POLL_INTERVAL_MS   = 2000;  // Đọc cảm biến mỗi 2 giây
constexpr uint32_t    TELEMETRY_PUB_INTERVAL_MS = 5000;  // Gửi telemetry mỗi 5 giây
constexpr uint32_t    WATCHDOG_TIMEOUT_SEC      = 15;    // Watchdog 15 giây

uint32_t       g_bootId            = 0;
uint32_t       g_telemetrySeq      = 0;
uint32_t       g_lastSensorPollMs  = 0;
uint32_t       g_lastTelemetryMs   = 0;
SensorSnapshot g_latestSnap        = {};

// ============================================================================
// 2. KHỞI TẠO HARDWARE TASK WATCHDOG TIMER (TƯƠNG THÍCH ESP-IDF v4 & v5)
// ============================================================================
void initWatchdogSafe() {
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0)
    esp_task_wdt_config_t twdt_config = {
        .timeout_ms     = WATCHDOG_TIMEOUT_SEC * 1000,
        .idle_core_mask = (1 << 0),
        .trigger_panic  = true
    };
    if (esp_task_wdt_reconfigure(&twdt_config) != ESP_OK) {
        esp_task_wdt_init(&twdt_config);
    }
    esp_task_wdt_add(NULL);
#else
    esp_task_wdt_init(WATCHDOG_TIMEOUT_SEC, true);
    esp_task_wdt_add(NULL);
#endif
}

// ============================================================================
// 3. XUẤT TELEMETRY LÊN MQTT (HOẶC BỘ ĐỆM OFFLINE) & IN LOG SERIAL
// ============================================================================
void emitTelemetryAndEnqueue(const char* triggerEvent) {
    const uint8_t flags = g_pump.getSafetyFlags();
    if (flags & SAFETY_LOW_WATER) {
        g_latestSnap.tankOk = false;
    }
    g_telemetrySeq++;
    uint32_t nowMs = millis();

    char flagsBuf[128] = "";
    size_t pos = 0;
    auto appendFlag = [&](const char* fName) {
        if (pos > 0) pos += snprintf(flagsBuf + pos, sizeof(flagsBuf) - pos, ",");
        pos += snprintf(flagsBuf + pos, sizeof(flagsBuf) - pos, "\"%s\"", fName);
    };
    if (flags & SAFETY_LOW_WATER)          appendFlag("LOW_WATER");
    if (flags & SAFETY_SOIL_SENSOR_ERROR)  appendFlag("SOIL_SENSOR_ERROR");
    if (flags & SAFETY_MAX_CYCLE_EXCEEDED) appendFlag("MAX_CYCLE_EXCEEDED");
    if (flags & SAFETY_HW_10S_CUTOFF)      appendFlag("HW_10S_CUTOFF");

    // 1. In dòng trạng thái tóm tắt trên Serial Monitor
    Serial.printf("[TELEMETRY #%04lu | %s] Net:%s | Mode:%-8s | State:%-13s | Pump:%-3s | Soil:%5.1f%% (%4umV) | Tank:%-5s | Buf:%u",
                  (unsigned long)g_telemetrySeq,
                  triggerEvent,
                  g_net.isMqttConnected() ? "MQTT_OK" : (g_net.isWifiConnected() ? "WIFI_ONLY" : "OFFLINE"),
                  g_pump.getModeStr(),
                  g_pump.getStateStr(),
                  g_pump.isPumpOutputOn() ? "ON" : "OFF",
                  g_latestSnap.soilMoistureIndex,
                  g_latestSnap.soilVoltageMv,
                  g_latestSnap.tankOk ? "OK" : "EMPTY",
                  (unsigned int)g_offlineBuffer.count());
    if (g_pump.getState() == STATE_SOAKING) {
        Serial.printf(" | SoakLeft:%lus", (unsigned long)(g_pump.getSoakRemainingMs() / 1000));
    }
    Serial.println();

    // 2. In dòng JSON chuẩn (Đồng thời hỗ trợ cầu nối USB-Serial nếu máy tính không dùng Wi-Fi 2.4GHz)
    Serial.printf("  -> JSON: {\"device_id\":\"%s\",\"boot_id\":%lu,\"seq\":%lu,\"uptime_ms\":%lu,"
                  "\"measured_at\":null,\"clock_synced\":%s,\"time_source\":\"%s\",\"source\":\"%s\","
                  "\"is_buffered_replay\":false,"
                  "\"sensors\":{\"soil_raw\":%u,\"soil_mv\":%u,\"soil_moisture_index\":%.1f,\"tank_ok\":%s},"
                  "\"state\":{\"control_mode\":\"%s\",\"irrigation_state\":\"%s\",\"pump_output_on\":%s,"
                  "\"cycle_pumped_ms\":%lu,\"safety_flags\":[%s]}}\n",
                  DEVICE_ID,
                  (unsigned long)g_bootId,
                  (unsigned long)g_telemetrySeq,
                  (unsigned long)nowMs,
                  g_net.isClockSynced() ? "true" : "false",
                  g_net.isClockSynced() ? "NTP" : "UNKNOWN",
                  g_latestSnap.sourceStr,
                  g_latestSnap.soilRawAdc,
                  g_latestSnap.soilVoltageMv,
                  g_latestSnap.soilMoistureIndex,
                  g_latestSnap.tankOk ? "true" : "false",
                  g_pump.getModeStr(),
                  g_pump.getStateStr(),
                  g_pump.isPumpOutputOn() ? "true" : "false",
                  (unsigned long)g_pump.getCyclePumpedMs(),
                  flagsBuf);

    // 3. Đẩy vào MQTT (nếu đang Online) hoặc lưu vào Bộ đệm Offline 120 mẫu (nếu đang Offline)
    g_net.enqueueOrPublishTelemetry(g_telemetrySeq, g_latestSnap);
}

// ============================================================================
// 4. BẢNG HƯỚNG DẪN & XỬ LÝ LỆNH QUA SERIAL MONITOR
// ============================================================================
void printHelpMenu() {
    const IrrigationConfig& cfg = g_pump.getConfig();
    Serial.println("\n================================================================================");
    Serial.printf(" SMART GARDENING - FULL FIRMWARE (%s)\n", BOARD_NAME_STR);
    Serial.printf(" device_id: %s | boot_id: %lu | Mode: %s | State: %s\n",
                  DEVICE_ID, (unsigned long)g_bootId, g_pump.getModeStr(), g_pump.getStateStr());
    Serial.printf(" Wi-Fi SSID: '%s' (%s) | MQTT Broker: %s:%u (%s) | Buffer: %u/%u mau\n",
                  g_net.getWifiSsid().c_str(),
                  g_net.isWifiConnected() ? WiFi.localIP().toString().c_str() : "DISCONNECTED",
                  g_net.getBrokerHost().c_str(),
                  g_net.getBrokerPort(),
                  g_net.isMqttConnected() ? "ONLINE" : "OFFLINE",
                  (unsigned int)g_offlineBuffer.count(),
                  (unsigned int)g_offlineBuffer.capacity());
    Serial.printf(" Cau hinh AUTO: Bat < %.0f%% | Dung >= %.0f%% | Bom %lus | Ngam %lus | Toi da %lus/chu ky\n",
                  cfg.startThreshold, cfg.stopThreshold,
                  (unsigned long)(cfg.pulseMs / 1000),
                  (unsigned long)(cfg.soakMs / 1000),
                  (unsigned long)(cfg.maxCyclePumpMs / 1000));
    Serial.println("--------------------------------------------------------------------------------");
    Serial.println(" [1] CAU HINH WI-FI & MQTT BROKER (Luu vao Flash NVS - Khong can nap lai code!):");
    Serial.println("   WIFISSID <Ten_WiFi_2.4GHz>  (Vi du: WIFISSID MyHome2.4G)");
    Serial.println("   WIFIPASS <Mat_Khau_WiFi>    (Vi du: WIFIPASS 12345678)");
    Serial.println("   BROKER <IP_May_Tinh>        (Mosquitto LAN, port 1883)");
    Serial.println("   NETOFF                      (Gia lap mat Wi-Fi de test bo dem Offline N2)");
    Serial.println("   NETON                       (Khoi phuc Wi-Fi de xem gui bu du lieu N2)");
    Serial.println("   NETINFO                     (Xem SSID, Broker IP & trang thai Wi-Fi/MQTT)");
    Serial.println("   SCAN                        (Quet cac mang Wi-Fi 2.4GHz ESP32 nhin thay)");
    Serial.println("--------------------------------------------------------------------------------");
    Serial.println(" [2] DIEU KHIEN CHE DO & MAY BOM (Hoac dieu khien truc tiep tren Web Dashboard!):");
    Serial.println("   [S] : EMERGENCY STOP (Cat bom tuc thi & chuyen ve DISABLED)");
    Serial.println("   [0] : Chuyen sang DISABLED | [A] : Chuyen sang AUTO | [M] : Chuyen sang MANUAL");
    Serial.println("   [P] : Bat bom thu cong 5s  | [T] : Test N4 (Bom 15s -> Tu cat cung o 10.0s)");
    Serial.println("   [K] : Chuyen nhanh thoi gian cho tham (Soak) giua 10s (Demo) va 60s (Chuan)");
    Serial.println("--------------------------------------------------------------------------------");
    Serial.println(" [3] GIA LAP CAM BIEN TREN BO MACH TRAN & HIEU CHUAN:");
    Serial.println("   [1] : Gia lap DAT KHO (25%) + Binh OK   | [2] : Gia lap DAT AM (60%) + Binh OK");
    Serial.println("   [3] : Gia lap BINH CAN NUOC (LOW_WATER) | [4] : Gia lap LOI CAM BIEN DAT");
    Serial.println("   [R] : Quay ve doc CAM BIEN PHAN CUNG THAT (source = REAL)");
    Serial.println("   [D] : Luu mV hien tai lam moc DAT KHO   | [W] : Luu mV hien tai lam moc DAT UOT");
    Serial.println("   [H] : In lai bang huong dan nay");
    Serial.println("================================================================================\n");
}

void processSerialLine(String line) {
    line.trim();
    if (line.length() == 0) return;

    // 1. Hỗ trợ lệnh nhiều ký tự để cài đặt Wi-Fi / Broker / Test mất mạng N2
    if (line.startsWith("SETWIFI ") || line.startsWith("setwifi ")) {
        String rest = line.substring(8);
        rest.trim();
        int spaceIdx = rest.indexOf(' ');
        if (spaceIdx > 0) {
            String ssid = rest.substring(0, spaceIdx);
            String pass = rest.substring(spaceIdx + 1);
            ssid.trim(); pass.trim();
            g_net.setWifiCredentials(ssid, pass);
            return;
        }
    }
    if (line.startsWith("WIFISSID ") || line.startsWith("wifissid ")) {
        String ssid = line.substring(9);
        ssid.trim();
        g_net.setWifiCredentials(ssid, g_nvs.getString("wifi_pass", DEFAULT_WIFI_PASS));
        return;
    }
    if (line.startsWith("WIFIPASS ") || line.startsWith("wifipass ")) {
        String pass = line.substring(9);
        pass.trim();
        g_net.setWifiCredentials(g_net.getWifiSsid(), pass);
        return;
    }
    if (line.startsWith("BROKER ") || line.startsWith("broker ")) {
        String host = line.substring(7);
        host.trim();
        g_net.setBrokerEndpoint(host, 1883);
        return;
    }
    if (line.equalsIgnoreCase("NETOFF")) {
        g_net.setSimulatedNetworkOutage(true);
        return;
    }
    if (line.equalsIgnoreCase("NETON")) {
        g_net.setSimulatedNetworkOutage(false);
        return;
    }
    if (line.equalsIgnoreCase("NETINFO")) {
        g_net.printNetworkDiagnostics();
        return;
    }
    if (line.equalsIgnoreCase("SCAN")) {
        esp_task_wdt_reset();
        g_net.scanWifiNetworks();
        esp_task_wdt_reset();
        return;
    }
    if (line.equalsIgnoreCase("CALIBRESET")) {
        g_sensors.resetCalibrationDefaults();
        g_latestSnap = g_sensors.readAll();
        Serial.printf("\n[CALIB-OK] Da khoi phuc moc mac dinh KHO=%u mV, UOT=%u mV.\n",
                      g_sensors.getCalibDryMv(), g_sensors.getCalibWetMv());
        emitTelemetryAndEnqueue("CALIB_RESET");
        return;
    }
    if (line.startsWith("CALIB ") || line.startsWith("calib ")) {
        String rest = line.substring(6);
        rest.trim();
        int sp = rest.indexOf(' ');
        if (sp > 0) {
            uint16_t dryMv = (uint16_t)rest.substring(0, sp).toInt();
            uint16_t wetMv = (uint16_t)rest.substring(sp + 1).toInt();
            const char* err = "";
            if (g_sensors.setCalibrationMv(dryMv, wetMv, err)) {
                g_latestSnap = g_sensors.readAll();
                Serial.printf("\n[CALIB-OK] Da luu moc KHO=%u mV, UOT=%u mV vao NVS.\n", dryMv, wetMv);
                emitTelemetryAndEnqueue("CALIB_CUSTOM");
            } else {
                Serial.printf("\n[CALIB-ERR] %s\n", err);
            }
            return;
        }
    }

    // 2. Xử lý các phím lệnh 1 ký tự
    char ch = toupper(line.charAt(0));
    const char* resMsg = "";

    switch (ch) {
        case 'H':
        case '?':
            printHelpMenu();
            break;

        case 'S':
            g_pump.emergencyStop("SERIAL_USER_STOP");
            Serial.println("\n[ACK:COMPLETED] Lenh STOP khan cap da thuc thi -> Mode = DISABLED, Pump = OFF.");
            break;

        case '0':
            g_pump.setMode(MODE_DISABLED, resMsg);
            Serial.printf("\n[ACK:COMPLETED] Chuyen che do -> DISABLED (%s)\n", resMsg);
            break;

        case 'A':
            g_pump.setMode(MODE_AUTO, resMsg);
            Serial.printf("\n[ACK:COMPLETED] Chuyen che do -> AUTO (%s)\n", resMsg);
            break;

        case 'M':
            g_pump.setMode(MODE_MANUAL, resMsg);
            Serial.printf("\n[ACK:COMPLETED] Chuyen che do -> MANUAL (%s). Go 'P' de bat bom 5s.\n", resMsg);
            break;

        case 'P':
            if (g_pump.startManualPump(5000, resMsg)) {
                Serial.printf("\n[ACK:ACCEPTED] Da bat may bom thu cong 5000 ms (%s)\n", resMsg);
            } else {
                Serial.printf("\n[ACK:REJECTED] Tu choi bat bom thu cong! Ly do: %s\n", resMsg);
            }
            break;

        case 'T':
            if (g_pump.getMode() != MODE_MANUAL) {
                g_pump.setMode(MODE_MANUAL, resMsg);
                Serial.println("[INFO] Tu dong chuyen sang che do MANUAL de test N4...");
            }
            if (g_pump.startManualPump(15000, resMsg)) {
                Serial.println("[TEST-N4] Yeu cau bom 15,000 ms -> Quan sat timer phan cung tu cat o 10,000 ms!");
            } else {
                Serial.printf("[ACK:REJECTED] Khong the bat bom test N4! Ly do: %s (Go '1' de gia lap binh day nuoc)\n", resMsg);
            }
            break;

        case 'K': {
            uint32_t currentSoak = g_pump.getConfig().soakMs;
            uint32_t newSoak     = (currentSoak == 60000) ? 10000 : 60000;
            g_pump.setSoakTimeMs(newSoak);
            Serial.printf("\n[CONFIG] Da doi thoi gian cho tham (soak_ms) thanh: %lu giay.\n",
                          (unsigned long)(newSoak / 1000));
            break;
        }

        case '1':
            g_sensors.setSimulatedSoilFault(false);
            g_sensors.setSimulatedTankOk(true);
            g_sensors.setSimulatedSoilMoisture(25.0f);
            g_latestSnap = g_sensors.readAll();
            Serial.println("\n[SIMULATED] >>> Kich ban 1: DAT KHO (25.0%) + BINH DU NUOC (OK). <<<");
            emitTelemetryAndEnqueue("SIM_DRY_SOIL");
            break;

        case '2':
            g_sensors.setSimulatedSoilFault(false);
            g_sensors.setSimulatedTankOk(true);
            g_sensors.setSimulatedSoilMoisture(60.0f);
            g_latestSnap = g_sensors.readAll();
            Serial.println("\n[SIMULATED] >>> Kich ban 2: DAT DA AM (60.0% >= 55%) + BINH DU NUOC (OK). <<<");
            emitTelemetryAndEnqueue("SIM_WET_SOIL");
            break;

        case '3':
            g_sensors.setSimulatedTankOk(false);
            g_latestSnap = g_sensors.readAll();
            Serial.println("\n[SIMULATED] >>> Kich ban 3: BINH CAN NUOC (tank_ok = false)! <<<");
            break;

        case '4':
            g_sensors.setSimulatedSoilFault(true);
            g_latestSnap = g_sensors.readAll();
            Serial.println("\n[SIMULATED] >>> Kich ban 4: DUT DAY CAM BIEN DAT (SOIL_SENSOR_ERROR)! <<<");
            break;

        case 'R':
            g_sensors.setSimulatedMode(false);
            g_latestSnap = g_sensors.readAll();
            Serial.println("\n[REAL-MODE] >>> Da chuyen ve doc CAM BIEN PHAN CUNG THAT (source = REAL). <<<");
            emitTelemetryAndEnqueue("SWITCH_TO_REAL_SENSORS");
            break;

        case 'D': {
            uint16_t savedMv = 0;
            const char* err  = "";
            if (g_sensors.calibrateDryCurrent(savedMv, err)) {
                g_latestSnap = g_sensors.readAll();
                Serial.printf("\n[CALIB-OK] Da luu moc DAT KHO (0%%) = %u mV vao NVS.\n", savedMv);
                emitTelemetryAndEnqueue("CALIB_DRY");
            } else {
                Serial.printf("\n[CALIB-ERR] Khong the luu moc KHO (%u mV): %s\n", savedMv, err);
            }
            break;
        }

        case 'W': {
            uint16_t savedMv = 0;
            const char* err  = "";
            if (g_sensors.calibrateWetCurrent(savedMv, err)) {
                g_latestSnap = g_sensors.readAll();
                Serial.printf("\n[CALIB-OK] Da luu moc DAT UOT (100%%) = %u mV vao NVS.\n", savedMv);
                emitTelemetryAndEnqueue("CALIB_WET");
            } else {
                Serial.printf("\n[CALIB-ERR] Khong the luu moc UOT (%u mV): %s\n", savedMv, err);
            }
            break;
        }

        default:
            Serial.printf("[WARN] Lenh '%s' khong hop le. Go 'H' de xem bang dieu khien.\n", line.c_str());
            break;
    }
}

void pollSerialNonBlocking() {
    static String rxLine = "";
    while (Serial.available() > 0) {
        char c = (char)Serial.read();
        if (c == '\n' || c == '\r') {
            if (rxLine.length() > 0) {
                processSerialLine(rxLine);
                rxLine = "";
            }
        } else if (rxLine.length() < 256) {
            rxLine += c;
        }
    }
}

// ============================================================================
// 5. SETUP & VÒNG LẶP THỜI GIAN THỰC (REAL-TIME CONTROL LOOP)
// ============================================================================
void setup() {
    // 1. Khóa an toàn chân MOSFET máy bơm về LOW ngay dòng đầu tiên (Yêu cầu N4)
    initHardwarePinsSafe();

    Serial.begin(115200);
    uint32_t waitStart = millis();
    while (!Serial && (millis() - waitStart < 2000)) {
        delay(10);
    }

    // 2. Mở NVS và tăng boot_id cho phiên khởi động mới (Yêu cầu F2)
    g_nvs.begin("smart_garden", false);
    g_bootId = g_nvs.getUInt("boot_id", 0) + 1;
    g_nvs.putUInt("boot_id", g_bootId);

    // 3. Khởi tạo SensorManager, PumpController, OfflineBuffer và NetworkMqttManager
    g_offlineBuffer.clear();
    g_sensors.begin(&g_nvs);
    g_pump.begin(&g_nvs, &g_sensors);
    g_net.begin(DEVICE_ID, g_bootId, &g_nvs, &g_pump, &g_offlineBuffer, &g_sensors);

    // 4. Đọc mẫu cảm biến đầu tiên
    g_latestSnap       = g_sensors.readAll();
    g_lastSensorPollMs = millis();
    g_lastTelemetryMs  = millis();

    // 5. Bật Task Watchdog Timer giám sát vòng lặp điều khiển
    initWatchdogSafe();

    printHelpMenu();
    emitTelemetryAndEnqueue("BOOT_INITIAL");
}

void loop() {
    // 1. Reset Watchdog mỗi vòng lặp
    esp_task_wdt_reset();

    // 2. Đọc lệnh từ Serial Monitor (không chặn)
    pollSerialNonBlocking();

    // 3. Cập nhật kết nối Wi-Fi, NTP, MQTT Command/ACK và Gửi bù dữ liệu Offline
    g_net.update();

    // 4. Đọc cảm biến định kỳ mỗi 2 giây
    uint32_t now = millis();
    if (now - g_lastSensorPollMs >= SENSOR_POLL_INTERVAL_MS) {
        g_lastSensorPollMs = now;
        g_latestSnap       = g_sensors.readAll();
    }

    // 5. Cập nhật máy trạng thái điều khiển bơm & khóa an toàn liên tục mỗi vòng lặp (< 2ms)
    g_pump.update(g_latestSnap);

    // 6. Nếu có sự kiện đổi trạng thái quan trọng (bật/tắt bơm, đổi chế độ, cảnh báo) -> Phát bản tin ngay!
    const char* eventName = nullptr;
    if (g_pump.consumeStateChangedEvent(eventName)) {
        g_lastTelemetryMs = millis();
        emitTelemetryAndEnqueue(eventName);
    }

    // 7. Phát bản tin Telemetry định kỳ mỗi 5 giây
    now = millis();
    if (now - g_lastTelemetryMs >= TELEMETRY_PUB_INTERVAL_MS) {
        g_lastTelemetryMs = now;
        emitTelemetryAndEnqueue("PERIODIC_5S");
    }
}
