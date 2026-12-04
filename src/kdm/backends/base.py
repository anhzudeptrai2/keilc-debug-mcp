"""Giao diện DebugBackend (plan mục 8).

Phương thức bắt buộc là abstract; phương thức tuỳ chọn mặc định ném NOT_SUPPORTED.
Biểu thức chỉ được nhận dưới dạng cây đã qua safe_expr.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..errors import ErrorCode, KdmError
from ..safe_expr import Node, SafeExpr


class TargetState(str, Enum):
    RUNNING = "running"
    HALTED = "halted"
    NOT_DEBUGGING = "not_debugging"


@dataclass(frozen=True)
class Status:
    state: TargetState
    pc: int | None = None


@dataclass(frozen=True)
class ProjectInfo:
    uvprojx: str | None = None
    target: str | None = None
    axf: str | None = None


@dataclass
class Value:
    value: Any                   # int | float | dict (struct) | list (mảng) | None
    type: str | None
    address: int | None = None
    size: int | None = None
    optimized_out: bool = False
    source: str = "uvsc_eval"


@dataclass
class Frame:
    address: int
    function: str | None = None
    file: str | None = None
    line: int | None = None
    locals: dict | None = None


@dataclass
class Breakpoint:
    id: int
    kind: str                    # exec | read | write | access
    address: int
    size: int = 2
    location: str | None = None
    condition: str | None = None
    count: int = 1


@dataclass
class TaskInfo:
    name: str
    state: str
    priority: int | None = None
    stack_used: int | None = None
    stack_size: int | None = None


@dataclass
class OutputLine:
    time: float
    text: str


@dataclass
class BuildResult:
    ok: bool
    output: str = ""


def _unsupported(name: str):
    raise KdmError(ErrorCode.NOT_SUPPORTED, f"Backend không hỗ trợ '{name}'")


class DebugBackend(ABC):
    name = "base"

    # ---- bắt buộc
    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def version(self) -> dict: ...

    @abstractmethod
    def status(self) -> Status: ...

    @abstractmethod
    def project_info(self) -> ProjectInfo: ...

    @abstractmethod
    def read_memory(self, address: int, length: int) -> bytes: ...

    @abstractmethod
    def write_memory(self, address: int, data: bytes) -> None: ...

    @abstractmethod
    def eval_expression(self, expr: SafeExpr) -> Value: ...

    @abstractmethod
    def address_of(self, node: Node) -> tuple[int, int] | None:
        """(địa chỉ, kích thước) của lvalue mà KHÔNG đọc nội dung nó; None nếu ở thanh ghi
        CPU hoặc không xác định được. Với bitfield trả vùng chứa bitfield."""

    @abstractmethod
    def read_core_registers(self) -> dict[str, int]: ...

    @abstractmethod
    def halt(self) -> None: ...

    @abstractmethod
    def run(self) -> None: ...

    @abstractmethod
    def step(self, mode: str, count: int) -> None: ...

    @abstractmethod
    def reset(self, halt_after: bool) -> None: ...

    @abstractmethod
    def add_breakpoint(self, kind: str, address: int, size: int, location: str | None,
                       condition: SafeExpr | None, count: int) -> Breakpoint: ...

    @abstractmethod
    def remove_breakpoint(self, breakpoint_id: int) -> None: ...

    @abstractmethod
    def list_breakpoints(self) -> list[Breakpoint]: ...

    # ---- tuỳ chọn
    def call_stack(self, with_locals: bool, max_frames: int) -> list[Frame]:
        _unsupported("call_stack")

    def addr_to_line(self, address: int) -> Frame | None:
        _unsupported("addr_to_line")

    def line_to_addr(self, file: str, line: int) -> int | None:
        _unsupported("line_to_addr")

    def disassemble(self, address: int, count: int) -> list[str]:
        _unsupported("disassemble")

    def run_to(self, address: int, timeout_ms: int) -> bool:
        _unsupported("run_to")

    def rtos_tasks(self) -> list[TaskInfo]:
        _unsupported("rtos_tasks")

    def read_output(self, channel: str, since: float | None, max_lines: int) -> list[OutputLine]:
        _unsupported("read_output")

    def build(self, target: str | None) -> BuildResult:
        _unsupported("build")

    def poll_events(self) -> list[dict]:
        return []

    def set_symbol_resolver(self, resolver) -> None:
        """Service đưa hàm tra tên hàm vật lý từ .axf (address -> tên | None). Backend nào lấy
        tên hàm không đáng tin (UVSC ở build -O3) thì dùng nó; mặc định bỏ qua."""

    def set_type_provider(self, provider) -> None:
        """Service đưa hàm trả chỉ mục kiểu DWARF của axf đang debug (`core.dwarf.TypeIndex` |
        None). Backend không biết bố cục struct (UVSC) dùng nó để đọc struct/mảng/static;
        mặc định bỏ qua."""

    def set_read_guard(self, guard) -> None:
        """Service đưa hàm `guard(address, size)` ném KdmError nếu vùng đọc bị chặn. Backend tự
        dựng địa chỉ (đi theo con trỏ) phải gọi nó ngay trước mỗi lần đọc; mặc định bỏ qua."""

    def scalar_info(self, node: Node):
        """`core.ctype.Scalar` của lvalue khi backend biết kiểu chính xác hơn tên kiểu (typedef,
        enum, ...), để sampler gộp đọc được; None = không biết (sampler tự đọc từng biểu thức)."""
        return None


@dataclass
class SerializedBackend:
    """Bọc backend để mọi lời gọi đi qua một khoá duy nhất (tool và recorder dùng chung)."""

    inner: DebugBackend
    lock: threading.RLock = field(default_factory=threading.RLock)

    def __getattr__(self, name: str):
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def locked(*args, **kwargs):
            with self.lock:
                return target(*args, **kwargs)

        return locked
