/**
 * @file wokwi_simulation.ino
 * @brief Code mô phỏng hoàn chỉnh cho dự án Smart Gardening trên Wokwi
 *        Bo mạch: Seeed Studio XIAO ESP32-C3
 *
 * Sơ đồ chân mô phỏng:
 * - Chân D1 (GPIO3)  : Chiết áp (Potentiometer) giả lập Cảm biến độ ẩm đất (0..100%)
 * - Chân D2 (GPIO4)  : Công tắc gạt (Slide Switch) giả lập Phao nước (Gạt trái = OK, Gạt phải = Cạn)
 * - Chân D10 (GPIO10): Đèn LED xanh lá giả lập Máy bơm nước 12V (Sáng = Bơm ON, Tắt = Bơm OFF)
 */

#include <Arduino.h>

// ============================================================================
// 1. ĐỊNH NGHĨA CHÂN PHẦN CỨNG
// ============================================================================
constexpr uint8_t PIN_SOIL_ADC     = 3;   // D1 / GPIO3
constexpr uint8_t PIN_FLOAT_SW     = 4;   // D2 / GPIO4 (INPUT_PULLUP)
constexpr uint8_t PIN_PUMP_MOSFET  = 10;  // D10 / GPIO10 (Kích bơm)

// Thông số logic AUTO
constexpr float    AUTO_START_THRESHOLD = 35.0f; // < 35% thì bắt đầu bơm
constexpr float    AUTO_STOP_THRESHOLD  = 55.0f; // >= 55% thì dừng chu kỳ
constexpr uint32_t AUTO_PULSE_MS        = 5000;  // Bơm 5 giây mỗi đợt
constexpr uint32_t AUTO_SOAK_MS         = 10000; // Chờ thấm 10 giây (để demo nhanh trên Wokwi)
constexpr uint32_t MAX_CYCLE_PUMP_MS    = 20000; // Tối đa 20 giây mỗi chu kỳ
constexpr uint32_t MAX_CONTINUOUS_MS    = 10000; // Giới hạn cứng 10 giây (N4)

// Trạng thái vận hành
enum Mode { MODE_DISABLED, MODE_AUTO, MODE_MANUAL };
enum State { STATE_IDLE, STATE_PUMPING, STATE_SOAKING, STATE_CYCLE_LOCKOUT, STATE_FAULT_LOCKOUT };

Mode     g_mode          = MODE_AUTO; // Mặc định để AUTO để bạn thấy nó tự bơm trên Wokwi
State    g_state         = STATE_IDLE;
bool     g_pumpOn        = false;
uint32_t g_pumpStartedAt = 0;
uint32_t g_soakStartedAt = 0;
uint32_t g_cyclePumpedMs = 0;
uint32_t g_lastPrintMs   = 0;
uint32_t g_seq           = 0;

// ============================================================================
// 2. HÀM ĐIỀU KHIỂN BƠM & AN TOÀN
// ============================================================================
bool isTankOk() {
    // Công tắc gạt: vị trí đóng xuống GND = Đủ nước (LOW)
    return (digitalRead(PIN_FLOAT_SW) == LOW);
}

void setPump(bool on, const char* reason) {
    if (on && !isTankOk()) {
        Serial.println("\n[REJECTED] Binh nuoc dang CAN -> Khoa may bom!");
        return;
    }
    g_pumpOn = on;
    digitalWrite(PIN_PUMP_MOSFET, on ? HIGH : LOW);
    if (on) {
        g_pumpStartedAt = millis();
        Serial.printf("\n>>> [PUMP ON] Bat may bom (%s) - Den LED xanh SANG! <<<\n", reason);
    } else {
        Serial.printf("\n>>> [PUMP OFF] Tat may bom (%s) - Den LED xanh TAT! <<<\n", reason);
    }
}

void emergencyStop() {
    setPump(false, "EMERGENCY_STOP");
    g_mode          = MODE_DISABLED;
    g_state         = STATE_IDLE;
    g_cyclePumpedMs = 0;
    Serial.println("\n[STOP] Da thuc thi STOP khan cap -> Chuyen ve che do DISABLED.");
}

// ============================================================================
// 3. ĐỌC CẢM BIẾN ĐỘ ẨM ĐẤT TỪ CHIẾT ÁP (POTENTIOMETER)
// ============================================================================
float readSoilMoisture() {
    uint32_t raw = analogRead(PIN_SOIL_ADC); // 0 .. 4095
    // Đảo thang đo: Vặn chiết áp về 0V = Đất ướt 100%, vặn về 3.3V = Đất khô 0%
    float pct = (4095.0f - (float)raw) * 100.0f / 4095.0f;
    if (pct < 0.0f)   pct = 0.0f;
    if (pct > 100.0f) pct = 100.0f;
    return pct;
}

// ============================================================================
// 4. SETUP
// ============================================================================
void setup() {
    // Khóa bơm ngay lập tức khi khởi động
    pinMode(PIN_PUMP_MOSFET, OUTPUT);
    digitalWrite(PIN_PUMP_MOSFET, LOW);

    pinMode(PIN_FLOAT_SW, INPUT_PULLUP);
    analogReadResolution(12);

    Serial.begin(115200);
    delay(500);

    Serial.println("\n==============================================================");
    Serial.println(" SMART GARDENING - WOKWI INTERACTIVE SIMULATION");
    Serial.println(" Bo mach: Seeed Studio XIAO ESP32-C3");
    Serial.println("==============================================================");
    Serial.println(" HUONG DAN TEST TREN MAN HINH WOKWI:");
    Serial.println(" 1. XOAY NUM CHIET AP (D1):");
    Serial.println("    - Xoay ve ben PHAI de gia lap DAT KHO (<35%) -> Bom tu chay!");
    Serial.println("    - Xoay ve ben TRAI de gia lap DAT AM (>55%) -> Bom tu ngat!");
    Serial.println(" 2. GAT CONG TAC PHAO (D2):");
    Serial.println("    - Gat sang phai (Ho mach/Can nuoc) -> Bom ngat lap tuc!");
    Serial.println(" 3. GO PHIM LENH TREN TERMINAL (Serial):");
    Serial.println("    [P] : Bat bom thu cong 2s  | [S] : DUNG KHAN CAP (STOP)");
    Serial.println("    [A] : Che do AUTO          | [M] : Che do MANUAL");
    Serial.println("==============================================================\n");
}

// ============================================================================
// 5. VÒNG LẶP CHÍNH (LOOP)
// ============================================================================
void loop() {
    uint32_t now = millis();
    float soilPct = readSoilMoisture();
    bool  tankOk  = isTankOk();

    // 1. Kiểm tra an toàn tức thì: Nếu bình cạn nước mà bơm đang bật -> CẮT NGAY!
    if (!tankOk && g_pumpOn) {
        setPump(false, "LOW_WATER_EMERGENCY");
        g_state = STATE_FAULT_LOCKOUT;
    }

    // 2. Bảo vệ cắt cứng 10 giây (N4): Bơm không bao giờ được chạy quá 10.0s liên tục
    if (g_pumpOn && (now - g_pumpStartedAt >= MAX_CONTINUOUS_MS)) {
        setPump(false, "N4_HARDWARE_CUTOFF_10S");
        g_state = STATE_FAULT_LOCKOUT;
        Serial.println("[N4-SAFETY] Da cat bom cuong buc vi chay cham moc 10.0 giay!");
    }

    // 3. Xử lý máy trạng thái tưới tự động (MODE_AUTO)
    if (g_mode == MODE_AUTO) {
        if (!tankOk) {
            g_state = STATE_FAULT_LOCKOUT;
        } else {
            switch (g_state) {
                case STATE_IDLE:
                    // Đất khô (< 35%) -> Bắt đầu bơm đợt 1 (5s)
                    if (soilPct < AUTO_START_THRESHOLD) {
                        g_cyclePumpedMs = 0;
                        setPump(true, "AUTO_START (Dat kho <35%)");
                        g_state = STATE_PUMPING;
                    }
                    break;

                case STATE_PUMPING:
                    // Bơm đủ 5 giây -> Chuyển sang chờ ngấm
                    if (now - g_pumpStartedAt >= AUTO_PULSE_MS) {
                        setPump(false, "AUTO_PULSE_DONE");
                        g_cyclePumpedMs += (now - g_pumpStartedAt);
                        g_soakStartedAt = now;
                        g_state = STATE_SOAKING;
                        Serial.printf("[AUTO] Da bom %lus/chu ky -> Dang cho nuoc ngam (%lus)...\n",
                                      (unsigned long)(g_cyclePumpedMs / 1000),
                                      (unsigned long)(AUTO_SOAK_MS / 1000));
                    }
                    break;

                case STATE_SOAKING:
                    // Chờ ngấm xong
                    if (now - g_soakStartedAt >= AUTO_SOAK_MS) {
                        if (soilPct >= AUTO_STOP_THRESHOLD) {
                            Serial.printf("[AUTO] Dat da du am (%.1f%% >= 55%%) -> HOAN TAT CHU KY TUOI!\n", soilPct);
                            g_cyclePumpedMs = 0;
                            g_state = STATE_IDLE;
                        } else if (g_cyclePumpedMs >= MAX_CYCLE_PUMP_MS) {
                            Serial.println("[AUTO-LOCKOUT] Da bom toi da 20s ma dat chua am -> Khoa de chong tran nuoc!");
                            g_state = STATE_CYCLE_LOCKOUT;
                        } else {
                            Serial.println("[AUTO] Dat van chua du am -> Bom tiep dot 5s...");
                            setPump(true, "AUTO_NEXT_PULSE");
                            g_state = STATE_PUMPING;
                        }
                    }
                    break;

                case STATE_CYCLE_LOCKOUT:
                case STATE_FAULT_LOCKOUT:
                    if (tankOk && soilPct >= AUTO_STOP_THRESHOLD) {
                        g_state = STATE_IDLE;
                    }
                    break;
            }
        }
    }

    // 4. Đọc phím lệnh từ Terminal
    if (Serial.available() > 0) {
        char ch = (char)toupper(Serial.read());
        if (ch == 'P') {
            g_mode = MODE_MANUAL;
            setPump(true, "MANUAL_COMMAND_2S");
            delay(2000);
            setPump(false, "MANUAL_PULSE_COMPLETED");
        } else if (ch == 'S') {
            emergencyStop();
        } else if (ch == 'A') {
            g_mode = MODE_AUTO;
            g_state = STATE_IDLE;
            Serial.println("[MODE] Da chuyen sang AUTO (Tu dong).");
        } else if (ch == 'M') {
            g_mode = MODE_MANUAL;
            setPump(false, "SWITCH_TO_MANUAL");
            Serial.println("[MODE] Da chuyen sang MANUAL (Go 'P' de bat bom).");
        }
    }

    // 5. In số liệu định kỳ mỗi 1.5 giây
    if (now - g_lastPrintMs >= 1500) {
        g_lastPrintMs = now;
        g_seq++;
        const char* modeStr = (g_mode == MODE_AUTO) ? "AUTO" : ((g_mode == MODE_MANUAL) ? "MANUAL" : "DISABLED");
        const char* stateStr = "IDLE";
        if (g_state == STATE_PUMPING) stateStr = "PUMPING";
        else if (g_state == STATE_SOAKING) stateStr = "SOAKING";
        else if (g_state == STATE_FAULT_LOCKOUT) stateStr = "FAULT_LOCKOUT";
        else if (g_state == STATE_CYCLE_LOCKOUT) stateStr = "CYCLE_LOCKOUT";

        Serial.printf("[#%03lu] Do am dat: %5.1f%% | Binh: %-5s | Mode: %-8s | State: %-13s | Bom: %s\n",
                      (unsigned long)g_seq,
                      soilPct,
                      tankOk ? "OK" : "EMPTY",
                      modeStr,
                      stateStr,
                      g_pumpOn ? "ON (LED SANG)" : "OFF");
    }
}
