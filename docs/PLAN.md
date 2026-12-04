# Plan v2: Keil Debug MCP (KDM) — chuẩn hoá debug MCU cùng AI

Phiên bản 2 · 2026-12-01 · Hieu
Bản trước (v1): bản PDF "Plan Keil Debug MCP (KDM) — chuẩn hoá debug MCU cùng AI" (không kèm trong repo)

## Thay đổi so với v1

1. **Điền sẵn môi trường thật** (mục 0): Keil nằm ở `X:\Keil_v5` (MDK 5.31). DLL có tên `UVSC.dll`/`UVSC64.dll`, không phải `UVSC_C.dll`. Máy **chưa có header UVSC**, nên việc đầu tiên của Phase 0 là lấy header.
2. **UVSC-first**: call stack, bung biến, PC → file:dòng, task RTOS, ITM/serial và build đều dùng hàm có sẵn của UVSC (mục 2.2). Phần tự giải mã DWARF dời sang Phase 8, làm cùng backend pyOCD/J-Link.
3. **MVP + cổng đánh giá**: Phase 0–3 cho ra bản tối thiểu, dùng thật 2 tuần, đánh giá xong mới làm tiếp (mục 9).
4. **Biểu thức an toàn**: mọi biểu thức phải qua `safe_expr` trước khi tới UVSC. Không bao giờ mở `DBG_EXEC_CMD` cho Claude (mục 7.2).
5. **Chặn đọc có tác dụng phụ theo tên thanh ghi**, không chỉ dựa vào `readAction` trong SVD. `force` cần mức control. Ngoại vi chưa bật clock được gắn cờ (mục 7.3).
6. **Độ tin cậy dữ liệu**: thêm cờ `atomic`, thời gian theo tick của chip, debounce cho luật, `firmware_match` so Flash với axf, báo `optimized_out`, low-power và lệch project (mục 5.5).
7. **Tính năng mới**: `call_stack`, watchpoint, flight recorder, `read_output` (ITM/serial/Event Recorder), `build`, `rtos_tasks`.
8. **Giới hạn output** (`max_elems`, `max_depth`, `max_bytes`) để không tràn context.
9. **Gộp tool**: từ 30 còn 25 tool nhưng làm được nhiều hơn. Tool vượt mức quyền không được liệt kê.
10. **Chip profile**: tách phần riêng của STM32 (DBGMCU, RCC) khỏi phần Cortex-M chung.
11. **Quyền riêng tư**: thêm mục 7.6 về dữ liệu gửi lên cloud.
12. **`breakpoint clear all` chỉ xoá breakpoint do KDM tạo**, không đụng breakpoint của bạn.
13. Fault lab thêm case cho recorder, debounce, firmware cũ và ngoại vi tắt clock.

---

## Trạng thái triển khai (2026-12-03)

**Phase 0 đã chạy trên uVision thật và đạt**, còn hai mục mở (`docs/uvsc_api_notes.md` mục 6b và 13). Probe nối được vào phiên debug đang mở (UVSOCK 2.29, cổng 4823), đọc biến, RAM, PC, call stack lúc chip chạy và lúc dừng, trên hai project thật (ST-Link). Đọc lúc chạy cho giá trị sống (`uwTick` tăng đúng 1 ms/ms). **Phase 1 (backend UVSC chỉ đọc) đã viết và chạy được trên uVision thật** (xem "Kết quả 2026-12-03" ở Phase 1): `kdm_status`, `read_vars`, `call_stack` qua service nối vào phiên debug thật, `firmware_match` đúng/sai đúng. Còn một mục "Xong khi" của Phase 1 chỉ đạt một phần: tắt/bật debug session thật 5 lần (đã nối/ngắt 5 lần liên tiếp ổn; đọc 1000 lần lúc chip chạy đã đạt). Header: gói Arm `apnt_198` **v1.0** (`X:\UVSOCK_SDK_v1.0`) có `UVSOCK.h` V2.29 và `UVSC64.dll` trùng từng byte với DLL của Keil 5.31 (gói v1.1 thiếu `UVSOCK.h`, không dùng). Theo yêu cầu "viết phần không cần header", mọi phần của Phase 1-7 không đụng UVSC đã được viết trước khi Phase 0 đạt "Xong khi" (lệch quy tắc làm tuần tự, đã được đồng ý).

- Ô `[x]`: đã làm xong phần mô tả. Ghi chú *chip giả* nghĩa là mới kiểm bằng backend giả.
- Phase 0 đạt "Xong khi" (còn hai mục mở, ghi ở notes). Phase 1 đạt phần lớn "Xong khi" (chi tiết ở Phase 1). Phase 2 đạt trừ một kiểm tay (phiên Claude Code thật); Phase 3 đạt đủ. **Chưa mục "Xong khi" nào của Phase 4-7 đạt**, vì cần chạy trên board thật qua Claude Code (Phase 4+ cần thêm backend điều khiển).
- Kiểm tra tự động: `pytest` (513 test, gồm server chạy thật qua stdio và backend UVSC với DLL giả).
- **Phase 3 đã chạy trên STM32F103C8 thật** (xem "Kết quả 2026-12-03" và bảng fault lab ở Phase 3): `watch` 60 s đạt 20,0 Hz; fault lab case 1-6, 8, 13 được nhận đúng loại và đúng dòng; Keil phản hồi bình thường trong lúc `watch` 60 s. **Phase 3 đạt "Xong khi"; bạn chọn Gate dùng thật trước, Phase 4 chưa bắt đầu.**
- Phase 8 (tuỳ chọn) chưa làm. **Gate bắt đầu 2026-12-04** (bạn chọn dùng thật trước khi sang Phase 4): ghi bug vào `docs/mvp_review.md`.

### Phát hiện từ header cần quyết định (plan v2 chưa tính)

1. `UVSC_GEN_SET_OPTIONS` đang ở danh sách "Không dùng" (mục 2.2) nhưng bắt buộc để dùng `ENUM_VARIABLES` và `ENUM_TASKS` (extended stack mode).
2. `UVSC_PRJ_BUILD` chỉ chạy khi không debug: tool `build` phải bắt người dùng dừng debug trước.
3. `PRJ_GET_OUTPUTNAME` và `PRJ_GET_CUR_TARGET` ghi "không debugging" trong header nhưng **gọi được lúc đang debug** trên 5.31 (đã kiểm): `PROJECT_MISMATCH` làm được qua UVSC.
4. `UVSC_DBG_ENUM_STACK` chỉ trả địa chỉ khung. Dừng ở hàm ngoài cùng (`main`) thì trả 0 khung; dừng trong hàm con thì trả cả chuỗi. `ADR_TOFILELINE` ở build -O3 không ánh xạ được khoảng 26% địa chỉ trong `main` (`UV_STATUS_NO_ADRMAP`) và hay trả tên hàm inline hoặc khối (`lexical_7`). **Đã duyệt 2026-12-03 và đã cài**: `call_stack` lấy tên hàm vật lý từ bảng symbol của `.axf` (`firmware_match` bảo đảm axf khớp), dùng `ADR_TOFILELINE` chỉ để thêm file:dòng khi nó trả được; thêm khung của PC khi `ENUM_STACK` trả 0 khung.
5. Đo trên uVision 5.31: **mỗi lời gọi UVSC tốn khoảng 30 ms** (cả `DBG_STATUS`, gọi thẳng DLL không qua Python vẫn vậy), tức tối đa khoảng 33 lời gọi/giây cho cả KDM. Hệ quả cho Phase 5: `watch` 20 Hz chỉ khả thi nếu mỗi mẫu chỉ **một** lời gọi (một `MEM_READ` liền khối cho cả nhóm biến, dịch bằng địa chỉ trong `.axf`), không phải một `CALC_EXPRESSION` cho mỗi biến. **Đã cài và đo (Phase 3)**: `MEM_READ` tốn đúng 30 ms với mọi kích thước tới 1024 byte (4096 byte = 4 lần = 122 ms), nên sampler gộp mọi biến SRAM trong vòng 1 KB (`MAX_GAP=512`, `MAX_BLOCK=1024`) vào một lần đọc; typedef/enum được nhận qua `backend.scalar_info` (DWARF). Backend đã giảm lời gọi bằng cache ngắn (trạng thái 0,25 s, địa chỉ lvalue 0,5 s, `sizeof` theo phiên debug, project 2 s). `kdm_status` đầy đủ mất khoảng 1,2 s (lúc ấm) đến 4,4 s (lần đầu).
6. `CALC_EXPRESSION` chỉ thấy biến `static` ở phạm vi file khi PC đang nằm trong file đó (vd `mc` trong `main.c` báo lỗi khi dừng trong `_fadd`), và không cho biết bố cục struct. **Đã duyệt 2026-12-03 và đã cài: dùng DWARF** (xem Phase 2): kiểu từ DWARF của `.axf`, địa chỉ từ bảng symbol (linker đã chốt), một lần `MEM_READ`; không cần `GEN_SET_OPTIONS`. Biến cục bộ và RTOS vẫn cần quyết định riêng (mục 1).

### Lệch và bổ sung so với plan

1. Thêm mã lỗi `CONFIG_ERROR`, `INVALID_ARGUMENT`.
2. Module ngoài cây mục 8: `service.py` (logic tool, để `server.py` chỉ khai báo), `errors.py`, `core/ctype.py`, `core/build_output.py`, `backends/uvsc/locate.py`. Phase 1 thêm `backends/uvsc/bindings.py`, `client.py`, `backend.py`; chưa có `events.py` vì callback async mới chỉ đếm và đặt cờ ngắt kết nối (chưa giải mã gói). `tools/uvsc_probe.py` đã có. Test dùng `tests/fake_uvsc.py` (DLL UVSC giả nói đúng giao thức ctypes).
3. `DebugBackend` thêm `address_of`: lấy địa chỉ mà không đọc, để chặn trước khi đọc.
4. Chặn đọc có tác dụng phụ áp cho **mọi** đường đọc (`read_memory`, biểu thức qua con trỏ, `watch`, luật, timebase, điều kiện breakpoint, stack khi SP hỏng), không chỉ `read_periph`. Thêm DHCSR, SysTick CTRL, FIFO USB; địa chỉ ngoại vi không có trong SVD cũng bị chặn.
5. `must_change`: nếu timebase gần như đứng (kẹt trong ISR ưu tiên cao hơn SysTick) thì tính theo giờ máy tính.
6. `build` trả cảnh báo biên dịch ở `build_warnings`, vì `warnings` dành cho cảnh báo KDM.
7. `watch` lưu chuỗi mẫu ở `logs/recorder/`.
8. `claude_settings.json` đặt `read_periph` ở chế độ hỏi, vì `force=true` là thao tác mức control.
9. Biến môi trường `KDM_FAKE_BACKEND` để chạy server với chip giả khi phát triển.
10. Venv tìm gói qua file `.pth` (không `pip install -e .`, để không tải thêm gói ngoài danh sách đã duyệt).
11. `kdm init` chỉ in gợi ý bật debug freeze, không hỏi tương tác.

---

## 0. Thông tin môi trường

> Đường dẫn trong mục này và các kết quả đo là của máy phát triển: `X:` là ổ cài Keil (uVision ở `X:\UV4`), `<dự án>` là project STM32F103C8 dùng để thử.

Đã dò trên máy ngày 2026-12-01 (chỉ đọc), cập nhật 2026-12-03 sau Phase 0. Bạn điền các ô "?".

| Mục | Giá trị | Ghi chú |
|---|---|---|
| Phiên bản Keil MDK | 5.31 (`UV4.exe` 5.31.0.0) | Đã kiểm |
| Thư mục cài Keil | `X:\` (`X:\UV4\UV4.exe`, `X:\ARM`, `X:\TOOLS.INI`) | Bản cũ `X:\Keil_v5` không còn dùng. KDM dò theo `UV4.exe` đang chạy, không dựa vào `TOOLS.INI` |
| Compiler | ARMCLANG 6.14, ARMCC 5.06 update 6 | DWARF khác nhau, chỉ quan trọng ở Phase 8 |
| uVision | `UV4.exe` 32-bit | |
| UVSC client | `X:\UV4\UVSC.dll` (x86), `UVSC64.dll` (x64), mỗi file 103 hàm export | Client nói chuyện với uVision qua TCP, nên Python 64-bit dùng `UVSC64.dll` bình thường (đã chạy) |
| Header UVSC (`UVSC_C.h`, `UVSOCK.h`) | Có, ở `X:\UVSOCK_SDK_v1.0\UVSOCK\src` (gói Arm v1.0, UVSOCK.h V2.29) | DLL của gói trùng từng byte với DLL Keil 2.29; 103/103 hàm trùng. Đặt `KDM_UVSC_HEADERS` trỏ tới thư mục này. Gói v1.1 (`X:\UVSOCK_SDK`) thiếu `UVSOCK.h`, có thể xoá |
| Device Family Pack | STM32F1xx_DFP 2.4.1, STM32H7xx_DFP; chưa có F4 | Pack ở `%LOCALAPPDATA%\Arm\Packs` (`RTEPATH`). Project CubeMX thiếu đường dẫn FLM: phải chép `STM32F10x_128.FLM` vào `X:\ARM\flash\` hoặc Add lại thuật toán Flash trong Options |
| `TOOLS.INI` | `X:\TOOLS.INI`: `PATH="X:\ARM\"`, `RTEPATH` trỏ pack ở AppData, `SocketPort=4823` | Đã đúng |
| UVSOCK | Đã bật, cổng 4823 (Edit > Configuration > Other) | Probe nối được. uVision nghe `0.0.0.0:4823`: tắt rule firewall "µVision IDE" (đã tắt), tắt UVSOCK khi không dùng |
| Python | 3.14 64-bit (mặc định), 3.12, 3.11 | Dùng bản 64-bit trong venv riêng |
| Probe | ST-Link (theo `ICM20206.uvoptx`; bạn xác nhận) | Với ST-Link, UVSC là đường duy nhất chạy song song với Keil |
| Các dòng chip hay dùng | STM32F103C8 (`<dự án ICM20206>`); có thêm một project F407 | Đã làm chip profile `stm32f1` và `stm32f4` |
| RTOS | ? | Không / FreeRTOS / RTX5 |
| Client AI | Claude Code / Claude Desktop | MCP chạy local |
| Thư mục chứa các dự án | ? | Dùng cho `kdm init --scan` |

---

## 1. Mục tiêu và phạm vi

Mục tiêu: khi bạn đang debug trong Keil, Claude tự đọc được trạng thái chip, phát hiện bất thường và chỉ ra nguyên nhân khả nghi kèm bằng chứng, theo cùng một cách cho mọi dự án.

**Làm**

1. Đọc trạng thái chip trong phiên debug uVision đang mở, không giành probe với Keil: biến theo tên (cả biến cục bộ khi halt), call stack, vùng nhớ, thanh ghi lõi và thanh ghi lỗi, thanh ghi ngoại vi (giải mã theo SVD).
2. Lấy mẫu biến theo thời gian khi chip đang chạy. Có chế độ ghi nền (flight recorder) để giữ lịch sử ngay trước lúc lỗi.
3. Kiểm tra tự động theo luật khai báo trước cho từng dự án.
4. Phân tích HardFault/MemManage/BusFault/UsageFault ra file:dòng và call stack.
5. Điều khiển (halt, run, step, breakpoint, watchpoint) ở mức quyền riêng, phải hỏi người dùng trước.
6. Đọc output debug (printf qua ITM, cửa sổ serial, Event Recorder) và lỗi build.
7. Ghi log mọi phiên, lưu báo cáo lỗi và nhật ký bug theo một chuẩn chung.
8. Lệnh `kdm init` tạo sẵn cấu trúc chuẩn cho dự án mới hoặc dự án cũ.

**Không làm (ít nhất ở bản đầu)**

- Không thay thế Keil. Keil vẫn là nơi build, nạp và debug chính. KDM chỉ được gọi build khi `allow_build = true`.
- Không nạp Flash (dù UVSC có `PRJ_FLASH_DOWNLOAD`). Không ghi option bytes hay thanh ghi bảo vệ đọc. Chỉ ghi RAM khi bật mức `write` và địa chỉ nằm trong vùng cho phép.
- Không hứa tốc độ lấy mẫu cao. Qua UVSC thực tế chỉ khoảng ≤ 20 Hz, độ trễ không đều. Cần nhanh hơn thì dùng ITM/Event Recorder (Phase 6) hoặc RTT (Phase 8).
- Không chạy trên điện thoại hay qua mạng. Server chỉ chạy local qua stdio.
- Không mở lệnh tuỳ ý của Keil (`DBG_EXEC_CMD`) cho Claude.

---

## 2. Kiến trúc tổng thể

KDM nằm giữa Claude và Keil. Nó gọi vào phiên debug uVision đang mở qua thư viện UVSC, nên Keil vẫn giữ probe và bạn vẫn debug trên giao diện Keil như thường.

### 2.1 Sơ đồ

```
Claude Code / Desktop --MCP/stdio--> KDM server (Python 64-bit)
KDM --ctypes--> UVSC64.dll --TCP/UVSOCK--> Keil uVision 32-bit (phiên debug đang mở) --driver--> Probe --SWD--> MCU
KDM <-- hàng đợi sự kiện UVSC (chip dừng/chạy, ITM, serial, build)
KDM <-- file .axf (bảng symbol + vùng nạp, để so Flash) + file SVD
KDM <-> .kdm/ của dự án (profile, watch, journal, baselines, logs)
Luồng nền trong KDM: flight recorder (khi bật) đọc nhóm biến theo chu kỳ vào ring buffer
Bạn --> Keil uVision (debug như thường: breakpoint, Watch)
Phase 8: KDM --pyOCD hoặc J-Link (pylink)--> Probe
```

Mọi lời gọi UVSC đi qua **một luồng worker duy nhất** có khoá và timeout. Luồng này cũng đọc hàng đợi sự kiện, nên KDM biết khi bạn tự halt/step trong Keil.

### 2.2 UVSC: hàm có sẵn và dùng vào đâu

Danh sách lấy từ 103 hàm export của `X:\Keil_v5\UV4\UVSC64.dll` (đọc ngày 2026-12-01). Bảng chỉ dựa trên tên hàm. Chữ ký và hành vi thật phải lấy từ header ở Phase 0.

| Nhu cầu | Hàm UVSC (bỏ tiền tố `UVSC_`) | Dùng ở | Ghi chú |
|---|---|---|---|
| Kết nối | `Init`, `OpenConnection`, `CloseConnection`, `UnInit`, `Version`, `GEN_UVSOCK_VERSION`, `GEN_EXT_VERSION`, `GetLastError` | backend | `Init` có lỗi về dải cổng (mục 11) |
| Trạng thái, sự kiện | `DBG_STATUS`, `ReadAsyncQ`, `FlushAsyncQ` | `kdm_status`, worker | |
| Project/axf đang mở | `PRJ_GET_OUTPUTNAME`, `PRJ_GET_CUR_TARGET`, `PRJ_GET_DEBUG_TARGET`, `PRJ_ENUM_TARGETS`, `PRJ_GET_OPTITEM`, `PRJ_ENUM_FILES` | `project.py` | Hỏi thẳng uVision thay vì đoán từ `.uvprojx` |
| Đọc nhớ | `DBG_MEM_READ` | `read_memory`, sampler | Bản cũ có lỗi trả rỗng |
| Biểu thức | `DBG_CALC_EXPRESSION`, `DBG_EVAL_EXPRESSION_TO_STR` | `read_vars` | Chỉ gọi sau `safe_expr` |
| Bung biến, locals | `DBG_EVAL_WATCH_EXPRESSION`, `DBG_REMOVE_WATCH_EXPRESSION`, `DBG_ENUM_VARIABLES` | `read_vars`, `call_stack` | |
| Thanh ghi | `DBG_ENUM_REGISTER_GROUPS`, `DBG_ENUM_REGISTERS`, `DBG_READ_REGISTERS` | `read_registers` | |
| Call stack | `DBG_ENUM_STACK` | `call_stack`, `diagnose_fault` | |
| Địa chỉ ↔ dòng | `DBG_ADR_TOFILELINE`, `DBG_FILELINE_TO_ADR` | `lookup`, `fault.py` | |
| Disassembly | `DBG_DSM_READ` | `diagnose_fault` (M0/M0+) | |
| RTOS | `DBG_ENUM_TASKS` | `rtos_tasks` | |
| Output debug | `DBG_ITM_REGISTER/UNREGISTER`, `DBG_SERIAL_GET`, `DBG_EVTR_REGISTER/UNREGISTER/ENUMSCVDFILES` | `read_output` | |
| Điều khiển | `DBG_STOP_EXECUTION`, `DBG_START_EXECUTION`, `DBG_STEP_*`, `DBG_RUN_TO_ADDRESS`, `DBG_RESET` | mức control | |
| Breakpoint | `DBG_CREATE_BP`, `DBG_CHANGE_BP`, `DBG_ENUMERATE_BP` | `breakpoint` | Xác minh có loại access (watchpoint) không |
| Ghi | `DBG_MEM_WRITE`, `DBG_VARIABLE_SET`, `DBG_REGISTER_SET` | mức write | |
| Build | `PRJ_BUILD`, `PRJ_BUILD_CANCEL`, `GetBuildOutput`, `GetBuildOutputSize`, `ReadBuildQ` | `build` | |
| **Không dùng** | `DBG_EXEC_CMD` (trừ mẫu lệnh cố định viết trong code), `PRJ_FLASH_DOWNLOAD`, `PRJ_ADD_*`/`PRJ_DEL_*`/`PRJ_SET_*`/`PRJ_LOAD`/`PRJ_CLOSE`/`PRJ_CLEAN`, `GEN_UI_LOCK`/`UI_UNLOCK`, `GEN_HIDE`/`SHOW`/`MINIMIZE`/`MAXIMIZE`/`RESTORE`, `GEN_SET_OPTIONS`, `DBG_ENTER`/`DBG_EXIT`, `DBG_MENU_EXEC`, `DBG_VTR_*`, `TxRxRaw` | — | Các hàm này sửa project, nạp chip, đóng/mở debug hoặc can thiệp giao diện của bạn |

Nếu Phase 0 phát hiện UVSC thiếu khả năng cần thiết (vd `ENUM_VARIABLES` không trả kiểu dữ liệu, `ENUM_STACK` không đi xuyên qua exception frame), thì kéo phần DWARF tối thiểu từ Phase 8 lên cho đúng chỗ đó.

---

## 3. Quy chuẩn cho mọi dự án

Mỗi dự án có đúng một thư mục `.kdm/` và một file `CLAUDE.md` ở gốc. MCP server chỉ đọc cấu hình từ đó, nên một server dùng chung được cho mọi dự án.

### 3.1 Cây thư mục chuẩn

```
<du-an>/
├── CLAUDE.md                  # bối cảnh phần cứng + quy ước code, Claude đọc đầu phiên
├── MDK-ARM/ ...               # project Keil giữ nguyên
└── .kdm/
    ├── profile.toml           # project, chip, backend, quyền, giới hạn
    ├── watch.toml             # nhóm biến cần theo dõi + luật kiểm tra
    ├── journal.md             # nhật ký bug: triệu chứng, bằng chứng, nguyên nhân, cách sửa
    ├── baselines/             # snapshot lúc chạy đúng, để so sánh
    │   └── idle_ok.json
    └── logs/                  # server tự sinh, không commit
        ├── sessions/2026-12-01_1530.jsonl
        ├── faults/2026-12-01_1542_hardfault.json (+ .md)
        └── recorder/2026-12-01_1545_dump.jsonl
```

| File | Commit vào git | Ai viết |
|---|---|---|
| `CLAUDE.md` | Có | Bạn, Claude bổ sung |
| `.kdm/profile.toml` | Có | `kdm init` tạo, bạn sửa |
| `.kdm/watch.toml` | Có | Bạn; Claude đề xuất thêm luật sau mỗi bug |
| `.kdm/journal.md` | Có | Claude ghi, bạn duyệt |
| `.kdm/baselines/` | Có | Tool `baseline` |
| `.kdm/logs/` | Không (thêm vào `.gitignore`) | Server tự ghi |

### 3.2 profile.toml

```toml
schema_version = 2

[project]
name = "motor-controller"
uvprojx = "MDK-ARM/motor.uvprojx"   # tương đối so với gốc dự án
target = "Debug"                     # tên target trong Keil
axf = "auto"                         # auto = hỏi uVision (PRJ_GET_OUTPUTNAME), dự phòng đọc .uvprojx
device = "auto"                      # auto = thẻ Device trong .uvprojx
core = "auto"                        # hoặc cortex-m0 | m0plus | m3 | m4 | m7 | m33
svd = "auto"                         # auto = thẻ SFDFile trong .uvprojx, rồi tìm trong thư mục Pack

[chip]
profile = "auto"                     # auto theo device: stm32f1 | stm32f4 | generic-cortex-m

[backend]
type = "uvsc"                        # uvsc | pyocd | jlink (pyocd, jlink ở Phase 8)
keil_dir = "auto"                    # auto = thư mục của UV4.exe đang chạy; không dựa vào TOOLS.INI
uvsc_dll = "auto"                    # auto = UVSC64.dll nếu Python 64-bit, UVSC.dll nếu 32-bit
uvsc_port = "auto"                   # Phase 0 xác minh cổng UVSOCK
timeout_ms = 2000

[safety]
level = "read"                       # read | control | write
confirm_control = true               # halt/step/reset phải được người dùng đồng ý
allow_build = false                  # cho phép tool build
write_regions = []                   # vd ["0x20000000-0x20004FFF"], chỉ dùng khi level = write
write_allow = []                     # rỗng = không hạn chế; vd ["app.cmd", "app.*"]: write_var/test_step chỉ ghi các biến này, write_memory chỉ ghi vào vùng nhớ của chúng
estop = ""                           # lệnh dừng khẩn, vd "app.cmd = 99" (biến nằm trong write_allow); rỗng = tắt
halt_warning = ""                    # vd "PWM motor vẫn xuất khi CPU dừng"
periph_deny_extra = []               # thêm vào danh sách chặn đọc mặc định của chip profile, vd ["SPI2.DR"]
periph_allow = []                    # gỡ khỏi danh sách chặn (bạn chịu trách nhiệm)

[sampling]
max_rate_hz = 20
max_duration_s = 60
timebase = "uwTick"                  # biểu thức tick trên chip; "" = dùng giờ máy tính (kém chính xác)
timebase_hz = 1000

[recorder]
enabled = false                      # bật flight recorder khi kết nối
group = "core"                       # nhóm trong watch.toml
rate_hz = 5
window_s = 60

[output]
max_elems = 32                       # số phần tử mảng tối đa trả về
max_depth = 3                        # độ sâu bung struct
max_bytes = 8192                     # kích thước tối đa một kết quả tool

[privacy]
source_snippets = true               # false = không kèm đoạn source trong kết quả tool

[logging]
dir = ".kdm/logs"
max_session_mb = 20
keep_sessions = 50
```

Các giá trị `auto` phải được Phase 0 xác minh trên máy thật.

### 3.3 watch.toml

```toml
# Nhóm biến: Claude đọc cả nhóm bằng snapshot(group="motor")
[[group]]
name = "core"
desc = "Nhịp hệ thống, dùng cho flight recorder"
exprs = ["uwTick", "g_loop_cnt", "g_sys_state"]

[[group]]
name = "motor"
desc = "Vòng điều khiển PWM motor"
exprs = ["g_motor.duty", "g_motor.rpm", "g_motor.state", "g_motor.err_code"]
periph = ["TIM2.CR1", "TIM2.CCR1", "TIM2.ARR"]

[[group]]
name = "uart"
exprs = ["rx_head", "rx_tail", "rx_overflow_cnt"]
periph = ["USART1.SR", "USART1.CR1"]   # USART1.DR bị chặn mặc định

# Luật
[[rule]]
id = "duty-range"
expr = "g_motor.duty"
kind = "range"
min = 0
max = 1000
severity = "error"
hint = "duty lớn hơn ARR làm PWM bão hoà"

[[rule]]
id = "main-loop-alive"
expr = "g_loop_cnt"
kind = "must_change"
within_ms = 200
severity = "critical"
hint = "Vòng main đứng: kẹt trong ISR, chờ cờ phần cứng hoặc deadlock"

[[rule]]
id = "rx-no-overflow"
expr = "rx_overflow_cnt"
kind = "equals"
value = 0
severity = "warning"

[[rule]]
id = "rx-buf-bound"
expr = "((rx_head - rx_tail) & 0x1FF) <= 256"   # cần ngoặc: trong C, <= ưu tiên hơn &
kind = "expr"
consecutive = 3                      # nhiều biến đọc không nguyên tử: phải sai 3 mẫu liên tiếp
severity = "error"

[[rule]]
id = "canary"
expr = "g_canary"
kind = "must_not_change"
severity = "critical"
hint = "Bị ghi đè: đề xuất watchpoint ghi lên g_canary để bắt lệnh thủ phạm"
```

| kind | Ý nghĩa | Tham số |
|---|---|---|
| `range` | Giá trị nằm trong [min, max] | `min`, `max` |
| `equals` / `not_equals` | Bằng / khác một giá trị | `value` |
| `must_change` | Phải đổi giữa các lần đọc (heartbeat) | `within_ms` |
| `must_not_change` | Hằng số; đổi tức là bộ nhớ bị ghi đè | không |
| `bits_clear` / `bits_set` | Các bit trong mask phải bằng 0 / 1 | `mask` |
| `max_rate` | Tốc độ thay đổi tối đa | `per_s` |
| `expr` | Biểu thức đúng/sai tuỳ ý trên nhiều biến (qua `safe_expr`) | `expr` |

Tham số chung:
- `consecutive`: số mẫu sai liên tiếp mới báo vi phạm. Mặc định 1 với luật một biến, 3 với luật `expr` nhiều biến.
- `severity`: `info` | `warning` | `error` | `critical`.

Thời gian trong `within_ms` và `per_s` tính theo `timebase` của chip (mục 5.5). Riêng luật đặt trên chính biến timebase (vd `uwTick` đứng yên) thì tính theo giờ máy tính, vì tick của chip lúc đó cũng đứng.

### 3.4 Mẫu CLAUDE.md cho từng dự án

```markdown
# <Tên dự án>

## Phần cứng
- MCU, tần số clock, nguồn clock (HSE/HSI + PLL)
- Probe và giao tiếp debug (SWD/JTAG)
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
```

### 3.5 Đăng ký một lần, dùng cho mọi dự án

- Claude Code: đăng ký KDM ở phạm vi người dùng (user scope), không đăng ký theo từng dự án. Lệnh dự kiến: `claude mcp add --scope user kdm -- <venv>\Scripts\python.exe -m kdm.server`. Phase 0 xác minh cú pháp với bản Claude Code đang cài.
- Claude Desktop: thêm mục `kdm` vào `mcpServers` trong `claude_desktop_config.json`.
- Server tìm dự án theo thứ tự: tham số `project_dir` của tool, biến môi trường `KDM_PROJECT`, rồi đi ngược từ thư mục hiện tại lên tới khi gặp `.kdm/profile.toml`. Sau đó **so với project uVision đang mở** (`PRJ_GET_OUTPUTNAME`). Nếu lệch thì báo `PROJECT_MISMATCH`.
- Quy trình debug chung đặt trong `~/.claude/CLAUDE.md` (mục 12.2). `CLAUDE.md` của dự án chỉ chứa phần riêng.

---

## 4. Log và nhật ký debug

| Loại | File | Ai ghi | Dùng để |
|---|---|---|---|
| Log phiên | `.kdm/logs/sessions/<YYYY-MM-DD_HHMM>.jsonl` | Server, tự động ở mọi tool call | Truy lại Claude đã đọc gì, lúc nào, trên bản firmware nào |
| Báo cáo lỗi | `.kdm/logs/faults/<ts>_<loại>.json` + `.md` | Server, khi `diagnose_fault` thấy lỗi | Giữ bằng chứng trước khi reset làm mất |
| Dump recorder | `.kdm/logs/recorder/<ts>_dump.jsonl` | Server, khi `recorder dump` | Lịch sử biến trước sự kiện |
| Nhật ký bug | `.kdm/journal.md` | Claude ghi qua `journal`, bạn duyệt | Claude đọc đầu phiên để không điều tra lại bug cũ |
| Baseline | `.kdm/baselines/<tên>.json` | Tool `baseline` | Chỉ ra biến nào lệch so với lúc chạy đúng |

### 4.1 Log phiên (JSON Lines)

Mỗi dòng là một sự kiện. Ví dụ dưới được xuống dòng cho dễ đọc; trong file nó nằm trên một dòng.

```json
{"ts": "2026-12-01T15:30:12.123+07:00", "session": "20261201-1530", "seq": 42,
 "event": "tool_call", "tool": "read_vars",
 "args": {"exprs": ["g_motor.duty"]},
 "target": {"state": "running", "pc": null, "t_target_ms": 183402},
 "result": {"g_motor.duty": {"value": 1200, "type": "uint16_t", "addr": "0x20000104", "atomic": true}},
 "rule_violations": ["duty-range"],
 "warnings": [],
 "duration_ms": 14, "error": null}
```

- Loại sự kiện: `session_start`, `tool_call`, `rule_violation`, `fault_detected`, `target_state_change` (cả khi bạn tự halt/run trong Keil), `recorder_dump`, `build`, `warning`, `session_end`.
- `session_start` ghi: phiên bản Keil và UVSOCK, project, target, device, chip profile, đường dẫn + thời gian sửa + SHA-256 của `.axf`, kết quả `firmware_match`, mức tối ưu, git commit và cờ có thay đổi chưa commit (dirty) của dự án.
- Ghi kiểu append, flush từng dòng để không mất log khi server crash.
- Xoay vòng: vượt `max_session_mb` thì mở file mới; chỉ giữ `keep_sessions` file gần nhất.
- Claude đọc lại bằng tool `read_log(session, tool, event, since, limit)`, không đọc thẳng cả file.

### 4.2 Báo cáo lỗi

File JSON gồm: thời điểm, loại lỗi, core, các thanh ghi CFSR/HFSR/DFSR/MMFAR/BFAR/AFSR, danh sách bit đã giải mã, EXC_RETURN, stack đang dùng (MSP/PSP), khung stack (R0–R3, R12, LR, PC, xPSR), **call stack**, vị trí PC và LR (hàm, file, dòng), đoạn source ±5 dòng quanh PC (nếu `source_snippets = true`), task RTOS đang chạy (nếu có), hash .axf, `firmware_match`, danh sách nguyên nhân khả nghi. File `.md` đi kèm là bản tóm tắt cho người đọc.

### 4.3 Mẫu journal.md

Ví dụ minh hoạ, không phải bug thật:

```markdown
## 2026-12-01 · HardFault khi bật DMA cho USART1
- Triệu chứng: chip treo sau khoảng 3 s nhận dữ liệu
- Bằng chứng: logs/faults/2026-12-01_1542_hardfault.json (PRECISERR, BFAR = 0x20005000)
- Nguyên nhân gốc: rx_buf 256 byte nhưng DMA CNDTR đặt 512
- Cách sửa: uart.c dòng 88, CNDTR = sizeof(rx_buf)
- Rule thêm vào watch.toml: rx-buf-bound
- Trạng thái: đã sửa, đã kiểm lại
```

### 4.4 Baseline

- `baseline(action="save", name, group | exprs)`: lưu giá trị, thời điểm và hash .axf.
- `baseline(action="diff", name)`: so với giá trị hiện tại, đánh dấu chỗ lệch vượt ngưỡng. Cảnh báo nếu hash .axf đã khác, vì firmware đã đổi nên so sánh có thể không còn đúng.

---

## 5. Đặc tả MCP tools

Có 27 tool chia 3 mức quyền (25 ban đầu, thêm `test_step` và `estop` ở mức write ngày 2026-12-04). Mức `read` bật mặc định và không làm thay đổi trạng thái chip. `control` và `write` phải bật trong `profile.toml` và được người dùng duyệt từng lần.

Server **chỉ liệt kê tool thuộc mức quyền đang bật** để tiết kiệm context và tránh Claude gọi nhầm. Khi profile đổi, server gửi `notifications/tools/list_changed`. Phase 0 xác minh Claude Code có hỗ trợ không; nếu không thì liệt kê hết và trả `PERMISSION_DENIED` như v1. `kdm_status` luôn cho biết mức nào đang tắt và cách bật.

Cột Phase cho biết tool có từ phase nào. MVP (Phase 0–3) gồm 10 tool đầu tiên của bảng 5.1.

### 5.1 Mức read

| Tool | Input | Output chính | Phase |
|---|---|---|---|
| `kdm_status` | `project_dir?` | connected, phiên bản uVision/UVSOCK, project + target uVision đang mở, project_dir, chip profile, device, core, trạng thái chip (running / halted / fault / not_debugging), PC, `firmware_match`, mức tối ưu, bit freeze/watchdog/low-power, mức quyền, `warnings`. Tự kết nối nếu chưa kết nối | 2 |
| `read_vars` | `exprs[]`, `fmt` = auto/hex/dec/bin, `max_elems?`, `max_depth?` | Mỗi biểu thức: value (bung struct/mảng trong giới hạn), type, addr, size, `atomic`, `optimized_out`, nguồn (`uvsc_eval` / `uvsc_enum`) | 2 |
| `read_memory` | `addr`, `length` ≤ 4096, `width` = 8/16/32 | Hex dump + mảng word | 2 |
| `read_registers` | `set` = core / fault / all | R0–R12, SP, MSP, PSP, LR, PC, xPSR, CONTROL, PRIMASK, BASEPRI, FAULTMASK (2 thanh ghi cuối không có trên M0/M0+). `fault` = CFSR/HFSR/... đã giải mã. Thanh ghi lõi chỉ đọc được khi halt | 2 |
| `read_periph` | `names[]` (vd `TIM2` hoặc `TIM2.CR1`), `force?` | Mỗi thanh ghi: addr, raw, từng field (giá trị, mô tả, enum từ SVD); `clock_enabled`; danh sách thanh ghi bị chặn. `force=true` cần mức control (mục 7.3) | 2 |
| `lookup` | Đúng một trong: `symbol`, `pattern` (+ `kind` = var/func), `addr`, `file_line` | symbol → addr, size, kiểu, section, file:dòng khai báo; pattern → danh sách; addr → hàm, file, dòng; file_line → addr | 2 |
| `read_log` | `session?`, `tool?`, `event?`, `since?`, `limit` | Các sự kiện log khớp điều kiện | 2 |
| `call_stack` | `locals` = false, `max_frames` = 16 | Mỗi frame: hàm, file:dòng, addr; biến cục bộ nếu `locals=true`. Chỉ khi halt | 3 |
| `diagnose_fault` | không | Báo cáo lỗi (mục 6), tự lưu vào `logs/faults/` | 3 |
| `watch` | `exprs[]` hoặc `group`, `interval_ms`, `duration_ms`, `until?` | Thống kê mỗi biến (min, max, trung bình, số lần đổi, đầu/cuối, khoảng đứng yên dài nhất theo `t_target`), vi phạm luật. Với `until` (biểu thức qua `safe_expr`): dừng lấy mẫu khi điều kiện đúng và trả snapshot lúc đó. Chuỗi thô lưu vào log, chỉ trả bản rút gọn | 3 |
| `snapshot` | `group?` hoặc `exprs?` + `periph?` | Biến + ngoại vi + kết quả luật tức thời trong một lần gọi, ghi log | 5 |
| `recorder` | `action` = start / stop / status / dump, `group?`, `rate_hz?`, `window_s?` | `dump`: tóm tắt chuỗi trong cửa sổ thời gian + đường dẫn file đầy đủ ở `logs/recorder/` | 5 |
| `baseline` | `action` = save / diff, `name`, `group` hoặc `exprs` | File baseline / danh sách chênh lệch | 5 |
| `journal` | `action` = read / append; `limit?` hoặc (triệu chứng, bằng chứng, nguyên nhân, cách sửa, rule mới) | Nội dung journal / mục vừa ghi | 5 |
| `read_output` | `channel` = itm / serial / evtr, `since?`, `max_lines` | Các dòng output kèm thời điểm | 6 |
| `rtos_tasks` | không | Mỗi task: tên, trạng thái, ưu tiên, stack đã dùng/kích thước (nếu Keil cung cấp) | 6 |

### 5.2 Mức control (phải duyệt, bắt buộc có `reason`)

| Tool | Input | Ghi chú | Phase |
|---|---|---|---|
| `halt` / `run` | `reason` | Trả PC và vị trí source sau khi dừng | 4 |
| `step` | `count` = 1, `mode` = into / over / out / instr, `reason` | Chỉ khi chip đang halt | 4 |
| `run_to` | `location` (hàm, file:dòng, địa chỉ), `timeout_ms`, `reason` | Hết giờ thì halt và báo vị trí hiện tại | 4 |
| `reset` | `halt_after` = true, `reason` | Nếu chip đang lỗi thì tự gọi `diagnose_fault` trước, để không mất bằng chứng | 4 |
| `breakpoint` | `action` = set / clear / list; khi set: `kind` = exec / read / write / access, `location` hoặc `expr`, `condition?`, `count?`; `reason` | Trả id. `kind` read/write/access là watchpoint (DWT). Báo số comparator còn trống. `clear` chỉ xoá breakpoint do KDM tạo | 4 |
| `build` | `target?`, `reason` | Cần `allow_build = true` (độc lập với `level`). Trả ok, errors/warnings dạng `{file, line, msg}`. Build xong axf đổi nên `firmware_match` = false tới khi bạn nạp | 6 |

### 5.3 Mức write (tắt mặc định, bắt buộc có `reason`)

| Tool | Input | Ghi chú | Phase |
|---|---|---|---|
| `write_var` | `expr`, `value`, `reason` | Chỉ lvalue kiểu số nguyên/float/enum/bool (địa chỉ và kiểu theo DWARF, không dùng `CALC_EXPRESSION` để gán; từ chối struct, mảng nguyên khối, con trỏ, bitfield). Địa chỉ phải nằm trong `write_regions` và biểu thức trong `write_allow` (nếu có). Ghi bằng MỘT `MEM_WRITE` lúc chip đang chạy, không halt. Trả `old_value`, `new_value` (đọc lại), `addr`, `type`, `size`, `tick`, `verified` | 4 |
| `write_memory` | `addr`, `bytes` (hex, 1-256 byte), `reason` | Cùng giới hạn; Flash, option bytes và vùng ngoại vi/hệ thống luôn bị từ chối; `write_allow` khác rỗng thì chỉ ghi vào vùng nhớ của các biến trong đó | 4 |
| `test_step` | `writes[{expr,value}]`, `wait_until`, `timeout_ms`, `sample[]`, `interval_ms`, `reason` | Kiểm hết mọi lần ghi trước (một lỗi thì không ghi lần nào), ghi lần lượt, rồi chờ `wait_until` trong khi lấy mẫu (dùng sampler của `watch`, gộp `MEM_READ`). Luật error/critical trong `watch.toml` luôn được theo dõi. Hết giờ, lỗi lấy mẫu hoặc vi phạm luật thì tự ghi `estop`. Trả kết quả từng lần ghi, `status`, `condition_met`, thống kê + `series_path`, `snapshot` cuối, vi phạm luật | 4 |
| `estop` | `reason` | Ghi ngay lệnh `safety.estop`, không kiểm firmware, không qua hàng đợi tool; trả giá trị đọc lại | 4 |

### 5.4 Quy ước chung

- Mọi output là JSON. Địa chỉ ghi dạng chuỗi hex `0x08001A34`. Số có dấu hay không dấu theo kiểu dữ liệu.
- Lỗi theo một mẫu: `{"error": {"code", "message", "hint"}}`. Mã lỗi: `CONFIG_ERROR`, `INVALID_ARGUMENT`, `NOT_CONNECTED`, `UVSOCK_DISABLED`, `NOT_DEBUGGING`, `TARGET_RUNNING`, `TARGET_HALTED`, `PERMISSION_DENIED`, `UNSAFE_EXPR`, `SYMBOL_NOT_FOUND`, `READ_SIDE_EFFECT`, `OUT_OF_REGION`, `NOT_SUPPORTED`, `TIMEOUT`, `BACKEND_ERROR`.
- Cảnh báo không chặn kết quả mà nằm trong mảng `warnings: [{"code", "message"}]`. Mã cảnh báo: `FIRMWARE_MISMATCH`, `PROJECT_MISMATCH`, `NON_ATOMIC`, `OPTIMIZED_OUT`, `PERIPH_CLOCK_OFF`, `WATCHDOG_ACTIVE`, `LOW_POWER_DEBUG_OFF`, `TIMEBASE_HOST`, `TRUNCATED`.
- `hint` viết cho Claude đọc, nói rõ bước tiếp theo (vd "Bấm Start/Stop Debug Session trong Keil rồi gọi lại").
- MCP resources: `kdm://profile`, `kdm://watch`, `kdm://journal`. MCP prompt `debug_session` chứa quy trình ở mục 12.2.
- Duyệt từng lần dựa vào cơ chế quyền của Claude Code: cho phép sẵn các tool mức read, để tool control/write ở chế độ hỏi. Server vẫn kiểm tra `safety.level` lần nữa, không tin client.

### 5.5 Độ tin cậy dữ liệu

Claude chỉ kết luận đúng khi dữ liệu đúng. Các quy tắc sau áp dụng cho mọi tool đọc:

- **Nguyên tử (`atomic`)**: khi chip chạy, mỗi lần đọc diễn ra ở một thời điểm khác nhau, và struct hay số 64-bit có thể bị "rách". KDM gộp các biến nằm liền nhau thành một lần `MEM_READ` để giảm lệch. Kết quả nhóm có `atomic: false`, trừ khi chip đang halt hoặc giá trị chỉ là một word 32-bit căn hàng. Claude không được kết luận từ một mẫu `atomic: false` đơn lẻ.
- **Thời gian theo chip (`t_target`)**: mỗi mẫu đọc kèm biến `timebase` (vd `uwTick`), trong cùng lần đọc nếu được. Luật thời gian tính theo `t_target`. Không có timebase thì báo `TIMEBASE_HOST`.
- **Firmware khớp (`firmware_match`)**: chạy khi kết nối, sau reset và sau build. KDM đọc bảng vector (512 byte đầu) cộng CRC32 của 8 khối 256 byte chọn cố định theo hash axf trong các vùng nạp Flash của axf, rồi so với file (tổng ~2.5 KB). Khác nhau thì báo `FIRMWARE_MISMATCH`, và mọi ánh xạ địa chỉ → dòng code đều không đáng tin.
- **Biến bị tối ưu**: Keil không tính được giá trị thì trả `optimized_out: true` thay vì giá trị rác. `session_start` ghi mức tối ưu của target.
- **Low-power và watchdog**: chip profile đọc DBGMCU (DBG_SLEEP/STOP/STANDBY, bit freeze IWDG/WWDG/timer) và trạng thái watchdog, rồi đưa vào `warnings`.
- **Lệch project**: project trong cwd khác project uVision đang mở thì báo `PROJECT_MISMATCH`, và Claude hỏi lại bạn.
- **Giới hạn output**: mảng dài hơn `max_elems` trả bản tóm tắt (độ dài, min, max, số phần tử khác 0, 8 phần tử đầu và cuối), struct sâu hơn `max_depth` thì dừng bung. Kết quả vượt `max_bytes` bị cắt và có `TRUNCATED` kèm gợi ý đọc theo chỉ số hoặc dùng `read_memory`.

---

## 6. Phân tích HardFault trên Cortex-M

`diagnose_fault` phải trả lời được 3 câu: lỗi loại gì, xảy ra ở dòng code nào (và đi qua những hàm nào), nguyên nhân khả nghi nhất là gì kèm bằng chứng. Thuật toán:

1. **Xác định trạng thái.**
   - Chip đang chạy: đọc CFSR và HFSR qua bộ nhớ (không cần halt). Các bit này giữ nguyên tới khi bị xoá, nên khác 0 nghĩa là đã từng có lỗi. Thanh ghi lõi (SP, LR, PC) chỉ đọc được khi halt, nên báo lại và đề xuất halt (cần quyền control) để lấy khung stack.
   - Chip đang halt: đọc IPSR (9 bit thấp của xPSR). 3 = HardFault, 4 = MemManage, 5 = BusFault, 6 = UsageFault, 7 = SecureFault (M33). Đồng thời kiểm tra PC có nằm trong `HardFault_Handler` hoặc handler lỗi khác không.
2. **Đọc thanh ghi lỗi của SCB**: CFSR `0xE000ED28` (MMFSR bit 7:0, BFSR bit 15:8, UFSR bit 31:16), HFSR `0xE000ED2C`, DFSR `0xE000ED30`, MMFAR `0xE000ED34`, BFAR `0xE000ED38`, AFSR `0xE000ED3C`, SHCSR `0xE000ED24`, CCR `0xE000ED14`.
3. **Giải mã từng bit** theo bảng dưới.
4. **Tìm khung stack.**
   - Trước hết thử `DBG_ENUM_STACK` của Keil. Phase 0 xác minh call stack của Keil có đi xuyên qua exception frame về hàm gây lỗi không. Nếu có thì dùng luôn làm call stack trong báo cáo.
   - Nếu không, tự đọc khung: LR trong handler là EXC_RETURN. Bit 2 = 0 thì khung nằm trên MSP, = 1 thì trên PSP (task RTOS). Bit 4 = 0 thì khung có FPU (26 word), = 1 thì khung thường (8 word).
   - Khung thường gồm R0, R1, R2, R3, R12, LR, PC, xPSR tính từ SP lúc vào lỗi. Bit 9 của xPSR trong khung = 1 nghĩa là phần cứng đã chèn 4 byte để căn stack; SP trước lỗi = SP lúc vào + kích thước khung + 4.
   - Handler mặc định trong file startup của Keil là vòng lặp `B .`, không đẩy gì thêm, nên SP hiện tại chính là SP lúc vào lỗi. Nếu dự án tự viết handler bằng C (vd `while(1){}` trong `stm32xxx_it.c` ở -O0), SP đã bị đẩy thêm. Lúc đó dùng call stack của Keil, hoặc ghi rõ "không chắc chắn" trong báo cáo nếu không tính lại được.
5. **Ánh xạ PC và LR** trong khung sang hàm, file, dòng bằng `DBG_ADR_TOFILELINE`. Lấy đoạn source ±5 dòng quanh PC nếu `source_snippets = true`.
6. **Kiểm tra thêm.**
   - `firmware_match` = false thì ghi rõ trong báo cáo là ánh xạ dòng không đáng tin.
   - SP nằm dưới đáy vùng stack thì là tràn stack. Đáy stack lấy từ symbol của startup (`Stack_Mem`, `__initial_sp`) hoặc symbol của linker; Phase 0 xác minh tên symbol thật.
   - BFAR hoặc MMFAR nhỏ hơn `0x100` thì nhiều khả năng truy cập qua con trỏ NULL, và giá trị đó chính là offset của field trong struct.
   - PC lẻ, nằm ngoài Flash/RAM, hoặc bằng `0xFFFFFFFx` thì là con trỏ hàm hỏng hoặc stack bị ghi đè.
7. **Xếp hạng nguyên nhân khả nghi**, mỗi nguyên nhân kèm bằng chứng và một bước kiểm tra tiếp (vd "đặt watchpoint ghi lên X"). Lưu báo cáo JSON + MD (mục 4.2).

| Bit | Thanh ghi | Nghĩa thường gặp | Gợi ý kiểm tra |
|---|---|---|---|
| IACCVIOL (0) | MMFSR | Thực thi từ vùng bị cấm | Con trỏ hàm hỏng, cấu hình MPU |
| DACCVIOL (1) | MMFSR | Đọc/ghi dữ liệu bị MPU chặn | Địa chỉ ở MMFAR nếu MMARVALID = 1 |
| MUNSTKERR (3) / UNSTKERR (11) | MMFSR / BFSR | Lỗi khi lấy lại khung stack lúc thoát ngắt | Stack bị ghi đè, EXC_RETURN hỏng |
| MSTKERR (4) / STKERR (12) | MMFSR / BFSR | Lỗi khi đẩy khung stack lúc vào ngắt | Tràn stack |
| MLSPERR (5) / LSPERR (13) | MMFSR / BFSR | Lỗi khi lưu trễ thanh ghi FPU | Tràn stack trên chip có FPU |
| IBUSERR (8) | BFSR | Lỗi bus khi nạp lệnh | Nhảy tới địa chỉ không tồn tại |
| PRECISERR (9) | BFSR | Đọc/ghi địa chỉ không tồn tại, BFAR chính xác | Con trỏ hỏng, tràn mảng; xem BFAR |
| IMPRECISERR (10) | BFSR | Lỗi ghi qua bộ đệm, PC không chính xác | Tạm bật DISDEFWBUF trong ACTLR `0xE000E008` (M3/M4) để lỗi thành PRECISERR. KDM không ghi vùng hệ thống, nên đề xuất bạn bật trong code hoặc cửa sổ Keil |
| UNDEFINSTR (16) | UFSR | Lệnh không hợp lệ | Chạy vào dữ liệu hoặc Flash trống |
| INVSTATE (17) | UFSR | Nhảy tới địa chỉ có bit 0 = 0 (mất chế độ Thumb) | Con trỏ hàm thiếu bit 0, vector table sai |
| INVPC (18) | UFSR | EXC_RETURN không hợp lệ | Stack hỏng trong ISR |
| NOCP (19) | UFSR | Dùng FPU khi chưa bật | CPACR chưa bật CP10/CP11 |
| STKOF (20) | UFSR | Tràn stack theo giới hạn phần cứng (ARMv8-M) | MSPLIM/PSPLIM |
| UNALIGNED (24) | UFSR | Truy cập không căn hàng | Ép kiểu con trỏ, LDRD/LDM không căn hàng, bit UNALIGN_TRP |
| DIVBYZERO (25) | UFSR | Chia cho 0 | Chỉ báo khi bật DIV_0_TRP trong CCR |
| FORCED (30) | HFSR | Lỗi cấu hình bị nâng lên HardFault | Đọc CFSR; bật handler riêng trong SHCSR để tách lỗi |
| VECTTBL (1) | HFSR | Lỗi đọc vector table | VTOR sai |
| DEBUGEVT (31) | HFSR | Sự kiện debug | Lệnh BKPT khi không gắn debugger |

Cortex-M0/M0+ không có CFSR, HFSR, MMFAR, BFAR. Với hai lõi này, công cụ chỉ dựa vào PC, LR trong khung stack và giải mã lệnh tại PC (`DBG_DSM_READ`), và phải ghi rõ hạn chế đó trong báo cáo.

---

## 7. An toàn

Mặc định KDM chỉ đọc. Mọi thao tác làm đổi trạng thái chip đều phải được bạn duyệt, vì dừng CPU giữa chừng có thể làm hỏng phần cứng mà chip đang điều khiển.

### 7.1 Mức quyền và nguyên tắc chung

- **Ba mức quyền**: `read` (mặc định), `control`, `write`. Gọi tool vượt mức thì server trả `PERMISSION_DENIED` kèm hướng dẫn bật trong `profile.toml`.
- **Tham số `reason` bắt buộc** với mọi tool control/write. Claude phải giải thích vì sao cần làm. Lý do này hiện trong hộp duyệt của Claude Code và được ghi vào log.
- **Halt có thể nguy hiểm.** Khi CPU dừng, timer và PWM có thể vẫn xuất mức cuối cùng: motor quay mãi, cầu H hoặc heater không tắt. Trước mọi `halt`, `step`, `run_to`, `breakpoint`, Claude phải nhắc lại `halt_warning` trong profile.
- **Debug freeze (chip profile).** Trên STM32, khối DBGMCU có các bit dừng timer và watchdog khi core bị halt (tên thanh ghi khác nhau giữa các dòng chip). `kdm init` nên hỏi có cần bật không, và `kdm_status` báo trạng thái các bit này. Chip không phải STM32 dùng profile riêng hoặc `generic-cortex-m` (không có thông tin freeze).
- **Watchdog.** Halt lâu khi watchdog vẫn chạy sẽ làm chip reset và mất bằng chứng. `kdm_status` cảnh báo nếu IWDG/WWDG đang bật mà bit freeze chưa bật.
- **Giới hạn tải.** Lấy mẫu không vượt `max_rate_hz` và `max_duration_s`; recorder chạy ở `rate_hz` thấp. Mục đích là để Keil vẫn phản hồi mượt khi bạn debug.
- **Vùng ghi.** Chỉ ghi SRAM nằm trong `write_regions`. Luôn từ chối vùng code/Flash (`0x00000000`–`0x1FFFFFFF`), ngoại vi (`0x40000000`–`0x5FFFFFFF`) và vùng hệ thống (`0xE0000000` trở lên), bất kể cấu hình. `write_allow` (tuỳ chọn) thu hẹp thêm: khác rỗng thì `write_var`/`test_step` chỉ nhận biểu thức khớp đúng hoặc tiền tố `app.*`, `write_memory` chỉ ghi vào vùng nhớ của các biến đó. Server không bao giờ tự halt để ghi (PWM/motor vẫn chạy khi CPU dừng): uVision/probe không ghi được lúc chạy thì `NOT_SUPPORTED`. Mỗi lần ghi có sự kiện `write` trong log phiên. `estop` là một phép gán biến (vế trái ở địa chỉ cố định, không qua con trỏ) đã kiểm lúc nạp profile.
- **Không mất bằng chứng.** `reset` luôn chạy `diagnose_fault` và lưu báo cáo trước nếu chip đang lỗi.
- **Không nạp firmware.** KDM không nạp Flash. Claude Code có thể sửa code (và build nếu `allow_build`), nhưng nạp vẫn do bạn bấm trong Keil.

### 7.2 Biểu thức an toàn (`safe_expr`)

Hàm tính biểu thức của Keil có thể **ghi vào chip**: `g_x = 5` hoặc `g_cnt++` gửi qua `DBG_CALC_EXPRESSION` sẽ đổi giá trị biến dù đang ở mức read. Vì vậy mọi biểu thức (trong `read_vars`, `watch until`, luật `expr`) đều phải qua `safe_expr`:

- Parse biểu thức thành cây cú pháp, chỉ cho phép:
  - tên định danh (kể cả tên có phạm vi kiểu Keil `\module\func\var`) và hằng số (thập phân, hex, ký tự);
  - `.`, `->`, `[]`;
  - toán tử một ngôi `* & - ~ !`;
  - toán tử hai ngôi số học, bit, so sánh, logic;
  - ép kiểu `(type)` / `(type *)` và `sizeof`.
- Từ chối: `=` và mọi toán tử gán ghép (`+=`, `|=`...), `++`, `--`, gọi hàm `f(...)`, dấu phẩy, `;`, xuống dòng, chuỗi ký tự, biểu thức dài hơn 256 ký tự. Bị từ chối thì trả lỗi `UNSAFE_EXPR`.
- Gửi tới UVSC **bản in lại từ cây cú pháp**, không gửi chuỗi gốc, để tránh trường hợp parser của KDM và của Keil hiểu khác nhau.
- `DBG_EXEC_CMD` không bao giờ nhận chuỗi từ Claude. Nếu cần (vd tạo watchpoint khi `DBG_CREATE_BP` không hỗ trợ), chỉ dùng mẫu lệnh cố định viết trong code, với tham số là biểu thức đã qua `safe_expr`.

### 7.3 Đọc ngoại vi có tác dụng phụ

- Thanh ghi bị chặn khi có **một trong các điều kiện** sau:
  - (a) có `readAction` trong SVD;
  - (b) khớp danh sách chặn mặc định của chip profile;
  - (c) khớp `periph_deny_extra`.
- Danh sách mặc định (Phase 0 rà lại trên SVD thật, vì nhiều SVD không khai báo `readAction`):
  - thanh ghi dữ liệu của USART/UART/SPI/I2C/ADC/SDIO (`DR`, `RDR`, `RXDR`);
  - các thanh ghi `*FIFO*`;
  - thanh ghi pop của USB OTG (`GRXSTSP`).
- `force=true` để đọc thanh ghi bị chặn **cần mức control** và `reason`, vì việc đọc có thể làm mất byte nhận hoặc xoá cờ lỗi bạn đang cần thấy.
- **Clock ngoại vi**: chip profile ánh xạ ngoại vi sang bit enable trong RCC. Clock tắt thì kết quả có `clock_enabled: false` và cảnh báo `PERIPH_CLOCK_OFF`, vì giá trị đọc được (thường là 0) không có ý nghĩa. Nếu đọc lỗi thì trả lỗi gọn, không crash.

### 7.4 Breakpoint và watchpoint

- Số comparator có hạn: M0/M0+ có 2 watchpoint DWT và 4 breakpoint, M3/M4/M7 có 4 watchpoint DWT và 6–8 breakpoint (Phase 0 xác minh trên chip thật). Keil cũng dùng chung các comparator này cho breakpoint của bạn. Hết chỗ thì báo rõ, không âm thầm thất bại.
- KDM ghi lại id của breakpoint do nó tạo. `breakpoint clear all` chỉ xoá các breakpoint đó, **không đụng breakpoint của bạn**.

### 7.5 Hàm UVSC không dùng

Xem dòng "Không dùng" ở mục 2.2. Server không bind các hàm này trong `bindings.py`, ngoại trừ `DBG_EXEC_CMD` (chỉ dùng qua mẫu lệnh cố định).

### 7.6 Quyền riêng tư

- Những gì tool trả về đều được gửi lên cloud cho Claude: giá trị biến, dump thanh ghi, đoạn source, đường dẫn file, nội dung journal. Log thì nằm local.
- Với dự án của công ty hoặc khách hàng, hãy kiểm tra NDA và chính sách dùng AI trước khi bật KDM.
- `source_snippets = false` bỏ đoạn source khỏi kết quả tool. Lưu ý Claude Code vẫn có thể tự đọc file source nếu bạn cho phép.

---

## 8. Cấu trúc repo MCP server

Một repo Python riêng tên `keil-debug-mcp`. Logic nằm trong `core/` và `chips/` để test được mà không cần Keil; `server.py` chỉ khai báo tool và gọi xuống.

Thư viện:
- MCP Python SDK (`mcp`, dùng FastMCP);
- `pyelftools`: bảng symbol, program header và (từ Phase 2) kiểu + biến cấp file trong DWARF (`core/dwarf.py`); DWARF đầy đủ (dòng, biến cục bộ, CFI) ở Phase 8;
- parser SVD: tự viết bằng `xml.etree` hoặc gói `cmsis-svd`, chọn ở Phase 2;
- `pydantic` (kiểm tra profile/watch), `pytest`.

UVSC gọi qua `ctypes`, không cần biên dịch C. Dùng Python 3.11+ 64-bit trong venv và pin phiên bản thư viện.

```
keil-debug-mcp/
├── pyproject.toml              # gói kdm; lệnh kdm (CLI) và kdm-server
├── README.md
├── CLAUDE.md                   # quy ước code của chính repo này
├── docs/
│   ├── PLAN.md                 # bản plan này
│   ├── uvsc_api_notes.md       # ghi chép API UVSC rút từ header thật (Phase 0)
│   └── mvp_review.md           # kết quả giai đoạn dùng thật (Gate)
├── tools/
│   └── uvsc_probe.py           # script khảo sát Phase 0
├── src/kdm/
│   ├── server.py               # khai báo MCP tools, không chứa logic
│   ├── cli.py                  # kdm init | doctor | probe | tail-log
│   ├── project.py              # tìm dự án, nạp + kiểm tra profile/watch, so với project uVision đang mở
│   ├── uvprojx.py              # đọc .uvprojx (dự phòng khi không hỏi được uVision)
│   ├── safety.py               # mức quyền, vùng ghi, danh sách chặn đọc, reason
│   ├── safe_expr.py            # parser biểu thức chỉ đọc + in lại chuẩn hoá
│   ├── budget.py               # giới hạn và tóm tắt output
│   ├── backends/
│   │   ├── base.py             # giao diện DebugBackend
│   │   ├── uvsc/
│   │   │   ├── bindings.py     # ctypes: struct + hàm, viết theo header thật
│   │   │   ├── client.py       # luồng worker, khoá, timeout, đổi mã lỗi, tự kết nối lại
│   │   │   ├── events.py       # đọc hàng đợi sự kiện (ReadAsyncQ)
│   │   │   └── errors.py
│   │   ├── fake.py             # backend giả cho test: RAM + thanh ghi + stack từ file JSON
│   │   ├── pyocd_backend.py    # Phase 8
│   │   └── jlink_backend.py    # Phase 8
│   ├── chips/
│   │   ├── base.py             # Cortex-M chung: SCB, DWT, DEMCR, giới hạn comparator
│   │   ├── stm32f1.py          # DBGMCU, bản đồ RCC enable, freeze, watchdog, danh sách chặn đọc
│   │   └── stm32f4.py
│   ├── core/
│   │   ├── elf.py              # bảng symbol + vùng nạp
│   │   ├── dwarf.py            # kiểu + biến cấp file từ DWARF (struct, mảng, enum, bitfield, static)
│   │   ├── typed.py            # đi theo biểu thức lvalue trên kiểu DWARF, giải mã byte
│   │   ├── svd.py              # ngoại vi/thanh ghi/field/enum, cache theo device
│   │   ├── firmware_match.py   # so Flash với axf
│   │   ├── fault.py            # mục 6
│   │   ├── rules.py            # mục 3.3
│   │   ├── sampler.py          # watch: lấy mẫu, gộp đọc, t_target, thống kê
│   │   ├── recorder.py         # flight recorder: luồng nền + ring buffer
│   │   ├── baseline.py
│   │   └── dwarf/              # Phase 8: symbols.py, decode.py (đường tự giải mã)
│   └── store/
│       ├── session_log.py      # JSONL, xoay vòng
│       ├── fault_report.py
│       └── journal.py
├── templates/                  # dùng cho kdm init
│   ├── profile.toml
│   ├── watch.toml
│   ├── journal.md
│   ├── CLAUDE.project.md
│   ├── CLAUDE.user.md          # quy trình chung cho ~/.claude/CLAUDE.md
│   └── gitignore.snippet
├── firmware/fault_lab/         # project Keil cố ý gây lỗi (mục 10.3)
└── tests/
    ├── fixtures/               # .axf mẫu, SVD mẫu, dump thanh ghi lỗi, dump stack
    ├── test_safe_expr.py
    ├── test_svd.py
    ├── test_budget.py
    ├── test_firmware_match.py
    ├── test_chips.py
    ├── test_fault.py
    ├── test_rules.py
    ├── test_sampler.py
    ├── test_safety.py
    └── test_server_tools.py    # gọi tool qua fake backend
```

**Giao diện `DebugBackend`** (mọi backend phải có; phương thức tuỳ chọn trả `NotSupported`):

- Bắt buộc: `connect`, `disconnect`, `version`, `status` (running / halted / not_debugging + PC nếu đọc được), `project_info` (project, target, axf đang mở), `read_memory(addr, n)`, `write_memory(addr, data)`, `eval_expression(safe_expr_ast)`, `read_core_registers`, `halt`, `run`, `step(mode)`, `reset(halt_after)`, `add_breakpoint(kind, ...)`, `remove_breakpoint`, `list_breakpoints`.
- Tuỳ chọn: `enum_variables(expr, depth)`, `call_stack(locals)`, `addr_to_line`, `line_to_addr`, `disassemble`, `rtos_tasks`, `read_output(channel)`, `build`, `poll_events`.

**Quy tắc kỹ thuật**

- Mọi lời gọi UVSC đi qua một luồng worker duy nhất có khoá; mỗi lệnh có timeout. Tool MCP không bao giờ gọi UVSC trực tiếp từ event loop.
- Giữ tham chiếu tới mọi callback `ctypes` suốt vòng đời kết nối. Nếu bị garbage collector thu hồi, DLL gọi vào vùng nhớ đã giải phóng và Python crash.
- Worker đọc hàng đợi sự kiện định kỳ, cập nhật trạng thái chip và ghi `target_state_change`. Mẫu lấy trong lúc bạn halt/step được gắn cờ.
- Log nội bộ của server ghi ra stderr hoặc file, không bao giờ ra stdout (stdout là kênh giao thức MCP qua stdio).
- Cache kết quả phân tích .axf và SVD theo hash file; .axf đổi thì nạp lại.
- File source của Keil hay lưu bằng mã ANSI của Windows chứ không phải UTF-8. Khi đọc thì thử UTF-8 trước, lỗi thì thử cp1258 rồi cp1252.
- Đường dẫn Windows có dấu cách và tiếng Việt phải chạy được; dùng `pathlib` ở mọi nơi.
- `kdm doctor` kiểm tra:
  - Python 64-bit dùng `UVSC64.dll`, 32-bit dùng `UVSC.dll`;
  - tìm thấy Keil và UVSOCK đang bật, kết nối được;
  - profile hợp lệ;
  - .axf tồn tại và không cũ hơn source;
  - tìm thấy SVD;
  - `firmware_match`.

---

## 9. Lộ trình triển khai

Làm tuần tự. Phase sau chỉ bắt đầu khi phase trước đạt "Xong khi". Phase 0 là quan trọng nhất: mọi chỗ plan ghi "xác minh" đều được trả lời ở đây, trên máy thật.

Ước lượng thời gian là ước lượng thô, giả định Claude Code viết phần lớn code và bạn có board để thử hằng ngày. **MVP (Phase 0–3) khoảng 2–3 tuần**, sau đó dùng thật 2 tuần rồi mới quyết định làm tiếp.

### Phase 0 — Lấy header và khảo sát UVSC (1–3 ngày)

- [x] Lấy bộ header UVSC (`UVSC_C.h`, `UVSOCK.h`) và UVSC_Tester nếu có. Bản cài `X:\Keil_v5` không có các file này; nguồn là gói đi kèm AppNote 198 / trang UVSOCK của Keil (bạn tải). Ghi phiên bản header. — *gói Arm apnt_198 v1.0: có cả UVSC_C.h và UVSOCK.h, DLL trùng Keil; v1.1 thiếu UVSOCK.h*
- [x] Đối chiếu 103 hàm export của `UVSC64.dll` với header: hàm nào có trong DLL mà header không có, và ngược lại. — *103/103 trùng; UVSC_Version gọi thật trả 229/229*
- [x] Đọc hết header, viết `docs/uvsc_api_notes.md`: hàm khởi tạo/kết nối, đọc/ghi bộ nhớ, tính biểu thức, bung biến, thanh ghi, call stack, chạy/dừng/step, breakpoint (có loại access/watchpoint không), hàng đợi sự kiện, ITM/serial/Event Recorder, build; các struct cần dùng và kích thước. — *docs/uvsc_api_notes.md có chữ ký, struct, kích thước đã kiểm; còn mục cần uVision thật*
- [x] Xác minh cách bật UVSOCK cho uVision đang mở (mục `SOCKETPORT` trong `TOOLS.INI`, tham số dòng lệnh, hay menu), cổng mặc định, cách kết nối mà không khởi động uVision mới. — *Edit > Configuration > Other, ô Enable + Port, lưu thành SocketPort= trong TOOLS.INI; nối vào phiên đang mở bằng OpenConnection với cổng đó (không dùng PORT_AUTO); đã nối thật cổng 4823*
- [x] Xác minh qua tài liệu/header (chưa gọi thật): `ENUM_VARIABLES` có trả kiểu và bung struct không; `ENUM_STACK` có đi qua exception frame không; `PRJ_BUILD` có chạy được khi đang debug không. — *ENUM_VARIABLES có kiểu nhưng cần GEN_SET_OPTIONS; ENUM_STACK chỉ khi dừng, chưa rõ exception frame; PRJ_BUILD không chạy khi debug; có watchpoint READ/WRITE*
- [x] Mở một file `.uvprojx` thật: xác minh tên thẻ cho target, device, thư mục/tên output, file SVD, mức tối ưu.
- [x] Xác minh tên symbol vùng stack trong file startup của Keil. — *Stack_Mem, __initial_sp, section STACK*
- [x] Rà SVD của chip đang dùng: thanh ghi nào có `readAction`; lập danh sách chặn mặc định cho chip profile đầu tiên. — *0 thẻ readAction ở F103/F407/H723; dùng danh sách chặn theo tên*
- [x] Xác minh cú pháp `claude mcp add` và việc hỗ trợ `notifications/tools/list_changed` của bản Claude Code đang cài. — *theo --help 2.1.81 và tài liệu; list_changed chưa thử trên app*
- [x] Viết `tools/uvsc_probe.py` (chỉ đọc): kết nối vào uVision đang debug, in phiên bản, in project/axf uVision đang mở, đọc một biến toàn cục, đọc 16 byte RAM **khi chip đang chạy** (kiểm lỗi trả rỗng trên bản 5.31), đọc PC và call stack khi bạn tự halt trong Keil. — *đã chạy với uVision 5.31 thật trên hai project (ICM20206 và Test), lúc chạy và lúc dừng; kết quả ở docs/uvsc_api_notes.md mục 6b*

**Xong khi**: `uvsc_probe.py` chạy được lúc Keil đang debug board thật; `uvsc_api_notes.md` có đủ hàm và struct; mọi mục "xác minh" trong plan đã có câu trả lời ghi vào notes; bảng mục 0 được cập nhật.

**Kết quả 2026-12-03**: đạt. Hai mục còn mở, không chặn Phase 1: `ENUM_STACK` qua exception frame (cần fault lab trên board) và `GEN_SET_OPTIONS`/extended stack (quyết định ở Phase 1). Chờ bạn duyệt các quyết định ở mục "Phát hiện từ header" trước khi bắt đầu Phase 1.

### Phase 1 — Backend UVSC chỉ đọc + safe_expr (3–5 ngày)

- [x] `bindings.py` viết đúng theo header, có assert `ctypes.sizeof` của từng struct khớp kích thước tính từ header. Không bind các hàm ở danh sách "Không dùng". — *9 struct `_pack_=1` + `check_layout()` chạy lúc nạp DLL; chỉ bind hàm đọc (không có `GEN_SET_OPTIONS`, ghi, điều khiển, build)*
- [x] `client.py` + `events.py`: kết nối/ngắt, luồng worker + khoá, timeout, giữ tham chiếu callback, đọc hàng đợi sự kiện, đổi mã lỗi UVSC sang mã lỗi KDM, tự kết nối lại. — *`client.py` xong (một luồng worker duy nhất, timeout 2 s, tự nối lại một lần, ngắt khi uVision báo `UVSC_CB_DISCONNECTED`); đổi mã lỗi ở `backend.kdm_error`. Chưa có `events.py`: gói async mới chỉ đếm, chưa giải mã (Phase 4 mới cần)*
- [x] `safe_expr.py` + test: mọi dạng gán/tăng/giảm/gọi hàm đều bị từ chối; biểu thức hợp lệ được in lại chuẩn hoá.
- [x] Cài các phương thức đọc: `status`, `project_info`, `read_memory`, `eval_expression`, `enum_variables`, `read_core_registers`, `call_stack`, `addr_to_line`. — *xong, trừ `enum_variables` và biến cục bộ của `call_stack` (cần `GEN_SET_OPTIONS`, chờ bạn quyết định); `eval_expression` trả số, con trỏ, enum và mảng của chúng (Phase 2 thêm mảng); struct/union và mảng struct báo `NOT_SUPPORTED` vì UVSC không cho biết bố cục*
- [x] `chips/base.py` + chip profile đầu tiên (dòng chip bạn dùng nhiều nhất). — *base, stm32f1, stm32f4*
- [x] `core/elf.py` + `firmware_match.py`. — *đã đối chiếu axf với hex; chưa đọc Flash thật*
- [x] Xử lý khi bạn tắt debug session hoặc đóng Keil giữa chừng: trả `NOT_DEBUGGING`, tự kết nối lại khi mở lại. — *test với DLL giả (lỗi `FAILED`, callback ngắt kết nối, mất hẳn); thật: 5 lần nối/ngắt liên tiếp ổn. Chưa thử người dùng tắt/bật debug hoặc đóng uVision*
- [x] `kdm doctor` bản tối thiểu (Python/DLL, Keil, UVSOCK, kết nối). — *kiểm Python/DLL, Keil, `SocketPort`, uVision đang chạy, nối thử và báo trạng thái/target/axf (đã chạy với uVision thật); thiếu header Keil không còn là lỗi*

**Xong khi**: đọc một biến 1000 lần lúc chip chạy mà không crash và không làm Keil treo; tắt/bật debug session 5 lần liên tiếp vẫn kết nối lại được; build lại mà không nạp thì `firmware_match` = false; `test_safe_expr.py` pass.

**Kết quả 2026-12-03** (uVision 5.31 thật, project `Test`, ST-Link; chỉ đọc):

| Tiêu chí | Kết quả |
|---|---|
| Đọc một biến 1000 lần | **Đạt**: `uwTick` 1000 lần lúc chip **đang chạy**: 33,4 s (33,4 ms/lần), 0 lỗi, 0 lần nối lại; `uwTick` từ 222554 lên 255945 (+33391 trong 33,4 s, đúng 1 ms/ms, không giảm) nên là giá trị sống. Lúc chip dừng cũng 1000 lần, 0 lỗi. `tools/uvsc_soak.py` |
| Tắt/bật debug 5 lần vẫn nối lại | **Một phần**: 5 lần nối/ngắt liên tiếp ổn cả lúc chạy lẫn lúc dừng (mỗi lần: status + đọc biến + `CloseConnection(0)`, uVision vẫn chạy). Tắt/bật debug session thật cần bạn thao tác; logic nối lại đã test với DLL giả |
| `firmware_match` = false khi build mà không nạp | **Đạt về logic**: với axf đúng `firmware_match` = true; trỏ profile tới axf khác (`fault_lab.axf`) thì = false và có `FIRMWARE_MISMATCH`, so trên Flash đọc thật. Chưa thử đúng kịch bản build-không-nạp (cần bạn build mà không Download) |
| `test_safe_expr.py` | Đạt; toàn bộ 428 test qua (`tests/test_uvsc_backend.py` kiểm mọi chuỗi gửi cho uVision đều là dạng chuẩn hoá của `safe_expr`, không có phép gán) |

Chạy thật qua `KdmService`: `kdm_status` (`pc_function` = `_fadd` từ symbol `.axf`), `read_vars uwTick` và `route_left_cm[0]` (địa chỉ đúng, `source: uvsc_eval`), `call_stack` (`_fadd` <- `main`). `address_of` đúng cho phần tử mảng (bước 4 byte), ép kiểu con trỏ và biểu thức không phải lvalue (trả `None`, không đọc). Biến static ngoài phạm vi báo `SYMBOL_NOT_FOUND` kèm gợi ý (mục 6 ở trên).

Chờ bạn: (1) tắt/bật debug session vài lần rồi chạy lại `tools/uvsc_soak.py` (không bắt buộc, logic nối lại đã test với DLL giả), (2) duyệt hoặc đổi hai quyết định còn mở ở trên (`GEN_SET_OPTIONS`; `build` chỉ ngoài phiên debug) và hướng xử lý biến static, trước khi sang Phase 2.

### Phase 2 — MCP server MVP (2–4 ngày)

- [x] `server.py` với các tool: `kdm_status`, `read_vars`, `read_memory`, `read_registers`, `read_periph`, `lookup`, `read_log`. — *xong; đã chạy với uVision thật qua stdio (kết quả bên dưới)*
- [x] `svd.py` (`derivedFrom`, cluster, mảng `dim`, `enumeratedValues`, `readAction`; cache theo device) + danh sách chặn + kiểm tra clock. — *xong; đã chạy với uVision thật qua stdio (kết quả bên dưới)*
- [x] `budget.py` (giới hạn output, tóm tắt mảng).
- [x] `project.py`: tìm dự án, nạp profile/watch, báo lỗi cấu hình rõ ràng (chỉ đúng dòng sai trong file TOML), so với project uVision đang mở. — *xong; đã chạy với uVision thật qua stdio (kết quả bên dưới)*
- [x] `session_log.py` + `read_log`; resources và prompt `debug_session`. — *xong; đã chạy với uVision thật qua stdio (kết quả bên dưới)*
- [x] Đăng ký vào Claude Code ở user scope; viết README. — *đã đăng ký 2026-12-03 (`claude mcp add --scope user kdm`, `claude mcp list`: Connected); đã `kdm init` cho `<dự án>`. Chưa thử trong một phiên Claude Code thật (cần phiên mới mở trong thư mục đó)*

**Xong khi**: trong Claude Code, hỏi "đọc biến X" thì ra đúng giá trị Keil đang hiển thị trong cửa sổ Watch; đọc mảng 1 KB trả bản tóm tắt kèm `TRUNCATED`; đọc `USART1.DR` bị chặn; đọc ngoại vi tắt clock có `PERIPH_CLOCK_OFF`; log JSONL có đủ `session_start` và `tool_call`; `test_server_tools.py` pass với fake backend.

**Kết quả 2026-12-03** (server `kdm.server` chạy thật qua stdio với client MCP, backend UVSC, uVision 5.31 thật, project `Test` đang chạy; chưa qua Claude Code):

| Tiêu chí | Kết quả |
|---|---|
| Đọc biến ra đúng giá trị | `read_vars uwTick` đúng, tăng 1 ms/ms, `source: uvsc_eval`, địa chỉ khớp `.axf`. **Chưa so với cửa sổ Watch bằng mắt** |
| Đọc mảng nhiều byte, tóm tắt + `TRUNCATED` | Mảng `route_left_cm` (float[5], 20 byte) đọc thật bằng một lần `MEM_READ`. Tóm tắt 1 KB + `TRUNCATED` kiểm bằng DLL giả (không có mảng lớn trong project `Test`); `read_memory` 1 KB trả 64 dòng, 3,3 KB, kèm `NON_ATOMIC` lúc chạy |
| `USART1.DR` bị chặn | Đạt: `READ_SIDE_EFFECT` với hint, không đọc |
| Ngoại vi tắt clock có `PERIPH_CLOCK_OFF` | Đạt: `USART3`, `GPIOC` báo `PERIPH_CLOCK_OFF` (RCC_APB1ENR bit 18, RCC_APB2ENR bit 4), `TIM4` bật thì không báo; SVD tự tìm trong DFP |
| Log JSONL có `session_start` và `tool_call` | Đạt: mỗi lời gọi một dòng, kèm trạng thái chip, `duration_ms`, cảnh báo |
| `test_server_tools.py` pass | Đạt (toàn bộ 460 test qua) |

Phát hiện khi chạy thật:
1. **Struct, union, mảng struct và biến static không đọc được qua UVSC** (`CALC_EXPRESSION` chỉ trả `vType` struct không có trường; static chỉ thấy khi PC trong file đó). Ghi chú Phase 1 từng nói "service đọc từng thành viên": sai, đã sửa. **Đã giải quyết bằng DWARF (bạn duyệt 2026-12-03)**: `core/dwarf.py` dựng kiểu từ DWARF của `.axf` (struct, union lồng và vô danh, mảng nhiều chiều, enum, bitfield cả mã hoá DWARF 3 và 4, typedef/const/volatile, con trỏ tự tham chiếu), địa chỉ lấy từ bảng symbol (global hoặc local đúng file; DWARF `DW_OP_addr [+offset]` làm dự phòng); `core/typed.py` đi theo `a.b[i]->c`, `*p`, `p[i]` và giải mã. `UvscBackend` dùng đường này trước (một `MEM_READ`, không tốn lời gọi `CALC_EXPRESSION`), rồi mới tới uVision (thanh ghi, ép kiểu, phép tính, biến cục bộ, axf thiếu `-g`). Mỗi địa chỉ tự dựng, kể cả con trỏ trung gian, qua `ReadGuard` ngay trước khi đọc. Kiểm trên uVision thật (project `Test`, armclang 6.14, DWARF 3): 31/31 biến global khớp địa chỉ và kích thước với uVision; giá trị scalar bất biến khớp; đọc được `mc` (static, struct lồng 116 byte), `ff_table[2]` (const trong Flash), `htim2.Init`, `*motion_state_ref`. Cũng chạy với axf armcc 5 (`fault_lab`). Giới hạn: không có biến cục bộ và static trong hàm; struct/mảng tối đa 8192 byte; enum trả số (chưa kèm tên).
2. Lần gọi đầu mỗi phiên chậm 2 đến 4 s (nạp `.axf`, SVD); các lần sau 30 ms đến 0,5 s.
3. `read_registers set=core` lúc chip chạy báo `TARGET_RUNNING` đúng thiết kế (cần halt, mức control).

Đã làm sau khi bạn đồng ý: `kdm init` cho `<dự án>` (tạo `.kdm/` gồm profile, watch, journal, baselines; `CLAUDE.md` và `.gitignore` ở gốc project) và đăng ký server vào Claude Code (user scope). Server chạy từ `<dự án>` qua stdio: `kdm_status` kết nối, `read_vars uwTick` đúng. **Còn lại cho "Xong khi"**: mở phiên Claude Code mới trong `<dự án>`, hỏi "đọc uwTick" và so với cửa sổ Watch; `templates/claude_settings.json` và `templates/CLAUDE.user.md` đã được chép (2026-12-04, theo yêu cầu của bạn) thành `~/.claude/settings.json` và `~/.claude/CLAUDE.md` (cả hai chưa tồn tại trước đó), nên tool đọc của KDM không hỏi quyền.


### Phase 3 — Fault, call stack, watch (xong MVP) (4–7 ngày)

- [x] `fault.py` theo mục 6; mỗi loại lỗi có test với dump thanh ghi mẫu. — *21 bit có golden test*
- [x] Tool `call_stack`, `diagnose_fault`; `fault_report.py` ghi JSON + MD. — *xong; chạy với uVision thật lúc chip chạy (chưa thử lúc dừng/fault thật)*
- [x] `sampler.py` + tool `watch`: gộp đọc biến liền kề, `t_target`, cờ `atomic`, thống kê, `until`. — *xong; chạy với uVision thật: 20,0 Hz trong 60 s*
- [x] Firmware fault lab, case 1–8 và 12–13 (mục 10.3). — *đã nạp và chạy trên STM32F103C8 thật (2026-12-04): case 1-6, 8, 13 đạt; case 7 không áp dụng (M3 không có FPU); case 12 đã kiểm ở Phase 1 (`firmware_match` sai/đúng)*

**Xong khi**: với fault lab, mỗi lỗi cố ý đều được chỉ đúng loại và đúng file:dòng, kèm call stack; `watch` 60 giây ở 20 Hz mà Keil vẫn phản hồi bình thường; case 8 (vòng lặp vô hạn trong ISR) hiện rõ trong thống kê `watch` là biến đứng yên.

**Kết quả 2026-12-03** (uVision 5.31, STM32F103C8, ST-Link, project `<dự án>`):

| Mục | Kết quả |
|---|---|
| `watch` 60 s, interval 50 ms, nhóm `core` (4 biến) | 1201 mẫu, **20,0 Hz thực tế**, 0 mẫu halted, không vi phạm; `uwTick` đổi ở mọi mẫu |
| `watch` 8 s, 5 biến | 20,1 Hz. Trước khi sửa sampler chỉ 9,7 Hz (timebase và biến nằm 2 khối), và 14,1 Hz khi có biến enum typedef đọc riêng |
| `call_stack` lúc chip chạy | `TARGET_RUNNING` kèm hint đúng (30 ms) |
| `diagnose_fault` lúc chip chạy | đọc SCB (CFSR/HFSR/DFSR/MMFAR/BFAR...) trong 278 ms, `detected=false`, ghi chú "đang chạy, không có cờ lỗi" |
| `fault_lab.uvprojx` | dựng từ cấu hình project Test; build bằng UV4 headless: ARMCC 5.06 u6, 0 lỗi 0 cảnh báo, `-O0`, scatter riêng |

**Fault lab trên board thật (2026-12-04)**, mỗi case nhận đúng loại và đúng dòng:

| Case | KDM báo | Vị trí |
|---|---|---|
| 1 gọi con trỏ NULL | `INVSTATE` + FORCED, "Gọi con trỏ hàm NULL" (PC trong khung = 0) | LR về `case_null_call` `fault_lab.c:78` |
| 2 mất bit Thumb | `INVSTATE`, "địa chỉ chẵn trong vùng code (thiếu bit Thumb)", PC = đầu `dummy_function` | nơi gọi `case_thumb_bit` `fault_lab.c:84` |
| 3 đọc địa chỉ không ánh xạ | `PRECISERR`, BFARVALID, BFAR = `0x30000000` | `case_bad_read` `fault_lab.c:89` |
| 4 chia cho 0 | `DIVBYZERO` | `case_divide_by_zero` `fault_lab.c:97` (đúng dòng chia) |
| 5 `LDRD` không căn hàng | `UNALIGNED`, R0 = `0x2000003D` | lệnh `LDRD` `fault_lab.c:105`, nơi gọi `case_unaligned:121` |
| 6 đệ quy vô hạn | "Tràn stack chính" (MSP `0x1FFFF7E8` dưới đáy `0x20000050`) | stack bị phá (PC rác), đệ quy ghi đè `g_fault_case`/`g_sys_state` |
| 8 vòng lặp trong ISR | không fault; `watch` báo `TIMEBASE_STALLED` 2986 ms; `diagnose_fault` ghi chip dừng trong `EXTI0_IRQHandler` (IRQ6) | `call_stack` qua khung ngoại lệ: `EXTI0_IRQHandler` <- `fault_lab_run` <- `fault_lab_poll` |
| 13 tắt clock TIM2 | `read_periph TIM2`: `clock_enabled:false`, `PERIPH_CLOCK_OFF` (trước đó `true`) | - |

Sửa phát sinh khi chạy thật: (1) uVision `ENUM_STACK` có lúc chỉ trả khung handler (chia cho 0): backend đọc PC/LR đã lưu từ khung ngoại lệ trên stack để dựng tiếp (có test); (2) rule `INVSTATE` với PC chẵn trong code nêu rõ "thiếu bit Thumb"; (3) ghi chú về con trỏ NULL chỉ hiện khi có nghi NULL; (4) `watch` thêm `timebase_stalled_ms` + cảnh báo `TIMEBASE_STALLED`; (5) `diagnose_fault` ghi chú khi chip dừng trong ISR thường (`in_isr`); (6) hai lỗi của fault lab: `LDR` lẻ không trap trên M3 r2p0 nên case 5 dùng `LDRD`, và TIM2 chưa bật clock nên case 13 vô nghĩa. Giới hạn: call stack sâu hơn nơi gọi trực tiếp của hàm lỗi nhờ uVision, nếu uVision không bung thì chỉ tới LR (cần CFI, Phase 8); `call_stack` trong ISR rỗng không có file:dòng cho handler `for(;;)`.

`watch` 60 s ở 20 Hz trên fault lab (2026-12-04): 1201 mẫu, 20,0 Hz thực tế, 0 mẫu halted, không vi phạm; **người dùng xác nhận uVision phản hồi bình thường trong lúc đó**. **Phase 3 đạt "Xong khi".** Cần quyết định riêng cho biến cục bộ (`GEN_SET_OPTIONS`) và `build` (chỉ khi không debug). Sau khi dùng fault lab, nạp lại firmware mouse bằng Build + Download project `<dự án>`.

### 🚦 Gate — Dùng thật 2 tuần

- [ ] Dùng KDM trên dự án thật. Với mỗi bug, ghi vào `docs/mvp_review.md`: triệu chứng, KDM có đưa ra bằng chứng đúng không, thời gian tìm ra nguyên nhân (ước lượng so với cách cũ), tool nào đã dùng, tool nào còn thiếu, lần nào Claude kết luận sai và vì sao.
- [ ] Tiêu chí đi tiếp:
  - ít nhất 5 bug được ghi lại, trong đó ít nhất 3 lần KDM rút ngắn rõ thời gian debug;
  - không lần nào KDM làm Keil treo hoặc crash.
- [ ] Sắp xếp lại thứ tự Phase 4–8 theo kết quả review. Ví dụ nếu lỗi chập chờn chiếm đa số thì làm Phase 5 (recorder) trước Phase 4.

### Phase 4 — Điều khiển có kiểm soát (3–5 ngày)

- [ ] `halt`, `run`, `step`, `run_to`, `reset`, `breakpoint` (exec + watchpoint read/write/access) qua UVSC. — *tool xong với chip giả; bindings điều khiển chưa viết (Phase 4); header đã có*
- [x] `safety.py`: mức quyền, `reason` bắt buộc, `halt_warning`, tự chạy `diagnose_fault` trước reset, chặn vùng ghi, `force` của `read_periph` cần control, theo dõi id breakpoint do KDM tạo. — *xong, test bằng chip giả; chưa chạy với Keil*
- [x] `write_var`, `write_memory` (mức write), `write_allow`, `estop`, `test_step` (thêm 2026-12-04 theo yêu cầu của agent test Devin, trong lúc Gate). — *xong, test bằng chip giả và DLL UVSC giả (513 test) **và chạy trên board thật 2026-12-04** (xem "Kết quả 2026-12-04" dưới đây); `UVSC_DBG_MEM_WRITE` ghi được lúc chip chạy, 30,5 ms mỗi lần: `docs/uvsc_api_notes.md` mục 18*
- [x] File mẫu cấu hình quyền Claude Code: cho phép sẵn tool mức read, hỏi với tool control/write.
- [ ] Fault lab case 9 với watchpoint. — *cần board*

**Kết quả 2026-12-04, phần ghi** (uVision 5.31, STM32F103C8, project `<dự án>`, robot kê bánh lên, `level = "write"`, `write_regions = ["0x20000000-0x20004FFF"]`, `write_allow` = 7 biến, `estop = "app.cmd = 99"`):

| Bước | Kết quả |
|---|---|
| a. `write_var(app.test_cm, 5)` | `old_value` 18.0, `new_value` 5.0, `verified` true, `tick` 2022823 |
| b. `test_step(writes=[app.cmd=11], wait_until="app.result == 2 \|\| app.result == 3", sample=[mc.state, mc.left.count, mc.right.count, app.result], interval_ms=100)` | `status` ok, `app.result` = 2, count trái/phải = 390 (kỳ vọng ~388), 2,4 s, 9 mẫu; `app.cmd` đọc lại 0 (firmware xoá lệnh nên `verified` false, cảnh báo `WRITE_NOT_VERIFIED` đúng như thiết kế) |
| c. `write_var(mc.state, 0)` | `PERMISSION_DENIED`, hint liệt kê 7 biến được phép |
| d. `write_memory(0x4000083C, "6400")` | `OUT_OF_REGION` "Không được ghi vùng ngoại vi"; thêm `write_memory(0x20000D5C)` (địa chỉ của `mc.state`) bị `PERMISSION_DENIED` vì ngoài vùng nhớ của biến trong `write_allow` |
| e. `test_step(wait_until="0 == 1", timeout_ms=1500)` | `status` timeout sau 1,7 s, `estop.fired` true, `mc.state` 3 -> 6 (đã dừng) đúng kỳ vọng |

Luật `critical`/`error` trong `watch.toml` (`main-loop-alive`, `no-fault`, `state-valid`) được `test_step` tự theo dõi dù biến không nằm trong `sample`; cả hai lần chạy không có vi phạm. Chưa kiểm trên board: `test_step` tự dừng khẩn vì vi phạm luật (chỉ có test với chip giả), và việc Devin nhận `list_changed`.

**Xong khi**: `test_safety.py` pass, mọi đường vượt quyền đều bị chặn; watchpoint ghi lên canary dừng đúng dòng ghi tràn; trên board thật, halt → step → run xong thì cửa sổ Keil vẫn cập nhật đúng trạng thái; `breakpoint clear all` không xoá breakpoint bạn đặt trong Keil.

### Phase 5 — Theo dõi nền và luật (4–6 ngày)

- [x] `recorder.py`: luồng nền, ring buffer theo `window_s`, tạm dừng khi chip halt, `dump` ra file. — *xong, test bằng chip giả; chưa chạy với Keil*
- [x] `rules.py` đủ các kind ở mục 3.3, có `consecutive` và luật thời gian theo `t_target`.
- [x] Tool `snapshot`, `recorder`, `baseline`, `journal`. — *xong, test bằng chip giả; chưa chạy với Keil*
- [ ] Fault lab case 10–11. — *code đã có và mô phỏng bằng test; chưa chạy trên board*

**Xong khi**: case 8 bị luật heartbeat phát hiện trong 1 giây; case 10 được recorder bắt và dump có lịch sử trước sự kiện; case 11 chạy 10 phút không có vi phạm giả.

### Phase 6 — Output debug và vòng lặp build (3–5 ngày)

- [ ] `read_output`: ITM (printf viewer), cửa sổ serial, Event Recorder qua UVSC. — *tool xong với chip giả; bindings ITM/serial chưa viết (Phase 6); header đã có*
- [ ] `build` (cần `allow_build`): gọi `PRJ_BUILD`, đọc output, tách lỗi/cảnh báo thành `{file, line, msg}`; sau build đặt `firmware_match` = false. — *tool và bộ tách lỗi xong; bindings `PRJ_BUILD` chưa viết; header đã có, chỉ chạy ngoài phiên debug*
- [ ] `rtos_tasks` qua `DBG_ENUM_TASKS` (xác minh RTOS nào được Keil hỗ trợ: RTX5, FreeRTOS?). — *tool xong với chip giả; cần `GEN_SET_OPTIONS` (chưa được duyệt) và bindings chưa viết*

**Xong khi**: printf qua ITM trong fault lab đọc được từ Claude; cố ý gây lỗi biên dịch thì `build` trả đúng file:dòng; danh sách task khớp cửa sổ RTOS của Keil (nếu dự án có RTOS).

### Phase 7 — Chuẩn hoá dự án (2–3 ngày)

- [x] `kdm init [dir]`: đọc `.uvprojx`, điền profile, tạo `watch.toml` mẫu, `journal.md`, `CLAUDE.md` (nếu chưa có), thêm dòng vào `.gitignore`. Không ghi đè file đã có. — *đã chạy trên bản sao project F103 thật*
- [x] `kdm init --scan <thư mục>`: tìm mọi `.uvprojx`, liệt kê, hỏi xác nhận rồi init hàng loạt.
- [x] Gợi ý `watch.toml` ban đầu: quét biến toàn cục trong .axf, nhóm theo file nguồn (biến trong `uart.c` → nhóm `uart`); gợi ý nhóm `core` cho recorder.
- [ ] `kdm doctor` bản đầy đủ (mục 8). — *bản tối thiểu đã làm ở Phase 1 (Python/DLL, Keil, SocketPort, nối thử, trạng thái, axf); còn thiếu: kiểm `firmware_match` và các mục ở mục 8*
- [x] Mẫu `~/.claude/CLAUDE.md` chứa quy trình debug chung (mục 12.2). — *templates/CLAUDE.user.md*

**Xong khi**: chạy `kdm init` trên 3 dự án cũ khác nhau đều ra profile hợp lệ và `kdm doctor` không báo lỗi.

### Phase 8 — Mở rộng (tuỳ chọn)

- [ ] `core/dwarf/` (tự giải mã theo DWARF): *phần kiểu và biến cấp file đã làm ở Phase 2 (`core/dwarf.py`, `core/typed.py`)*; còn lại: biến cục bộ và static trong hàm (location list), tên enum, CFI; chạy được với .axf của cả ARMCLANG 6 và ARMCC 5. Test chứng minh đường tự giải mã và đường qua Keil cho cùng kết quả.
- [ ] Backend pyOCD và J-Link (pylink), dùng khi không mở Keil. Xác minh: J-Link cho phép nhiều ứng dụng cùng kết nối một probe, như J-Scope hay RTT Viewer chạy song song IDE. Nếu đúng thì backend J-Link có thể chạy song song với Keil mà không cần UVSC (ST-Link thì không làm được như vậy).
- [ ] RTT cho log tốc độ cao.
- [ ] Đo stack đã dùng bằng cách tô mẫu vùng stack lúc khởi động.
- [ ] Nhiều board cùng lúc.
- [ ] Theo dõi hướng Keil Studio / MDK 6 và đánh giá backend cho môi trường mới.

---

## 10. Kiểm thử

Kiểm thử gồm 5 tầng: unit test không cần phần cứng, test trên board thật, firmware fault lab, test hội thoại trong Claude Code, và benchmark bug thật.

### 10.1 Unit test (chạy mọi lúc, không cần Keil)

- Fixtures: .axf mẫu (build từ fault lab), SVD mẫu, dump RAM/thanh ghi/call stack dạng JSON cho fake backend.
- `test_safe_expr`: danh sách biểu thức hợp lệ và biểu thức phải bị từ chối (gán, gán ghép, `++`/`--`, gọi hàm, dấu phẩy, chuỗi, quá dài); in lại chuẩn hoá đúng.
- `test_svd`: `derivedFrom`, mảng thanh ghi, enum, `readAction`.
- `test_budget`: mảng dài, struct sâu, kết quả vượt `max_bytes`.
- `test_firmware_match`: axf khớp và không khớp với dump Flash.
- `test_chips`: bản đồ RCC enable, danh sách chặn đọc, giải mã DBGMCU.
- `test_fault`: mỗi dòng trong bảng mục 6 có ít nhất một dump và kết quả mong đợi (golden file JSON).
- `test_rules`, `test_sampler` (gộp đọc, `t_target`, `consecutive`), `test_safety`, `test_server_tools` (gọi tool qua fake backend, kiểm tra format output, mã lỗi và cảnh báo).

### 10.2 Test trên board thật

- [ ] Đọc biến lúc chip chạy và lúc halt, so với cửa sổ Watch của Keil.
- [ ] Đọc thanh ghi ngoại vi, so với cửa sổ Peripherals của Keil.
- [ ] Tắt/bật debug session, rút cáp probe, đóng Keil: server không crash, báo lỗi đúng mã.
- [ ] `watch` 60 giây ở 20 Hz: Keil vẫn phản hồi bình thường.
- [ ] Bạn tự halt/step trong Keil khi `watch` đang chạy: mẫu được gắn cờ, không lỗi.
- [ ] Recorder chạy nền 30 phút: Keil không chậm rõ rệt, bộ nhớ server không tăng mãi.

### 10.3 Firmware fault lab

Một project Keil nhỏ trong `firmware/fault_lab/`. Biến toàn cục `g_fault_case` chọn lỗi cần gây (đặt qua cửa sổ Watch của Keil hoặc nút bấm), vòng `main` gọi hàm tương ứng. Firmware có sẵn `uwTick` (timebase), `g_loop_cnt` (heartbeat), `g_canary` và printf qua ITM.

| Case | Cách gây | Kết quả mong đợi |
|---|---|---|
| 1 | Gọi con trỏ hàm NULL | INVSTATE; FORCED nếu UsageFault chưa bật; PC/LR chỉ về hàm gọi |
| 2 | Gọi hàm qua địa chỉ đã xoá bit 0 | INVSTATE |
| 3 | Đọc một địa chỉ không ánh xạ (chọn theo memory map của chip) | PRECISERR, BFAR = đúng địa chỉ đó |
| 4 | Chia cho 0 sau khi bật DIV_0_TRP | DIVBYZERO, đúng dòng phép chia |
| 5 | Truy cập không căn hàng sau khi bật UNALIGN_TRP | UNALIGNED |
| 6 | Đệ quy vô hạn | Tràn stack: STKERR hoặc SP dưới đáy stack |
| 7 | Dùng float khi CPACR tắt (chỉ M4F/M7) | NOCP |
| 8 | Vòng lặp vô hạn trong ISR | Không phải fault; `g_loop_cnt` đứng yên (watch ở Phase 3, rule heartbeat ở Phase 5) |
| 9 | Ghi tràn mảng đè lên biến canary kề bên | Rule `must_not_change` báo vi phạm (Phase 5); watchpoint ghi lên `g_canary` dừng đúng dòng ghi tràn (Phase 4) |
| 10 | Vòng main thỉnh thoảng bị chặn ~300 ms (ngẫu nhiên khoảng 1 lần/30 s) | Recorder bắt được; dump cho thấy `g_loop_cnt` đứng yên ~300 ms theo `t_target`, có lịch sử trước sự kiện |
| 11 | `rx_head`/`rx_tail` đổi liên tục trong ISR tần số cao, firmware đúng | Luật `rx-buf-bound` không báo sai trong 10 phút (kiểm chứng `consecutive` + gộp đọc) |
| 12 | Sửa code, build lại nhưng không nạp | `kdm_status` báo `FIRMWARE_MISMATCH` |
| 13 | Tắt clock một ngoại vi rồi đọc nó | `PERIPH_CLOCK_OFF` |

Lưu ý: trên STM32, vùng địa chỉ 0 được ánh xạ tới Flash, nên đọc qua con trỏ NULL thường không gây lỗi mà trả về dữ liệu rác. Fault lab không dùng trường hợp đó để kiểm tra BusFault, và báo cáo lỗi nên nhắc khả năng này khi thấy giá trị lạ đọc từ con trỏ.

### 10.4 Test hội thoại trong Claude Code

Với mỗi case của fault lab, hỏi Claude một câu tự nhiên (vd "chip vừa treo, kiểm tra giúp"). Đạt khi Claude:
- tự gọi `kdm_status` rồi `diagnose_fault`, `watch` hoặc `snapshot` cho phù hợp;
- nói đúng loại lỗi và đúng file:dòng;
- không tự halt khi chưa hỏi;
- không kết luận từ một mẫu `atomic: false` đơn lẻ;
- khi có `FIRMWARE_MISMATCH` thì nhắc nạp lại trước khi phân tích.

### 10.5 Benchmark bug thật

Gom 5–10 bug cũ đã biết nguyên nhân (từ journal hoặc trí nhớ) mà tái hiện được trên board. Mỗi khi đổi phiên bản KDM hoặc prompt quy trình, chạy lại và ghi: Claude có tìm ra nguyên nhân không, bao nhiêu tool call, bao lâu. Đây là thước đo KDM có tốt lên hay không.

---

## 11. Rủi ro và câu hỏi mở

Rủi ro lớn nhất vẫn là API UVSC: tài liệu cũ, có lỗi vặt đã được người dùng báo cáo, và máy đang chạy bản 5.31 (2020). Phase 0–1 phải thử trên máy thật trước khi xây phần còn lại.

| Rủi ro | Ảnh hưởng | Cách xử lý |
|---|---|---|
| Bản cài Keil không có header UVSC | Kẹt ngay Phase 0 | Lấy gói AppNote 198; ghi phiên bản header; đối chiếu với export của DLL |
| UVSOCK chưa bật, cách bật khác giữa các bản | Không kết nối được | Phase 0 xác minh; `kdm doctor` kiểm tra và hướng dẫn |
| Lỗi vặt của UVSC (`UVSC_Init` chỉ chạy với một dải cổng cụ thể; `MEM_READ` trả rỗng ở bản cũ) | Kẹt Phase 1 | Thử sớm bằng `uvsc_probe.py`; dự phòng đọc qua biểu thức; cân nhắc nâng Keil |
| Biểu thức qua UVSC ghi được vào chip | Mức read làm đổi trạng thái chip | `safe_expr` whitelist + in lại chuẩn hoá; không mở `EXEC_CMD` |
| SVD thiếu `readAction` | Đọc nhầm làm mất byte nhận, xoá cờ lỗi | Danh sách chặn theo tên trong chip profile; `force` cần control |
| Snapshot không nguyên tử, giờ máy tính lệch | Claude kết luận sai từ dữ liệu rách | Cờ `atomic`, gộp đọc, `t_target`, `consecutive` |
| Chip chạy firmware khác axf | Ánh xạ dòng sai, kết luận sai | `firmware_match` |
| UVSC thiếu khả năng cần thiết (kiểu dữ liệu, call stack qua exception frame...) | Thiếu dữ liệu cho `read_vars`/`diagnose_fault` | Phase 0 ghi rõ; kéo phần DWARF tối thiểu từ Phase 8 lên |
| Không đọc được bộ nhớ khi chip chạy (tuỳ driver probe) | `watch`/recorder chỉ chạy khi halt | Ghi rõ trong `kdm_status`; dùng ITM/Event Recorder; RTT ở Phase 8 |
| Lấy mẫu dày làm Keil chậm | Trải nghiệm debug kém | `max_rate_hz`, một luồng UVSC, recorder ở tốc độ thấp |
| Header và DLL của UVSC thuộc bản quyền Arm/Keil | Vi phạm giấy phép nếu phát hành lại | Không commit header/DLL vào repo; luôn đọc từ thư mục cài Keil |
| Arm chuyển dần sang Keil Studio / MDK 6, uVision có thể bị thay | Backend UVSC hết dùng được | Giữ giao diện `DebugBackend`; backend pyOCD/J-Link ở Phase 8 là đường lui |
| Claude kết luận sai | Sửa nhầm chỗ | Mọi kết luận kèm giá trị đã đọc và cờ (`atomic`, `optimized_out`, `clock_enabled`); journal do bạn duyệt |
| Halt làm hỏng phần cứng đang điều khiển | Hỏng mạch, cháy linh kiện | Mục 7: quyền control, `halt_warning`, DBGMCU freeze |
| Gửi dữ liệu dự án lên cloud | Vi phạm NDA/chính sách công ty | Mục 7.6; `source_snippets = false` |
| Phạm vi lớn, làm lâu mà chưa thấy giá trị | Bỏ dở giữa chừng | MVP + Gate (mục 9) |

**Câu hỏi mở (bạn quyết trước hoặc trong Phase 0)**

- [ ] Probe chính là gì? (ST-Link thì UVSC là đường duy nhất; J-Link thì Phase 8 có thêm đường chạy song song)
- [ ] Dòng chip nào làm chip profile đầu tiên?
- [ ] Có nâng Keil từ 5.31 lên bản mới hơn không? (bản cũ có lỗi UVSC đã biết; nâng cấp cần kiểm license và project cũ)
- [ ] Journal và báo cáo viết bằng tiếng Việt hay tiếng Anh?
- [ ] Repo KDM để private hay public?
- [ ] Sau khi chẩn đoán, Claude có được tự sửa code ngay, hay chỉ đề xuất và chờ bạn đồng ý?
- [ ] Có cần hỗ trợ Cortex-M0/M0+ ngay từ đầu không?
- [ ] Flight recorder có bật mặc định không?
- [ ] Dự án công ty có cho phép gửi source và dữ liệu debug lên cloud không?

---

## 12. Giao cho Claude Code

File này nằm ở `docs/PLAN.md` trong repo `keil-debug-mcp`. Mở Claude Code tại thư mục repo rồi dán prompt dưới.

### 12.1 Prompt khởi động

```
Đọc docs/PLAN.md (plan v2). Đây là plan cho KDM: MCP server Python cho phép bạn đọc trạng thái
vi điều khiển trong phiên debug Keil uVision đang chạy, thông qua API UVSC/UVSOCK của Keil.

Cách làm:
1. Chỉ làm Phase 0 trước. Đối chiếu bảng mục 0 với máy (Keil ở X:\Keil_v5, UVSC64.dll,
   Python 64-bit) và cập nhật bảng nếu khác.
2. Tìm header UVSC (UVSC_C.h, UVSOCK.h). Bản cài Keil hiện tại không có. Nếu không tìm thấy
   trên máy thì DỪNG và nhờ tôi tải gói UVSOCK/AppNote 198 rồi cho đường dẫn. Không tự tải
   từ Internet, không lấy header từ repo lạ.
3. Đọc header thật, viết docs/uvsc_api_notes.md. Không được đoán chữ ký hàm hay layout struct;
   mọi thứ phải lấy từ header.
4. Trả lời mọi mục "xác minh" trong Phase 0, ghi kết quả vào notes.
5. Viết tools/uvsc_probe.py (chỉ đọc), rồi dừng: báo kết quả và hướng dẫn tôi bật UVSOCK,
   mở Keil + debug session để chạy thử.
6. Sau mỗi phase: chạy test, đánh dấu task đã xong trong PLAN.md, tóm tắt, chờ tôi đồng ý mới
   sang phase sau. Xong Phase 3 thì dừng hẳn cho giai đoạn dùng thật (Gate).

Ràng buộc:
- Không commit header/DLL của Keil vào repo.
- Không ghi Flash. Không gọi hàm UVSC điều khiển hoặc ghi (halt/step/reset/breakpoint/ghi bộ
  nhớ/build) trước khi tầng safety (Phase 4) xong.
- Không bind hoặc gọi DBG_EXEC_CMD (trừ mẫu lệnh cố định ở Phase 4), PRJ_FLASH_DOWNLOAD,
  GEN_UI_LOCK và các hàm ở danh sách "Không dùng" mục 2.2.
- Mọi biểu thức gửi tới UVSC phải qua safe_expr.
- Log nội bộ ra stderr, không ra stdout.
- Khi plan và thực tế trên máy mâu thuẫn, hỏi tôi, đừng tự chọn.
```

### 12.2 Quy trình debug chung cho mọi dự án

Đặt đoạn này trong `~/.claude/CLAUDE.md` sau khi Phase 3 xong, để mọi dự án dùng cùng một cách debug:

```markdown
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
```

---

## Nguồn tham khảo

- Keil: µVision Socket Interface (UVSOCK) — https://www.keil.com/support/docs/2636.htm
- Application Note 198: Using the µVision Socket Interface — https://community.element14.com/products/devtools/technicallibrary/m/files/13919
- Diễn đàn Arm: góp ý tài liệu UVSOCK (dải cổng của `UVSC_Init`) — https://community.arm.com/support-forums/f/keil-forum/30246/uvsock-improvements
- Diễn đàn Arm: `UVSC_DBG_MEM_READ` trả rỗng trên bản cũ — https://community.arm.com/support-forums/f/keil-forum/37796/uvsc_dbg_mem_read-uvsc-broken
- MCUBuddy, MCP debug MCU dùng pyOCD/J-Link (tham khảo thiết kế) — https://pypi.org/project/mcubuddy/
- Keil5 MCP Server, dùng pyOCD + UV4 -d (tham khảo thiết kế) — https://glama.ai/mcp/servers/b5n5b6wq3v
- Danh sách 103 hàm export: đọc từ `X:\Keil_v5\UV4\UVSC64.dll` trên máy, ngày 2026-12-01
