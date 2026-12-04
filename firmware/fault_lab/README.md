# Fault lab

Firmware cố ý gây lỗi để kiểm chứng KDM (PLAN.md mục 10.3).

**Chỉ chạy trên board trống, không nối motor, heater hay tải công suất.**

Trạng thái: build được bằng ARMCC 5 (độc lập và qua `fault_lab.uvprojx`, 0 lỗi 0 cảnh báo); `fault_lab.c` compile được cho Cortex-M4F và bằng ARMCLANG 6. **Đã chạy trên STM32F103C8 thật (2026-12-04)**: case 1-6, 8, 13 được KDM nhận đúng (xem PLAN, Phase 3); case 7 cần FPU nên không chạy trên Cortex-M3.

## Cách 0: project uVision (nạp và debug trên board STM32F103C8 + ST-Link)

**Cảnh báo: bước Download xoá firmware đang có trên chip.** Nạp lại firmware cũ sau khi xong (Build + Download project cũ).

1. Rút motor/nguồn công suất khỏi board.
2. Mở `fault_lab.uvprojx` trong uVision (chung thư mục cài Keil, ARM Compiler 5, DFP `STM32F1xx_DFP`).
3. Build (F7), rồi Debug (Ctrl+F5). Cấu hình đã đặt ST-Link, SWD, nạp Flash trước khi debug.
4. Bấm Run (F5). Cửa sổ Watch có sẵn `g_fault_case`, `g_loop_cnt`, `uwTick`... Gõ số case vào `g_fault_case`.
5. Dùng KDM từ Claude Code mở trong thư mục project fault lab (`kdm init` ở đây, hoặc dùng `tools\`).

`uv_build\` là thư mục build của uVision, không phải `build\` của Cách 1; hai thư mục tách nhau.

## Cách 1: build độc lập (STM32F103C8)

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Kết quả: `build\fault_lab.axf` và `build\fault_lab.hex`. Script không nạp chip.

## Cách 2: ghép vào project CubeMX/Keil

1. Thêm `fault_lab.c`, `fault_lab.h` vào project; build file này ở `-O0`.
2. Gọi `fault_lab_poll()` trong vòng `while (1)` của `main`.
3. Gọi `fault_lab_systick()` trong `SysTick_Handler`.
4. Nếu project đã có `EXTI0_IRQHandler`, bỏ một trong hai.
5. Dòng chip khác F1: đặt `FAULT_LAB_RCC_APB1ENR` và `FAULT_BAD_ADDRESS` cho đúng memory map.
6. Case 11 viết cho SysTick tần số cao (bản độc lập chạy 10 kHz).

## Chạy case

Trong cửa sổ Watch của Keil đặt `g_fault_case` = số case.

| Case | Cách gây | Kết quả mong đợi |
|---|---|---|
| 1 | Gọi con trỏ hàm NULL | INVSTATE, FORCED; LR chỉ về hàm gọi |
| 2 | Gọi hàm qua địa chỉ đã xoá bit 0 | INVSTATE |
| 3 | Đọc địa chỉ không ánh xạ | PRECISERR, BFAR đúng địa chỉ |
| 4 | Chia cho 0 (đã bật DIV_0_TRP) | DIVBYZERO, đúng dòng chia |
| 5 | `LDRD` không căn hàng (đo thật: `LDR` thường không bị bắt trên Cortex-M3 r2p0 dù đã bật UNALIGN_TRP) | UNALIGNED |
| 6 | Đệ quy vô hạn | STKERR hoặc SP dưới đáy stack |
| 7 | Dùng float khi CPACR tắt (chỉ M4F/M7; Cortex-M3 chỉ in thông báo) | NOCP |
| 8 | Vòng lặp vô hạn trong ISR | Không fault; `g_loop_cnt` đứng yên |
| 9 | Ghi tràn `g_canary.buf` | Luật `must_not_change` trên `g_canary.value`; watchpoint ghi dừng đúng dòng |
| 10 | Main bị chặn ~300 ms, lặp mỗi 20-40 s | Recorder bắt được, có lịch sử trước sự kiện |
| 11 | head/tail đổi liên tục | Luật `rx-buf-bound` không báo sai trong 10 phút |
| 12 | Sửa code, build lại, không nạp | `FIRMWARE_MISMATCH` |
| 13 | Tắt clock TIM2 (bản độc lập bật clock này lúc khởi động) rồi đọc `TIM2` | `PERIPH_CLOCK_OFF` |
