# TÀI LIỆU CHUYỂN ĐỔI SƠ ĐỒ CHÂN AN TOÀN: ESP32-WROOM-32 $\rightarrow$ SEEED STUDIO XIAO ESP32-C3

**Dự án:** Smart Gardening (Bài tập nhóm 05)  
**Phụ trách phần cứng & Firmware:** Phạm Quang Trung (`20235445`)  
**Mục đích:** Thay thế Bảng chân kết nối Mục IV (Trang 5 – [PhamQuangTrung.pdf](file:///c:/IOT/PhamQuangTrung.pdf)) từ ESP32-WROOM-32 sang **Seeed Studio XIAO ESP32-C3**, đảm bảo an toàn điện, không kẹt Bootloader, không nháy máy bơm khi khởi động lại (yêu cầu **N4**) và không bị xung đột ADC khi bật Wi-Fi.

---

## 1. Tại sao không thể giữ nguyên sơ đồ chân ESP32-WROOM-32 trên XIAO ESP32-C3?

Trong đề cương ban đầu (Mục IV, trang 5), nhóm thiết kế trên **ESP32-WROOM-32** (kiến trúc Xtensa 38/30 chân). Khi chuyển sang **Seeed Studio XIAO ESP32-C3** (kiến trúc RISC-V siêu nhỏ gọn, chỉ có 11 chân tín hiệu `D0`–`D10`), có **4 xung đột phần cứng nghiêm trọng** nếu không chuyển đổi đúng kỹ thuật:

1. **Chân không tồn tại vật lý:** Các chân `GPIO34`, `GPIO22`, `GPIO27`, `GPIO26` trong đề cương **hoàn toàn không tồn tại** trên vi điều khiển ESP32-C3.
2. **Bẫy chân Strapping (`D0/GPIO2`, `D8/GPIO8`, `D9/GPIO9`):**
   - Khi vừa cấp nguồn hoặc nhấn nút Reset, ROM của ESP32-C3 đọc mức logic trên `GPIO8`, `GPIO9` và `GPIO2` để quyết định chế độ chạy.
   - Nếu gắn **Phao nước** (kéo xuống `GND`) vào `D9 (GPIO9)` hoặc `D8 (GPIO8)`, mạch sẽ bị kẹt cứng ở chế độ *Download Boot* và **không thể khởi động chương trình** khi bình có nước!
3. **Bẫy xung UART lúc khởi động (`D6/GPIO21` - `TX`):**
   - Ngay khi cấp điện, ROM của ESP32-C3 tự động bắn chuỗi log khởi động ở tốc độ `115200 baud` ra chân `D6 (GPIO21)`. Nếu gắn chân điều khiển **MOSFET máy bơm** vào đây, máy bơm sẽ bị kích chạy giật cục trong ~200–500ms đầu tiên mỗi khi mất điện có lại (vi phạm nghiêm trọng yêu cầu an toàn **N4**).
4. **Bẫy lỗi phần cứng `ADC2` khi bật Wi-Fi (`D3/GPIO5`):**
   - Theo tài liệu *ESP32-C3 Errata* của Espressif, bộ chuyển đổi `ADC2` (`GPIO5` / chân `D3`) bị xung đột phần cứng với khối thu phát Wi-Fi (trả về lỗi hoặc giá trị rác khi Wi-Fi đang truyền). Do đó, cảm biến độ ẩm đất **bắt buộc phải cắm vào kênh `ADC1`** (`D1/GPIO3` hoặc `D2/GPIO4`).

---

## 2. Bảng quy hoạch toàn bộ 14 chân trên Seeed Studio XIAO ESP32-C3

Sơ đồ nhìn từ mặt trên bo mạch (cổng USB-C hướng lên trên):

```text
                    +--------- [ USB-C ] ---------+
   (Avoid/Strap) D0 | 1 (GPIO2)         14 (5V)   | 5V (VBUS)
   [SOIL ADC1]   D1 | 2 (GPIO3)         13 (GND)  | GND (Common Ground)
   [FLOAT SW]    D2 | 3 (GPIO4)         12 (3V3)  | 3V3 (Cap cho Sensors)
   (Unused / Free) D3 | 4 (GPIO5)         11 (GPIO10)| D10 [PUMP MOSFET GATE]
   (Unused / Free) D4 | 5 (GPIO6)         10 (GPIO9) | D9  (Avoid: BOOT Strap)
   (Unused / Free) D5 | 6 (GPIO7)          9 (GPIO8) | D8  (Avoid: SPI Strap)
   (UART0 TX)    D6 | 7 (GPIO21)         8 (GPIO20)| D7  (UART0 RX)
                    +-----------------------------+
```

### Bảng phân loại toàn bộ các chân trên XIAO ESP32-C3

| Ký hiệu trên vỏ XIAO | Mã GPIO trong Code | Chức năng phần cứng | Quyết định sử dụng trong Smart Gardening | Trạng thái an toàn |
|:---:|:---:|---|---|---|
| **`D0` / `A0`** | `GPIO2` | `ADC1_CH2` / **Strapping Pin** | **Dự phòng / Không dùng** (Tránh gắn tải kéo áp thấp lúc boot) | ⚠️ Hạn chế |
| **`D1` / `A1`** | **`GPIO3`** | `ADC1_CH3` | **Cảm biến độ ẩm đất (Analog `OUT`)** | ✅ **An toàn tuyệt đối** |
| **`D2` / `A2`** | **`GPIO4`** | `ADC1_CH4` / Digital GPIO | **Phao mực nước (`INPUT_PULLUP` nối với `GND`)** | ✅ **An toàn tuyệt đối** |
| **`D3` / `A3`** | `GPIO5` | Digital GPIO / `ADC2` | **Dự phòng / Không dùng** *(Tránh dùng `ADC2` khi bật Wi-Fi)* | ✅ **Dự phòng** |
| **`D4` / `SDA`** | `GPIO6` | Digital GPIO / `I2C SDA` | **Dự phòng / Không dùng** | ✅ **Dự phòng** |
| **`D5` / `SCL`** | `GPIO7` | Digital GPIO / `I2C SCL` | **Dự phòng / Không dùng** | ✅ **Dự phòng** |
| **`D6` / `TX`** | `GPIO21` | `UART0 TX` (Phát xung khi boot) | **Cấm gắn MOSFET/Relay** (Dành riêng cho Debug UART) | ⛔ **Cấm dùng cho tải** |
| **`D7` / `RX`** | `GPIO20` | `UART0 RX` | **Dự phòng** (Dành riêng cho Debug UART) | ⚠️ Dự phòng |
| **`D8` / `SCK`** | `GPIO8` | **Strapping Pin** (Cần mức `HIGH` khi boot) | **Cấm gắn MOSFET hoặc trở kéo xuống `GND`** | ⛔ **Cấm dùng** |
| **`D9` / `MISO`** | `GPIO9` | **Strapping Pin (`BOOT` mode)** | **Cấm gắn Phao nước hoặc nút nhấn kéo xuống `GND`** | ⛔ **Cấm dùng** |
| **`D10` / `MOSI`** | **`GPIO10`** | Digital GPIO (High-Z sạch khi boot) | **Điều khiển `MOSFET` máy bơm DC 12V** | ✅ **An toàn tuyệt đối** |

---

## 3. Bảng chân kết nối cập nhật (Dùng để thay thế trực tiếp Mục IV – Trang 5 Đề cương)

| Thành phần | Chân cũ (WROOM-32) | Chân mới chuẩn trên **XIAO ESP32-C3** | Ghi chú đấu nối và an toàn điện bắt buộc |
|---|---|---|---|
| **Cảm biến đất điện dung** *(Capacitive Soil Sensor)* | `GPIO34 / ADC1` | **`D1` (`GPIO3` / `ADC1_CH3`)** | - Cấp nguồn **`VCC = 3.3V`** từ chân `3V3` của XIAO (không cấp `5V` để điện áp `OUT` không vượt ngưỡng đo an toàn của ADC ESP32-C3).<br>- Cấu hình suy giảm `ADC_11db`, đọc bằng `analogReadMilliVolts(3)` và hiệu chuẩn khô/ướt theo giá thể thật.<br>- Thuộc `ADC1` nên không bị nhiễu/lỗi khi bật Wi-Fi. |
| **Phao bình nước** *(Water Float Switch)* | `GPIO27 + GND` | **`D2` (`GPIO4`) + `GND`** | - Một dây của phao nối vào **`D2` (`GPIO4`)**, dây còn lại nối vào **`GND`**.<br>- Bật điện trở kéo lên nội `pinMode(4, INPUT_PULLUP)`.<br>- **Logic Fail-safe:** Khi bình đủ nước phao đóng (`LOW`); khi bình cạn **hoặc đứt/tuột dây phao** chân đọc mức `HIGH` $\rightarrow$ khóa máy bơm ngay lập tức. |
| **MOSFET và bơm DC 12V** | `GPIO26` | **`D10` (`GPIO10`)** | - Chân **`D10` (`GPIO10`)** chỉ xuất tín hiệu điều khiển Gate (`3.3V`), không bị nháy xung lúc khởi động.<br>- **Bắt buộc:** Mắc điện trở kéo xuống **`10 kΩ`** từ chân `D10` xuống `GND` để giữ MOSFET khóa (`OFF`) tuyệt đối trong lúc chip đang Reset.<br>- Nguồn `12V` cấp riêng cho bơm, **nối chung `GND`** giữa nguồn `12V` và chân `GND` của XIAO.<br>- Có diode dập xung ngược (`1N4007` hoặc `SS34`) mắc song song ngược chiều hai cực máy bơm. |

---

## 4. Sơ đồ nguyên lý đấu nối an toàn (Electrical Wiring Diagram)

```mermaid
flowchart LR
    subgraph Power["Khối Nguồn Độc Lập"]
        USB["Nguồn USB-C 5V\n(Cấp cho XIAO)"]
        PSU12["Nguồn Adapter 12V DC\n(Cấp riêng cho Máy bơm)"]
        GND_BUS["Thanh GND Chung (Common Ground)"]
    end

    subgraph XIAO["Seeed Studio XIAO ESP32-C3"]
        P_3V3["Chân 3V3 (3.3V Out)"]
        P_GND["Chân GND"]
        P_D1["Chân D1 (GPIO3 - ADC1_CH3)"]
        P_D2["Chân D2 (GPIO4 - INPUT_PULLUP)"]
        P_D10["Chân D10 (GPIO10 - Output)"]
    end

    subgraph Sensors["Khối Cảm Biến (3.3V Logic)"]
        SOIL["Cảm biến đất điện dung\n(VCC=3.3V, GND, OUT)"]
        FLOAT["Công tắc Phao nước\n(Đóng khi đủ nước)"]
    end

    subgraph Actuator["Khối Công Suất & Bảo Vệ Tải Cảm"]
        R_PD["Điện trở Pull-down 10 kΩ\n(Nối D10 xuống GND)"]
        MOS["Module MOSFET Logic-Level\n(Gate 3.3V, IRLZ44N / AOD4184)"]
        DIODE["Diode dập xung 1N4007 / SS34\n(Cathode vào +12V, Anode vào Drain)"]
        PUMP["Máy bơm nước 12V DC"]
    end

    USB --> XIAO
    P_GND --- GND_BUS
    PSU12 -- "Cực âm (-)" --- GND_BUS

    P_3V3 --> SOIL

    SOIL -- "Analog OUT (1.2V..2.6V)" --> P_D1
    FLOAT -- "1 dây vào D2, 1 dây vào GND" --> P_D2
    FLOAT --- GND_BUS

    P_D10 --> MOS
    P_D10 --- R_PD
    R_PD --- GND_BUS

    PSU12 -- "Cực dương (+12V)" --> PUMP
    PSU12 -- "Cathode (Vạch trắng)" --> DIODE
    PUMP -- "Cực âm bơm" --> MOS
    DIODE -- "Anode" --> MOS
    MOS -- "Source" --- GND_BUS
```

---

## 5. Quy trình 4 bước kiểm tra an toàn trước khi cấp điện (Pre-Flight Hardware Checklist)

Trước khi cắm cáp USB-C hoặc bật nguồn 12V cho bơm, **Phạm Quang Trung** cần kiểm tra lần lượt 4 bước sau:

1. **Bước 1 – Kiểm tra chân nguồn cảm biến đất (`3.3V`):**
   - Đảm bảo dây `VCC` của cảm biến đất cắm vào chân **`3V3`** (chân số 12 bên phải của XIAO), **không** cắm vào chân `5V` (chân số 14).
2. **Bước 2 – Kiểm tra điện trở kéo xuống (`10 kΩ`) và chung `GND` của MOSFET:**
   - Rút nguồn, dùng thang đo thông mạch / điện trở trên đồng hồ vạn năng đo giữa chân **`D10` (`GPIO10`)** và **`GND`**: phải thấy điện trở $\approx 10\text{ k}\Omega$.
   - Đo thông mạch giữa cực âm (`-`) của nguồn 12V và chân `GND` của XIAO ESP32-C3: phải thông nhau ($0\text{ }\Omega$).
3. **Bước 3 – Kiểm tra chiều Diode dập xung ngược trên máy bơm:**
   - Đầu có **vạch trắng (Cathode)** của diode `1N4007` phải nối vào dây **`+12V`** của máy bơm; đầu không vạch (Anode) nối vào dây **`-`** của máy bơm (phía cực Drain của MOSFET). *(Lưu ý: Nếu lắp ngược chiều diode sẽ gây chập nguồn 12V ngay khi MOSFET mở!).*
4. **Bước 4 – Kiểm tra khởi động an toàn (Test chỉ tiêu N4):**
   - Bật nguồn `12V` của máy bơm trước khi cắm USB cho XIAO ESP32-C3 $\rightarrow$ Máy bơm phải **đứng im (`OFF`)**.
   - Cắm cáp USB-C vào XIAO ESP32-C3 và bấm nút Reset 3 lần $\rightarrow$ Máy bơm vẫn phải **đứng im tuyệt đối**, không được rung hay nháy chạy dù chỉ một khoảnh khắc.
