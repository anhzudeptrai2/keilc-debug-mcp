"""DLL UVSC giả: nói đúng giao thức ctypes của `bindings.Uvsc` (byref, bộ đệm, mã trạng thái),
để test client/backend mà không cần Keil. Không mô phỏng cú pháp biểu thức của uVision: mỗi biểu
thức được đăng ký tường minh bằng `World.add_var` / `World.values`.
"""

from __future__ import annotations

import ctypes as c
import time
from pathlib import Path

from kdm.backends.uvsc import bindings as b

PARSE_ERROR, NO_PROJECT, NOT_DEBUGGING, NO_ADRMAP = 13, 2, 6, 32


class World:
    def __init__(self):
        self.debugging = True
        self.running = False
        self.target = "Test"
        self.axf = "Objects\\fault_lab.axf"
        self.registers: dict[str, int] = {}
        self.memory: dict[int, int] = {}
        self.stack: list[tuple[int, int, int]] = []
        self.lines: dict[int, tuple[int, str, str]] = {}
        self.values: dict[str, tuple[int, int]] = {}     # văn bản chuẩn hoá -> (vType, raw)
        self.errors: dict[str, tuple[int, str]] = {}     # văn bản -> (uv_status, thông báo)
        self.calls: list[tuple] = []
        self.texts: list[str] = []                       # mọi biểu thức đã gửi cho calc
        self.pending: dict[str, list[int]] = {}          # tên hàm -> các mã lỗi sẽ trả lần lượt
        self.always: dict[str, int] = {}                 # tên hàm -> luôn trả mã lỗi này
        self.delay = 0.0
        self.writes: list[tuple[int, bytes]] = []        # mọi lần MEM_WRITE thành công
        self.write_error: tuple[int, str] | None = None  # (uv_status, thông báo) cho mọi MEM_WRITE
        self.callback = None
        self.last_error = (0, 0, "")
        self.opened = 0

    def factory(self, _path: Path) -> "FakeUvsc":
        return FakeUvsc(self)

    def add_var(self, name: str, vtype: int, value: int, address: int, size: int) -> None:
        """Đăng ký biến: tên, (&tên) và sizeof(tên)."""
        self.values[name] = (vtype, value)
        self.values[f"(&{name})"] = (12, address)
        self.values[f"sizeof({name})"] = (6, size)

    def poke(self, address: int, data: bytes) -> None:
        for offset, byte in enumerate(data):
            self.memory[address + offset] = byte

    def inject(self, function: str, *statuses: int) -> None:
        self.pending.setdefault(function, []).extend(statuses)

    def count(self, function: str) -> int:
        return sum(1 for call in self.calls if call[0] == function)


class FakeUvsc:
    def __init__(self, world: World):
        self.w = world

    # ------------------------------------------------------------ tiện ích
    def _begin(self, name: str, *detail) -> int:
        self.w.calls.append((name, *detail))
        if name in self.w.always:
            return self.w.always[name]
        if self.w.pending.get(name):
            return self.w.pending[name].pop(0)
        return 0

    def _error(self, uv_status: int, text: str, operation: int = 0) -> int:
        self.w.last_error = (operation, uv_status, text)
        return b.UVSC_COMMAND_ERROR

    # ------------------------------------------------------------ hàm DLL
    def version(self, pa, pb):
        pa._obj.value, pb._obj.value = 229, 229

    def init(self, low, high):
        return self._begin("init", low, high)

    def uninit(self):
        return self._begin("uninit")

    def open(self, name, phandle, pport, uvcmd, runmode, callback, custom, logfile, logwin, logcb):
        status = self._begin("open", pport._obj.value)
        if status:
            return status
        self.w.callback = callback
        self.w.opened += 1
        phandle._obj.value = 0
        return 0

    def close(self, handle, terminate):
        return self._begin("close", handle, terminate)

    def last_error(self, handle, pop, puv, text, size):
        operation, uv_status, message = self.w.last_error
        pop._obj.value, puv._obj.value = operation, uv_status
        text.value = message.encode("latin-1")
        return 0

    def sock_version(self, handle, pmajor, pminor):
        pmajor._obj.value, pminor._obj.value = 2, 29
        return 0

    def dbg_status(self, handle, pexec):
        status = self._begin("dbg_status")
        if status:
            return status
        if not self.w.debugging:
            return self._error(NOT_DEBUGGING, "Target is not in debug mode")
        pexec._obj.value = 1 if self.w.running else 0
        return 0

    def _path(self, name, answer, value):
        status = self._begin(name)
        if status:
            return status
        if not self.w.debugging and name == "cur_target" and not self.w.target:
            return self._error(NO_PROJECT, "No project")
        answer._obj.szStr = value.encode("latin-1")
        answer._obj.nLen = len(value) + 1
        return 0

    def cur_target(self, handle, request, answer, size):
        return self._path("cur_target", answer, self.w.target)

    def output_name(self, handle, request, answer, size):
        return self._path("output_name", answer, self.w.axf)

    def calc(self, handle, pvset, length):
        status = self._begin("calc")
        vset = pvset._obj
        text = vset.str.szStr.decode("ascii")
        assert vset.str.nLen == len(text)
        assert length == c.sizeof(b.VSET) - b.SSTR_CAPACITY + len(text) + 1
        self.w.texts.append(text)
        if self.w.delay:
            time.sleep(self.w.delay)
        if status:
            return status
        if not self.w.debugging:
            return self._error(NOT_DEBUGGING, "Target is not in debug mode")
        if text in self.w.errors:
            return self._error(*self.w.errors[text])
        if text in self.w.registers:
            vset.val.vType, vset.val.v = 9, self.w.registers[text]
            return 0
        if text in self.w.values:
            vset.val.vType, vset.val.v = self.w.values[text]
            return 0
        return self._error(PARSE_ERROR, "Error in expression")

    def mem_read(self, handle, address, size):
        status = self._begin("mem_read", address, size)
        if status:
            return status
        amem = b.AMEM.from_address(address)
        start, count = amem.nAddr, amem.nBytes
        assert size == c.sizeof(b.AMEM) + count
        offset = b.AMEM.aBytes.offset
        for i in range(count):
            if start + i not in self.w.memory:
                amem.nErr, amem.ErrAddr = 1, start + i
                return 0
            c.c_ubyte.from_address(address + offset + i).value = self.w.memory[start + i]
        return 0

    def mem_write(self, handle, address, size):
        status = self._begin("mem_write", address, size)
        if self.w.delay:
            time.sleep(self.w.delay)
        if status:
            return status
        amem = b.AMEM.from_address(address)
        start, count = amem.nAddr, amem.nBytes
        assert size == c.sizeof(b.AMEM) + count
        offset = b.AMEM.aBytes.offset
        if self.w.write_error is not None:                      # mô phỏng probe từ chối ghi
            return self._error(*self.w.write_error)
        for i in range(count):
            if start + i not in self.w.memory:
                amem.nErr, amem.ErrAddr = 1, start + i
                return 0
        for i in range(count):
            self.w.memory[start + i] = c.c_ubyte.from_address(address + offset + i).value
        self.w.writes.append((start, bytes(self.w.memory[start + i] for i in range(count))))
        return 0

    def enum_stack(self, handle, request, frames, pcount):
        status = self._begin("enum_stack")
        if status:
            return status
        for index, (item, address, ret) in enumerate(self.w.stack):
            frames[index].nItem, frames[index].nAdr, frames[index].nRetAdr = item, address, ret
        pcount._obj.value = len(self.w.stack)
        return 0

    def to_fileline(self, handle, prequest, buffer_address, plength):
        address = prequest._obj.nAdr
        status = self._begin("to_fileline", address, prequest._obj.flags)
        if status:
            return status
        if address not in self.w.lines:
            return self._error(NO_ADRMAP, "Address mapping failed\n", 0x2018)
        line, file, function = self.w.lines[address]
        header = b.AFLMAP.from_address(buffer_address)
        header.nLine, header.nAdr = line, address
        header.iFile, header.iFunc = 1, 1 + len(file) + 1
        tail = b"\0" + file.encode() + b"\0" + function.encode() + b"\0"
        base = b.AFLMAP.szFile.offset
        c.memmove(buffer_address + base, tail, len(tail))
        plength._obj.value = base + len(tail)
        return 0
