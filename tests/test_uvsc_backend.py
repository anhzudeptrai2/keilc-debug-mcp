"""Backend UVSC với DLL giả: kết nối, đọc, lỗi, tự nối lại, call stack, an toàn biểu thức."""

import ctypes
import json
import struct

import pytest

from kdm import safe_expr
from kdm.backends.base import TargetState
from kdm.backends.uvsc import UvscBackend, bindings as b, create_backend, locate
from kdm.backends.uvsc.client import UvscClient
from kdm.core.elf import load_elf
from kdm.errors import ErrorCode, KdmError
from kdm.service import KdmService

from conftest import AXF, make_project
from fake_uvsc import NO_ADRMAP, World

UINT, CHAR, SHORT, FLOAT, DOUBLE, PTR, STRUCT, ENUM, ULONG = 5, 2, 6, 10, 11, 12, 14, 17, 9


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def keil(tmp_path):
    (tmp_path / "UV4").mkdir()
    (tmp_path / "UV4" / "UV4.exe").write_bytes(b"")
    (tmp_path / "UV4" / "UVSC64.dll").write_bytes(b"")
    (tmp_path / "TOOLS.INI").write_text("[UV2]\nSocketPort=4823\n[ARM]\nPATH=\"X:\\\"\n")
    return tmp_path


@pytest.fixture
def world():
    return World()


@pytest.fixture
def make(keil, world):
    created = []

    def build(**options) -> UvscBackend:
        options.setdefault("keil_dir", str(keil))
        options.setdefault("dll", str(keil / "UV4" / "UVSC64.dll"))
        options.setdefault("uvsc_factory", world.factory)
        options.setdefault("clock", Clock())
        backend = UvscBackend(**options)
        created.append(backend)
        return backend

    yield build
    for backend in created:
        backend.disconnect()


@pytest.fixture
def backend(make):
    instance = make()
    instance.connect()
    return instance


def code(call) -> str:
    with pytest.raises(KdmError) as caught:
        call()
    return caught.value.code.value


def parsed(text: str):
    return safe_expr.parse(text)


# ------------------------------------------------------------ kết nối

def test_port_comes_from_tools_ini(backend, world):
    assert ("open", 4823) in world.calls
    assert backend.version() == {"uvsc": "2.29", "uvsock": "2.29", "port": 4823}


def test_configured_port_wins(make, world):
    make(port=5000).connect()
    assert ("open", 5000) in world.calls


def test_never_connects_with_port_zero(make, world):
    assert code(make(port=0).connect) == "CONFIG_ERROR"
    assert world.count("open") == 0
    with pytest.raises(ValueError):
        UvscClient("x", 0)


def test_uvsock_disabled_without_socketport(make, keil, world):
    (keil / "TOOLS.INI").write_text("[UV2]\n")
    assert code(make().connect) == "UVSOCK_DISABLED"
    assert world.count("open") == 0


def test_no_keil_folder(make, tmp_path):
    assert code(make(keil_dir=str(tmp_path / "khong-co")).connect) == "NOT_CONNECTED"


def test_open_failure_blames_uvision_not_running(make, world, monkeypatch):
    world.always["open"] = 1
    monkeypatch.setattr(locate, "running_uvision", lambda: [])
    backend = make()
    with pytest.raises(KdmError) as caught:
        backend.connect()
    assert caught.value.code.value == "NOT_CONNECTED" and "chưa chạy" in caught.value.message


def test_open_failure_with_uvision_running_blames_uvsock(make, world, monkeypatch):
    world.always["open"] = 1
    monkeypatch.setattr(locate, "running_uvision", lambda: ["UV4.exe"])
    assert code(make().connect) == "UVSOCK_DISABLED"


def test_disconnect_never_terminates_uvision(backend, world):
    backend.disconnect()
    assert ("close", 0, 0) in world.calls  # (handle, terminate=0)
    assert backend.client is None
    assert code(backend.status) == "NOT_CONNECTED"


def test_create_backend_from_profile_section(keil):
    section = type("S", (), {"keil_dir": "auto", "uvsc_dll": "auto", "uvsc_port": 4823,
                             "timeout_ms": 500})()
    made = create_backend(section)
    assert isinstance(made, UvscBackend) and made.port == 4823 and made.timeout_ms == 500


# ------------------------------------------------------------ trạng thái, project

def test_status_halted_running_and_not_debugging(backend, world):
    clock = backend.clock
    world.registers["PC"] = 0x080001C2
    status = backend.status()
    assert status.state == TargetState.HALTED and status.pc == 0x080001C2
    clock.now += 1
    world.running = True
    assert backend.status().state == TargetState.RUNNING
    clock.now += 1
    world.debugging = False
    assert backend.status().state == TargetState.NOT_DEBUGGING


def test_status_is_cached_for_a_short_time(backend, world):
    world.registers["PC"] = 0x08000100
    backend.status()
    backend.status()
    assert world.count("dbg_status") == 1
    backend.clock.now += 1
    backend.status()
    assert world.count("dbg_status") == 2


def test_project_info_is_relative_axf(backend, world):
    world.target, world.axf = "Debug", "Objects\\x.axf"
    info = backend.project_info()
    assert (info.target, info.axf, info.uvprojx) == ("Debug", "Objects\\x.axf", None)
    backend.project_info()
    assert world.count("cur_target") == 1 and world.count("output_name") == 1   # cache ngắn
    backend.clock.now += 5
    world.target = "Release"
    assert backend.project_info().target == "Release"


# ------------------------------------------------------------ đọc bộ nhớ

def test_read_memory_is_chunked(backend, world):
    world.poke(0x20000000, bytes(i % 251 for i in range(2500)))
    data = backend.read_memory(0x20000000, 2500)
    assert data == bytes(i % 251 for i in range(2500))
    base = ctypes.sizeof(b.AMEM)             # header 25 byte, tính cả byte đầu của dữ liệu
    assert [call[2] for call in world.calls if call[0] == "mem_read"] == [
        base + 1024, base + 1024, base + 452]


def test_read_memory_error_address(backend, world):
    world.poke(0x20000000, bytes(8))
    with pytest.raises(KdmError) as caught:
        backend.read_memory(0x20000000, 16)
    assert caught.value.code.value == "BACKEND_ERROR"
    assert "0x20000008" in caught.value.message
    assert code(lambda: backend.read_memory(0xFFFFFFF0, 64)) == "INVALID_ARGUMENT"


# ------------------------------------------------------------ biểu thức

def test_eval_scalar_types(backend, world):
    world.add_var("uwTick", UINT, 206456, 0x20000248, 4)
    world.add_var("temp", CHAR, 0xFB, 0x20000100, 1)
    world.add_var("gain", FLOAT, struct.unpack("<I", struct.pack("<f", 1.5))[0], 0x20000104, 4)
    world.add_var("ratio", DOUBLE, struct.unpack("<Q", struct.pack("<d", -2.25))[0],
                  0x20000108, 8)
    world.add_var("state", ENUM, 2, 0x20000110, 1)
    world.add_var("g_ptr", PTR, 0x20000004, 0x20000114, 4)
    value = backend.eval_expression(parsed("uwTick"))
    assert (value.value, value.type, value.address, value.size) == (206456, "uint", 0x20000248, 4)
    assert backend.eval_expression(parsed("temp")).value == -5
    assert backend.eval_expression(parsed("gain")).value == 1.5
    assert backend.eval_expression(parsed("ratio")).value == -2.25
    state = backend.eval_expression(parsed("state"))
    assert (state.value, state.type, state.size) == (2, "enum", 1)
    pointer = backend.eval_expression(parsed("g_ptr"))
    assert pointer.value == 0x20000004 and pointer.type == "void *"   # service in 0x...


def test_eval_rvalue_has_no_address(backend, world):
    world.values["(uwTick + 1)"] = (UINT, 7)
    value = backend.eval_expression(parsed("uwTick + 1"))
    assert value.value == 7 and value.address is None and value.size == 4


def f32(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def test_eval_reads_scalar_array_with_one_memory_read(backend, world):
    # tên mảng hiện ra như con trỏ có giá trị = địa chỉ của chính nó
    world.add_var("route", PTR, 0x200000AC, 0x200000AC, 20)
    world.add_var("route[0]", FLOAT, f32(1.5), 0x200000AC, 4)
    world.poke(0x200000AC, b"".join(struct.pack("<f", v) for v in (1.5, -2.0, 0, 3.25, 9)))
    value = backend.eval_expression(parsed("route"))
    assert value.value == [1.5, -2.0, 0.0, 3.25, 9.0]
    assert (value.type, value.address, value.size) == ("float[5]", 0x200000AC, 20)
    assert world.count("mem_read") == 1


def test_eval_reads_small_and_multidimensional_arrays(backend, world):
    # uint16_t a[2]: sizeof bằng con trỏ nhưng giá trị = địa chỉ nên vẫn là mảng
    world.add_var("a", PTR, 0x20000300, 0x20000300, 4)
    world.add_var("a[0]", 7, 1, 0x20000300, 2)
    world.poke(0x20000300, struct.pack("<HH", 513, 65535))
    assert backend.eval_expression(parsed("a")).value == [513, 65535]
    # uint8_t m[2][3]
    world.add_var("m", PTR, 0x20000400, 0x20000400, 6)
    world.add_var("m[0]", PTR, 0x20000400, 0x20000400, 3)
    world.add_var("m[0][0]", 3, 1, 0x20000400, 1)
    world.poke(0x20000400, bytes([1, 2, 3, 4, 5, 6]))
    grid = backend.eval_expression(parsed("m"))
    assert grid.value == [[1, 2, 3], [4, 5, 6]] and grid.type == "uchar[2][3]"
    # mảng con trỏ: giá trị phần tử không phải địa chỉ của mảng
    world.add_var("pp", PTR, 0x20000500, 0x20000500, 8)
    world.add_var("pp[0]", PTR, 0x20000010, 0x20000500, 4)
    world.poke(0x20000500, struct.pack("<II", 0x20000010, 0))
    assert backend.eval_expression(parsed("pp")).value == [0x20000010, 0]


def test_eval_refuses_structs_and_unreadable_arrays(backend, world):
    world.values["g_motor"] = (STRUCT, 0)
    assert code(lambda: backend.eval_expression(parsed("g_motor"))) == "NOT_SUPPORTED"
    world.add_var("items", PTR, 0x20000600, 0x20000600, 16)
    world.add_var("items[0]", STRUCT, 0, 0x20000600, 8)           # mảng struct: chưa biết bố cục
    with pytest.raises(KdmError) as caught:
        backend.eval_expression(parsed("items"))
    assert caught.value.code.value == "NOT_SUPPORTED" and "struct" in caught.value.message
    world.add_var("huge", PTR, 0x20001000, 0x20001000, 0)
    world.values["sizeof(huge)"] = (UINT, 70000)                  # sizeof(short) không chứa nổi
    assert code(lambda: backend.eval_expression(parsed("huge"))) == "NOT_SUPPORTED"
    assert world.count("mem_read") == 0


def test_eval_unknown_symbol_maps_to_symbol_not_found(backend, world):
    with pytest.raises(KdmError) as caught:
        backend.eval_expression(parsed("nonexistent_xyz"))
    assert caught.value.code.value == "SYMBOL_NOT_FOUND"
    assert "static" in caught.value.hint


def test_eval_reports_not_debugging(backend, world):
    world.add_var("uwTick", UINT, 1, 0x20000248, 4)
    world.debugging = False
    assert code(lambda: backend.eval_expression(parsed("uwTick"))) == "NOT_DEBUGGING"


def test_only_canonical_safe_expr_text_reaches_uvision(backend, world):
    world.registers.update(PC=0x08000100, SP=0x20000400)
    world.add_var("a", UINT, 1, 0x20000000, 4)
    world.add_var("b", UINT, 2, 0x20000004, 4)
    for text in ("a", "a+b", "(a)", "a [0]", "*(&a)", "g.f->h", "sizeof(a)"):
        try:
            backend.eval_expression(parsed(text))
        except KdmError:
            pass
    backend.status()
    backend.read_core_registers()
    assert world.texts
    for sent in world.texts:
        assert safe_expr.parse(sent).text == sent, sent
        assert "=" not in sent.replace("==", "").replace("<=", "").replace(">=", "") \
            .replace("!=", "")


def test_unsafe_expressions_never_get_that_far():
    for text in ("PC = 0x99", "x++", "f(1)", "a = 1"):
        with pytest.raises(KdmError):
            safe_expr.parse(text)


# ------------------------------------------------------------ address_of

def test_address_of_lvalue_and_rvalue(backend, world):
    world.add_var("uwTick", UINT, 1, 0x20000248, 4)
    assert backend.address_of(parsed("uwTick").node) == (0x20000248, 4)
    assert backend.address_of(parsed("uwTick + 1").node) is None
    assert backend.address_of(parsed("nonexistent").node) is None   # không đọc gì


def test_address_of_uses_short_cache_and_session_size_cache(backend, world):
    world.add_var("uwTick", UINT, 1, 0x20000248, 4)
    node = parsed("uwTick").node
    backend.address_of(node)
    backend.address_of(node)
    assert world.texts.count("(&uwTick)") == 1
    backend.clock.now += 1                       # hết TTL: hỏi lại địa chỉ, không hỏi lại sizeof
    backend.address_of(node)
    assert world.texts.count("(&uwTick)") == 2 and world.texts.count("sizeof(uwTick)") == 1


def test_address_of_bitfield_falls_back_to_container(backend, world):
    world.add_var("reg", UINT, 0, 0x40004400, 4)
    world.errors["(&reg.bit)"] = (13, "Error in expression")
    assert backend.address_of(parsed("reg.bit").node) == (0x40004400, 4)
    world.add_var("(*p)", UINT, 0, 0x40004404, 4)
    world.errors["(&p->bit)"] = (13, "Error in expression")
    assert backend.address_of(parsed("p->bit").node) == (0x40004404, 4)


# ------------------------------------------------------------ thanh ghi

def test_core_registers_need_halted_and_skip_unknown_names(backend, world):
    world.registers.update(R0=7, SP=0x20000400, PC=0x08000100, xPSR=0x01000000)
    registers = backend.read_core_registers()
    assert registers["R0"] == 7 and registers["xPSR"] == 0x01000000 and "R5" not in registers
    backend.clock.now += 1
    world.running = True
    assert code(backend.read_core_registers) == "TARGET_RUNNING"


# ------------------------------------------------------------ call stack, dòng code

def test_call_stack_uses_symbol_resolver_and_maps_lines(backend, world):
    world.registers["PC"] = 0x08000200
    world.stack = [(1, 0x08000200, 0x08000300), (2, 0x08000300, 0x08000300)]
    world.lines[0x08000200] = (42, "../Core/Src/a.c", "lexical_7")
    world.lines[0x080002FF] = (77, "../Core/Src/main.c", "main")      # địa chỉ trả về - 1
    backend.set_symbol_resolver(lambda a: {0x08000200: "_fadd", 0x080002FF: "main"}.get(a))
    frames = backend.call_stack(False, 16)
    assert [(f.address, f.function, f.file, f.line) for f in frames] == [
        (0x08000200, "_fadd", "../Core/Src/a.c", 42),
        (0x08000300, "main", "../Core/Src/main.c", 77)]
    assert ("to_fileline", 0x080002FF, 0) in world.calls


def test_call_stack_adds_pc_frame_when_uvision_returns_none(backend, world):
    world.registers["PC"] = 0x08000200
    backend.set_symbol_resolver(lambda a: "main")
    frames = backend.call_stack(False, 16)
    assert [(f.address, f.function, f.file, f.line) for f in frames] == [
        (0x08000200, "main", None, None)]        # NO_ADRMAP: vẫn có hàm từ symbol


def _exception_world(world, stacked_pc, stacked_lr, lr=0xFFFFFFF9, sp=0x20000410):
    world.registers.update({"PC": 0x0800008A, "LR": lr, "MSP": sp, "PSP": 0x20000800})
    world.stack = [(1, 0x0800008A, 0x0800008A)]        # uVision chỉ ra khung handler
    world.lines[0x0800008A] = (75, "startup.s", "HardFault_Handler")
    world.lines[0x0800010A] = (97, "fault_lab.c", "case_divide_by_zero")
    world.lines[0x0800034F] = (161, "fault_lab.c", "fault_lab_run")
    world.poke(sp, struct.pack("<8I", 0x64, 0, 0x20000450, 0, 0, stacked_lr, stacked_pc, 0x01000000))


def test_call_stack_reads_the_exception_frame_when_uvision_stops_at_the_handler(backend, world):
    """Đo thật (chia cho 0): ENUM_STACK chỉ trả khung handler, PC/LR đã lưu nằm trên stack."""
    _exception_world(world, stacked_pc=0x0800010A, stacked_lr=0x08000351)
    names = {0x0800008A: "HardFault_Handler", 0x0800010A: "case_divide_by_zero",
             0x08000350: "fault_lab_run"}
    backend.set_symbol_resolver(lambda a: names.get(a))
    frames = backend.call_stack(False, 16)
    assert [(f.address, f.function, f.line) for f in frames] == [
        (0x0800008A, "HardFault_Handler", 75), (0x0800010A, "case_divide_by_zero", 97),
        (0x08000350, "fault_lab_run", 161)]                    # LR lẻ -> địa chỉ chẵn, dòng của lời gọi
    assert ("to_fileline", 0x0800034F, 0) in world.calls       # tra tại địa chỉ trả về - 1
    assert len(backend.call_stack(False, 2)) == 2


def test_exception_frame_skips_null_pc_and_non_exception_state(backend, world):
    _exception_world(world, stacked_pc=0, stacked_lr=0x08000351)      # case 1: gọi con trỏ NULL
    frames = backend.call_stack(False, 16)
    assert [f.address for f in frames] == [0x0800008A, 0x08000350]
    world.registers["LR"] = 0x08000151                                  # thread mode: LR thường
    backend.clock.now += 1
    assert [f.address for f in backend.call_stack(False, 16)] == [0x0800008A]


def test_exception_frame_read_is_guarded_and_failure_is_not_fatal(backend, world):
    _exception_world(world, stacked_pc=0x0800010A, stacked_lr=0x08000351)
    seen = []
    backend.set_read_guard(lambda address, size: seen.append((address, size)))
    assert len(backend.call_stack(False, 16)) == 3 and seen == [(0x20000410, 32)]

    def deny(address, size):
        raise KdmError(ErrorCode.READ_SIDE_EFFECT, "chặn")
    backend.set_read_guard(deny)
    backend.clock.now += 1
    assert [f.address for f in backend.call_stack(False, 16)] == [0x0800008A]   # bỏ phần bổ sung


def test_call_stack_without_resolver_drops_lexical_names(backend, world):
    world.registers["PC"] = 0x08000200
    world.lines[0x08000200] = (9, "x.c", "lexical_3")
    assert backend.call_stack(False, 4)[0].function is None
    world.lines[0x08000200] = (9, "x.c", "real_func")
    backend.set_symbol_resolver(None)
    assert backend.call_stack(False, 4)[0].function == "real_func"


def test_call_stack_limits_and_needs_halted(backend, world):
    world.registers["PC"] = 0x08000200
    world.stack = [(i + 1, 0x08000200 + 2 * i, 0) for i in range(10)]
    assert len(backend.call_stack(False, 3)) == 3
    backend.clock.now += 1
    world.running = True
    assert code(lambda: backend.call_stack(False, 3)) == "TARGET_RUNNING"


def test_addr_to_line(backend, world):
    world.lines[0x08000200] = (42, "a.c", "foo")
    frame = backend.addr_to_line(0x08000200)
    assert (frame.function, frame.file, frame.line) == ("foo", "a.c", 42)
    assert backend.addr_to_line(0x08000999) is None                  # NO_ADRMAP, không có symbol
    backend.set_symbol_resolver(lambda a: "handler")
    assert backend.addr_to_line(0x08000999).function == "handler"
    assert NO_ADRMAP == 32


# ------------------------------------------------------------ tự nối lại, timeout

def test_reconnects_once_after_a_failed_call(backend, world):
    world.registers["PC"] = 0x08000100
    world.inject("dbg_status", 1)                       # UVSC_STATUS_FAILED
    assert backend.status().state == TargetState.HALTED
    assert backend.client.reconnects == 1 and world.opened == 2


def test_reconnects_after_uvision_reports_disconnect(backend, world):
    world.registers["PC"] = 0x08000100
    world.callback(None, b.UVSC_CB_DISCONNECTED, None)
    assert backend.client.disconnected_flag is True
    assert backend.status().state == TargetState.HALTED
    assert backend.client.reconnects == 1 and not backend.client.disconnected_flag


def test_permanent_loss_is_not_connected(backend, world):
    world.always["dbg_status"] = 1
    world.always["open"] = 1
    assert code(backend.status) == "NOT_CONNECTED"


def test_timeout(make, world):
    world.add_var("uwTick", UINT, 1, 0x20000248, 4)
    backend = make(timeout_ms=100)
    backend.connect()
    world.delay = 0.4
    with pytest.raises(KdmError) as caught:
        backend.eval_expression(parsed("uwTick"))
    assert caught.value.code.value == "TIMEOUT"


# ------------------------------------------------------------ chưa cài (Phase 4)

def test_control_and_write_are_not_implemented(backend):
    for call in (lambda: backend.halt(), lambda: backend.run(), lambda: backend.step("over", 1),
                 lambda: backend.reset(True),
                 lambda: backend.add_breakpoint("exec", 0x08000100, 2, None, None, 1),
                 lambda: backend.remove_breakpoint(1), lambda: backend.list_breakpoints()):
        assert code(call) == "NOT_SUPPORTED"


# ------------------------------------------------------------ ghi nhớ (MEM_WRITE)

def test_write_memory_is_one_mem_write_call(backend, world):
    world.poke(0x20000100, bytes(8))
    backend.connect()
    backend.write_memory(0x20000100, (0x12345678).to_bytes(4, "little"))
    assert world.writes == [(0x20000100, bytes.fromhex("78563412"))]
    assert world.count("mem_write") == 1                    # một lời gọi: word ghi nguyên tử
    assert backend.read_memory(0x20000100, 4) == bytes.fromhex("78563412")


def test_write_memory_rejects_bad_arguments(backend, world):
    backend.connect()
    for address, data in [(0x20000000, b""), (0x20000000, bytes(1025)), (0xFFFFFFFF, bytes(2))]:
        assert code(lambda: backend.write_memory(address, data)) == "INVALID_ARGUMENT"
    assert world.count("mem_write") == 0


def test_write_memory_reports_byte_error(backend, world):
    backend.connect()                                       # địa chỉ chưa có trong bộ nhớ giả
    assert code(lambda: backend.write_memory(0x20009000, b"\x01")) == "BACKEND_ERROR"
    assert world.writes == []


def test_write_while_running_refused_is_not_supported(backend, world):
    world.poke(0x20000100, bytes(4))
    world.running = True
    world.write_error = (30, "probe busy")                  # probe từ chối ghi khi chip chạy
    backend.connect()
    with pytest.raises(KdmError) as caught:
        backend.write_memory(0x20000100, b"\x01")
    assert caught.value.code.value == "NOT_SUPPORTED"
    assert "halt" in caught.value.hint
    assert world.count("dbg_status") >= 1 and world.writes == []


def test_write_refused_while_halted_stays_backend_error(backend, world):
    world.poke(0x20000100, bytes(4))
    world.running = False
    world.write_error = (30, "probe busy")
    backend.connect()
    assert code(lambda: backend.write_memory(0x20000100, b"\x01")) == "BACKEND_ERROR"


# ------------------------------------------------------------ qua service

def test_service_reads_variable_and_call_stack_through_uvsc(tmp_path, keil, world):
    root = make_project(tmp_path / "proj")
    elf = load_elf(AXF)
    for address, data in elf.load_segments:
        world.poke(address, data)
    world.target = "Debug"
    world.axf = "Objects/fault_lab.axf"            # tương đối so với thư mục .uvprojx
    world.poke(0x20000044, (1234).to_bytes(4, "little"))        # uwTick: DWARF + symbol, đọc 1 lần MEM_READ
    inside = elf.find("fault_lab_run").address + 2        # một địa chỉ bất kỳ trong hàm (không dò số cứng)
    world.registers["PC"] = inside
    world.stack = [(1, inside, 0x08000300), (2, 0x08000300, 0x08000300)]

    def factory(project):
        return UvscBackend(keil_dir=str(keil), dll=str(keil / "UV4" / "UVSC64.dll"),
                           uvsc_factory=world.factory)

    service = KdmService(cwd=root, env={}, backend_factory=factory)
    try:
        result = service.call("read_vars", {"exprs": ["uwTick"]})
        assert result["values"]["uwTick"]["value"] == 1234, result
        assert result["values"]["uwTick"]["source"] == "dwarf_mem"
        assert result["values"]["uwTick"]["type"] == "uint32_t"
        assert not any("uwTick" in text for text in world.texts), world.texts   # không hỏi uVision
        assert not any(w["code"] in ("FIRMWARE_MISMATCH", "PROJECT_MISMATCH")
                       for w in result.get("warnings", [])), result
        stack = service.call("call_stack", {})
        assert stack["frames"][0]["function"] == "fault_lab_run", stack
        assert "locals_note" not in stack
        asked = service.call("call_stack", {"locals": True})          # UVSC chưa lấy được biến cục bộ
        assert "locals" not in asked["frames"][0] and "locals_note" in asked
        # mảng 1 KB: backend đọc một lần, service tóm tắt và báo TRUNCATED
        world.add_var("big", PTR, 0x20000800, 0x20000800, 1024)
        world.add_var("big[0]", 3, 0, 0x20000800, 1)
        world.poke(0x20000800, bytes(i % 256 for i in range(1024)))
        before = len(world.calls)
        result = service.call("read_vars", {"exprs": ["big"]})
        block = ctypes.sizeof(b.AMEM) + 1024
        assert sum(1 for c in world.calls[before:] if c[0] == "mem_read" and c[2] == block) == 1
        assert result["values"]["big"]["type"] == "uchar[1024]" and result["values"]["big"]["size"] == 1024
        assert "TRUNCATED" in [w["code"] for w in result["warnings"]]
        assert len(json.dumps(result)) < 3000, "output phải được tóm tắt, không đổ cả 1 KB"
    finally:
        service.close()


# ------------------------------------------------------------ DWARF: struct, static, con trỏ

@pytest.fixture
def typed_backend(backend):
    backend.set_type_provider(load_elf(AXF).types)
    return backend


def test_struct_and_static_read_with_one_memory_read_and_no_calc(typed_backend, world):
    world.poke(0x20000010, bytes(range(16)) + struct.pack("<I", 0xDEADBEEF))   # g_canary
    world.poke(0x20000038, struct.pack("<I", 77))                              # s_random (static)
    canary = typed_backend.eval_expression(parsed("g_canary"))
    assert canary.value == {"buf": list(range(16)), "value": 0xDEADBEEF}
    assert (canary.address, canary.size, canary.source) == (0x20000010, 20, "dwarf_mem")
    static = typed_backend.eval_expression(parsed("s_random"))
    assert (static.value, static.type, static.address) == (77, "uint32_t", 0x20000038)
    assert typed_backend.eval_expression(parsed("g_canary.buf[3]")).value == 3
    assert typed_backend.address_of(parsed("g_canary.value").node) == (0x20000020, 4)
    assert world.count("calc") == 0 and world.count("mem_read") == 3


def test_dwarf_falls_back_to_uvision_for_what_it_cannot_walk(typed_backend, world):
    world.add_var("local_only", UINT, 5, 0x20000900, 4)            # không có trong DWARF cấp file
    assert typed_backend.eval_expression(parsed("local_only")).source == "uvsc_eval"
    world.values["(g_loop_cnt + 1)"] = (UINT, 8)                    # biểu thức không phải lvalue
    assert typed_backend.eval_expression(parsed("g_loop_cnt + 1")).value == 8
    assert code(lambda: typed_backend.eval_expression(parsed("nonexistent_xyz"))) == "SYMBOL_NOT_FOUND"


def test_missing_or_broken_type_provider_keeps_uvision_path(backend, world):
    world.add_var("uwTick", UINT, 9, 0x20000044, 4)
    assert backend.eval_expression(parsed("uwTick")).source == "uvsc_eval"
    backend.set_type_provider(lambda: None)
    assert backend.eval_expression(parsed("uwTick")).source == "uvsc_eval"

    def broken():
        raise KdmError(ErrorCode.CONFIG_ERROR, "x")
    backend.set_type_provider(broken)
    assert backend.eval_expression(parsed("uwTick")).source == "uvsc_eval"


def test_pointer_chain_is_guarded_before_every_read(backend, world):
    from test_dwarf import make_world
    backend.set_type_provider(make_world)
    world.poke(0x20000200, struct.pack("<I", 0x20000108))           # p -> pts[1]
    world.poke(0x20000108, struct.pack("<ii", 11, 22))
    checked = []
    backend.set_read_guard(lambda address, size: checked.append((address, size)))
    value = backend.eval_expression(parsed("p->y"))
    assert (value.value, value.address) == (22, 0x2000010C)
    assert checked == [(0x20000200, 4), (0x2000010C, 4)]            # con trỏ rồi đích, mỗi lần đọc
    assert backend.eval_expression(parsed("*p")).value == {"x": 11, "y": 22}

    def deny(address, size):
        if address >= 0x20000100 and address < 0x20000200:
            raise KdmError(ErrorCode.READ_SIDE_EFFECT,
                           "chặn")
    backend.set_read_guard(deny)
    before = world.count("mem_read")
    assert code(lambda: backend.eval_expression(parsed("p->y"))) == "READ_SIDE_EFFECT"
    assert world.count("mem_read") - before == 1                    # chỉ đọc con trỏ, không đọc đích


def test_ambiguous_static_name_is_reported(backend, world):
    from test_dwarf import FakeElf, U32, index_of
    from kdm.core.elf import Symbol
    symbols = [Symbol("count", 0x20000010, 4, "var", False, "a.c"),
               Symbol("count", 0x20000014, 4, "var", False, "b.c")]
    index = index_of(("count", "a.c", False, None, U32), ("count", "b.c", False, None, U32),
                     symbols=symbols)
    backend.set_type_provider(lambda: index)
    with pytest.raises(KdmError) as caught:
        backend.eval_expression(parsed("count"))
    assert caught.value.code.value == "SYMBOL_NOT_FOUND" and "a.c" in caught.value.message


def test_oversized_and_unbounded_types_are_refused(backend, world):
    from test_dwarf import Die, U8, array_die, index_of
    huge = array_die(U8, 9000)
    flexible = Die("DW_TAG_array_type", [Die("DW_TAG_subrange_type")], type=U8)
    index = index_of(("huge", "a.c", True, 0x20001000, huge),
                     ("flex", "a.c", True, 0x20002000, flexible))
    backend.set_type_provider(lambda: index)
    assert code(lambda: backend.eval_expression(parsed("huge"))) == "NOT_SUPPORTED"
    assert code(lambda: backend.eval_expression(parsed("flex"))) == "NOT_SUPPORTED"
    assert world.count("mem_read") == 0


def test_service_reads_struct_static_and_blocks_side_effect_pointer(tmp_path, keil, world):
    root = make_project(tmp_path / "proj")
    for address, data in load_elf(AXF).load_segments:
        world.poke(address, data)
    world.target, world.axf = "Debug", "Objects/fault_lab.axf"
    world.poke(0x20000010, bytes(range(16)) + struct.pack("<I", 5))
    world.poke(0x20000038, struct.pack("<I", 123))
    world.registers["PC"] = 0x080001C2
    service = KdmService(cwd=root, env={}, backend_factory=lambda p: UvscBackend(
        keil_dir=str(keil), dll=str(keil / "UV4" / "UVSC64.dll"), uvsc_factory=world.factory))
    try:
        result = service.call("read_vars", {"exprs": ["g_canary", "s_random"]})
        assert result["values"]["g_canary"]["value"]["value"] == 5, result
        assert result["values"]["g_canary"]["value"]["buf"][:3] == [0, 1, 2]
        assert result["values"]["s_random"]["value"] == 123
        found = service.call("lookup", {"symbol": "g_canary"})["symbols"][0]
        assert found["type"] == "struct {...}" and found["size"] == 20
        listed = {m["name"]: m for m in service.call("lookup", {"pattern": "s_random"})["matches"]}
        assert listed["s_random"]["type"] == "uint32_t" and listed["s_random"]["scope"] == "static"
        with pytest.raises(KdmError) as caught:                      # vùng có tác dụng phụ
            service._check_address(0x40013804, 4)                    # USART1.DR
        assert caught.value.code.value == "READ_SIDE_EFFECT"
    finally:
        service.close()


def test_scalar_info_resolves_typedef_enum_and_refuses_aggregates(backend, world):
    from test_dwarf import Die, U32, index_of, struct_die, member
    colour = Die("DW_TAG_enumeration_type", [Die("DW_TAG_enumerator", DW_AT_name=b"A",
                 DW_AT_const_value=1)], DW_AT_name=b"colour", DW_AT_byte_size=1)
    alias = Die("DW_TAG_typedef", type=colour, DW_AT_name=b"colour_t")
    pair = struct_die("Pair", [member("a", U32, 0), member("b", U32, 4)], 8)
    index = index_of(("state", "a.c", True, 0x20000010, alias), ("n", "a.c", True, 0x20000020, U32),
                     ("pair", "a.c", True, 0x20000030, pair))
    backend.set_type_provider(lambda: index)
    info = backend.scalar_info(parsed("state").node)
    assert (info.kind, info.size) == ("uint", 1)
    assert backend.scalar_info(parsed("n").node).size == 4
    assert backend.scalar_info(parsed("pair").node) is None          # struct: không phải vô hướng
    assert backend.scalar_info(parsed("pair.a").node).size == 4
    assert backend.scalar_info(parsed("unknown_symbol").node) is None
    assert world.count("calc") == 0
    backend.set_type_provider(None)
    assert backend.scalar_info(parsed("state").node) is None         # không DWARF: không đoán
