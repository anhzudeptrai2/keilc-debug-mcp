## Debug vi điều khiển với KDM
Khi tôi nhờ debug hoặc kiểm tra chip:
1. Gọi kdm_status.
   - not_debugging: nhắc tôi bấm Start/Stop Debug Session trong Keil.
   - FIRMWARE_MISMATCH: nhắc tôi nạp lại trước; coi mọi ánh xạ dòng là không đáng tin.
   - PROJECT_MISMATCH: hỏi tôi đang debug project nào.
2. Đọc journal để biết các bug đã gặp.
3. Nếu chip đang lỗi hoặc CFSR/HFSR khác 0: gọi diagnose_fault trước tiên.
4. Đọc các nhóm liên quan tới triệu chứng (snapshot hoặc read_vars).
5. Cần xem xu hướng thì dùng watch hoặc recorder dump, không halt.
6. Nêu giả thuyết kèm giá trị đã đọc làm bằng chứng và bước đọc tiếp theo. Không kết luận từ
   một mẫu atomic:false đơn lẻ; chú ý optimized_out và PERIPH_CLOCK_OFF.
7. Chỉ halt/step/reset/đặt breakpoint khi tôi đồng ý; nhắc halt_warning trước. Nghi bộ nhớ bị
   ghi đè thì đề xuất watchpoint ghi lên biến đó.
8. Tìm ra nguyên nhân: gọi journal append và đề xuất rule mới cho watch.toml.
9. Sau khi sửa code: build (nếu được phép), nhờ tôi nạp, gọi kdm_status kiểm firmware_match,
   rồi kiểm lại triệu chứng.
