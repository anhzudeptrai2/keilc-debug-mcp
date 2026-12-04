"""Ràng buộc ctypes với UVSC64.dll / UVSC.dll (chỉ các hàm ĐỌC của plan mục 2.2).

Struct và hằng số theo UVSOCK.h V2.29 và UVSC_C.h (gói Arm apnt_198 v1.0, trùng từng byte với
DLL của Keil 5.31), `#pragma pack(1)`. Kích thước đã kiểm bằng static assert biên dịch với header
thật (docs/uvsc_api_notes.md mục 4); `check_layout()` kiểm lại lúc chạy.

KHÔNG bind: các hàm ở danh sách "Không dùng" (plan mục 2.2), cụ thể EXEC_CMD, GEN_SET_OPTIONS,
nạp Flash, sửa project, ENTER/EXIT debug, UI lock. Hàm điều khiển/ghi (halt, run, step, ghi nhớ,
breakpoint) thuộc Phase 4 nên cũng chưa bind ở đây.
"""

from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path

from ...core.ctype import float32

c = ctypes

UVSC_PORT_AUTO = 0          # KHÔNG BAO GIỜ dùng: tự mở uVision mới
UVSC_RUNMODE_NORMAL = 0
UVSC_CB_ASYNC_MSG = 1
UVSC_CB_DISCONNECTED = 2

# Dải cổng mà UVSC_Init nhận (mã mẫu Keil); dải 1..65535 theo diễn đàn Arm bị lỗi.
INIT_MIN_PORT, INIT_MAX_PORT = 5101, 5110


class _Packed(c.Structure):
    _pack_ = 1


class SSTR(_Packed):
    _fields_ = [("nLen", c.c_int), ("szStr", c.c_char * 256)]


class TVAL(_Packed):
    # union 8 byte; giải mã theo vType (VTT_*)
    _fields_ = [("vType", c.c_int), ("v", c.c_uint64)]


class VSET(_Packed):
    _fields_ = [("val", TVAL), ("str", SSTR)]


class AMEM(_Packed):
    _fields_ = [("nAddr", c.c_uint64), ("nBytes", c.c_uint32), ("ErrAddr", c.c_uint64),
                ("nErr", c.c_uint32), ("aBytes", c.c_ubyte * 1)]


class iPATHREQ(_Packed):
    _fields_ = [("flags", c.c_uint32), ("nRes", c.c_uint32 * 7)]


class iSTKENUM(_Packed):
    _fields_ = [("flags", c.c_uint32), ("nTask", c.c_uint32), ("nRes", c.c_uint32 * 6)]


class STACKENUM(_Packed):
    _fields_ = [("nItem", c.c_uint32), ("nAdr", c.c_uint64), ("nRetAdr", c.c_uint64),
                ("nVars", c.c_uint32), ("nEqual", c.c_uint32), ("nTotal", c.c_uint32),
                ("nTask", c.c_uint32), ("nRes", c.c_uint32 * 3)]


class ADRMTFL(_Packed):
    _fields_ = [("flags", c.c_uint32), ("nAdr", c.c_uint64), ("nRes", c.c_uint32 * 7)]


class AFLMAP(_Packed):
    _fields_ = [("nLine", c.c_uint32), ("nAdr", c.c_uint64), ("iFile", c.c_uint32),
                ("iFunc", c.c_uint32), ("nRes", c.c_int * 5), ("szFile", c.c_char * 1)]


EXPECTED_SIZES = {SSTR: 260, TVAL: 12, VSET: 272, AMEM: 25, iPATHREQ: 32, iSTKENUM: 32,
                  STACKENUM: 48, ADRMTFL: 40, AFLMAP: 41}

SSTR_CAPACITY = SSTR.szStr.size  # 256 gồm cả byte NUL


def check_layout() -> None:
    """Dừng ngay nếu kích thước struct lệch header (sai layout sẽ làm hỏng bộ nhớ)."""
    for cls, size in EXPECTED_SIZES.items():
        if c.sizeof(cls) != size:
            raise RuntimeError(f"sizeof({cls.__name__}) = {c.sizeof(cls)}, header yêu cầu {size}")


# ------------------------------------------------------------------ hằng số

VTT = {0: "void", 1: "bit", 2: "char", 3: "uchar", 4: "int", 5: "uint", 6: "short",
       7: "ushort", 8: "long", 9: "ulong", 10: "float", 11: "double", 12: "ptr", 13: "union",
       14: "struct", 15: "func", 16: "string", 17: "enum", 18: "field", 19: "int64",
       20: "uint64"}
# Kiểu vô hướng đọc được từ TVAL: vType -> (struct format, kích thước byte; None = tuỳ biến).
SCALAR_FORMATS = {2: ("<b", 1), 3: ("<B", 1), 4: ("<i", 4), 5: ("<I", 4), 6: ("<h", 2),
                  7: ("<H", 2), 8: ("<i", 4), 9: ("<I", 4), 10: ("<f", 4), 11: ("<d", 8),
                  12: ("<I", 4), 17: ("<I", None), 19: ("<q", 8), 20: ("<Q", 8)}

UVSC_STATUS = {0: "SUCCESS", 1: "FAILED", 2: "NOT_SUPPORTED", 3: "NOT_INIT", 4: "TIMEOUT",
               5: "INVALID_CONTEXT", 6: "INVALID_PARAM", 7: "BUFFER_TOO_SMALL",
               8: "CALLBACK_IN_USE", 9: "COMMAND_ERROR"}
UVSC_COMMAND_ERROR = 9

UV_STATUS = {0: "SUCCESS", 1: "FAILED", 2: "NO_PROJECT", 3: "WRITE_PROTECTED", 4: "NO_TARGET",
             5: "NO_TOOLSET", 6: "NOT_DEBUGGING", 7: "ALREADY_PRESENT", 8: "INVALID_NAME",
             9: "NOT_FOUND", 10: "DEBUGGING", 11: "TARGET_EXECUTING", 12: "TARGET_STOPPED",
             13: "PARSE_ERROR", 14: "OUT_OF_RANGE", 15: "BP_CANCELLED", 16: "BP_BADADDRESS",
             17: "BP_NOTSUPPORTED", 18: "BP_FAILED", 19: "BP_REDEFINED", 20: "BP_DISABLED",
             21: "BP_ENABLED", 22: "BP_CREATED", 23: "BP_DELETED", 24: "BP_NOTFOUND",
             25: "BUILD_OK_WARNINGS", 26: "BUILD_FAILED", 27: "BUILD_CANCELLED",
             28: "NOT_SUPPORTED", 29: "TIMEOUT", 30: "UNEXPECTED_MSG", 31: "VERIFY_FAILED",
             32: "NO_ADRMAP", 33: "INFO", 34: "NO_MEM_ACCESS", 35: "FLASH_DOWNLOAD",
             36: "BUILDING", 37: "HARDWARE", 38: "SIMULATOR", 39: "BUFFER_TOO_SMALL",
             40: "EVTR_FAILED"}

CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.c_int, c.c_void_p)


def decode_tval(vtype: int, raw: int, size: int | None = None):
    """Giá trị Python của TVAL, hoặc None nếu không phải kiểu vô hướng."""
    if vtype == 1:  # bit
        return raw & 1
    entry = SCALAR_FORMATS.get(vtype)
    if entry is None:
        return None
    fmt, _ = entry
    data = raw.to_bytes(8, "little")
    if vtype == 17 and size in (1, 2, 4):  # enum: kích thước do compiler chọn
        return int.from_bytes(data[:size], "little")
    number = struct.unpack_from(fmt, data)[0]
    return float32(number) if vtype == 10 else number


def scalar_size(vtype: int) -> int | None:
    """Kích thước byte cố định của kiểu vô hướng; None nếu tuỳ biến (enum, bit) hoặc không phải."""
    entry = SCALAR_FORMATS.get(vtype)
    return entry[1] if entry else None


# ------------------------------------------------------------------ DLL

class Uvsc:
    """Bọc UVSC64.dll. Mọi phương thức trả mã `UVSC_STATUS` (0 = thành công)."""

    def __init__(self, dll_path: Path):
        check_layout()
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(Path(dll_path).parent))
        self.dll = c.CDLL(str(dll_path))
        P = c.POINTER

        def bind(name, restype, *argtypes):
            function = getattr(self.dll, name)
            function.restype = restype
            function.argtypes = list(argtypes)
            return function

        self.version = bind("UVSC_Version", None, P(c.c_uint), P(c.c_uint))
        self.init = bind("UVSC_Init", c.c_int, c.c_int, c.c_int)
        self.uninit = bind("UVSC_UnInit", c.c_int)
        self.open = bind("UVSC_OpenConnection", c.c_int, c.c_char_p, P(c.c_int), P(c.c_int),
                         c.c_char_p, c.c_int, CALLBACK, c.c_void_p, c.c_char_p, c.c_ubyte,
                         c.c_void_p)
        self.close = bind("UVSC_CloseConnection", c.c_int, c.c_int, c.c_ubyte)
        self.last_error = bind("UVSC_GetLastError", c.c_int, c.c_int, P(c.c_int), P(c.c_int),
                               c.c_char_p, c.c_int)
        self.sock_version = bind("UVSC_GEN_UVSOCK_VERSION", c.c_int, c.c_int, P(c.c_uint),
                                 P(c.c_uint))
        self.dbg_status = bind("UVSC_DBG_STATUS", c.c_int, c.c_int, P(c.c_int))
        self.cur_target = bind("UVSC_PRJ_GET_CUR_TARGET", c.c_int, c.c_int, P(iPATHREQ),
                               P(SSTR), c.c_int)
        self.output_name = bind("UVSC_PRJ_GET_OUTPUTNAME", c.c_int, c.c_int, P(iPATHREQ),
                                P(SSTR), c.c_int)
        self.calc = bind("UVSC_DBG_CALC_EXPRESSION", c.c_int, c.c_int, P(VSET), c.c_int)
        self.mem_read = bind("UVSC_DBG_MEM_READ", c.c_int, c.c_int, c.c_void_p, c.c_int)
        self.mem_write = bind("UVSC_DBG_MEM_WRITE", c.c_int, c.c_int, c.c_void_p, c.c_int)
        self.enum_stack = bind("UVSC_DBG_ENUM_STACK", c.c_int, c.c_int, P(iSTKENUM),
                               P(STACKENUM), P(c.c_int))
        self.to_fileline = bind("UVSC_DBG_ADR_TOFILELINE", c.c_int, c.c_int, P(ADRMTFL),
                                c.c_void_p, P(c.c_int))
