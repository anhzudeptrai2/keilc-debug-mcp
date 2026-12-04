"""Backend UVSC (plan Phase 1 đọc, Phase 4 phần ghi bộ nhớ).

Làm: trạng thái, project/axf, đọc nhớ, ghi nhớ (MEM_WRITE, một lần gọi), tính biểu thức (vô hướng
và mảng vô hướng), địa chỉ của lvalue, thanh ghi lõi, call stack, địa chỉ -> file:dòng. Chưa làm
(Phase 4, mức control): halt, run, step, reset, breakpoint. Chưa làm vì cần GEN_SET_OPTIONS (chưa
được duyệt): biến cục bộ, RTOS.

Biến cấp file (global, static của file) đọc bằng KIỂU từ DWARF của axf + ĐỊA CHỈ từ bảng symbol
(`set_type_provider`, service cung cấp): một lần MEM_READ, đọc được struct/union/mảng struct/static
mà uVision không thấy, và không tốn lời gọi tính biểu thức (~30 ms mỗi lời gọi). Còn lại (thanh
ghi, ép kiểu, phép tính, biến cục bộ, axf không có DWARF) dùng CALC_EXPRESSION của uVision. Địa chỉ
tự dựng (đi theo con trỏ) đều qua `set_read_guard` ngay trước mỗi lần đọc.

Mọi biểu thức đưa vào uVision đều là `SafeExpr` (CALC_EXPRESSION của Keil GHI được, vd
"PC = 0x99"). Biểu thức do backend tự dựng (&x, sizeof(x), PC, R0...) cũng được dựng từ cây
safe_expr và in lại chuẩn hoá, không ghép chuỗi thô.

Tên hàm của call stack lấy từ bảng symbol của .axf (qua `symbol_resolver`, service cung cấp) vì
ADR_TOFILELINE ở build -O3 không ánh xạ được khoảng 26% địa chỉ và hay trả tên hàm inline hoặc
khối (`lexical_N`). ADR_TOFILELINE chỉ bổ sung file:dòng khi nó trả được.
"""

from __future__ import annotations

import re
import struct
import time
from pathlib import Path
from typing import Callable

from ... import safe_expr
from ...core import typed
from ...core.ctype import Scalar
from ...core.dwarf import AmbiguousName
from ...errors import ErrorCode, KdmError
from ...safe_expr import Index, Node, Num, SafeExpr, SizeofExpr, Unary, is_lvalue
from ..base import (Breakpoint, DebugBackend, Frame, ProjectInfo, Status, TargetState, Value)
from . import bindings as b
from . import locate
from .client import UvscClient, UvscError

CORE_REGISTERS = ("R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11",
                  "R12", "SP", "LR", "PC", "xPSR", "MSP", "PSP", "CONTROL", "PRIMASK",
                  "BASEPRI", "FAULTMASK")
POINTER_SIZE = 4            # Cortex-M
MAX_ARRAY_BYTES = 8192      # mảng lớn hơn: đọc từng đoạn bằng read_memory
_NOT_FOUND = re.compile(r"undefined|unknown|not found|không tìm|no such|not exist", re.I)
_PHASE4 = ("Backend UVSC chưa có thao tác điều khiển (halt/run/step/reset/breakpoint, plan Phase 4). "
           "Đọc và ghi biến khi chip chạy thì đã có.")


def _version_text(number: int) -> str:
    return f"{number // 100}.{number % 100:02d}"


def kdm_error(exc: UvscError, doing: str) -> KdmError:
    """Đổi lỗi UVSC sang mã lỗi KDM (plan mục 5.4)."""
    name = exc.uv_name
    if name in ("NOT_DEBUGGING", "NO_PROJECT"):
        return KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
    if name == "TARGET_EXECUTING":
        return KdmError(ErrorCode.TARGET_RUNNING, "Thao tác này cần chip đang dừng")
    if name == "NO_MEM_ACCESS":
        return KdmError(ErrorCode.BACKEND_ERROR,
                        f"{doing}: probe không cho đọc bộ nhớ khi chip đang chạy",
                        "Halt chip (mức control, hỏi người dùng trước) rồi đọc lại.")
    if name == "PARSE_ERROR" or (exc.status == b.UVSC_COMMAND_ERROR
                                 and _NOT_FOUND.search(exc.message or "")):
        return KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                        f"{doing}: uVision không tính được biểu thức ({exc.message.strip()})",
                        "Tên không tồn tại, hoặc là biến cục bộ/static trong hàm (uVision chỉ thấy "
                        "khi PC nằm trong hàm đó; biến static cấp file thì KDM đọc được nếu axf có "
                        "DWARF). Dùng lookup(pattern=...) lấy địa chỉ rồi đọc bằng read_memory.")
    if exc.status == 4:
        return KdmError(ErrorCode.TIMEOUT, f"{doing}: uVision không trả lời kịp",
                        "uVision có thể đang hiện hộp thoại hoặc bận nạp/build; thử lại sau.")
    if exc.is_connection_problem:
        return KdmError(ErrorCode.NOT_CONNECTED, f"{doing}: mất kết nối với uVision",
                        "Mở lại uVision (UVSOCK bật) rồi gọi lại; KDM tự nối lại.")
    return KdmError(ErrorCode.BACKEND_ERROR, f"{doing}: {exc}", "")


class UvscBackend(DebugBackend):
    name = "uvsc"

    # Mỗi lời gọi UVSC tốn ~30 ms (đo trên uVision 5.31, kể cả DBG_STATUS), nên giảm số lời gọi
    # bằng cache ngắn: trạng thái và địa chỉ lvalue đổi chậm so với một lần gọi tool.
    STATUS_TTL = 0.25
    ADDRESS_TTL = 0.5
    PROJECT_TTL = 2.0      # target/axf chỉ đổi khi người dùng đổi target hoặc build lại

    def __init__(self, keil_dir: str = "auto", dll: str = "auto", port: int | str = "auto",
                 timeout_ms: int = 2000,
                 uvsc_factory: Callable[[Path], object] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.keil_dir = keil_dir
        self.dll = dll
        self.port = port
        self.timeout_ms = timeout_ms
        self.uvsc_factory = uvsc_factory
        self.clock = clock
        self.client: UvscClient | None = None
        self.versions: dict = {}
        self.resolved_port: int | None = None
        self.symbol_resolver: Callable[[int], str | None] | None = None
        self.type_provider: Callable[[], object | None] | None = None
        self.read_guard: Callable[[int, int], None] | None = None
        self._status_cache: tuple[float, Status] | None = None
        self._address_cache: dict[str, tuple[float, tuple[int, int] | None]] = {}
        self._project_cache: tuple[float, ProjectInfo] | None = None
        self._size_cache: dict[str, int | None] = {}  # theo phiên debug: sizeof không đổi

    def invalidate(self) -> None:
        """Bỏ cache trạng thái/địa chỉ (gọi sau mọi thao tác đổi trạng thái chip, Phase 4)."""
        self._status_cache = None
        self._project_cache = None
        self._address_cache.clear()

    def set_symbol_resolver(self, resolver: Callable[[int], str | None] | None) -> None:
        self.symbol_resolver = resolver

    def set_type_provider(self, provider) -> None:
        self.type_provider = provider
        self._address_cache.clear()

    def set_read_guard(self, guard) -> None:
        self.read_guard = guard

    # ------------------------------------------------------------ kết nối

    def connect(self) -> None:
        keil = locate.find_keil_dir(self.keil_dir)
        if keil is None:
            raise KdmError(ErrorCode.NOT_CONNECTED, "Không tìm thấy thư mục Keil (UV4\\UV4.exe)",
                           "Mở uVision, hoặc đặt backend.keil_dir trong .kdm/profile.toml.")
        dll = Path(self.dll) if self.dll != "auto" else keil / "UV4" / locate.dll_name()
        if not dll.is_file():
            raise KdmError(ErrorCode.CONFIG_ERROR, f"Không có DLL UVSC: {dll}",
                           f"Python {locate.python_bits()}-bit cần {locate.dll_name()}.")
        port = self.port if isinstance(self.port, int) else locate.socket_port(keil)
        if port is None:
            raise KdmError(ErrorCode.UVSOCK_DISABLED,
                           f"UVSOCK chưa bật (TOOLS.INI trong {keil} không có SocketPort)")
        if not 0 < port <= 65535:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"backend.uvsc_port={port} không hợp lệ",
                           "Dùng cổng đã nhập ở Edit > Configuration > Other > UVSOCK.")
        self.resolved_port = port
        options = {"uvsc_factory": self.uvsc_factory} if self.uvsc_factory else {}
        client = UvscClient(dll, port, self.timeout_ms, **options)
        try:
            versions = client.connect()
        except UvscError as exc:
            client.disconnect()
            running = locate.running_uvision()
            if not running:
                raise KdmError(ErrorCode.NOT_CONNECTED, "uVision chưa chạy",
                               "Mở uVision (bật UVSOCK), vào debug session rồi gọi lại.") from exc
            raise KdmError(ErrorCode.UVSOCK_DISABLED,
                           f"Không nối được uVision ở cổng {port}: {exc}",
                           "Kiểm tra Edit > Configuration > Other > UVSOCK: bật Enable, đúng số "
                           "Port, khởi động lại uVision; firewall không chặn loopback.") from exc
        except ValueError as exc:
            client.disconnect()
            raise KdmError(ErrorCode.CONFIG_ERROR, str(exc)) from exc
        self.client = client
        self.versions = {"uvsc": _version_text(int(versions["uvsc"])),
                         "uvsock": versions["uvsock"], "port": port}

    def disconnect(self) -> None:
        if self.client is not None:
            self.client.disconnect()
            self.client = None

    def _client(self) -> UvscClient:
        if self.client is None:
            raise KdmError(ErrorCode.NOT_CONNECTED, "Chưa kết nối uVision")
        return self.client

    def version(self) -> dict:
        return dict(self.versions)

    def poll_events(self) -> list[dict]:
        return []  # Phase 1: callback chỉ đếm; chưa giải mã gói async

    # ------------------------------------------------------------ trạng thái

    def status(self) -> Status:
        now = self.clock()
        if self._status_cache and now - self._status_cache[0] < self.STATUS_TTL:
            return self._status_cache[1]
        client = self._client()
        try:
            running = client.status()
        except UvscError as exc:
            if exc.uv_name in ("NOT_DEBUGGING", "NO_PROJECT"):
                self._size_cache.clear()      # phiên mới có thể là chương trình khác
                self._address_cache.clear()
                result = Status(TargetState.NOT_DEBUGGING)
                self._status_cache = (now, result)
                return result
            raise kdm_error(exc, "DBG_STATUS") from exc
        result = Status(TargetState.RUNNING) if running else Status(TargetState.HALTED,
                                                                    self._read_pc())
        self._status_cache = (now, result)
        return result

    def _read_pc(self) -> int | None:
        try:
            value = self._scalar(safe_expr.parse("PC").text)
        except (KdmError, UvscError):
            return None
        return value & 0xFFFFFFFF if isinstance(value, int) else None

    def project_info(self) -> ProjectInfo:
        now = self.clock()
        if self._project_cache and now - self._project_cache[0] < self.PROJECT_TTL:
            return self._project_cache[1]
        client = self._client()
        try:
            target = client.cur_target()
            axf = client.output_name()
        except UvscError as exc:
            if exc.uv_name in ("NO_PROJECT", "NO_TARGET"):
                return ProjectInfo()
            raise kdm_error(exc, "PRJ_GET_*") from exc
        info = ProjectInfo(None, target or None, axf or None)
        self._project_cache = (now, info)
        return info

    # ------------------------------------------------------------ đọc

    def read_memory(self, address: int, length: int) -> bytes:
        if length < 0 or address < 0 or address + length > 1 << 32:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Địa chỉ/độ dài ngoài không gian 32-bit")
        try:
            return self._client().mem_read(address, length)
        except UvscError as exc:
            raise kdm_error(exc, f"MEM_READ 0x{address:08X}") from exc

    def _calc(self, text: str) -> tuple[int, int]:
        """Gửi biểu thức ĐÃ qua safe_expr (đã được in lại chuẩn hoá)."""
        try:
            return self._client().calc(text)
        except UvscError as exc:
            raise kdm_error(exc, f"Tính '{text}'") from exc

    def _scalar(self, text: str):
        vtype, raw = self._calc(text)
        return b.decode_tval(vtype, raw)

    def _size_of(self, node: Node) -> int | None:
        text = SafeExpr(SizeofExpr(node)).text
        if text not in self._size_cache:
            value = self._scalar(safe_expr.parse(text).text)
            self._size_cache[text] = value if isinstance(value, int) and value > 0 else None
        return self._size_cache[text]

    def eval_expression(self, expr: SafeExpr) -> Value:
        if is_lvalue(expr.node):
            place = self._place(expr.node)
            if place is not None:
                return self._read_place(place)
        vtype, raw = self._calc(expr.text)
        name = b.VTT.get(vtype, str(vtype))
        size = None
        if is_lvalue(expr.node):
            location = self.address_of(expr.node)
            address, size = location if location else (None, None)
        else:
            address = None
        fixed = b.scalar_size(vtype)
        if vtype == 12 and address is not None and size is not None and (
                size > POINTER_SIZE or (b.decode_tval(vtype, raw) & 0xFFFFFFFF) == address):
            return self._read_array(expr.node, address, size)    # tên mảng hiện ra như con trỏ
        if vtype not in b.SCALAR_FORMATS and vtype != 1:
            raise KdmError(ErrorCode.NOT_SUPPORTED,
                           f"'{expr.text}' có kiểu {name}: uVision chỉ trả số, con trỏ, enum và "
                           "mảng của chúng",
                           "KDM đọc struct/union nhờ DWARF của axf nhưng biểu thức này không đi "
                           "được (biến cục bộ? axf thiếu -g?). Đọc từng trường, vd mc.left.count.")
        if size is not None and fixed is not None and size != fixed:
            # Mảng/struct hiện ra như giá trị vô hướng (vd tên mảng ~ con trỏ): từ chối thay vì
            # trả số sai.
            raise KdmError(ErrorCode.NOT_SUPPORTED,
                           f"'{expr.text}' chiếm {size} byte, không phải giá trị vô hướng",
                           "Đọc từng phần tử/trường, vd buf[0] hoặc mc.left.count.")
        value = b.decode_tval(vtype, raw, size)
        type_name = "void *" if vtype == 12 else name
        return Value(value, type_name, address, size if size is not None else fixed)

    # ------------------------------------------------------------ đường DWARF (kiểu từ axf)

    def _types(self):
        if self.type_provider is None:
            return None
        try:
            return self.type_provider()
        except KdmError:
            return None

    def _place(self, node: Node) -> typed.Place | None:
        """(địa chỉ, kiểu) của lvalue theo DWARF + symbol của axf, không hỏi uVision (trừ chỉ số
        mảng là biểu thức). None = DWARF không đi được (biến cục bộ, ép kiểu, thiếu DWARF):
        dùng đường tính của uVision."""
        types = self._types()
        if types is None:
            return None
        try:
            place = typed.resolve(node, types, self._read_pointer, self._index_value)
        except typed.Unresolved:
            return None
        except AmbiguousName as exc:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Tên trùng: {exc}",
                           "Biến static cùng tên ở nhiều file. Dùng lookup(pattern=...) lấy địa "
                           "chỉ đúng rồi đọc bằng read_memory.") from exc
        if place.type.strip().kind in ("func", "void"):
            return None
        return place

    def scalar_info(self, node: Node):
        """Kiểu vô hướng theo DWARF (typedef/enum cũng giải được) để sampler gộp MEM_READ."""
        place = self._place(node) if is_lvalue(node) else None
        if place is None or place.bit is not None:
            return None
        kind = place.type.strip()
        if kind.kind == "enum":
            name = "int" if kind.signed else "uint"
        elif kind.kind in ("int", "uint", "bool", "ptr", "float"):
            name = kind.kind
        else:
            return None
        return Scalar(name, kind.size) if kind.size in (1, 2, 4, 8) else None

    def _check_read(self, address: int, size: int) -> None:
        if self.read_guard is not None:
            self.read_guard(address, size)

    def _read_pointer(self, address: int) -> int:
        self._check_read(address, 4)
        return int.from_bytes(self.read_memory(address, 4), "little")

    def _index_value(self, node: Node) -> int:
        value = self._scalar(SafeExpr(node).text)
        if not isinstance(value, int):
            raise typed.Unresolved("index")
        return value

    def _read_place(self, place: typed.Place) -> Value:
        size = place.size
        if size <= 0:
            raise KdmError(ErrorCode.NOT_SUPPORTED, "Kiểu không rõ kích thước (mảng không giới hạn)",
                           "Đọc theo chỉ số, vd buf[0], hoặc read_memory.")
        if size > MAX_ARRAY_BYTES:
            raise KdmError(ErrorCode.NOT_SUPPORTED,
                           f"{place.type.name} chiếm {size} byte, quá lớn (giới hạn {MAX_ARRAY_BYTES})",
                           "Đọc từng trường/phần tử hoặc read_memory theo đoạn.")
        self._check_read(place.address, size)          # kiểm lại: con trỏ trung gian có thể đã đổi
        data = self.read_memory(place.address, size)
        try:
            value = typed.decode(place.type, data, place.bit)
        except ValueError as exc:
            raise KdmError(ErrorCode.NOT_SUPPORTED, str(exc), "Đọc từng trường.") from exc
        return Value(value, place.type.name, place.address, size, source="dwarf_mem")

    def _read_array(self, node: Node, address: int, size: int) -> Value:
        """Mảng vô hướng (nhiều chiều cũng được) đọc bằng MỘT lần MEM_READ rồi giải mã theo kiểu
        phần tử. UVSC không cho biết bố cục struct nên mảng struct thì từ chối."""
        if size > MAX_ARRAY_BYTES:
            raise KdmError(ErrorCode.NOT_SUPPORTED,
                           f"Mảng {size} byte quá lớn (giới hạn {MAX_ARRAY_BYTES})",
                           "Đọc từng đoạn bằng read_memory hoặc dùng chỉ số, vd buf[0].")
        dims, current, chunk = [], node, size
        while True:
            element = Index(current, Num("0", 0))
            element_size = self._size_of(element)
            if not element_size or chunk % element_size or len(dims) >= 4:
                raise KdmError(ErrorCode.NOT_SUPPORTED, "Không xác định được kiểu phần tử mảng",
                               "Đọc từng phần tử, vd buf[0].")
            dims.append(chunk // element_size)
            vtype, raw = self._calc(SafeExpr(element).text)
            if vtype == 12 and (b.decode_tval(vtype, raw) & 0xFFFFFFFF) == address:
                current, chunk = element, element_size      # phần tử lại là mảng
                continue
            break
        if vtype not in b.SCALAR_FORMATS:
            raise KdmError(ErrorCode.NOT_SUPPORTED,
                           f"Mảng phần tử kiểu {b.VTT.get(vtype, vtype)}: chưa biết bố cục",
                           "Đọc từng trường, vd arr[0].field (axf không có DWARF cho biến này).")
        data = self.read_memory(address, size)
        flat = [b.decode_tval(vtype, int.from_bytes(data[i:i + element_size], "little"),
                              element_size) for i in range(0, size, element_size)]
        for count in reversed(dims[1:]):
            flat = [flat[i:i + count] for i in range(0, len(flat), count)]
        name = "void *" if vtype == 12 else b.VTT.get(vtype, str(vtype))
        return Value(flat, name + "".join(f"[{n}]" for n in dims), address, size)

    def address_of(self, node: Node) -> tuple[int, int] | None:
        """(địa chỉ, kích thước) của lvalue mà KHÔNG đọc nội dung nó. Với `p->x`, `x[i]` uVision
        phải đọc con trỏ/chỉ số p, i để ra địa chỉ: service đã kiểm các lần đọc đó trước."""
        if not is_lvalue(node):
            return None
        key = SafeExpr(node).text
        now = self.clock()
        cached = self._address_cache.get(key)
        if cached and now - cached[0] < self.ADDRESS_TTL:
            return cached[1]
        result = self._locate(node)
        self._address_cache[key] = (now, result)
        return result

    def _locate(self, node: Node) -> tuple[int, int] | None:
        place = self._place(node)
        if place is not None:
            return place.address, place.size
        try:
            address = self._address_value(node)
        except KdmError:
            address = None
        if address is None and isinstance(node, safe_expr.Member):
            # bitfield/trường không lấy được địa chỉ riêng: dùng vùng chứa của đối tượng cha
            parent = Unary("*", node.obj) if node.arrow else node.obj
            return self.address_of(parent)
        if address is None:
            return None
        try:
            size = self._size_of(node)
        except KdmError:
            size = None
        return address, size or 1

    def _address_value(self, node: Node) -> int | None:
        text = SafeExpr(Unary("&", node)).text
        vtype, raw = self._calc(safe_expr.parse(text).text)
        value = b.decode_tval(vtype, raw)
        return value & 0xFFFFFFFF if isinstance(value, int) else None

    def read_core_registers(self) -> dict[str, int]:
        status = self.status()
        if status.state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
        if status.state != TargetState.HALTED:
            raise KdmError(ErrorCode.TARGET_RUNNING, "Đọc thanh ghi cần chip đang dừng")
        registers: dict[str, int] = {}
        for name in CORE_REGISTERS:
            try:
                value = self._scalar(safe_expr.parse(name).text)
            except KdmError:
                continue  # uVision không biết tên này: bỏ qua, người gọi dùng .get()
            if isinstance(value, int):
                registers[name] = value & 0xFFFFFFFF
        return registers

    # ------------------------------------------------------------ call stack, dòng code

    def _symbol(self, address: int) -> str | None:
        if self.symbol_resolver is None:
            return None
        try:
            return self.symbol_resolver(address)
        except Exception:  # noqa: BLE001 - tra symbol hỏng không được làm hỏng call stack
            return None

    def _frame(self, address: int, caller: bool) -> Frame:
        """Khung ở `address`. Với khung gọi (địa chỉ trả về) tra dòng/hàm tại address-1, vì lệnh
        gọi nằm ngay trước địa chỉ trả về và hàm vừa gọi có thể là lệnh cuối của hàm."""
        probes = [address - 1, address] if caller and address > 0 else [address]
        mapping = None
        for candidate in probes:
            try:
                mapping = self._client().to_fileline(candidate)
            except UvscError as exc:
                raise kdm_error(exc, f"ADR_TOFILELINE 0x{candidate:08X}") from exc
            if mapping:
                break
        function = self._symbol(probes[0])
        file = line = None
        if mapping:
            file, line = mapping["file"], mapping["line"]
            if function is None:
                name = mapping["function"]
                function = None if (name or "").startswith("lexical_") else name
        return Frame(address, function, file, line)

    def call_stack(self, with_locals: bool, max_frames: int) -> list[Frame]:
        status = self.status()
        if status.state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
        if status.state != TargetState.HALTED:
            raise KdmError(ErrorCode.TARGET_RUNNING, "Call stack cần chip đang dừng")
        try:
            items = sorted(self._client().enum_stack())
        except UvscError as exc:
            raise kdm_error(exc, "ENUM_STACK") from exc
        addresses = [address for _, address, _ in items]
        # Khi dừng ở hàm ngoài cùng (vd main) UVSC trả 0 khung: tự thêm khung của PC.
        if status.pc is not None and (not addresses or addresses[0] != status.pc):
            addresses.insert(0, status.pc)
        entries = [(address, index > 0) for index, address in enumerate(addresses)]
        if len(entries) <= 1:
            # uVision không phải lúc nào cũng bung qua khung ngoại lệ (đo thật: chia cho 0 chỉ ra
            # mỗi khung handler): tự đọc PC/LR đã lưu trên stack.
            entries += self._exception_entries()
        return [self._frame(address, caller=caller) for address, caller in entries[:max_frames]]

    def _exception_entries(self) -> list[tuple[int, bool]]:
        """[(PC bị ngắt, False), (LR đã lưu, True)] từ khung ngoại lệ trên stack, hoặc [] khi đang
        không ở trong handler hay đọc không được. PC = 0 hoặc ngoài code (con trỏ hỏng) bị bỏ."""
        try:
            lr = self._scalar(safe_expr.parse("LR").text)
            if not isinstance(lr, int):
                return []
            lr &= 0xFFFFFFFF
            if (lr >> 8) != 0xFFFFFF or (lr & 0xF) not in (1, 9, 0xD):
                return []                                   # không phải EXC_RETURN: không ở handler
            sp = self._scalar(safe_expr.parse("PSP" if lr & 0x4 else "MSP").text)
            if not isinstance(sp, int) or sp % 4:
                return []
            self._check_read(sp, 32)
            words = struct.unpack("<8I", self.read_memory(sp, 32))
        except KdmError:
            return []
        stacked_lr, stacked_pc = words[5], words[6]
        entries = []
        if 0x100 <= stacked_pc < 0xE0000000:
            entries.append((stacked_pc & ~1, False))
        if 0x100 <= stacked_lr < 0xE0000000:
            entries.append((stacked_lr & ~1, True))
        return entries

    def addr_to_line(self, address: int) -> Frame | None:
        frame = self._frame(address, caller=False)
        if frame.function is None and frame.file is None:
            return None
        return frame

    # ------------------------------------------------------------ ghi (Phase 4, mức write)

    def write_memory(self, address: int, data: bytes) -> None:
        """MỘT lần UVSC_DBG_MEM_WRITE. Service đã kiểm quyền và vùng ghi; backend không tự halt:
        uVision/probe không ghi được lúc chip chạy thì báo NOT_SUPPORTED."""
        if not 1 <= len(data) <= 1024 or address < 0 or address + len(data) > 1 << 32:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Địa chỉ/độ dài ghi không hợp lệ (1..1024 byte)")
        try:
            self._client().mem_write(address, bytes(data))
        except UvscError as exc:
            error = kdm_error(exc, f"MEM_WRITE 0x{address:08X}")
            if error.code in (ErrorCode.BACKEND_ERROR, ErrorCode.TARGET_RUNNING):
                try:
                    running = self.status().state == TargetState.RUNNING
                except KdmError:
                    running = False
                if running:
                    raise KdmError(
                        ErrorCode.NOT_SUPPORTED,
                        f"MEM_WRITE 0x{address:08X}: uVision/probe không ghi được khi chip đang "
                        f"chạy ({exc})",
                        "KDM không tự halt để ghi (PWM/motor vẫn chạy khi CPU dừng). Người dùng "
                        "tự dừng chip trong Keil nếu chấp nhận.") from exc
            raise error from exc

    def halt(self) -> None:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def run(self) -> None:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def step(self, mode: str, count: int) -> None:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def reset(self, halt_after: bool) -> None:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def add_breakpoint(self, kind, address, size, location, condition, count) -> Breakpoint:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def remove_breakpoint(self, breakpoint_id: int) -> None:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)

    def list_breakpoints(self) -> list[Breakpoint]:
        raise KdmError(ErrorCode.NOT_SUPPORTED, _PHASE4)
