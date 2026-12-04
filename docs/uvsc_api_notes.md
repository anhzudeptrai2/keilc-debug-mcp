# Ghi chép Phase 0: môi trường và UVSC

Cập nhật 2026-12-03. Chỉ ghi điều đã kiểm trên máy này hoặc đọc từ tài liệu nêu rõ nguồn.

## 1. Trạng thái

Phase 0 **đạt** (2026-12-03): probe chạy trên uVision 5.31 thật, nối vào phiên debug đang mở, đọc biến, RAM, PC, call stack lúc chip chạy và lúc dừng (kết quả ở mục 6b). Còn hai mục mở ở mục 13: `ENUM_STACK` qua exception frame (cần fault lab trên board) và `GEN_SET_OPTIONS`. Phase 1 (backend UVSC chỉ đọc) đã viết và chạy được trên uVision thật: xem mục 14. Hai quyết định ở mục 7 (`GEN_SET_OPTIONS`, `build` ngoài phiên debug) vẫn chờ bạn.

## 2. Nguồn header: hai gói của Arm, chỉ dùng v1.0

Trang chính thức: https://support.arm.com/documentation/kan198/latest/ (Application Note 198; trang cũ keil.com chuyển hướng về đây). Cả hai gói tải về 2026-12-03 với sự cho phép của người dùng, không chạy file nào trong gói.

| | v1.0 (Superseded) | v1.1 (Latest) |
|---|---|---|
| Link | `https://documentation-service.arm.com/static/611c28e3674a052ae36c77dd?token=` | `https://documentation-service.arm.com/static/678911ba3f2a9a07789e22e7?token=` |
| Kích thước | 13.779.342 byte | 14.466.524 byte |
| SHA-256 | `5ea52191580ad45d327b373872874b8d13f36f46af5e0eb8c8d5c8c086903951` | `04b06be4a08e1f8ccdfb7b664f17af216292eaed05309e5eb0927908176478c7` |
| Giải nén ở | `X:\UVSOCK_SDK_v1.0` | `X:\UVSOCK_SDK` |
| `UVSOCK.h` | **Có**, V2.29: `UVSOCK\src\UVSOCK.h` | **Không có** |
| `UVSC_C.h` | `UVSOCK\src\UVSC\UVSC_DLL\UVSC_C.h` (V2.28) | V2.30 |
| `UVSC64.dll` | 2.29.0.0, **trùng từng byte với DLL trong Keil 5.31** | 2.30.0.0 |

**Dùng `X:\UVSOCK_SDK_v1.0`.** Gói v1.1 thiếu `UVSOCK.h` nên không dùng được; bạn có thể xoá `X:\UVSOCK_SDK`. Đặt `KDM_UVSC_HEADERS=X:\UVSOCK_SDK_v1.0` để `kdm doctor` thấy header. Không chép header, DLL của gói vào repo (đã có trong `.gitignore`).

## 3. Đối chiếu với Keil trên máy

- `X:\Keil_v5\UV4\UVSC64.dll` (2.29.0.0, SHA-256 `D3001C167DB1654A95D7776AC2F537399F46B324CE944077FB8BD361448A1EFC`) **trùng hoàn toàn** `UVSOCK\bin\UVSC64.dll` của gói v1.0.
- 103 prototype trong `UVSC_C.h` trùng đúng 103 hàm export, không thừa không thiếu.
- Gọi thật `UVSC_Version`: UVSC = 229, UVSOCK = 229, khớp `UV3_SOCKIF_VERS 229` trong `UVSOCK.h`. `UVSC_Init(5101, 5110)` trả SUCCESS.
- Ghi chú V2.30 (chỉ có ở gói v1.1): "initialise m_Socket variable, which randomly closed socket handles". Bản 2.29 trong Keil có thể bị lỗi này; nếu gặp socket tự đóng khi dùng thật thì cân nhắc xử lý (tự nối lại).

## 4. Struct và kích thước

`UVSOCK.h` dùng `#pragma pack(1)` cho mọi struct (dòng 847 và 1954 đến 2103), kiểu x86 little endian. `xBOOL` là `unsigned char`, `xU64` là `unsigned __int64`, enum là `int`; một gói UVSOCK tối đa 32768 byte (`SOCK_NDATA`).

Kích thước được kiểm bằng static assert, biên dịch bằng ARMCC với `UVSOCK.h` thật (phép kiểm âm cho kết quả lỗi đúng như mong đợi): SSTR 260, TVAL 12, VSET 272, AMEM 25, iPATHREQ 32, iSTKENUM 32, STACKENUM 48, ADRMTFL 40, AFLMAP 41, UVSOCK_OPTIONS 4, BKPARM 1044, BKRSP 540, BKCHG 40, REGENUM 53, TASKENUM 276, IVARENUM 16, EXTVERS 131, UVLICINFO 44, DBGTGTOPT 44, EXECCMD 292, UVSOCK_CMD 32800. Giới hạn của phép kiểm: dùng ARMCC chứ không phải MSVC (mọi bitfield nằm trong đơn vị 32 bit nên kết quả giống nhau).

Quy ước độ dài trong mã mẫu của Keil (`UVSC_Tester\PgDebug2.cpp`):
- `VSET`: `str.nLen` = độ dài chuỗi (không tính NUL); độ dài truyền vào = `sizeof(VSET) - sizeof(str.szStr) + nLen + 1`.
- `AMEM`: `nAddr`, `nBytes`; độ dài truyền vào = `sizeof(AMEM) + nBytes`; dữ liệu ở `aBytes`, lỗi ở `nErr`/`ErrAddr`.

## 5. Đã xác minh từ header và mã mẫu

- **Nối vào uVision đang mở:** `UVSC_OpenConnection(name, &handle, &port, uvCmd=NULL, runmode, callback, cb_custom, logFileName, logFileAppend, logCallback)` với `*port` là cổng của phiên đang chạy. `UVSC_PORT_AUTO` (= 0) **tự khởi động uVision mới**: KDM không được dùng. Đóng bằng `UVSC_CloseConnection(handle, xFALSE)` để uVision tiếp tục chạy.
- **Cổng:** mã mẫu `UVSC_Tester` đặt sẵn **4823** làm cổng kết nối (giá trị mặc định của chính chương trình mẫu; chưa xác nhận là mặc định của uVision) và gọi `UVSC_Init(5101, 5110)`. Diễn đàn Arm báo `UVSC_Init` lỗi nếu dùng `UVSC_MIN_AUTO_PORT`/`UVSC_MAX_AUTO_PORT` (1..65535), nên probe dùng 5101..5110.
- **Timeout:** phản hồi lệnh 10 giây, bất đồng bộ 3 phút. Không gọi hàm `UVSC_xxx` trong callback. `UVSC_ReadAsyncQ` chỉ dùng khi `callback = NULL`.
- `UVSC_DBG_STATUS`: 1 đang chạy, 0 đã dừng; cần đang debug. Mã trạng thái lỗi của uVision gồm `NOT_DEBUGGING` (6), `TARGET_EXECUTING` (11), `TARGET_STOPPED` (12), `BUFFER_TOO_SMALL` (39).
- `UVSC_DBG_CALC_EXPRESSION`: tính như cửa sổ lệnh và **ghi được** (`"PC = 0x99"`), nên `safe_expr` là bắt buộc. Kết quả: `TVAL` (loại `vType` VTT_* và giá trị).
- `UVSC_DBG_MEM_READ`: tuỳ chọn, đọc cả khối; `AMEM` biến độ dài.
- `UVSC_DBG_ENUM_STACK`: chỉ khi chip **đã dừng**; yêu cầu `iSTKENUM` toàn 0; trả mảng `STACKENUM` (số khung, **chỉ có địa chỉ** callee `nAdr` và caller `nRetAdr`). Tên hàm, file, dòng lấy bằng `UVSC_DBG_ADR_TOFILELINE` cho từng địa chỉ (`AFLMAP.szFile` chứa "file" và "hàm" cách nhau NUL, `iFile`/`iFunc` là chỉ số). Mã mẫu dùng bộ đệm 512 khung và 2048 byte cho `AFLMAP`.
- **Breakpoint:** `BKTYPE` gồm EXEC (1), READ (2), WRITE (3), READWRITE (4), COMPLEX (5): có watchpoint đọc/ghi. `BKPARM` mang biểu thức và lệnh trong `szBuffer[1024]` (`nExpLen`, `nCmdLen`).
- `UVSC_DBG_READ_REGISTERS`: bộ đệm chuỗi, mỗi thanh ghi 32 byte (khuyến nghị 4096); `REGENUM` (53 byte) có tên, giá trị chuỗi và cờ `isPC`.
- `UVSC_DBG_ENUM_VARIABLES` (`VARINFO`: tên, kiểu, giá trị dạng chuỗi, cờ struct/array/pointer, số phần tử) và `UVSC_DBG_ENUM_TASKS`: cần **extended stack mode** qua `UVSC_GEN_SET_OPTIONS`; `UVSOCK_OPTIONS` là một DWORD, bit 0 = `bExtendedStack`; chỉ gọi được một lần sau `OpenConnection`.
- `UVSC_PRJ_BUILD`: tiền điều kiện "không building, downloading hoặc debugging". Output build về qua `UVSC_ReadBuildQ`/`GetBuildOutput` hoặc callback.
- Header yêu cầu nạp DLL từ thư mục cài Keil, không đóng gói kèm ứng dụng.

## 6. Trả lời các mục xác minh của Phase 0

| Mục | Kết quả |
|---|---|
| Lấy header, đối chiếu export | Xong (mục 2, 3) |
| `ENUM_VARIABLES` có trả kiểu, bung struct | Có (`VARINFO` có `type`, `name`, cờ struct/array); cần `GEN_SET_OPTIONS` |
| `ENUM_STACK` đi qua exception frame | **Chưa kiểm** (cần fault lab trên board). Đã kiểm: dừng trong hàm lồng thì trả chuỗi khung (mục 6b) |
| `PRJ_BUILD` khi đang debug | **Không** theo tiền điều kiện của header |
| Breakpoint có loại watchpoint | **Có** (READ/WRITE/READWRITE) |
| Dải cổng của `UVSC_Init` | 5101..5110 chạy được; 1..65535 theo diễn đàn là lỗi |
| Cách nối mà không mở uVision mới | Truyền cổng của phiên đang chạy (mục 5) |
| Cổng UVSOCK mặc định, lưu ở đâu | Do ô `Port` quyết định (đã nhập 4823), lưu thành `SocketPort=` trong `X:\TOOLS.INI`; giá trị mặc định khi chưa nhập chưa xác định |
| `DBG_MEM_READ` khi chạy trên 5.31 (lỗi trả rỗng) | **Không bị lỗi**; đọc lúc chạy cho giá trị sống, đúng (mục 6b) |
| `PRJ_GET_OUTPUTNAME`/`GET_CUR_TARGET` lúc đang debug | **Gọi được** cả lúc chạy và lúc dừng, dù header ghi "không debugging" |
| `uvsc_probe.py` | Đã chạy với uVision thật, hai project (mục 6b) |

## 6b. Kết quả probe với uVision thật (2026-12-03)

Máy: uVision 5.31.0.0 (`X:\UV4\UV4.exe`), UVSOCK bật cổng 4823, ST-Link. Hai project: `ICM20206` (STM32F103C8, firmware tự dừng vì cảm biến không trả lời) và `Test` (firmware chạy liên tục). Probe chỉ đọc.

| Phép thử | Kết quả |
|---|---|
| Nối: `UVSC_Version`, `UVSC_Init(5101,5110)`, `OpenConnection` cổng 4823, `GEN_UVSOCK_VERSION` | UVSC 229, UVSOCK 2.29, nối được; `CloseConnection(terminate=0)` giữ uVision chạy |
| `DBG_STATUS` chưa debug | `COMMAND_ERROR`, `uv_status=NOT_DEBUGGING` ("Target is not in debug mode") |
| `DBG_STATUS` đang debug | Trả được chạy / dừng |
| `PRJ_GET_CUR_TARGET`, `PRJ_GET_OUTPUTNAME` | Gọi được cả lúc chưa debug, đang chạy và đang dừng: `ICM20206` + `ICM20206\ICM20206.axf`; `Test` + `Test\Test.axf` |
| Địa chỉ biến qua `&tên` (`CALC_EXPRESSION`) | Đúng và khớp `.axf`: `uwTick` ở `0x20000030` (ICM20206), `0x20000248` (Test); `icm_status` ở `0x20000018` |
| Đọc biến lúc chip **đang chạy** | Được, không có lỗi trả rỗng. Project Test: `uwTick` tăng đúng 1 ms mỗi ms đồng hồ máy (4 mẫu cách 5 s: tăng 5025 / 4970 / 4995 ms trong 5011 / 4985 / 4975 ms) nên là giá trị sống, không phải cache |
| `MEM_READ` | 16 byte RAM lúc chạy và lúc dừng, `nErr=0`; Flash 8 KB (8 đoạn 1 KB) của ICM20206 trùng từng byte với `.hex`. Chứng cứ "sống" là `uwTick` ở project Test; phép so Flash không tự chứng minh đọc trực tiếp từ chip |
| PC lúc dừng (`PC` qua `CALC_EXPRESSION`) | Đúng: khớp cửa sổ Registers của uVision và disassembly của `.axf` |
| `ENUM_STACK` (`iSTKENUM` toàn 0) | Dừng ở hàm ngoài cùng (`main`): **0 khung**. Dừng trong `_fadd` gọi từ `main`: **2 khung**, `{nItem 1, nAdr = PC, nRetAdr = địa chỉ trả về trong main}`, `{nItem 2, nAdr = địa chỉ trong main, nRetAdr = chính nó}`; khung cuối là hàm ngoài cùng, `nRetAdr` lặp lại `nAdr` |
| `ADR_TOFILELINE` (`bFull=0`) | Trả `AFLMAP` đúng: `nLine`; `szFile` = `\0` + đường dẫn file + `\0` + tên hàm + `\0`; `iFile`, `iFunc` là offset byte trong `szFile` (1 và 20 với `../Core/Src/main.c`). Địa chỉ không có dòng: `UV_STATUS_NO_ADRMAP` (32) |
| Độ phủ của `ADR_TOFILELINE` (project Test, ARMCC5 -O3) | Quét 804 địa chỉ chẵn trong `main`: **208 (26%) không ánh xạ được**, gồm cả địa chỉ trả về của khung stack; địa chỉ trong thư viện runtime (`_fadd`) không bao giờ có dòng. Tên hàm trả về có thể là hàm inline hoặc khối (`lexical_7`, `SystemClock_Config`, `Error_Handler` nằm trong `main`) chứ không phải hàm vật lý |
| Callback async | Nhận 0 đến 4 gói trong một lần probe; chưa phân loại nội dung |

Chưa giải thích: cửa sổ Command của uVision có 9 dòng "Cannot access Memory" sau các lần probe ở project ICM20206 (lúc firmware đứng). Chưa xác định nguồn.

## 7. Mâu thuẫn với PLAN v2 (cần quyết định trước Phase 1)

1. `UVSC_GEN_SET_OPTIONS` đang ở danh sách "Không dùng" (mục 2.2) nhưng bắt buộc để dùng `ENUM_VARIABLES`, `ENUM_TASKS` và các trường "extended" của `ENUM_STACK`. Hàm chỉ đặt một cờ cho kết nối, nhưng chưa rõ tác động lên uVision. Call stack cơ bản không cần nó.
2. `build` chỉ chạy được ngoài phiên debug: người dùng phải dừng debug trước.
3. `PRJ_GET_OUTPUTNAME`/`PRJ_GET_CUR_TARGET` **gọi được lúc đang debug** (đã kiểm, mục 6b) dù header ghi "không debugging": phát hiện `PROJECT_MISMATCH` làm được qua UVSC; giữ `profile.toml` và `.uvprojx` làm dự phòng cho bản Keil khác.
4. `ENUM_STACK` chỉ trả địa chỉ, và `ADR_TOFILELINE` ở build -O3 không ánh xạ được khoảng 26% địa chỉ, lại hay trả tên hàm inline hoặc khối (mục 6b). **Đề xuất, cần bạn duyệt** vì khác plan (plan lấy tên hàm từ UVSC): `call_stack` lấy tên hàm vật lý từ bảng symbol của `.axf` (đã có `firmware_match` bảo đảm axf khớp chip), dùng `ADR_TOFILELINE` chỉ để thêm file:dòng khi nó trả được; không có dòng thì ghi hàm và địa chỉ.
5. Khi dừng ở hàm ngoài cùng, `ENUM_STACK` trả 0 khung: `call_stack` phải tự thêm khung của PC.

## 8. Chạy probe (việc của bạn)

1. Trong Keil: **Edit > Configuration > thẻ Other > UVSOCK (TCP/IP) Settings**, tick `Enable`, ghi số `Port`, khởi động lại uVision. Nếu Windows Firewall hỏi, không cho phép truy cập từ mạng.
2. Mở project, nối board, **Start/Stop Debug Session** (chip đang chạy).
3. Chạy (thay `<port>` và tên biến toàn cục của bạn, vd `uwTick`):

```powershell
.\.venv\Scripts\python.exe tools\uvsc_probe.py --port <port> --var uwTick --wait-halt --report probe_report.json
```

Khi probe nhắc, bấm **Stop** trong Keil rồi nhấn Enter ở cửa sổ probe. Gửi tôi nội dung in ra hoặc `probe_report.json`.

Probe chỉ gọi hàm đọc, không halt/run/step/reset, không ghi bộ nhớ, không gọi `GEN_SET_OPTIONS`/`EXEC_CMD`/build, không dùng cổng 0, không tắt uVision khi đóng. Biểu thức đi qua `safe_expr`; địa chỉ biến và vùng nhớ đọc được kiểm trước và chỉ nhận Flash/RAM.

## 9. Keil trên máy

> Đường dẫn `X:\...` là máy phát triển (`X:` là ổ cài Keil); `<dự án>` là project STM32F103C8 dùng để thử.

| Mục | Kết quả |
|---|---|
| Thư mục | `X:\` (`X:\UV4\UV4.exe`, `X:\ARM`, `X:\TOOLS.INI`); bản cài cũ `X:\Keil_v5` không còn dùng |
| Phiên bản | MDK 5.31 (`UV4.exe` 5.31.0.0, 29/06/2020) |
| Compiler | ARMCC 5.06u6 (đã build được fault lab bằng dòng lệnh), ARMCLANG 6.14 (đã compile được) |
| `TOOLS.INI` | `X:\TOOLS.INI`: `PATH="X:\ARM\"`, `RTEPATH="%LOCALAPPDATA%\Arm\Packs"`, `SocketPort=4823` (UVSOCK đã bật; mở lại uVision vẫn giữ) |
| Pack | `%LOCALAPPDATA%\Arm\Packs`: ARM CMSIS, STM32F1xx_DFP 2.4.1, STM32H7xx_DFP 4.1.3; chưa có F4 |
| Flash algorithm | Project CubeMX (`ICM20206`) không ghi `-FP0(...)` trong `.uvoptx`, nên uVision tìm `X:\ARM\flash\STM32F10x_128.FLM` và báo "Cannot Load Flash Device Description". Đã chép FLM từ DFP vào đó (2026-12-03). Cách chuẩn: Options > Debug > Settings > Flash Download, xoá rồi Add lại thuật toán |
| Firewall | uVision nghe `0.0.0.0:4823`; rule "µVision IDE" (Public) đã tắt, probe nối qua loopback vẫn được |
| `UV4.exe` | 32-bit; `UVSC.dll` x86, `UVSC64.dll` x64 |

Bật UVSOCK (nguồn `uv4.chm`, trang `uv4_dg_other.htm`): **Edit > Configuration > Other > UVSOCK (TCP/IP) Settings**, ô `Enable` và `Port`. Là cấu hình chung của MDK, không gắn với project; trang tham số dòng lệnh không có tuỳ chọn cho UVSOCK. `UV4.exe` có chuỗi `SOCKETPORT`.

## 10. File project thật

Đã đọc `ICM20206.uvprojx` (STM32F103C8) và `PCB_V1.uvprojx` (STM32F407VETx).

- Thẻ dùng được: `TargetName`, `Device`, `Cpu` (dải `IRAM`/`IROM`, `CPUTYPE`), `OutputDirectory`, `OutputName`, `TargetArmAds/Cads/Optim`.
- `PackID`, `uAC6`, `SFDFile` có thể vắng hoặc rỗng (project F103 không có `SFDFile`).
- ARMCC5: `Optim=4` tương ứng `-O3` (đối chiếu file `.dep`). Cả hai project đang build ở mức này, nên nhiều biến sẽ bị tối ưu mất khi debug.
- `ICM20206.uvoptx`: driver debug là `STLink\ST-LINKIII-KEIL_SWO.dll` (ST-Link).

## 11. axf, symbol stack, SVD

- `startup_stm32f103xb.s`: vùng `STACK`, symbol `Stack_Mem`, `__initial_sp`; cả ba có trong `ICM20206.axf` (đáy `0x20000320`, kích thước `0x400`). Symbol cục bộ không được tham chiếu có thể bị armasm bỏ; KDM dự phòng bằng symbol section `STACK`.
- Dữ liệu các segment `PT_LOAD` (theo `p_paddr`) của `ICM20206.axf` trùng từng byte với `ICM20206.hex`; đây là cơ sở của `firmware_match` (chưa so với Flash thật).
- SVD `STM32F103xx`, `STM32F407`, `STM32H723` tìm thấy trên máy đều có **0** thẻ `readAction`: danh sách chặn theo tên là bắt buộc. SVD F103 chỉ thấy trong extension ArduPilot của VS Code/Kiro; cài STM32F1xx_DFP hoặc đặt `project.svd`.

## 12. Claude Code và MCP

- CLI 2.1.81: `claude mcp add [options] <name> -- <command> [args...]`, phạm vi `-s/--scope local|user|project`.
- `list_changed`: tài liệu https://code.claude.com/docs/en/mcp nói Claude Code hỗ trợ cập nhật tool động; chưa thử trên bản đang cài với KDM. Giới hạn kích thước output MCP chưa xác minh.
- MCP Python SDK 1.30.0: phải khai `NotificationOptions(tools_changed=True)`; đã kiểm bằng test stdio.

## 13. Còn phải xác minh (cần uVision thật)

- [x] Chạy `uvsc_probe.py` lúc đang debug board thật (mục 6b).
- [x] Cổng UVSOCK: do ô `Port` quyết định, lưu thành `SocketPort=` trong `TOOLS.INI` (mặc định khi chưa nhập chưa xác định).
- [x] `DBG_MEM_READ` lúc chạy: có dữ liệu và là giá trị sống (project Test, mục 6b).
- [x] `PRJ_GET_CUR_TARGET`/`GET_OUTPUTNAME` lúc đang debug: gọi được.
- [ ] `ENUM_STACK` có đi qua exception frame (dùng fault lab trên board). Đã kiểm trong hàm thường, chưa kiểm trong exception.
- [ ] `GEN_SET_OPTIONS` (extended stack mode) và `ENUM_VARIABLES`: chưa thử, quyết định ở Phase 1.
- [ ] Nội dung các gói callback async (đếm được 0-4 gói mỗi lần probe).
- [x] `address_of`: tính `&(expr)` bằng `CALC_EXPRESSION` đúng cho biến toàn cục, phần tử mảng (`route_left_cm[2]` = gốc + 8), ép kiểu con trỏ (`((unsigned char*)&uwTick)[1]` = `0x20000249`), `*(unsigned int*)0x20000248`; biểu thức không phải lvalue (`uwTick + 1`) trả `None` và không đọc gì. Bitfield dùng container cha (đã test với DLL giả, chưa thử trên chip thật vì project Test không có bitfield).

## 14. Phase 1: backend UVSC chỉ đọc (2026-12-03)

Mã: `src/kdm/backends/uvsc/` (`bindings.py`, `client.py`, `backend.py`, `locate.py`), test `tests/test_uvsc_backend.py` với DLL giả `tests/fake_uvsc.py`, công cụ `tools/uvsc_soak.py`.

**Kiến trúc**
- `bindings.py`: 9 struct ctypes `_pack_=1` viết theo header, `check_layout()` so kích thước (SSTR 260, TVAL 12, VSET 272, AMEM 25, iPATHREQ 32, iSTKENUM 32, STACKENUM 48, ADRMTFL 40, AFLMAP 41) mỗi lần nạp DLL. Chỉ bind: version, init/uninit, open/close, last_error, sock_version, dbg_status, prj_get_cur_target, prj_get_outputname, calc_expression, mem_read, enum_stack, adr_tofileline.
- `client.py`: một luồng worker duy nhất gọi DLL (UVSC không an toàn đa luồng), mỗi lời gọi có timeout (mặc định 2 s, quá hạn thì `TIMEOUT`); giữ tham chiếu callback ctypes; callback loại 2 (`UVSC_CB_DISCONNECTED`) đặt cờ để lần gọi sau mở lại kết nối; lỗi kết nối (`FAILED`, `NOT_INIT`) thì mở lại một lần rồi thử lại; không bao giờ dùng `PORT_AUTO` (cổng lấy từ `backend.uvsc_port` hoặc `SocketPort=` trong `TOOLS.INI`), `CloseConnection(terminate=0)` nên không đóng uVision.
- `backend.py`: toàn bộ biểu thức gửi đi là chuỗi chuẩn hoá của `safe_expr` (backend chỉ nhận `SafeExpr`); `eval_expression` nhận số, con trỏ, enum và **mảng vô hướng** (nhiều chiều cũng được; nhận ra mảng vì tên mảng hiện ra như con trỏ có giá trị bằng địa chỉ của chính nó hoặc `sizeof` > 4; kiểu phần tử từ `x[0]`, một lần `MEM_READ` cho cả mảng, tối đa 8192 byte). Struct, union, hàm và mảng struct mà uVision trả về → `NOT_SUPPORTED`; trường hợp thường gặp đã được đường DWARF chặn trước (mục 15); con trỏ trả kiểu `"void *"` (UVSC không cho biết kiểu đích); `address_of` = `(&expr)` + `sizeof(expr)` mà không đọc đích.
- Ánh xạ lỗi: `NOT_DEBUGGING`/`NO_PROJECT` → `NOT_DEBUGGING`; `TARGET_EXECUTING` → `TARGET_RUNNING`; `PARSE_ERROR` hoặc thông báo "undefined/unknown/not found" → `SYMBOL_NOT_FOUND` (kèm gợi ý biến static/cục bộ); `NO_MEM_ACCESS` → `BACKEND_ERROR`; timeout → `TIMEOUT`; mất kết nối → `NOT_CONNECTED`.

**Đo trên uVision 5.31**
- **Mỗi lời gọi UVSC khoảng 30 ms**, kể cả `DBG_STATUS` và khi gọi thẳng DLL không qua worker/Future (`bench.py`). Qua `UvscClient` khoảng 32 ms. Trần khoảng 33 lời gọi/giây cho cả KDM. Backend giảm lời gọi bằng cache ngắn: trạng thái 0,25 s, địa chỉ lvalue 0,5 s, `sizeof` theo phiên debug, `project_info` 2 s (xoá khi `NOT_DEBUGGING` hoặc `invalidate()`).
- Hệ quả: `watch` (Phase 5) phải dùng một `MEM_READ` cho cả nhóm biến; `kdm_status` đầy đủ mất 1,2 đến 4,4 s (so khớp Flash với `.axf` là 9 lần `MEM_READ`, đọc thanh ghi lõi là 23 lần `CALC_EXPRESSION`). Có thể giảm tiếp bằng cách nhớ kết quả `firmware_match` theo (hash axf, phiên debug) và đọc thanh ghi lõi chỉ khi cần.
- `kdm_status` thật: `firmware_match` đúng (true với axf đúng, false khi trỏ profile tới axf khác, so trên Flash thật), `pc_function` lấy từ symbol `.axf`.
- 1000 lần đọc `uwTick`: lúc chip dừng 32,4 s, lúc chip **chạy** 33,4 s (`uwTick` +33391 trong 33,4 s), cả hai 0 lỗi, 0 lần nối lại. 5 chu kỳ nối/ngắt: ổn cả hai trạng thái.

**Giới hạn đã biết**
- `CALC_EXPRESSION` chỉ thấy biến `static` phạm vi file khi PC nằm trong file đó (`mc` trong `main.c` lỗi khi dừng ở `_fadd`; `\main\mc` cũng lỗi). Biến cục bộ cũng vậy. Hiện báo `SYMBOL_NOT_FOUND` kèm gợi ý dùng `lookup` + `read_memory`.
- `ENUM_STACK` chỉ trả địa chỉ khung; `call_stack` lấy tên hàm từ symbol `.axf` (`backend.set_symbol_resolver`, do `KdmService` gắn), `ADR_TOFILELINE` chỉ thêm file:dòng khi trả được (bỏ tên `lexical_N`); khung PC được thêm khi `ENUM_STACK` trả 0 khung hoặc khung đầu khác PC; với địa chỉ trả về thử `địa chỉ - 1` trước.
- `locals=true` trong `call_stack` chưa hỗ trợ: service trả `locals_note`.
- Callback async mới chỉ đếm và bắt loại ngắt kết nối; `poll_events()` trả rỗng (chưa giải mã gói).
- Lệnh điều khiển/ghi (`halt`, `run`, `step`, `reset`, `write_memory`, breakpoint) ném `NOT_SUPPORTED` "Phase 4".
- `kdm doctor`: kiểm `SocketPort`, nối thử và in trạng thái/target/axf; thiếu header Keil không còn là lỗi (bindings không cần header lúc chạy).

## 15. Đọc struct, mảng struct và static bằng DWARF (Phase 2, 2026-12-03)

UVSC không cho biết bố cục struct (`CALC_EXPRESSION` chỉ trả `vType` 14/13 không có trường) và không thấy biến `static` cấp file khi PC ở file khác. Giải pháp (bạn duyệt): kiểu từ DWARF của `.axf`, địa chỉ từ bảng symbol, đọc bằng một `MEM_READ`. Không cần `GEN_SET_OPTIONS`.

- Mã: `core/dwarf.py` (`TypeIndex`: quét `DW_TAG_variable` cấp CU, dựng `CType` lười và có nhớ), `core/typed.py` (`resolve`: đi theo `Ident`, `.`, `->`, `[]`, `*` ra `Place(địa chỉ, kiểu)`; `decode`), nối vào `UvscBackend` qua `set_type_provider` và `set_read_guard`, service cung cấp (`_type_index`, `_check_address`). `lookup` giờ trả thêm `type`. `kdm doctor` báo thiếu DWARF.
- Địa chỉ: **symbol của linker thắng DWARF** (global: symbol global; static: symbol local có `STT_FILE` trùng file của CU). Lý do: armclang 6.14 đặt vị trí biến dạng `DW_OP_addr base; DW_OP_plus_uconst n` (gộp biến vào một vùng) và đôi khi biểu thức tính toán lạ (`DW_OP_addr; deref_size; ...` cho `motion_request_pending`), còn bảng symbol luôn có địa chỉ và kích thước đúng. DWARF chỉ dùng làm dự phòng khi dạng `addr [+uconst]`. Biến bị linker bỏ (địa chỉ 0, vd `APBPrescTable`) bị loại. Static trùng tên ở nhiều file: báo `SYMBOL_NOT_FOUND` "Tên trùng" kèm các file.
- DWARF thực tế trên máy: ARMCC 5.06 và armclang 6.14 đều xuất **DWARF 3** (pyelftools 0.33 đọc được). Vị trí thành viên là hằng hoặc khối `DW_OP_plus_uconst`; bitfield DWARF 3 dùng `DW_AT_bit_offset` (đếm từ bit cao của đơn vị lưu trữ) cộng `DW_AT_byte_size`, DWARF 4+ dùng `DW_AT_data_bit_offset`: cả hai đổi về (byte, bit thấp nhất) kiểu little-endian. Chưa gặp bitfield trong hai axf thật nên phần này chỉ kiểm bằng DIE giả; union/struct vô danh được gộp lên cấp cha.
- An toàn: đường DWARF chỉ đọc bằng `read_memory`; mọi lần đọc (con trỏ trung gian và vùng đích) qua `ReadGuard` ngay trước khi đọc, nên con trỏ đổi giữa chừng không lọt vùng có tác dụng phụ. Chỉ chạy cho lvalue; `&x`, ép kiểu, phép tính, thanh ghi vẫn qua `safe_expr` rồi `CALC_EXPRESSION`.
- Kiểm trên uVision thật (project `Test`): 31/31 biến global khớp `(&tên)` và `sizeof` của uVision; `mc` (static, 116 byte, struct lồng), `route_cm`/`ff_table[2]` (const trong Flash), `htim2.Init`, `htim2.Instance` (con trỏ), `*motion_state_ref` đọc được lúc chip chạy. `uwTick` đọc bằng một `MEM_READ` thay vì ba lời gọi tính biểu thức.
- Số float32 trả dạng ngắn nhất đọc lại đúng (10.8611 thay vì 10.861100196838379), cả đường DWARF lẫn đường uVision.
- Chưa có: biến cục bộ và static trong hàm (cần location list và CFI, Phase 8), tên enum, kiểu `long double`/half, mảng/struct lớn hơn 8192 byte.

## 16. Tốc độ đọc và `watch` 20 Hz (Phase 3, 2026-12-03)

- Đo trên uVision 5.31 + ST-Link: **mỗi lời gọi UVSC tốn 30,6-30,8 ms** với `MEM_READ` 4 byte tới 1024 byte; 4096 byte là 4 lần đọc (121,8 ms) vì `UVSC_DBG_MEM_READ` chia khối 1 KB. Độ trễ do uVision/ST-Link, không phải kích thước dữ liệu: gộp đọc có lợi gần như vô hạn trong 1 KB.
- `core/sampler.py` gộp mọi biến vô hướng ở SRAM (`0x20000000-0x3FFFFFFF`) trong vòng `MAX_BLOCK=1024` byte (khe tối đa `MAX_GAP=512`) vào một `MEM_READ`, kể cả biến timebase (`uwTick`). Biến ngoài SRAM (thanh ghi ngoại vi, có tác dụng phụ), con trỏ đổi đích hoặc biểu thức tính toán vẫn đi từng `eval_expression` (30 ms mỗi biến) và làm giảm tần số đạt được: `achieved_rate_hz` trong kết quả `watch` cho biết tần số thực.
- Typedef và enum (`MotionState_t`) không nhận ra bằng tên kiểu: sampler hỏi `backend.scalar_info(node)` (UVSC cài bằng DWARF, kích thước và dấu của enum) rồi mới gộp. Chưa hỏi được thì rơi về đọc riêng.
- Kết quả thật (project `Test`, interval 50 ms): 5 biến trong 1 khối cho **20,1 Hz** (8 s) và nhóm `core` 4 biến **20,0 Hz** (60 s, 1201 mẫu, 0 mẫu halted). Trước khi gộp rộng hơn: 9,7 Hz (`uwTick` và biến ở hai khối) và 14,1 Hz (biến enum đọc riêng).
- `call_stack` lúc chip chạy trả `TARGET_RUNNING` sau 30 ms; `diagnose_fault` lúc chạy đọc SCB (8 thanh ghi) trong khoảng 280 ms và báo không có cờ lỗi.
- `fault_lab.uvprojx`: dựng từ cấu hình project Test (cùng STM32F103C8, `STM32F10x_128.FLM`, ST-Link SWD); ARM Compiler 5.06 update 6 (`pCCUsed 5060750`, `uAC6=0`), `-O0` (`Optim=1`), scatter `fault_lab.sct` (`umfTarg=0`), `noStLib=1`, `--entry=Reset_Handler`. `UV4 -b fault_lab.uvprojx -j0` build sạch trong 4 giây khi uVision khác đang debug.

## 17. Fault lab trên board thật (Phase 3, 2026-12-04)

- **`ENUM_STACK` không phải lúc nào cũng bung qua khung ngoại lệ.** Đo trên STM32F103C8: case 1-3 uVision trả cả chuỗi (handler, hàm gây lỗi hoặc nơi gọi, ...) nhưng case 4 (chia cho 0) và dừng trong ISR đôi lúc chỉ trả khung handler. `UvscBackend.call_stack` khi chỉ có <= 1 khung và `LR` là EXC_RETURN (`0xFFFFFFF1/9/D`) thì đọc 32 byte tại MSP/PSP (qua `read_guard`), lấy PC (từ 6) và LR (từ 5) đã lưu: PC thành khung hàm gây lỗi (không trừ 1), LR thành khung nơi gọi (tra tại địa chỉ - 1). PC = 0 hoặc ngoài code thì bỏ. Sâu hơn nơi gọi trực tiếp cần CFI (Phase 8).
- **`LDR`/`STR` không căn hàng không bị bắt** trên Cortex-M3 r2p0 (CPUID `0x412FC230`, IDCODE `0x20030410`) dù `CCR.UNALIGN_TRP` = 1 (CCR = `0x208` xác nhận bit đã ghi). Chỉ `LDRD`/`LDM`/`STRD` không căn hàng mới gây `UNALIGNED` (UFSR bit 24) và nó leo thành HardFault FORCED vì UsageFault chưa bật trong SHCSR. Fault lab case 5 dùng `LDRD` viết tay (`__asm` của ARMCC 5; compiler không tự sinh `LDRD` cho `volatile uint64_t` ở `-O0`).
- **Tràn stack (case 6)**: stack của fault lab đặt ngay sau vùng dữ liệu (`0x20000050` là đáy), nên đệ quy ghi đè `g_fault_case`/`g_sys_state` trước khi xuống dưới SRAM; khung ngoại lệ cuối cùng nằm ở `0x1FFFF7E8` (không có RAM), PC đọc ra rác (`0x00FF5AA5`). Rule "Tràn stack chính" (SP dưới đáy) thắng các rule hệ quả vì điểm cao hơn.
- **Case 8** (ISR ưu tiên 0 vòng lặp vô hạn, SysTick cùng ưu tiên nên không chen vào được): cả `uwTick` lẫn `g_loop_cnt` đứng yên, `watch` báo `timebase_stalled_ms` (ngưỡng 500 ms) và `TIMEBASE_STALLED`; `diagnose_fault` ghi `in_isr` (IPSR, tên vector) khi chip dừng trong handler thường. `ADR_TOFILELINE` không ánh xạ được địa chỉ của vòng `for(;;)` rỗng (handler hiện không có file:dòng).
- **Case 13**: `RCC_APB1ENR` đọc qua `read_periph` (SVD) cho `clock_enabled` đúng cả hai chiều; bản độc lập phải bật clock TIM2 lúc khởi động thì case mới có thay đổi để thấy.
- **Thao tác với uVision khi làm thủ công** (ghi lại để người dùng sau đỡ vấp): sau RST startup xoá RAM nên giá trị gõ vào Watch trước khi chạy bị mất; quy trình đúng là RST, F5, Stop, gõ `g_fault_case`, F5, Stop. Gõ lúc chip đang chạy có thể làm chip dừng giữa chừng: chip giữ giá trị chờ, chỉ cần F5 rồi Stop lại. Sau khi Ctrl+F5 (nạp) chip dừng tại vector reset với RAM còn rác cũ, phải F5.


## 18. Ghi bộ nhớ qua `UVSC_DBG_MEM_WRITE` (Phase 4, phần ghi, 2026-12-04)

- Bind theo header thật (`UVSC_C.h` dòng 1240-1252, `UVSOCK.h` dòng 1114-1118): `UVSC_STATUS UVSC_DBG_MEM_WRITE(int iConnHandle, AMEM *pMem, int memLen)`, cùng struct `AMEM` (đã có `check_layout`) như `MEM_READ`: đặt `nAddr`, `nBytes`, `aBytes`; uVision trả lại cùng struct nên `nErr`/`ErrAddr` báo byte lỗi. Hàm này nằm ở dòng "Ghi" của PLAN mục 2.2, không thuộc danh sách "Không dùng". `UvscClient.mem_write` gửi MỘT lời gọi cho 1..1024 byte (không chia khối, để word 32 bit căn hàng đi nguyên một lần).
- `UvscBackend.write_memory` không tự halt. Nếu UVSC từ chối khi chip đang chạy (lỗi chung hoặc `TARGET_EXECUTING`/`NO_MEM_ACCESS`) thì ném `NOT_SUPPORTED` kèm hint, không âm thầm halt/run.
- Service kiểm quyền, `write_regions`, `write_allow`, kiểu và miền giá trị TRƯỚC khi gọi backend (`_resolve_write`), ghi bằng đúng một `MEM_WRITE`, rồi đọc lại bằng `MEM_READ` (qua `ReadGuard`).
- **Đo trên uVision 5.31 + ST-Link, STM32F103C8, chip ĐANG CHẠY (2026-12-04, project `Test`):**
  - `MEM_WRITE` **chạy được khi chip đang chạy**, không cần halt; ghi `app.test_cm` 18.0 -> 5.0 rồi đọc lại đúng, firmware vẫn chạy bình thường.
  - Mỗi lời gọi **30,5 ms** (median, min 29,1, max 31,7; n=30; 4 byte), bằng `MEM_READ` (30,4 ms). Cả `write_var` (kiểm + đọc trước + ghi + đọc lại + đọc tick) mất 150-190 ms.
  - Chưa kiểm chứng: uVision/ST-Link có ghi word 32 bit bằng một truy cập AHB 32 bit hay chia byte (ảnh hưởng tính nguyên tử khi firmware đọc đúng lúc đó). KDM đã gửi MỘT lời gọi `MEM_WRITE` 4 byte căn hàng; phần còn lại do uVision quyết định.
  - `test_step` lấy mẫu chỉ khoảng 3-4 Hz khi các biến nằm rải trên 3 khối SRAM (mỗi khối một `MEM_READ`) và `wait_until` tốn thêm một `CALC_EXPRESSION` mỗi vòng; dùng biến gần nhau trong `sample` thì nhanh hơn.
