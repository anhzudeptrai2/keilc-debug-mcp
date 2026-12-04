# __NAME__

## Phần cứng
- MCU: __DEVICE__; tần số clock, nguồn clock (HSE/HSI + PLL): ?
- Probe và giao tiếp debug (SWD/JTAG): ?
- Bảng chân: Chân | Chức năng | Ghi chú
- Ngoại vi đang dùng và mục đích (vd TIM2 CH1: PWM motor)
- Thứ tự ưu tiên ngắt
- Tải nguy hiểm khi CPU dừng (motor, heater, công suất)
- Chế độ low-power có dùng không (STOP/STANDBY)

## Firmware
- Biến toàn cục quan trọng và ý nghĩa
- Biến tick dùng làm timebase (vd uwTick, 1 kHz)
- Máy trạng thái chính
- RTOS và danh sách task (nếu có)
- Mức tối ưu của target Debug (-O0/-O1/...)

## Debug với KDM
- Đầu phiên: gọi kdm_status, đọc journal
- Không halt/step/reset khi chưa hỏi người dùng
- Bug mới tìm ra: ghi journal + đề xuất rule cho watch.toml

## Lỗi đã biết
- ...
