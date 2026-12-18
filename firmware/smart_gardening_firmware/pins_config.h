/**
 * @file pins_config.h
 * @brief Cau hinh chan phan cung an toan cho du an Smart Gardening
 *        Ho tro chuyen doi an toan tu ESP32-WROOM-32 (De cuong) sang Seeed Studio XIAO ESP32-C3 (Thuc te).
 *        Dat cung thu muc voi smart_gardening_firmware.ino de mo truc tiep tren Arduino IDE.
 */

#ifndef SMART_GARDENING_PINS_CONFIG_H
#define SMART_GARDENING_PINS_CONFIG_H

#include <Arduino.h>

// ============================================================================
// 1. NHAN DIEN BO MACH MUC TIEU (TARGET BOARD DETECTION)
// ============================================================================
#if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(ARDUINO_XIAO_ESP32C3)
    #define BOARD_XIAO_ESP32C3      1
    #define BOARD_ESP32_WROOM32     0
    #define BOARD_NAME_STR          "Seeed Studio XIAO ESP32-C3"
#else
    #define BOARD_XIAO_ESP32C3      0
    #define BOARD_ESP32_WROOM32     1
    #define BOARD_NAME_STR          "ESP32-WROOM-32 (Legacy Proposal)"
#endif

// ============================================================================
// 2. DINH NGHIA SO DO CHAN (PIN MAPPING)
// ============================================================================
#if BOARD_XIAO_ESP32C3

    // [1] Cam bien do am dat dien dung: D1 (A1) -> GPIO3 (ADC1_CH3)
    //     Cap nguon VCC = 3.3V (KHONG cap 5V). Thuoc ADC1 nen khong xung dot voi Wi-Fi.
    constexpr uint8_t PIN_SOIL_MOISTURE_ADC = 3;   // D1 / A1 / GPIO3 (ADC1_CH3)

    // [2] Phao muc nuoc: D2 (A2) -> GPIO4 + GND (INPUT_PULLUP)
    //     LOW (0) = Phao dong (Du nuoc), HIGH (1) = Phao mo hoac dut day (Can nuoc -> Khoa bom)
    constexpr uint8_t PIN_WATER_FLOAT_SW    = 4;   // D2 / GPIO4

    // [3] Dieu khien MOSFET May bom 12V: D10 (MOSI) -> GPIO10
    //     Khong phai chan strapping, khong nhay xung khi reset. Bat buoc co tro 10kOhm xuong GND.
    constexpr uint8_t PIN_PUMP_MOSFET       = 10;  // D10 / GPIO10

    // Chot chan kiem tra an toan ngay luc bien dich (Compile-time safety guards)
    static_assert(PIN_PUMP_MOSFET != 2 && PIN_PUMP_MOSFET != 8 && PIN_PUMP_MOSFET != 9,
                  "CRITICAL SAFETY ERROR: PIN_PUMP_MOSFET must NOT be placed on ESP32-C3 strapping pins (GPIO2, GPIO8, GPIO9)!");
    static_assert(PIN_PUMP_MOSFET != 20 && PIN_PUMP_MOSFET != 21,
                  "CRITICAL SAFETY ERROR: PIN_PUMP_MOSFET must NOT be placed on UART0 pins (GPIO20, GPIO21) due to boot ROM pulses!");
    static_assert(PIN_SOIL_MOISTURE_ADC >= 0 && PIN_SOIL_MOISTURE_ADC <= 4,
                  "CRITICAL ADC ERROR: Soil sensor on ESP32-C3 must use ADC1 (GPIO0..GPIO4), NOT ADC2 (GPIO5)!");

#else // BOARD_ESP32_WROOM32 (So do cu trong de cuong)

    constexpr uint8_t PIN_SOIL_MOISTURE_ADC = 34;  // GPIO34 / ADC1_CH6
    constexpr uint8_t PIN_WATER_FLOAT_SW    = 27;  // GPIO27 + GND (INPUT_PULLUP)
    constexpr uint8_t PIN_PUMP_MOSFET       = 26;  // GPIO26

#endif

// ============================================================================
// 3. HANG SO LOGIC DIEU KHIEN & AN TOAN DIEN
// ============================================================================
constexpr uint8_t PUMP_GPIO_ON_LEVEL        = HIGH;
constexpr uint8_t PUMP_GPIO_OFF_LEVEL       = LOW;

constexpr uint8_t FLOAT_TANK_OK_LEVEL       = LOW;   // Phao dong xuong GND = Du nuoc
constexpr uint8_t FLOAT_TANK_EMPTY_LEVEL    = HIGH;  // Phao mo hoac dut day = Can nuoc

constexpr uint8_t  SOIL_ADC_BIT_WIDTH       = 12;    // 0 .. 4095
constexpr uint16_t SOIL_FAULT_MIN_MV        = 100;   // < 100mV: Chap day tin hieu xuong GND
constexpr uint16_t SOIL_FAULT_MAX_MV        = 3100;  // > 3100mV: Dut day GND hoac treo ap
constexpr uint16_t SOIL_DEFAULT_DRY_MV      = 2450;  // Gia tri mac dinh khi dat kho (0%)
constexpr uint16_t SOIL_DEFAULT_WET_MV      = 1250;  // Gia tri mac dinh khi dat uot (100%)

// ============================================================================
// 4. HAM KHOI TAO PHAN CUNG AN TOAN (GOI DONG DAU TIEN TRONG setup())
// ============================================================================
inline void initHardwarePinsSafe() {
    digitalWrite(PIN_PUMP_MOSFET, PUMP_GPIO_OFF_LEVEL);
    pinMode(PIN_PUMP_MOSFET, OUTPUT);
    digitalWrite(PIN_PUMP_MOSFET, PUMP_GPIO_OFF_LEVEL);

    pinMode(PIN_WATER_FLOAT_SW, INPUT_PULLUP);

    analogReadResolution(SOIL_ADC_BIT_WIDTH);
    analogSetPinAttenuation(PIN_SOIL_MOISTURE_ADC, ADC_11db);
}

#endif // SMART_GARDENING_PINS_CONFIG_H
