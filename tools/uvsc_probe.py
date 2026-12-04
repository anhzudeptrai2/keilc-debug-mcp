#!/usr/bin/env python
"""Khảo sát UVSC (plan Phase 0): nối vào uVision ĐANG debug và chỉ ĐỌC.

Struct và hằng số lấy từ UVSOCK.h V2.29 / UVSC_C.h V2.28 (gói Arm apnt_198 v1.0, trùng từng
byte với UVSC64.dll của MDK 5.31). Kích thước đã kiểm bằng static assert với header thật.

Chỉ gọi các hàm đọc. KHÔNG gọi: halt/run/step/reset, ghi bộ nhớ, GEN_SET_OPTIONS, EXEC_CMD,
build, nạp Flash, ENTER/EXIT debug. KHÔNG dùng UVSC_PORT_AUTO (sẽ tự mở uVision mới) và khi
đóng kết nối luôn để uVision tiếp tục chạy (terminate = FALSE).

Biểu thức đưa vào uVision phải qua kdm.safe_expr (CALC_EXPRESSION của Keil ghi được, vd
"PC = 0x99"), và địa chỉ đích được kiểm TRƯỚC khi đọc để không chạm thanh ghi ngoại vi.

Cách chạy (Python 64-bit, uVision đang debug, UVSOCK đã bật trong Edit > Configuration > Other):

  python tools/uvsc_probe.py --port 4823 --var uwTick --wait-halt

  --check   chỉ nạp DLL, kiểm kích thước struct, UVSC_Version, Init/UnInit; không nối uVision.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kdm import safe_expr  # noqa: E402
from kdm.backends.uvsc import locate  # noqa: E402
from kdm.errors import KdmError  # noqa: E402

# ------------------------------------------------------------------ struct (UVSOCK.h, #pragma pack(1))

c = ctypes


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


# Kích thước đã kiểm bằng static assert biên dịch với UVSOCK.h thật (ARMCC, --enum_is_int).
EXPECTED_SIZES = {SSTR: 260, TVAL: 12, VSET: 272, AMEM: 25, iPATHREQ: 32, iSTKENUM: 32,
                  STACKENUM: 48, ADRMTFL: 40, AFLMAP: 41}

VTT = {0: "void", 1: "bit", 2: "char", 3: "uchar", 4: "int", 5: "uint", 6: "short",
       7: "ushort", 8: "long", 9: "ulong", 10: "float", 11: "double", 12: "ptr", 13: "union",
       14: "struct", 15: "func", 16: "string", 17: "enum", 18: "field", 19: "int64",
       20: "uint64"}
_VTT_FORMAT = {2: "<b", 3: "<B", 4: "<i", 5: "<I", 6: "<h", 7: "<H", 8: "<i", 9: "<I",
               10: "<f", 11: "<d", 12: "<I", 17: "<I", 19: "<q", 20: "<Q"}

UVSC_STATUS = {0: "SUCCESS", 1: "FAILED", 2: "NOT_SUPPORTED", 3: "NOT_INIT", 4: "TIMEOUT",
               5: "INVALID_CONTEXT", 6: "INVALID_PARAM", 7: "BUFFER_TOO_SMALL",
               8: "CALLBACK_IN_USE", 9: "COMMAND_ERROR"}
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

# Dải port auto của mã mẫu Keil (UVSC_Init). Dải 1..65535 theo hằng của header bị báo lỗi
# trên diễn đàn Arm.
INIT_MIN_PORT, INIT_MAX_PORT = 5101, 5110
UVSC_RUNMODE_NORMAL = 0
SAFE_CALLBACK = c.CFUNCTYPE(None, c.c_void_p, c.c_int, c.c_void_p)


def tval_value(tval: TVAL):
    kind = tval.vType
    raw = tval.v.to_bytes(8, "little")
    if kind == 1:
        return tval.v & 1
    if kind in _VTT_FORMAT:
        fmt = _VTT_FORMAT[kind]
        return struct.unpack_from(fmt, raw)[0]
    return None


def address_is_safe(address: int, length: int) -> bool:
    """Chỉ cho đọc Flash/RAM; ngoại vi (0x40000000-0x5FFFFFFF) và hệ thống (>= 0xE0000000) có
    thể có tác dụng phụ khi đọc."""
    end = address + length - 1
    return end < 0x40000000 or (0x60000000 <= address and end < 0xE0000000)


# ------------------------------------------------------------------ DLL

class Uvsc:
    def __init__(self, dll_path: Path):
        os.add_dll_directory(str(dll_path.parent))
        self.dll = c.CDLL(str(dll_path))

        def bind(name, restype, *argtypes):
            function = getattr(self.dll, name)
            function.restype = restype
            function.argtypes = list(argtypes)
            return function

        P = c.POINTER
        self.version = bind("UVSC_Version", None, P(c.c_uint), P(c.c_uint))
        self.init = bind("UVSC_Init", c.c_int, c.c_int, c.c_int)
        self.uninit = bind("UVSC_UnInit", c.c_int)
        self.open = bind("UVSC_OpenConnection", c.c_int, c.c_char_p, P(c.c_int), P(c.c_int),
                         c.c_char_p, c.c_int, SAFE_CALLBACK, c.c_void_p, c.c_char_p,
                         c.c_ubyte, c.c_void_p)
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
        self.enum_stack = bind("UVSC_DBG_ENUM_STACK", c.c_int, c.c_int, P(iSTKENUM),
                               P(STACKENUM), P(c.c_int))
        self.to_fileline = bind("UVSC_DBG_ADR_TOFILELINE", c.c_int, c.c_int, P(ADRMTFL),
                                c.c_void_p, P(c.c_int))


class Report:
    """Gom kết quả từng bước để in ra và (tuỳ chọn) lưu JSON."""

    def __init__(self):
        self.steps: dict = {}
        self.failed = False

    def add(self, name: str, ok: bool, **data):
        self.steps[name] = {"ok": ok, **data}
        mark = "OK  " if ok else "LỖI"
        print(f"[{mark}] {name}: " + ", ".join(f"{k}={v}" for k, v in data.items()))
        if not ok:
            self.failed = True


def describe_error(uvsc: Uvsc, handle: int, status: int) -> dict:
    info = {"uvsc_status": UVSC_STATUS.get(status, status)}
    if status == 9:  # COMMAND_ERROR: lấy chi tiết từ uVision
        operation, uv_status = c.c_int(), c.c_int()
        text = c.create_string_buffer(512)
        if uvsc.last_error(handle, c.byref(operation), c.byref(uv_status), text, 512) == 0:
            info.update(operation=hex(operation.value),
                        uv_status=UV_STATUS.get(uv_status.value, uv_status.value),
                        message=text.value.decode("latin-1", "replace"))
    return info


def read_expression(uvsc: Uvsc, handle: int, text: str):
    """Tính biểu thức (đã qua safe_expr). Trả (status, VSET)."""
    vset = VSET()
    data = text.encode("ascii")
    if len(data) >= 255:
        raise ValueError("biểu thức quá dài")
    vset.str.nLen = len(data)
    vset.str.szStr = data
    vset.val.vType = 0
    # Như mã mẫu Keil: sizeof(VSET) - sizeof(szStr) + nLen + 1. vset.str.szStr đọc ra là bytes
    # (ctypes đổi mảng char), nên lấy kích thước mảng từ định nghĩa field.
    length = c.sizeof(VSET) - SSTR.szStr.size + len(data) + 1
    return uvsc.calc(handle, c.byref(vset), length), vset


def read_value(uvsc: Uvsc, handle: int, text: str):
    """(giá trị, loại, thông tin lỗi). Chỉ nhận chuỗi canonical của safe_expr."""
    status, vset = read_expression(uvsc, handle, text)
    if status != 0:
        return None, None, describe_error(uvsc, handle, status)
    return tval_value(vset.val), VTT.get(vset.val.vType, vset.val.vType), None


def read_memory(uvsc: Uvsc, handle: int, address: int, length: int):
    size = c.sizeof(AMEM) + length  # như mã mẫu Keil: sizeof(AMEM) + số byte
    buffer = (c.c_ubyte * size)()
    amem = AMEM.from_buffer(buffer)
    amem.nAddr = address
    amem.nBytes = length
    status = uvsc.mem_read(handle, c.addressof(buffer), size)
    offset = AMEM.aBytes.offset
    return status, bytes(buffer[offset:offset + length]), amem.nErr, amem.ErrAddr


def check_environment(args, report: Report):
    bits = locate.python_bits()
    report.add("python", True, bits=bits, dll=locate.dll_name(),
               note="" if bits == 64 else "Python 32-bit dùng UVSC.dll (x86); nên dùng 64-bit")
    keil = locate.find_keil_dir(args.keil_dir or "auto")
    if keil is None:
        report.add("keil", False, note="không tìm thấy thư mục Keil; dùng --keil-dir")
        raise SystemExit(2)
    dll = Path(args.dll) if args.dll else keil / "UV4" / locate.dll_name()
    report.add("keil", dll.is_file(), keil=keil, dll=dll)
    if not dll.is_file():
        raise SystemExit(2)
    for cls, size in EXPECTED_SIZES.items():
        actual = c.sizeof(cls)
        if actual != size:
            report.add(f"sizeof({cls.__name__})", False, expected=size, actual=actual)
            raise SystemExit(2)
    report.add("struct_sizes", True, checked=len(EXPECTED_SIZES))
    return dll


def run(args) -> int:
    report = Report()
    dll = check_environment(args, report)
    uvsc = Uvsc(dll)
    callbacks = {"count": 0}

    def on_message(custom, kind, data):  # chạy trong luồng của UVSC; chỉ đếm
        callbacks["count"] += 1

    keep_alive = SAFE_CALLBACK(on_message)  # phải giữ tham chiếu suốt vòng đời kết nối

    uvsc_version, sock_version = c.c_uint(), c.c_uint()
    uvsc.version(c.byref(uvsc_version), c.byref(sock_version))
    report.add("UVSC_Version", True, uvsc=uvsc_version.value, uvsock=sock_version.value)

    status = uvsc.init(INIT_MIN_PORT, INIT_MAX_PORT)
    report.add("UVSC_Init", status == 0, range=f"{INIT_MIN_PORT}-{INIT_MAX_PORT}",
               status=UVSC_STATUS.get(status, status))
    if status != 0:
        return finish(args, report, 1)
    handle = c.c_int(-1)
    code = 0
    try:
        if args.check:
            report.add("check", True, note="không nối uVision (--check)")
        elif args.port <= 0 or args.port > 65535:
            report.add("port", False, note="--port phải là cổng UVSOCK của uVision đang chạy "
                                           "(không dùng 0 = tự mở uVision mới)")
            code = 2
        else:
            port = c.c_int(args.port)
            status = uvsc.open(None, c.byref(handle), c.byref(port), None, UVSC_RUNMODE_NORMAL,
                               keep_alive, None, None, 0, None)
            report.add("OpenConnection", status == 0, port=port.value, handle=handle.value,
                       status=UVSC_STATUS.get(status, status))
            if status == 0:
                probe_session(uvsc, handle.value, args, report)
                report.add("async_callbacks", True, received=callbacks["count"])
    finally:
        if handle.value >= 0:
            closed = uvsc.close(handle.value, 0)  # 0 = KHÔNG tắt uVision
            report.add("CloseConnection", closed == 0, terminate=False,
                       status=UVSC_STATUS.get(closed, closed))
        uvsc.uninit()
    return finish(args, report, code or (1 if report.failed else 0))


def finish(args, report: Report, code: int) -> int:
    if args.report:
        Path(args.report).write_text(json.dumps(report.steps, indent=2, default=str,
                                                ensure_ascii=False), encoding="utf-8")
        print(f"đã ghi báo cáo: {args.report}")
    return code


def probe_session(uvsc: Uvsc, handle: int, args, report: Report):
    major, minor = c.c_uint(), c.c_uint()
    status = uvsc.sock_version(handle, c.byref(major), c.byref(minor))
    report.add("GEN_UVSOCK_VERSION", status == 0,
               version=f"{major.value}.{minor.value}" if status == 0 else describe_error(
                   uvsc, handle, status))

    executing = c.c_int(-1)
    status = uvsc.dbg_status(handle, c.byref(executing))
    debugging = status == 0
    if debugging:
        report.add("DBG_STATUS", True, state="đang chạy" if executing.value == 1 else "đã dừng")
    else:
        info = describe_error(uvsc, handle, status)
        # Chưa vào debug là trạng thái hợp lệ để thử đường nối, không phải lỗi của probe.
        report.add("DBG_STATUS", info.get("uv_status") in ("NOT_DEBUGGING", "NO_PROJECT"),
                   state="uVision chưa ở chế độ debug", **info)

    # Plan mục 11: ghi nhận hai hàm thuộc project có gọi được ở trạng thái hiện tại không.
    where = "đang debug" if debugging else "chưa debug"
    for name, function in (("PRJ_GET_CUR_TARGET", uvsc.cur_target),
                           ("PRJ_GET_OUTPUTNAME", uvsc.output_name)):
        request, answer = iPATHREQ(), SSTR()
        status = function(handle, c.byref(request), c.byref(answer), c.sizeof(SSTR))
        if status == 0:
            report.add(name, True, state=where, value=answer.szStr.decode("latin-1", "replace"))
        else:
            report.add(name, True, state=where, **describe_error(uvsc, handle, status),
                       note="không gọi được ở trạng thái này (ghi nhận, không phải lỗi probe)")

    if not debugging:
        print("uVision chưa debug: dừng ở đây. Bấm Start/Stop Debug Session rồi chạy lại để đọc "
              "biến, bộ nhớ, PC và call stack.")
        return

    read_phase("khi chạy" if executing.value == 1 else "khi dừng", uvsc, handle, args, report)

    if args.wait_halt:
        if executing.value == 1:
            input("\nBấm Stop (halt) trong Keil rồi nhấn Enter ở đây... ")
        executing = c.c_int(-1)
        status = uvsc.dbg_status(handle, c.byref(executing))
        if status != 0 or executing.value != 0:
            report.add("halt_check", False, note="chip vẫn đang chạy hoặc không đọc được trạng thái")
            return
        read_phase("khi dừng", uvsc, handle, args, report)
        stack_phase(uvsc, handle, report)


def read_phase(label: str, uvsc: Uvsc, handle: int, args, report: Report):
    suffix = f" ({label})"
    if args.var:
        try:
            expr = safe_expr.parse(args.var)
        except KdmError as exc:
            report.add("var" + suffix, False, note=exc.message)
            return
        if not isinstance(expr.node, (safe_expr.Ident, safe_expr.Member)) or any(
                isinstance(n, safe_expr.Member) and n.arrow for n in _walk(expr.node)):
            report.add("var" + suffix, False,
                       note="--var chỉ nhận tên biến hoặc a.b (không con trỏ, mảng, ép kiểu)")
            return
        # Kiểm địa chỉ trước khi đọc giá trị (biểu thức &x chỉ tính địa chỉ).
        address, kind, error = read_value(uvsc, handle, safe_expr.parse("&" + expr.text).text)
        if error is not None or not isinstance(address, int):
            report.add("var_address" + suffix, False, expr=expr.text, error=error)
            return
        if not address_is_safe(address, 1):
            report.add("var_address" + suffix, False, expr=expr.text, address=hex(address),
                       note="biến nằm trong vùng ngoại vi/hệ thống: bỏ qua, không đọc")
            return
        value, kind, error = read_value(uvsc, handle, expr.text)
        report.add("read_var" + suffix, error is None, expr=expr.text,
                   address=hex(address), value=value, type=kind, error=error)

    if not address_is_safe(args.ram_addr, args.ram_bytes):
        report.add("read_memory" + suffix, False, note="địa chỉ nằm ngoài Flash/RAM, bỏ qua")
    else:
        status, data, n_err, err_addr = read_memory(uvsc, handle, args.ram_addr, args.ram_bytes)
        if status != 0:
            report.add("read_memory" + suffix, False, **describe_error(uvsc, handle, status))
        else:
            # Bản UVSC cũ có lỗi trả khối nhớ rỗng khi chip chạy: ghi nhận để so sánh.
            report.add("read_memory" + suffix, True, address=hex(args.ram_addr),
                       bytes=data.hex(), nErr=n_err, ErrAddr=hex(err_addr),
                       all_zero=not any(data))


def _walk(node):
    yield node
    for attribute in ("obj", "index", "operand", "left", "right"):
        child = getattr(node, attribute, None)
        if child is not None:
            yield from _walk(child)


def stack_phase(uvsc: Uvsc, handle: int, report: Report):
    value, kind, error = read_value(uvsc, handle, safe_expr.parse("PC").text)
    report.add("read_PC", error is None, value=hex(value) if isinstance(value, int) else value,
               type=kind, error=error)

    request = iSTKENUM()  # mọi trường = 0 (header)
    frames = (STACKENUM * 256)()
    count = c.c_int(256)
    status = uvsc.enum_stack(handle, c.byref(request), frames, c.byref(count))
    if status != 0:
        report.add("ENUM_STACK", False, **describe_error(uvsc, handle, status))
        return
    items = []
    for index in range(min(count.value, 256)):
        frame = frames[index]
        entry = {"nItem": frame.nItem, "nAdr": hex(frame.nAdr), "nRetAdr": hex(frame.nRetAdr)}
        for label, address in (("callee", frame.nAdr), ("caller", frame.nRetAdr)):
            entry[label + "_line"] = map_address(uvsc, handle, address)
        items.append(entry)
    report.add("ENUM_STACK", True, frames=len(items))
    for entry in items:
        print("   ", entry)
    report.steps["ENUM_STACK"]["detail"] = items


def map_address(uvsc: Uvsc, handle: int, address: int):
    request = ADRMTFL()
    request.flags = 0  # đường dẫn tương đối
    request.nAdr = address
    buffer = (c.c_ubyte * 2048)()
    length = c.c_int(2048)
    status = uvsc.to_fileline(handle, c.byref(request), c.addressof(buffer), c.byref(length))
    if status != 0:
        return {"error": describe_error(uvsc, handle, status)}
    header = AFLMAP.from_buffer(buffer)
    tail = bytes(buffer[AFLMAP.szFile.offset:max(AFLMAP.szFile.offset, length.value)])
    strings = tail.split(b"\0")
    return {"line": header.nLine, "iFile": header.iFile, "iFunc": header.iFunc,
            "szFile_raw": [s.decode("latin-1", "replace") for s in strings if s]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=0,
                        help="cổng UVSOCK của uVision (Edit > Configuration > Other); "
                             "mã mẫu Keil mặc định 4823")
    parser.add_argument("--keil-dir", help="thư mục cài Keil (mặc định tự tìm)")
    parser.add_argument("--dll", help="đường dẫn UVSC64.dll (mặc định trong thư mục Keil)")
    parser.add_argument("--var", help="tên biến toàn cục để đọc, vd uwTick hoặc g_motor.duty")
    parser.add_argument("--ram-addr", type=lambda s: int(s, 0), default=0x20000000)
    parser.add_argument("--ram-bytes", type=int, default=16)
    parser.add_argument("--wait-halt", action="store_true",
                        help="đọc khi chạy, chờ bạn halt trong Keil, rồi đọc PC và call stack")
    parser.add_argument("--report", help="ghi kết quả từng bước ra file JSON")
    parser.add_argument("--check", action="store_true",
                        help="không nối uVision: kiểm môi trường, DLL, struct, Init")
    args = parser.parse_args()
    if not 1 <= args.ram_bytes <= 1024:
        parser.error("--ram-bytes phải trong 1..1024")
    try:
        return run(args)
    except KdmError as exc:
        print(f"Lỗi {exc.code.value}: {exc.message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
