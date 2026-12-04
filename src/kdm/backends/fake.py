"""Backend giả cho test và demo: RAM, thanh ghi, symbol, call stack lấy từ dict/JSON.

Có bộ tính biểu thức nhỏ trên cây safe_expr với ngữ nghĩa C đủ dùng cho test.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from ..core.ctype import Scalar, decode, encode, scalar
from ..errors import ErrorCode, KdmError
from ..safe_expr import (Binary, Cast, Char, Ident, Index, Member, Node, Num, SafeExpr,
                         SizeofExpr, SizeofType, Unary, is_lvalue, parse)
from .base import (Breakpoint, BuildResult, DebugBackend, Frame, OutputLine, ProjectInfo,
                   Status, TargetState, TaskInfo, Value)


class _OptimizedOut(Exception):
    pass


def _int(value: Any) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)


class FakeBackend(DebugBackend):
    name = "fake"

    def __init__(self, spec: dict | None = None, clock: Callable[[], float] = time.monotonic):
        spec = spec or {}
        self.spec = spec
        self.clock = clock
        self.connected = False
        self.state = TargetState(spec.get("state", "running"))
        self.registers = {k: _int(v) for k, v in spec.get("registers", {}).items()}
        self.types: dict[str, dict] = spec.get("types", {})
        self.symbols: dict[str, dict] = dict(spec.get("symbols", {}))
        self.functions: dict[str, dict] = spec.get("functions", {})
        self.lines = {_int(k): v for k, v in spec.get("lines", {}).items()}
        self.memory: dict[int, int] = {}
        self.read_log: list[tuple[int, int]] = []
        self.write_log: list[tuple[int, bytes]] = []
        self.on_read: list[Callable[["FakeBackend"], None]] = []
        self.events: list[dict] = []
        self.fail: KdmError | None = None
        self.breakpoints = [Breakpoint(**{**bp, "address": _int(bp["address"])})
                            for bp in spec.get("breakpoints", [])]
        for block in spec.get("memory", []):
            address = _int(block["addr"])
            if "u32" in block:
                self.poke(address, _int(block["u32"]).to_bytes(4, "little"))
            if "hex" in block:
                self.poke(address, bytes.fromhex(block["hex"]))
            if "zero" in block:
                self.poke(address, bytes(_int(block["zero"])))
        for name, symbol in self.symbols.items():
            if "addr" in symbol and not symbol.get("optimized_out"):
                address = _int(symbol["addr"])
                self.poke(address, bytes(self.size_of(symbol["type"])))
                if "value" in symbol:
                    self.store(address, symbol["type"], symbol["value"])
        self._tick = spec.get("auto_tick")
        self._started = clock()

    @classmethod
    def from_file(cls, path: str | Path) -> "FakeBackend":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    # ------------------------------------------------------------ bộ nhớ & kiểu

    def poke(self, address: int, data: bytes) -> None:
        for offset, byte in enumerate(data):
            self.memory[address + offset] = byte

    def peek(self, address: int, length: int) -> bytes:
        try:
            return bytes(self.memory[address + i] for i in range(length))
        except KeyError:
            raise KdmError(ErrorCode.BACKEND_ERROR,
                           f"Không đọc được bộ nhớ tại 0x{address:08X} (bus error)",
                           "Kiểm tra địa chỉ.") from None

    def set_value(self, expr: str, value: Any) -> None:
        address, type_name = self._lvalue(parse(expr).node)
        self.store(address, type_name, value)

    def _parse_type(self, name: str):
        text = " ".join(name.replace("*", " * ").split())
        array = re.fullmatch(r"(.*?)\s*((?:\[\d+\])+)", text)
        if array:
            dims = re.findall(r"\[(\d+)\]", array.group(2))
            inner = array.group(1) + "".join(f"[{d}]" for d in dims[1:])
            return "array", inner, int(dims[0])
        if text.endswith("*"):
            return "ptr", text[:-1].strip()
        info = scalar(text)
        if info:
            return "scalar", info
        short = re.sub(r"^(struct|union|enum)\s+", "", text)
        if short in self.types:
            return "struct", self.types[short]
        raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Không biết kiểu '{name}'", "")

    def size_of(self, name: str) -> int:
        parsed = self._parse_type(name)
        if parsed[0] == "array":
            return parsed[2] * self.size_of(parsed[1])
        if parsed[0] == "ptr":
            return 4
        if parsed[0] == "scalar":
            return parsed[1].size
        return parsed[1]["size"]

    def load(self, address: int, name: str) -> Any:
        parsed = self._parse_type(name)
        if parsed[0] == "array":
            step = self.size_of(parsed[1])
            return [self.load(address + i * step, parsed[1]) for i in range(parsed[2])]
        if parsed[0] == "ptr":
            return decode(self.peek(address, 4), Scalar("ptr", 4))
        if parsed[0] == "scalar":
            return decode(self.peek(address, parsed[1].size), parsed[1])
        return {field: self.load(address + offset, kind)
                for field, (offset, kind) in parsed[1]["fields"].items()}

    def store(self, address: int, name: str, value: Any) -> None:
        parsed = self._parse_type(name)
        if parsed[0] == "array":
            step = self.size_of(parsed[1])
            for index, item in enumerate(value):
                self.store(address + index * step, parsed[1], item)
        elif parsed[0] == "ptr":
            self.poke(address, _int(value).to_bytes(4, "little"))
        elif parsed[0] == "scalar":
            self.poke(address, encode(value, parsed[1]))
        else:
            for field, item in value.items():
                offset, kind = parsed[1]["fields"][field]
                self.store(address + offset, kind, item)

    # ------------------------------------------------------------ tính biểu thức

    def _lvalue(self, node: Node) -> tuple[int, str]:
        if isinstance(node, Ident):
            name = node.name.rsplit("\\", 1)[-1]
            symbol = self.symbols.get(name)
            if symbol is None:
                raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Không có symbol '{node.name}'")
            if symbol.get("optimized_out"):
                raise _OptimizedOut()
            return _int(symbol["addr"]), symbol["type"]
        if isinstance(node, Member):
            if node.arrow:
                base, type_name = self._rvalue(node.obj)
                parsed = self._parse_type(type_name)
                if parsed[0] != "ptr":
                    raise self._type_error("'->' cần con trỏ")
                type_name = parsed[1]
            else:
                base, type_name = self._lvalue(node.obj)
            parsed = self._parse_type(type_name)
            if parsed[0] != "struct" or node.field not in parsed[1]["fields"]:
                raise KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                               f"'{type_name}' không có field '{node.field}'")
            offset, kind = parsed[1]["fields"][node.field]
            return base + offset, kind
        if isinstance(node, Index):
            index, _ = self._rvalue(node.index)
            if is_lvalue(node.obj):
                base, type_name = self._lvalue(node.obj)
                parsed = self._parse_type(type_name)
                if parsed[0] == "array":
                    return base + int(index) * self.size_of(parsed[1]), parsed[1]
            pointer, type_name = self._rvalue(node.obj)
            parsed = self._parse_type(type_name)
            if parsed[0] != "ptr":
                raise self._type_error("'[]' cần mảng hoặc con trỏ")
            return pointer + int(index) * self.size_of(parsed[1]), parsed[1]
        if isinstance(node, Unary) and node.op == "*":
            pointer, type_name = self._rvalue(node.operand)
            parsed = self._parse_type(type_name)
            if parsed[0] != "ptr":
                raise self._type_error("'*' cần con trỏ")
            return pointer, parsed[1]
        raise self._type_error("biểu thức không phải lvalue")

    @staticmethod
    def _type_error(message: str) -> KdmError:
        return KdmError(ErrorCode.INVALID_ARGUMENT, f"Lỗi kiểu: {message}", "Sửa biểu thức.")

    def _rvalue(self, node: Node) -> tuple[Any, str]:
        """Giá trị dùng trong phép tính: mảng thoái hoá thành con trỏ."""
        if isinstance(node, Num):
            if isinstance(node.value, float):
                return node.value, "double"
            unsigned = "u" in node.text.lower() or node.value > 0x7FFFFFFF
            wide = node.value > 0xFFFFFFFF or "ll" in node.text.lower()
            return node.value, (("unsigned long long" if unsigned else "long long") if wide
                                else ("unsigned int" if unsigned else "int"))
        if isinstance(node, Char):
            return node.value, "int"
        if isinstance(node, Ident) and node.name in self.functions:
            return _int(self.functions[node.name]["addr"]), "void *"
        if is_lvalue(node):
            address, type_name = self._lvalue(node)
            parsed = self._parse_type(type_name)
            if parsed[0] == "array":
                return address, parsed[1] + " *"
            if parsed[0] == "struct":
                return self.load(address, type_name), type_name
            return self.load(address, type_name), type_name
        if isinstance(node, Unary):
            if node.op == "&":
                address, type_name = self._lvalue(node.operand)
                return address, type_name + " *"
            value, type_name = self._rvalue(node.operand)
            if node.op == "!":
                return int(not value), "int"
            info = self._promote(type_name)
            if node.op == "~" and info.kind == "float":
                raise self._type_error("'~' cần số nguyên")
            result = -value if node.op == "-" else ~value
            return self._wrap(result, info), self._name_of(info)
        if isinstance(node, Binary):
            return self._binary(node)
        if isinstance(node, Cast):
            value, _ = self._rvalue(node.operand)
            name = str(node.type)
            if node.type.pointers:
                return int(value) & 0xFFFFFFFF, name
            info = scalar(name)
            if info is None:
                raise self._type_error(f"không ép được sang '{name}'")
            if info.kind == "float":
                return float(value), name
            if info.kind == "bool":
                return int(bool(value)), name
            return self._wrap(int(value), info), name
        if isinstance(node, SizeofType):
            return self.size_of(str(node.type)), "unsigned int"
        if isinstance(node, SizeofExpr):
            if is_lvalue(node.operand):
                return self.size_of(self._lvalue(node.operand)[1]), "unsigned int"
            return self.size_of(self._rvalue(node.operand)[1]), "unsigned int"
        raise self._type_error("biểu thức không hỗ trợ")

    def _promote(self, type_name: str) -> Scalar:
        parsed = self._parse_type(type_name)
        if parsed[0] == "ptr":
            return Scalar("uint", 4)
        if parsed[0] != "scalar":
            raise self._type_error(f"không tính toán được với '{type_name}'")
        info = parsed[1]
        if info.kind != "float" and info.size < 4:
            return Scalar("int", 4)
        return Scalar("uint", 4) if info.kind in ("ptr",) else info

    @staticmethod
    def _wrap(value: Any, info: Scalar) -> Any:
        if info.kind == "float":
            return float(value)
        bits = info.size * 8
        value = int(value) & ((1 << bits) - 1)
        if info.kind == "int" and value >> (bits - 1):
            value -= 1 << bits
        return value

    @staticmethod
    def _name_of(info: Scalar) -> str:
        if info.kind == "float":
            return "float" if info.size == 4 else "double"
        base = "long long" if info.size == 8 else "int"
        return ("unsigned " + base) if info.kind in ("uint", "ptr") else base

    def _binary(self, node: Binary) -> tuple[Any, str]:
        op = node.op
        left, left_type = self._rvalue(node.left)
        if op == "&&":
            return int(bool(left) and bool(self._rvalue(node.right)[0])), "int"
        if op == "||":
            return int(bool(left) or bool(self._rvalue(node.right)[0])), "int"
        right, right_type = self._rvalue(node.right)
        a, b = self._promote(left_type), self._promote(right_type)
        if op in ("<<", ">>"):
            result_info = a
        elif "float" in (a.kind, b.kind):
            result_info = Scalar("float", max(a.size if a.kind == "float" else 4,
                                              b.size if b.kind == "float" else 4))
        else:
            size = max(a.size, b.size)
            unsigned = any(i.kind == "uint" and i.size == size for i in (a, b))
            result_info = Scalar("uint" if unsigned else "int", size)
        if op not in ("<<", ">>") and result_info.kind != "float":
            left, right = self._wrap(left, result_info), self._wrap(right, result_info)
        left_pointer = self._parse_type(left_type)[0] == "ptr"
        if op in ("+", "-") and left_pointer and self._parse_type(right_type)[0] != "ptr":
            target = self._parse_type(left_type)[1]
            step = 1 if target == "void" else self.size_of(target)
            value = left + right * step if op == "+" else left - right * step
            return value & 0xFFFFFFFF, left_type
        comparisons = {"==": lambda: left == right, "!=": lambda: left != right,
                       "<": lambda: left < right, ">": lambda: left > right,
                       "<=": lambda: left <= right, ">=": lambda: left >= right}
        if op in comparisons:
            return int(comparisons[op]()), "int"
        if op in ("/", "%") and right == 0:
            raise self._type_error("chia cho 0")
        if result_info.kind == "float" and op not in ("+", "-", "*", "/"):
            raise self._type_error(f"'{op}' cần số nguyên")
        if op == "+":
            value = left + right
        elif op == "-":
            value = left - right
        elif op == "*":
            value = left * right
        elif op == "/":
            if result_info.kind == "float":
                value = left / right
            else:
                value = abs(left) // abs(right)
                value = -value if (left < 0) != (right < 0) else value
        elif op == "%":
            value = abs(left) % abs(right)
            value = -value if left < 0 else value
        elif op == "&":
            value = left & right
        elif op == "|":
            value = left | right
        elif op == "^":
            value = left ^ right
        elif op == "<<":
            value = left << (right & 63)
        else:
            value = left >> (right & 63)
        return self._wrap(value, result_info), self._name_of(result_info)

    # ------------------------------------------------------------ giao diện backend

    def _check(self) -> None:
        if self.fail is not None:
            raise self.fail
        if self.state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")

    def _before_read(self) -> None:
        self._check()
        if self._tick and self.state == TargetState.RUNNING:
            symbol = self.symbols[self._tick["symbol"]]
            ticks = int((self.clock() - self._started) * self._tick.get("per_second", 1000))
            self.store(_int(symbol["addr"]), symbol["type"], ticks & 0xFFFFFFFF)
        for hook in list(self.on_read):
            hook(self)

    def connect(self) -> None:
        if self.fail is not None:
            raise self.fail
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def version(self) -> dict:
        return dict(self.spec.get("version", {"uvision": "fake", "uvsock": "fake"}))

    def status(self) -> Status:
        if self.fail is not None:
            raise self.fail
        pc = self.registers.get("PC") if self.state == TargetState.HALTED else None
        return Status(self.state, pc)

    def project_info(self) -> ProjectInfo:
        info = self.spec.get("project", {})
        return ProjectInfo(info.get("uvprojx"), info.get("target"), info.get("axf"))

    def read_memory(self, address: int, length: int) -> bytes:
        self._before_read()
        self.read_log.append((address, length))
        return self.peek(address, length)

    def write_memory(self, address: int, data: bytes) -> None:
        self._check()
        self.peek(address, len(data))
        self.write_log.append((address, bytes(data)))
        self.poke(address, data)

    def eval_expression(self, expr: SafeExpr) -> Value:
        self._before_read()
        node = expr.node
        try:
            if is_lvalue(node) and not (isinstance(node, Ident) and node.name in self.functions):
                address, type_name = self._lvalue(node)
                size = self.size_of(type_name)
                self.read_log.append((address, size))
                return Value(self.load(address, type_name), type_name, address, size)
            value, type_name = self._rvalue(node)
            return Value(value, type_name, None, self.size_of(type_name))
        except _OptimizedOut:
            return Value(None, None, optimized_out=True)

    def address_of(self, node: Node) -> tuple[int, int] | None:
        self._check()
        if not is_lvalue(node):
            return None
        if isinstance(node, Ident) and node.name in self.functions:
            return None
        try:
            address, type_name = self._lvalue(node)
        except _OptimizedOut:
            return None
        return address, self.size_of(type_name)

    def read_core_registers(self) -> dict[str, int]:
        self._require_halted()
        return dict(self.registers)

    def _require_halted(self) -> None:
        self._check()
        if self.state != TargetState.HALTED:
            raise KdmError(ErrorCode.TARGET_RUNNING, "Chip đang chạy")

    def halt(self) -> None:
        self._check()
        self.state = TargetState.HALTED

    def run(self) -> None:
        self._check()
        self.state = TargetState.RUNNING

    def step(self, mode: str, count: int) -> None:
        self._require_halted()
        self.registers["PC"] = self.registers.get("PC", 0) + 2 * count

    def reset(self, halt_after: bool) -> None:
        self._check()
        for address in (0xE000ED28, 0xE000ED2C):
            if address in self.memory:
                self.poke(address, bytes(4))
        self.registers["PC"] = _int(self.spec.get("reset_pc", 0x08000100))
        self.registers["xPSR"] = 0x01000000
        self.state = TargetState.HALTED if halt_after else TargetState.RUNNING

    def add_breakpoint(self, kind, address, size, location, condition, count) -> Breakpoint:
        self._check()
        new_id = max((bp.id for bp in self.breakpoints), default=-1) + 1
        bp = Breakpoint(new_id, kind, address, size, location,
                        condition.text if condition else None, count)
        self.breakpoints.append(bp)
        return bp

    def remove_breakpoint(self, breakpoint_id: int) -> None:
        self._check()
        before = len(self.breakpoints)
        self.breakpoints = [bp for bp in self.breakpoints if bp.id != breakpoint_id]
        if len(self.breakpoints) == before:
            raise KdmError(ErrorCode.BACKEND_ERROR, f"Không có breakpoint id {breakpoint_id}", "")

    def list_breakpoints(self) -> list[Breakpoint]:
        self._check()
        return list(self.breakpoints)

    def call_stack(self, with_locals: bool, max_frames: int) -> list[Frame]:
        self._require_halted()
        if "call_stack" not in self.spec:
            return super().call_stack(with_locals, max_frames)
        return [Frame(_int(f["addr"]), f.get("function"), f.get("file"), f.get("line"),
                      f.get("locals") if with_locals else None)
                for f in self.spec["call_stack"][:max_frames]]

    def addr_to_line(self, address: int) -> Frame | None:
        self._check()
        if address in self.lines:
            function, file, line = self.lines[address]
            return Frame(address, function, file, line)
        for name, info in self.functions.items():
            start = _int(info["addr"])
            if start <= address < start + info.get("size", 2):
                return Frame(address, name, info.get("file"), info.get("line"))
        return None

    def line_to_addr(self, file: str, line: int) -> int | None:
        self._check()
        for address, (_, name, number) in self.lines.items():
            if number == line and Path(name).name.lower() == Path(file).name.lower():
                return address
        return None

    def disassemble(self, address: int, count: int) -> list[str]:
        self._check()
        table = self.spec.get("disassembly", {})
        key = f"0x{address:08X}"
        if key not in table:
            return super().disassemble(address, count)
        return table[key][:count]

    def run_to(self, address: int, timeout_ms: int) -> bool:
        self._check()
        self.state = TargetState.HALTED
        if address in [_int(a) for a in self.spec.get("unreachable", [])]:
            return False
        self.registers["PC"] = address
        return True

    def rtos_tasks(self) -> list[TaskInfo]:
        self._check()
        if "tasks" not in self.spec:
            return super().rtos_tasks()
        return [TaskInfo(**task) for task in self.spec["tasks"]]

    def read_output(self, channel: str, since: float | None, max_lines: int) -> list[OutputLine]:
        self._check()
        channels = self.spec.get("output")
        if channels is None:
            return super().read_output(channel, since, max_lines)
        lines = [OutputLine(item.get("t", 0.0), item["text"])
                 for item in channels.get(channel, [])]
        if since is not None:
            lines = [line for line in lines if line.time > since]
        return lines[-max_lines:]

    def build(self, target: str | None) -> BuildResult:
        if "build_output" not in self.spec:
            return super().build(target)
        text = self.spec["build_output"]
        return BuildResult(not re.search(r"\b[1-9]\d* Error\(s\)", text), text)

    def poll_events(self) -> list[dict]:
        events, self.events = self.events, []
        return events
