# Gate: dùng thật KDM (bắt đầu 2026-12-04)

Mục đích: dùng KDM (Phase 0-3, chỉ đọc) trên dự án thật khoảng 2 tuần, rồi quyết định làm gì tiếp
theo bằng số liệu thay vì đoán. Chi tiết tiêu chí: `docs/PLAN.md`, mục "Gate".

## Tiêu chí đi tiếp

- [ ] Ít nhất 5 bug được ghi lại bên dưới.
- [ ] Ít nhất 3 lần KDM rút ngắn rõ thời gian debug.
- [ ] Không lần nào KDM làm Keil treo hoặc crash (ghi cả lần nghi ngờ).
- [ ] Sắp xếp lại thứ tự Phase 4-8 theo bảng "Tool còn thiếu" bên dưới.

## Client đã chạy thử

- Claude Code: `claude mcp add` ở user scope (xem README).
- **Devin Local (Devin Desktop), 2026-12-04**: `kdm_status` và `read_vars uwTick` chạy đúng (uwTick tăng 522842 -> 525335, atomic, `firmware_match` đúng). Cấu hình: `templates/devin_mcp_config.json` chép thành `.devin/mcp_config.local.json` trong thư mục dự án (đã đặt ở `<dự án>`). Devin có thể tự nhập server từ `~/.claude.json` (env rỗng, không `KDM_PROJECT`), nhưng khi có file `.devin` thì `devin mcp list` chỉ thấy một `kdm`, nguồn là file `.devin`. Đã khắc phục: đặt `<thư mục cha>\.devin\mcp_config.local.json` có `KDM_PROJECT=<dự án>`; xác nhận trong phiên Devin mới, `kdm_status` không kèm `project_dir` trả đúng `<dự án>` và `uwTick` đọc được (1509042, atomic). Server nhớ `project_dir` sau lần truyền tay đầu tiên nên phải thử bằng phiên mới. Trước khi có `KDM_PROJECT`, mở Devin ở thư mục cha (`<thư mục cha>`) thì `kdm_status` đầu tiên báo `CONFIG_ERROR` vì không thấy `.kdm`; truyền `project_dir="<dự án>"` (Devin tự làm) hoặc mở Devin ngay trong thư mục dự án. KDM tự bảo vệ bằng `safety.level` trong profile nên không phụ thuộc quyền của client.

## Chuẩn bị mỗi lần dùng

1. Build + Download project (`<dự án>`), bấm Start Debug (Ctrl+F5), Run (F5) hoặc dừng tuỳ bug.
2. Mở Claude Code trong thư mục project, nhờ nó gọi `kdm_status` đầu tiên.
3. Chip đang `FIRMWARE_MISMATCH` thì nạp lại trước; mọi dòng code không đáng tin lúc đó.

## Mẫu ghi một bug

Sao chép khối này cho mỗi bug. Viết ngay khi xong, đừng để cuối tuần mới nhớ lại.

```markdown
### Bug N: <tên ngắn> (<ngày>)

- Triệu chứng:
- Chip lúc đó: đang chạy / đã dừng; project; firmware_match đúng/sai
- Tool đã dùng (theo thứ tự):
- KDM đưa ra bằng chứng đúng không (đúng / đúng một phần / sai / không có): giải thích
- Nguyên nhân thật và cách tìm ra:
- Thời gian tìm ra nguyên nhân: ... phút. Ước lượng cách cũ (Watch, printf, breakpoint): ... phút
- KDM rút ngắn rõ thời gian: có / không / không biết
- Tool còn thiếu, hoặc tool dùng thấy khó:
- Lần nào Claude kết luận sai, và vì sao (dữ liệu atomic:false, optimized_out, mẫu đơn lẻ, ...):
- Keil có treo, chậm, hoặc giao diện giật không:
```

## Các bug đã ghi

(chưa có)

## Tool còn thiếu (gom từ các bug)

| Cần gì | Gặp ở bug | Phase liên quan |
|---|---|---|
| (vd: halt/step để xem biến cục bộ) | | Phase 4 |
| (vd: watchpoint ghi lên biến bị ghi đè) | | Phase 4 |
| (vd: recorder bắt lỗi chập chờn) | | Phase 5 |
| (vd: biến cục bộ, RTOS) | | Phase 8 / `GEN_SET_OPTIONS` |

## Giới hạn đã biết khi dùng (để khỏi tưởng là lỗi)

- Mỗi lời gọi UVSC mất khoảng 30 ms: `read_vars` nhiều biến nhỏ vẫn nhanh nhờ gộp khối; biến
  không ở SRAM cố định (con trỏ, biểu thức) đọc từng cái. `watch` đạt 20 Hz với biến SRAM.
- Ghi (`write_var`, `write_memory`, `test_step`, `estop`) đã có nhưng tắt mặc định: cần `safety.level = "write"`, `write_regions`, nên đặt `write_allow` và `estop` (xem `docs/PLAN.md` mục 5.3). Đã chạy trên board thật 2026-12-04 (ghi lúc chip chạy được, 30,5 ms/lần; kết quả 5 bước ở `docs/PLAN.md` Phase 4), chi tiết `docs/uvsc_api_notes.md` mục 18.
- Chưa có halt/run/step/reset/breakpoint: cần dừng chip thì bạn bấm Stop trong Keil, không
  bấm RST/Run trước khi nhờ KDM đọc (RST xoá dấu vết fault).
- Chưa đọc được biến cục bộ và biến `static` trong hàm; đọc được biến toàn cục, `static` cấp
  file, struct, mảng, con trỏ (qua DWARF của `.axf`).
- Call stack chỉ sâu tới nơi gọi trực tiếp khi uVision không tự bung (chưa có CFI).
- `Keil build` chỉ khi không debug; KDM chưa có tool build chạy thật.
