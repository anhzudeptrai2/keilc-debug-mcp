"""Logic của các tool MCP: kiểm quyền, kiểm an toàn đọc, gọi core, ghi log.

server.py chỉ khai báo tool và gọi `KdmService.call`.
"""

from __future__ import annotations

import inspect
import math
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import budget, safe_expr
from .backends.base import DebugBackend, SerializedBackend, TargetState
from .backends.fake import FakeBackend
from .core import baseline as baseline_store
from .core import build_output, fault, firmware_match
from .core.ctype import decode as decode_scalar
from .core.ctype import encode, scalar
from .core.dwarf import AmbiguousName
from .core.elf import ElfImage
from .core.recorder import Recorder
from .core.rules import RuleEngine
from .core.sampler import Sampler, run_watch, statistics, timebase_stall, write_series
from .core.svd import decode as decode_register
from .errors import ErrorCode, KdmError, WarnCode, Warnings
from .project import ProjectContext, Rule, find_project_dir
from .safe_expr import SafeExpr
from .store import fault_report, journal as journal_store
from .store.session_log import SessionLog, read_log, unique_path

READ_TOOLS = ("kdm_status", "read_vars", "read_memory", "read_registers", "read_periph",
              "lookup", "read_log", "call_stack", "diagnose_fault", "watch", "snapshot",
              "recorder", "baseline", "journal", "read_output", "rtos_tasks")
CONTROL_TOOLS = ("halt", "run", "step", "run_to", "reset", "breakpoint")
BUILD_TOOL = "build"
WRITE_TOOLS = ("write_var", "write_memory", "test_step", "estop")
ALL_TOOLS = READ_TOOLS + CONTROL_TOOLS + (BUILD_TOOL,) + WRITE_TOOLS

CORE_REGISTERS = ("R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11",
                  "R12", "SP", "MSP", "PSP", "LR", "PC", "xPSR", "CONTROL", "PRIMASK",
                  "BASEPRI", "FAULTMASK")
MAX_EXPRS = 32
STALL_REPORT_MS = 500      # timebase đứng yên từng này ms khi chip chạy: báo TIMEBASE_STALLED
_FILE_LINE_RE = re.compile(r"((?:[A-Za-z]:)?[\w./\\ -]+\.(?:c|cc|cpp|h|hpp|s|asm)):(\d+)", re.I)
_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
_bytes = bytes  # tool write_memory có tham số tên `bytes`
ESTOP_NOTE = ("Biến lệnh bị firmware xoá ngay sau khi nhận là bình thường (verified=false); "
              "xác nhận dừng bằng trạng thái thiết bị (vd mc.state), không bằng giá trị đọc lại.")


def _hex(value: int, digits: int = 8) -> str:
    return f"0x{value:0{digits}X}"


def parse_address(value: Any) -> int:
    try:
        number = value if isinstance(value, int) else int(str(value).strip(), 0)
    except ValueError:
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Địa chỉ không hợp lệ: {value}",
                       'Dùng dạng "0x20000000".') from None
    if not 0 <= number <= 0xFFFFFFFF:
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Địa chỉ ngoài 32 bit: {value}", "")
    return number


def _format(value: Any, fmt: str, type_name: str | None, size: int | None) -> Any:
    if isinstance(value, dict):
        return {k: (v if k in ("_summary", "length", "nonzero")
                    else _format(v, fmt, None, None)) for k, v in value.items()}
    if isinstance(value, list):
        return [_format(v, fmt, None, None) for v in value]
    if not isinstance(value, int) or isinstance(value, bool):
        return value
    pointer = bool(type_name and type_name.rstrip().endswith("*"))
    if fmt == "auto":
        return _hex(value) if pointer else value
    if fmt == "dec":
        return value
    if value < 0:
        value &= (1 << (8 * (size or 4))) - 1
    if fmt == "hex":
        return f"0x{value:0{2 * size if size in (1, 2, 4, 8) else 1}X}"
    return f"0b{value:0{8 * size if size in (1, 2, 4) else 1}b}"


class KdmService:
    def __init__(self, cwd: Path | None = None, env: dict | None = None,
                 backend_factory: Callable[[ProjectContext], DebugBackend] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.cwd = cwd
        self.env = os.environ if env is None else env
        self.backend_factory = backend_factory or self._default_backend
        self.clock = clock
        self.sleep = sleep
        self.project: ProjectContext | None = None
        self.backend: SerializedBackend | None = None
        self.log: SessionLog | None = None
        self.recorder: Recorder | None = None
        self.owned_breakpoints: dict[int, tuple[str, int]] = {}
        self._firmware: dict | None = None
        self._firmware_key: str | None = None
        self._last_state: str | None = None
        self._resolver_elf: tuple[float, ElfImage | None] | None = None
        self._lock = threading.RLock()

    # ============================================================ hạ tầng

    def _default_backend(self, project: ProjectContext) -> DebugBackend:
        fake = self.env.get("KDM_FAKE_BACKEND")
        if fake:
            return FakeBackend.from_file(fake)
        kind = project.profile.backend.type
        if kind == "uvsc":
            from .backends import uvsc
            return uvsc.create_backend(project.profile.backend)
        raise KdmError(ErrorCode.NOT_SUPPORTED, f"Backend '{kind}' thuộc Phase 8, chưa có",
                       'Đặt backend.type = "uvsc".')

    def ensure_project(self, project_dir: str | None = None) -> ProjectContext:
        with self._lock:
            if project_dir and (self.project is None
                                or Path(project_dir).resolve() != self.project.directory):
                directory = find_project_dir(project_dir, self.env, self.cwd)
                context = ProjectContext(directory)
                self.close()
                self.project = context
            elif self.project is None:
                self.project = ProjectContext(find_project_dir(None, self.env, self.cwd))
            else:
                self.project.reload()
            if self.log is None:
                settings = self.project.profile.logging
                self.log = SessionLog(self.project.log_dir / "sessions",
                                      settings.max_session_mb, settings.keep_sessions)
            return self.project

    def require_backend(self) -> SerializedBackend:
        with self._lock:
            if self.backend is None:
                project = self.ensure_project()
                backend = SerializedBackend(self.backend_factory(project))
                backend.connect()
                backend.set_symbol_resolver(self._function_name)
                backend.set_type_provider(self._type_index)
                backend.set_read_guard(self._check_address)
                self.backend = backend
                self._firmware = None
                self._firmware_key = None
                self._write_session_start()
                if project.profile.recorder.enabled:
                    try:
                        self._start_recorder(None, None, None)
                    except KdmError as exc:
                        self._log("warning", message=f"Không bật được recorder: {exc.message}")
            return self.backend

    def close(self) -> None:
        with self._lock:
            if self.recorder:
                self.recorder.stop()
                self.recorder = None
            if self.log and self.log.seq:
                self._log("session_end")
            if self.backend:
                try:
                    self.backend.disconnect()
                except KdmError as exc:
                    print(f"kdm: lỗi khi ngắt kết nối: {exc.message}", file=sys.stderr)
            self.backend = None
            self.log = None
            self.project = None
            self.owned_breakpoints.clear()
            self._firmware = None
            self._last_state = None
            self._resolver_elf = None

    def _log(self, event: str, **data) -> None:
        if self.log is None:
            return
        try:
            self.log.write(event, **data)
        except OSError as exc:
            print(f"kdm: không ghi được log: {exc}", file=sys.stderr)

    def _git_info(self) -> dict:
        def run(*args):
            try:
                done = subprocess.run(["git", "-C", str(self.project.directory), *args],
                                      capture_output=True, text=True, timeout=5,
                                      stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                return None
            return done.stdout.strip() if done.returncode == 0 else None

        commit = run("rev-parse", "HEAD")
        if commit is None:
            return {"commit": None}
        return {"commit": commit, "dirty": bool(run("status", "--porcelain"))}

    def _write_session_start(self) -> None:
        project = self.project
        info: dict[str, Any] = {"project_dir": str(project.directory),
                                "project": project.profile.project.name,
                                "level": project.profile.safety.level}
        try:
            info["versions"] = self.backend.version()
            opened = self.backend.project_info()
            info["uvision_project"] = {"uvprojx": opened.uvprojx, "target": opened.target}
            target = project.target()
            info.update(target=target.name if target else None, device=project.device,
                        chip_profile=project.chip().name,
                        optimization=target.optimization if target else None)
            elf = self._elf()
            if elf:
                info["axf"] = {"path": str(elf.path), "sha256": elf.sha256,
                               "modified": datetime.fromtimestamp(
                                   elf.path.stat().st_mtime).isoformat(timespec="seconds")}
            if self.backend.status().state != TargetState.NOT_DEBUGGING:
                info["firmware_match"] = self.firmware().get("match")
        except KdmError as exc:
            info["incomplete"] = exc.message
        info["git"] = self._git_info()
        self._log("session_start", **info)

    def _target_snapshot(self) -> dict | None:
        """Trạng thái chip cho log; đồng thời ghi nhận đổi trạng thái do người dùng."""
        if self.backend is None:
            return None
        try:
            for event in self.backend.poll_events():
                self._log("target_state_change", source="uvision", detail=event)
            status = self.backend.status()
        except KdmError as exc:
            return {"state": "unknown", "error": exc.code.value}
        state = status.state.value
        if self._last_state is not None and state != self._last_state:
            self._log("target_state_change", previous=self._last_state, state=state)
            if self._last_state == TargetState.NOT_DEBUGGING.value:
                self._firmware = None  # vào debug lại: có thể vừa nạp firmware mới
        self._last_state = state
        result: dict[str, Any] = {"state": state,
                                  "pc": _hex(status.pc) if status.pc is not None else None}
        timebase = self.project.profile.sampling.timebase if self.project else ""
        if timebase and status.state != TargetState.NOT_DEBUGGING:
            try:
                expr = safe_expr.parse(timebase)
                self.guard(expr)
                value = self.backend.eval_expression(expr).value
                if isinstance(value, int):
                    hz = self.project.profile.sampling.timebase_hz
                    result["t_target_ms"] = round(value * 1000 / hz)
            except KdmError:
                pass
        return result

    def enabled_tools(self) -> list[str]:
        """Chỉ liệt kê tool thuộc mức quyền đang bật (plan mục 5)."""
        tools = list(READ_TOOLS)
        try:
            safety = self.ensure_project().safety
        except KdmError:
            return tools
        if safety.allows("control"):
            tools += CONTROL_TOOLS
        if safety.allow_build:
            tools.append(BUILD_TOOL)
        if safety.allows("write"):
            tools += WRITE_TOOLS
        return tools

    def call(self, name: str, arguments: dict | None = None) -> dict:
        arguments = {k: v for k, v in (arguments or {}).items() if v is not None}
        warnings = Warnings()
        started = self.clock()
        error = None
        target = None
        try:
            if name not in ALL_TOOLS:
                raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Không có tool '{name}'", "")
            project = self.ensure_project(arguments.get("project_dir"))
            if name in CONTROL_TOOLS:
                project.safety.require_level("control", name)
            elif name in WRITE_TOOLS:
                project.safety.require_level("write", name)
            elif name == BUILD_TOOL:
                project.safety.require_build()
            # estop là đường nhanh: không tốn thêm lời gọi UVSC để chụp trạng thái trước khi ghi.
            target = self._target_snapshot() if name != "estop" else None
            handler = getattr(self, f"tool_{name}")
            try:
                inspect.signature(handler).bind(warnings, **arguments)
            except TypeError as exc:
                raise KdmError(ErrorCode.INVALID_ARGUMENT,
                               f"Tham số không hợp lệ cho {name}: {exc}", "") from None
            result = handler(warnings, **arguments)
        except KdmError as exc:
            result, error = exc.to_dict(), exc.code.value
        except Exception as exc:  # noqa: BLE001 - luôn trả lỗi đúng mẫu cho client
            traceback.print_exc(file=sys.stderr)
            wrapped = KdmError(ErrorCode.BACKEND_ERROR,
                               f"Lỗi nội bộ: {type(exc).__name__}: {exc}",
                               "Xem log stderr của server.")
            result, error = wrapped.to_dict(), wrapped.code.value
        if target is None:
            target = self._target_snapshot()
        max_bytes = self.project.profile.output.max_bytes if self.project else 8192
        if warnings.to_list():
            result["warnings"] = warnings.to_list()
        result, truncated = budget.fit(result, max_bytes)
        if truncated:
            warnings.add(WarnCode.TRUNCATED,
                         f"Kết quả vượt {max_bytes} byte đã bị cắt; đọc ít biểu thức hơn, đọc "
                         "theo chỉ số hoặc dùng read_memory từng đoạn.")
        if warnings.has(WarnCode.TRUNCATED):
            result["warnings"] = warnings.to_list()
        logged, _ = budget.fit(result, 4096)
        self._log("tool_call", tool=name, args=arguments, target=target, result=logged,
                  rule_violations=[v["rule"] for v in result.get("violations", [])
                                   if isinstance(v, dict) and "rule" in v]
                  if isinstance(result.get("violations"), list) else [],
                  warnings=[w["code"] for w in warnings.to_list()],
                  duration_ms=round((self.clock() - started) * 1000), error=error)
        return result

    # ============================================================ phụ trợ đọc

    def _elf(self, required: bool = False) -> ElfImage | None:
        try:
            opened = self.backend.project_info().axf if self.backend else None
            return self.project.elf(opened)
        except KdmError:
            if required:
                raise
            return None

    def _function_name(self, address: int) -> str | None:
        """Tên hàm vật lý chứa `address`, lấy từ symbol của axf (backend UVSC dùng cho call stack
        vì ADR_TOFILELINE không đáng tin ở build -O3). Cache axf 2 giây để khỏi hỏi uVision
        project_info cho từng khung."""
        elf = self._cached_elf()
        symbol = elf.symbol_at(address) if elf else None
        return symbol.name if symbol else None

    def _cached_elf(self) -> ElfImage | None:
        now = self.clock()
        cached = self._resolver_elf
        if cached is None or now - cached[0] > 2.0:
            cached = (now, self._elf())
            self._resolver_elf = cached
        return cached[1]

    def _type_index(self):
        """Chỉ mục kiểu DWARF của axf đang debug cho backend (None nếu axf không có DWARF)."""
        elf = self._cached_elf()
        index = elf.types() if elf else None
        return index if index is not None and index.error is None else None

    def _variable_type(self, symbol) -> str | None:
        """Tên kiểu C của biến theo DWARF (đúng khi địa chỉ khớp symbol), hoặc None."""
        index = self._type_index()
        if index is None:
            return None
        try:
            found = index.variable(symbol.name)
        except AmbiguousName:
            return None
        return found.type.name if found and found.address == symbol.address else None

    def _check_address(self, address: int, size: int) -> None:
        """Chặn đọc có tác dụng phụ cho các địa chỉ mà backend tự dựng (đi theo con trỏ)."""
        self.project.read_guard().check(address, size)

    def firmware(self, force: bool = False) -> dict:
        backend = self.require_backend()
        try:
            elf = self._elf(required=True)
        except KdmError as exc:
            return {"match": None, "reason": exc.message}
        if force or self._firmware is None or self._firmware_key != elf.sha256:
            self._firmware = firmware_match.check(backend.read_memory, elf,
                                                  self.project.flash_ranges)
            self._firmware_key = elf.sha256
        return self._firmware

    def _project_mismatch(self) -> str | None:
        opened = self.backend.project_info()
        configured = self.project.uvprojx_path
        if opened.uvprojx and configured:
            a = os.path.normcase(os.path.abspath(opened.uvprojx))
            b = os.path.normcase(os.path.abspath(configured))
            if a != b:
                return f"uVision đang mở {opened.uvprojx}, profile trỏ tới {configured}"
        wanted = self.project.profile.project.target
        if opened.target and wanted and opened.target != wanted:
            return f"uVision đang chọn target '{opened.target}', profile ghi '{wanted}'"
        return None

    def _context_warnings(self, warnings: Warnings) -> None:
        mismatch = self._project_mismatch()
        if mismatch:
            warnings.add(WarnCode.PROJECT_MISMATCH, mismatch + ". Hỏi lại người dùng.")
        if self.backend.status().state != TargetState.NOT_DEBUGGING:
            if self.firmware().get("match") is False:
                warnings.add(WarnCode.FIRMWARE_MISMATCH,
                             "Chip chạy firmware khác axf: ánh xạ địa chỉ -> dòng code và địa "
                             "chỉ biến không đáng tin. Nhờ người dùng nạp lại.")

    def _reading(self, warnings: Warnings) -> SerializedBackend:
        backend = self.require_backend()
        if backend.status().state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
        self._context_warnings(warnings)
        return backend

    def _halted(self) -> bool:
        return self.backend.status().state == TargetState.HALTED

    def _require_halted(self) -> None:
        if not self._halted():
            raise KdmError(ErrorCode.TARGET_RUNNING, "Thao tác này cần chip đang dừng")

    def _read32(self, address: int) -> int:
        return int.from_bytes(self.backend.read_memory(address, 4), "little")

    def guard(self, expr: SafeExpr, include_top: bool = True) -> None:
        """Kiểm tra mọi vùng nhớ mà biểu thức sẽ đọc TRƯỚC khi gửi cho backend."""
        guard = None
        items = list(safe_expr.reads(expr.node))
        # Từ trong ra ngoài: con trỏ trung gian được kiểm trước khi bị đọc.
        for node, kind in reversed(items):
            if not include_top and node is expr.node:
                continue
            location = self.backend.address_of(node)
            if location is None:
                continue
            address, size = location
            if kind == "base" and size > 4:
                continue
            guard = guard or self.project.read_guard()
            guard.check(address, size)

    def _read_value(self, text: str, warnings: Warnings, fmt: str = "auto",
                    max_elems: int | None = None, max_depth: int | None = None) -> dict:
        output = self.project.profile.output
        expr = safe_expr.parse(text)
        self.guard(expr)
        value = self.backend.eval_expression(expr)
        halted = self._halted()
        if value.optimized_out:
            warnings.add(WarnCode.OPTIMIZED_OUT,
                         f"'{text}' bị tối ưu mất; build với mức tối ưu thấp hơn để xem.")
            return {"value": None, "optimized_out": True, "source": value.source}
        short, truncated = budget.summarize(value.value, max_elems or output.max_elems,
                                            max_depth or output.max_depth)
        if truncated:
            warnings.add(WarnCode.TRUNCATED, f"'{text}' được tóm tắt (max_elems/max_depth); "
                                             "đọc theo chỉ số hoặc tăng giới hạn.")
        atomic = halted or bool(
            value.address is not None and value.size in (1, 2, 4)
            and value.address % value.size == 0 and not isinstance(value.value, (dict, list)))
        result = {"value": _format(short, fmt, value.type, value.size), "type": value.type,
                  "atomic": atomic, "source": value.source}
        if value.address is not None:
            result["addr"] = _hex(value.address)
        if value.size is not None:
            result["size"] = value.size
        return result

    def _read_many(self, exprs: list[str], warnings: Warnings, **options) -> dict:
        if len(exprs) > MAX_EXPRS:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"Tối đa {MAX_EXPRS} biểu thức mỗi lần", "Chia nhỏ ra.")
        results = {}
        for text in exprs:
            try:
                results[text] = self._read_value(text, warnings, **options)
            except KdmError as exc:
                if len(exprs) == 1 or exc.code == ErrorCode.NOT_DEBUGGING:
                    raise
                results[text] = exc.to_dict()
        if not self._halted() and len(results) > 1:
            self._regroup(results, options.get("fmt", "auto"))
        if (not self._halted() and len(results) > 1) or any(
                r.get("atomic") is False for r in results.values()):
            warnings.add(WarnCode.NON_ATOMIC,
                         "Chip đang chạy: các giá trị đọc ở thời điểm khác nhau hoặc có thể bị "
                         "rách. Không kết luận từ một mẫu.")
        return results

    def _regroup(self, results: dict, fmt: str) -> None:
        """Đọc lại các biến vô hướng nằm gần nhau bằng một lần đọc khối để giảm lệch thời gian."""
        usable = [(text, safe_expr.parse(text)) for text, entry in results.items()
                  if "error" not in entry and not entry.get("optimized_out")]
        sampler = Sampler(self.backend, usable, None, guard=self.guard, clock=self.clock)
        shared = {item.text for _, _, members in sampler.groups if len(members) > 1
                  for item in members}
        if not shared:
            return
        sample = sampler.take()
        for text in shared:
            entry = results[text]
            if sample.values.get(text) is not None:
                entry["value"] = _format(sample.values[text], fmt, entry.get("type"),
                                         entry.get("size"))
                entry["source"] = "block_read"

    # ============================================================ tool mức read

    def tool_kdm_status(self, warnings: Warnings, project_dir: str | None = None) -> dict:
        project = self.project
        safety = project.safety
        result: dict[str, Any] = {"project_dir": str(project.directory),
                                  "project": project.profile.project.name,
                                  "level": safety.level, "allow_build": safety.allow_build}
        result["write"] = {
            "enabled": safety.allows("write"),
            "regions": [f"{_hex(low)}-{_hex(high)}" for low, high in safety.write_regions],
            "allow": safety.write_allow, "estop": safety.estop_text or None}
        disabled = [level for level in ("control", "write") if not safety.allows(level)]
        if disabled:
            result["disabled_levels"] = (
                f"{', '.join(disabled)} đang tắt; người dùng bật bằng safety.level trong "
                ".kdm/profile.toml.")
        if safety.halt_warning:
            result["halt_warning"] = safety.halt_warning
        try:
            target = project.target()
            result.update(chip_profile=project.chip().name, device=project.device,
                          core=project.core,
                          target=target.name if target else None,
                          optimization=target.optimization if target else None)
            svd = project.svd_path()
            result["svd"] = str(svd) if svd else (
                "không tìm thấy: cài DFP của chip hoặc đặt project.svd")
        except KdmError as exc:
            result["config_problem"] = exc.to_dict()["error"]
        try:
            backend = self.require_backend()
            status = backend.status()
        except KdmError as exc:
            result.update(connected=False, connect_error=exc.to_dict()["error"])
            return result
        opened = backend.project_info()
        result.update(connected=True, backend=backend.name, versions=backend.version(),
                      uvision_project={"uvprojx": opened.uvprojx, "target": opened.target},
                      state=status.state.value)
        elf = self._elf()
        result["axf"] = ({"path": str(elf.path), "sha256": elf.sha256} if elf
                         else "không tìm thấy axf")
        mismatch = self._project_mismatch()
        if mismatch:
            warnings.add(WarnCode.PROJECT_MISMATCH, mismatch + ". Hỏi lại người dùng.")
        if status.state == TargetState.NOT_DEBUGGING:
            result["hint"] = "Bấm Start/Stop Debug Session trong Keil rồi gọi lại."
            return result
        result["core_state"] = status.state.value
        if status.pc is not None:
            result["pc"] = _hex(status.pc)
            symbol = elf.symbol_at(status.pc) if elf else None
            if symbol:
                result["pc_function"] = symbol.name
        firmware = self.firmware(force=True)
        result["firmware_match"] = firmware.get("match")
        if firmware.get("match") is False:
            warnings.add(WarnCode.FIRMWARE_MISMATCH,
                         "Flash khác axf: nạp lại trước khi phân tích.")
        elif firmware.get("match") is None:
            result["firmware_match_reason"] = firmware.get("reason")
        if project.core not in fault.NO_FAULT_REGISTER_CORES:
            try:
                cfsr, hfsr = self._read32(0xE000ED28), self._read32(0xE000ED2C)
                ipsr = (backend.read_core_registers().get("xPSR", 0) & 0x1FF
                        if status.state == TargetState.HALTED else 0)
                if fault.has_fault_flags(cfsr, hfsr) or ipsr in fault.FAULT_EXCEPTIONS:
                    result["state"] = "fault"
                    result["fault_flags"] = [b["name"] for b in fault.decode_bits(cfsr, hfsr)]
                    result["hint"] = "Gọi diagnose_fault trước tiên."
            except KdmError as exc:
                result["fault_check"] = exc.message
        self._chip_health(result, warnings)
        return result

    def _chip_health(self, result: dict, warnings: Warnings) -> None:
        chip = self.project.chip()
        try:
            freeze = chip.freeze_status(self._read32)
            watchdog = chip.watchdog_status(self._read32)
        except KdmError as exc:
            result["debug_freeze"] = {"error": exc.message}
            return
        result["debug_freeze"] = freeze
        result["watchdog"] = watchdog
        if not freeze.get("supported"):
            return
        risky = []
        if watchdog.get("iwdg_possibly_active") and not freeze.get("iwdg_frozen"):
            risky.append("IWDG có thể đang bật mà DBG_IWDG_STOP chưa bật")
        if watchdog.get("wwdg_active") and not freeze.get("wwdg_frozen"):
            risky.append("WWDG đang bật mà DBG_WWDG_STOP chưa bật")
        if risky:
            warnings.add(WarnCode.WATCHDOG_ACTIVE,
                         "; ".join(risky) + ": halt lâu sẽ reset chip và mất bằng chứng.")
        low_power = freeze.get("low_power_debug", {})
        off = [name.upper() for name in ("stop", "standby") if not low_power.get(name)]
        if off:
            warnings.add(WarnCode.LOW_POWER_DEBUG_OFF,
                         f"Debug trong {'/'.join(off)} đang tắt: chip vào chế độ đó sẽ mất kết "
                         "nối debug.")

    def tool_read_vars(self, warnings, exprs: list[str], fmt: str = "auto",
                       max_elems: int | None = None, max_depth: int | None = None) -> dict:
        if fmt not in ("auto", "hex", "dec", "bin"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "fmt phải là auto/hex/dec/bin", "")
        if not exprs:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "exprs rỗng", "")
        self._reading(warnings)
        max_elems = min(max_elems, 1024) if max_elems else None
        max_depth = min(max_depth, 8) if max_depth else None
        return {"values": self._read_many(exprs, warnings, fmt=fmt, max_elems=max_elems,
                                          max_depth=max_depth)}

    def tool_read_memory(self, warnings, addr, length: int, width: int = 32) -> dict:
        address = parse_address(addr)
        if not 1 <= length <= 4096:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "length phải trong 1..4096", "")
        if width not in (8, 16, 32):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "width phải là 8, 16 hoặc 32", "")
        step = width // 8
        if address % step or length % step:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"addr và length phải chia hết cho {step} (width={width})",
                           "Dùng width=8 cho địa chỉ lẻ.")
        if address + length - 1 > 0xFFFFFFFF:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Vùng đọc vượt 32 bit", "")
        backend = self._reading(warnings)
        self.project.read_guard().check(address, length)
        data = backend.read_memory(address, length)
        words = [data[i:i + step][::-1].hex().upper() for i in range(0, len(data), step)]
        per_line = 16 // step
        dump = [f"{_hex(address + i * step)}: {' '.join(words[i:i + per_line])}"
                for i in range(0, len(words), per_line)]
        if length > step and not self._halted():
            warnings.add(WarnCode.NON_ATOMIC, "Chip đang chạy: khối nhớ có thể đổi khi đọc.")
        return {"addr": _hex(address), "length": length, "width": width, "dump": dump}

    def tool_read_registers(self, warnings, set: str = "core") -> dict:  # noqa: A002
        if set not in ("core", "fault", "all"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "set phải là core/fault/all", "")
        backend = self._reading(warnings)
        no_fault = self.project.core in fault.NO_FAULT_REGISTER_CORES
        result: dict[str, Any] = {}
        if set in ("core", "all"):
            if self._halted():
                registers = backend.read_core_registers()
                if no_fault:
                    registers = {k: v for k, v in registers.items()
                                 if k not in ("BASEPRI", "FAULTMASK")}
                result["core"] = {name: _hex(registers[name]) for name in CORE_REGISTERS
                                  if name in registers}
            elif set == "core":
                raise KdmError(ErrorCode.TARGET_RUNNING,
                               "Thanh ghi lõi chỉ đọc được khi chip dừng")
            else:
                result["core"] = "không đọc được khi chip đang chạy"
        if set in ("fault", "all"):
            if no_fault:
                if set == "fault":
                    raise KdmError(ErrorCode.NOT_SUPPORTED,
                                   "Cortex-M0/M0+ không có thanh ghi lỗi chi tiết",
                                   "Dùng diagnose_fault khi chip đang halt.")
            else:
                values = fault.read_fault_registers(backend)
                result["fault"] = {name: _hex(v) for name, v in values.items()}
                result["fault_bits"] = fault.decode_bits(values["CFSR"], values["HFSR"])
        return result

    def _read_periph(self, warnings, names: list[str], force: bool = False) -> dict:
        svd = self.project.svd()
        if svd is None:
            raise KdmError(ErrorCode.CONFIG_ERROR, "Không có file SVD cho chip này",
                           "Cài Device Family Pack của chip trong Keil Pack Installer hoặc đặt "
                           "project.svd trong profile.toml.")
        chip = self.project.chip()
        guard = self.project.read_guard()
        registers: dict[str, Any] = {}
        blocked: list[dict] = []
        skipped: list[str] = []
        clocks: dict[str, bool | None] = {}
        for spec in names:
            for register in svd.resolve(spec):
                if register.access in ("write-only", "writeOnce"):
                    skipped.append(f"{register.full_name} (chỉ ghi)")
                    continue
                problems = guard.problems(register.address, register.size)
                if problems and not force:
                    blocked.append({"register": register.full_name,
                                    "addr": _hex(register.address),
                                    "reason": "; ".join(problems)})
                    continue
                name = register.peripheral
                if name not in clocks:
                    gate = chip.clock_gate(name)
                    clocks[name] = None
                    if gate:
                        try:
                            clocks[name] = bool(self._read32(gate.address) >> gate.bit & 1)
                        except KdmError:
                            pass
                    if clocks[name] is False:
                        warnings.add(WarnCode.PERIPH_CLOCK_OFF,
                                     f"{name}: clock đang tắt ({gate.register} bit {gate.bit}),"
                                     " giá trị đọc được không có ý nghĩa.")
                entry: dict[str, Any] = {"addr": _hex(register.address)}
                try:
                    data = self.backend.read_memory(register.address, register.size)
                except KdmError as exc:
                    if exc.code == ErrorCode.NOT_DEBUGGING:
                        raise
                    entry["error"] = {"code": exc.code.value, "message": exc.message}
                else:
                    raw = int.from_bytes(data, "little")
                    entry["raw"] = _hex(raw, register.size * 2)
                    fields = decode_register(register, raw)
                    if len(names) > 1 or "." not in spec:
                        fields = [{k: v for k, v in f.items() if k != "desc"} for f in fields]
                    if fields:
                        entry["fields"] = fields
                if clocks[name] is not None:
                    entry["clock_enabled"] = clocks[name]
                registers[register.full_name] = entry
        if not registers and blocked:
            raise KdmError(
                ErrorCode.READ_SIDE_EFFECT,
                "; ".join(f"{b['register']}: {b['reason']}" for b in blocked[:6]),
                "Chỉ đọc khi người dùng đồng ý: force=true kèm reason, cần mức control "
                "(việc đọc có thể làm mất byte nhận hoặc xoá cờ).")
        result: dict[str, Any] = {"registers": registers}
        if blocked:
            result["blocked"] = blocked
        if skipped:
            result["skipped"] = skipped
        return result

    def tool_read_periph(self, warnings, names: list[str], force: bool = False,
                         reason: str | None = None) -> dict:
        if not names:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "names rỗng", 'Ví dụ ["TIM2.CR1"].')
        if force:
            safety = self.project.safety
            safety.require_level("control", "read_periph(force=true)")
            safety.require_reason(reason, "read_periph(force=true)")
        self._reading(warnings)
        result = self._read_periph(warnings, names, force)
        if not self._halted() and len(result["registers"]) > 1:
            warnings.add(WarnCode.NON_ATOMIC, "Chip đang chạy: thanh ghi đọc lần lượt.")
        return result

    def tool_lookup(self, warnings, symbol: str | None = None, pattern: str | None = None,
                    kind: str | None = None, addr=None, file_line: str | None = None) -> dict:
        given = [x for x in (symbol, pattern, addr, file_line) if x is not None]
        if len(given) != 1:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           "Đưa đúng một trong: symbol, pattern, addr, file_line", "")
        if kind not in (None, "var", "func"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "kind phải là var hoặc func", "")
        if self.backend is None:
            try:
                self.require_backend()
            except KdmError:
                pass  # tra axf vẫn dùng được khi chưa nối Keil
        debugging = (self.backend is not None
                     and self.backend.status().state != TargetState.NOT_DEBUGGING)

        def location(address: int) -> dict:
            if self.backend is None:
                return {}
            try:
                frame = self.backend.addr_to_line(address)
            except KdmError:
                return {}
            if not frame:
                return {}
            return {k: v for k, v in (("function", frame.function), ("file", frame.file),
                                      ("line", frame.line)) if v is not None}

        def describe(item) -> dict:
            out = {"name": item.name, "addr": _hex(item.address), "size": item.size,
                   "kind": item.kind, "section": item.section,
                   "scope": "global" if item.is_global else "static"}
            if item.source_file:
                out["source_file"] = item.source_file
            if item.kind == "var":
                shown = self._variable_type(item)
                if shown:
                    out["type"] = shown
            return out

        if symbol is not None:
            matches = self._elf(required=True).find_all(symbol)
            if not matches:
                raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Không có symbol '{symbol}' trong axf")
            results = []
            for item in matches[:20]:
                entry = describe(item)
                if item.kind == "func":
                    entry.update(location(item.address))
                elif item.kind == "var" and "type" not in entry and debugging \
                        and _IDENT_RE.fullmatch(item.name) and len(matches) == 1:
                    try:
                        expr = safe_expr.parse(item.name)
                        self.guard(expr)
                        entry["type"] = self.backend.eval_expression(expr).type
                    except KdmError:
                        pass
                results.append(entry)
            return {"symbols": results}
        if pattern is not None:
            found = self._elf(required=True).search(pattern, kind)
            return {"matches": [describe(item) for item in found], "limit": 100}
        if addr is not None:
            address = parse_address(addr)
            result = {"addr": _hex(address), **location(address)}
            elf = self._elf()
            found = elf.symbol_at(address, None) if elf else None
            if found:
                result["symbol"] = describe(found)
                result["offset"] = address - found.address
            if len(result) == 1:
                raise KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                               f"Không ánh xạ được {_hex(address)}", "")
            return result
        match = _FILE_LINE_RE.fullmatch(file_line.strip())
        if not match:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "file_line dạng 'main.c:42'", "")
        backend = self.require_backend()
        address = backend.line_to_addr(match.group(1), int(match.group(2)))
        if address is None:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Dòng {file_line} không có mã máy",
                           "Chọn dòng có câu lệnh thực thi.")
        return {"file_line": file_line, "addr": _hex(address)}

    def tool_read_log(self, warnings, session: str | None = None, tool: str | None = None,
                      event: str | None = None, since: str | None = None,
                      limit: int = 50) -> dict:
        return read_log(self.project.log_dir / "sessions", session, tool, event, since, limit)

    def tool_call_stack(self, warnings, locals: bool = False,  # noqa: A002
                        max_frames: int = 16) -> dict:
        backend = self._reading(warnings)
        self._require_halted()
        frames = backend.call_stack(locals, max(1, min(max_frames, 64)))
        output = self.project.profile.output
        result = []
        for frame in frames:
            entry = {"addr": _hex(frame.address), "function": frame.function,
                     "file": frame.file, "line": frame.line}
            if locals and frame.locals is not None:
                entry["locals"], truncated = budget.summarize(frame.locals, output.max_elems,
                                                              output.max_depth + 1)
                if truncated:
                    warnings.add(WarnCode.TRUNCATED, "Biến cục bộ được tóm tắt.")
            result.append({k: v for k, v in entry.items() if v is not None})
        answer = {"frames": result}
        if locals and not any("locals" in entry for entry in result):
            answer["locals_note"] = ("Backend này chưa lấy được biến cục bộ (UVSC cần chế độ stack "
                                     "mở rộng chưa được bật). Đọc biến toàn cục bằng read_vars, "
                                     "hoặc đọc vùng stack bằng read_memory.")
        return answer

    def _diagnose(self) -> tuple[dict, str | None]:
        project = self.project
        elf = self._elf()
        report = fault.diagnose(
            self.backend, core=project.core, elf=elf, flash_ranges=project.flash_ranges,
            ram_ranges=project.ram_ranges,
            source=project.source_context if project.profile.privacy.source_snippets else None,
            firmware_match=self.firmware().get("match"), device=project.device)
        if not report["detected"]:
            return report, None
        json_path, _ = fault_report.save(project.log_dir / "faults", report)
        self._log("fault_detected", fault_type=report["fault_type"], report_path=str(json_path))
        return report, str(json_path)

    def tool_diagnose_fault(self, warnings) -> dict:
        self._reading(warnings)
        report, path = self._diagnose()
        keys = ("detected", "fault_type", "state", "core", "causes", "bits", "pc", "lr",
                "source", "call_stack", "rtos_task", "registers", "valid_flags", "stack_frame",
                "stack", "exc_return", "disassembly", "firmware_match", "notes", "limitations")
        result = {k: report[k] for k in keys if report.get(k) not in (None, [], {})
                  or k == "detected"}
        if path:
            result["report_path"] = path
        return result

    # ------------------------------------------------------------ watch / luật

    def _exprs_for(self, exprs: list[str] | None, group: str | None) -> list[str]:
        result = list(self.project.group(group).exprs) if group else []
        result += [e for e in (exprs or []) if e not in result]
        if len(result) > MAX_EXPRS:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Tối đa {MAX_EXPRS} biểu thức", "")
        return result

    def _rules_for(self, exprs: list[str]) -> tuple[list[Rule], list[tuple[str, SafeExpr]]]:
        """Luật chỉ dùng biến đang đọc, cùng các biểu thức luật cần tính thêm."""
        known: set[str] = set()
        for text in exprs:
            known |= safe_expr.identifiers(safe_expr.parse(text).node)
        rules, extra = [], {}
        for rule in self.project.watch.rule:
            parsed = safe_expr.parse(rule.expr)
            names = safe_expr.identifiers(parsed.node)
            if rule.expr in exprs or (names and names <= known):
                if rule.expr not in exprs:
                    try:
                        self.guard(parsed)
                    except KdmError as exc:
                        # Chưa vào debug thì giữ luật: sampler kiểm lại ở mỗi lần tính.
                        if exc.code != ErrorCode.NOT_DEBUGGING:
                            self._log("warning", message=f"Bỏ luật {rule.id}: {exc.message}")
                            continue
                    extra[rule.expr] = parsed
                rules.append(rule)
        return rules, list(extra.items())

    def _timebase(self, warnings: Warnings | None) -> SafeExpr | None:
        text = self.project.profile.sampling.timebase.strip()
        if not text:
            if warnings is not None:
                warnings.add(WarnCode.TIMEBASE_HOST,
                             "Chưa cấu hình sampling.timebase: thời gian theo máy tính.")
            return None
        return safe_expr.parse(text)

    def _sampler(self, exprs: list[str], warnings: Warnings | None) -> Sampler:
        sampling = self.project.profile.sampling
        sampler = Sampler(self.backend, [(e, safe_expr.parse(e)) for e in exprs],
                          self._timebase(warnings), sampling.timebase_hz, self.guard, self.clock)
        if sampler.timebase_error and warnings is not None:
            warnings.add(WarnCode.TIMEBASE_HOST,
                         f"Không dùng được timebase '{sampling.timebase}': "
                         f"{sampler.timebase_error}. Thời gian theo máy tính.")
        return sampler

    def _series_path(self, suffix: str) -> Path:
        directory = self.project.log_dir / "recorder"
        directory.mkdir(parents=True, exist_ok=True)
        return unique_path(directory, f"{datetime.now():%Y-%m-%d_%H%M%S}_{suffix}", ".jsonl")

    def tool_watch(self, warnings, exprs: list[str] | None = None, group: str | None = None,
                   interval_ms: int = 100, duration_ms: int = 5000,
                   until: str | None = None) -> dict:
        sampling = self.project.profile.sampling
        wanted = self._exprs_for(exprs, group)
        if not wanted:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Cần exprs hoặc group", "")
        minimum = 1000 / sampling.max_rate_hz
        if interval_ms < minimum:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"interval_ms tối thiểu {minimum:g} (max_rate_hz)", "")
        if not 0 < duration_ms <= sampling.max_duration_s * 1000:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"duration_ms phải trong 1..{sampling.max_duration_s * 1000:g}",
                           "Cần lâu hơn thì dùng recorder.")
        self._reading(warnings)
        condition = safe_expr.parse(until) if until else None
        sampler = self._sampler(wanted, warnings)
        rules, rule_exprs = self._rules_for(wanted)
        engine = RuleEngine(rules, sampling.timebase) if rules else None
        outcome = run_watch(sampler, interval_ms, duration_ms, engine, rule_exprs, condition,
                            self.sleep, self.clock)
        samples = outcome.samples
        path = self._series_path("watch")
        write_series(path, samples)
        for violation in outcome.violations:
            self._log("rule_violation", **violation)
        output = self.project.profile.output
        stats = statistics(samples, wanted, sampling.timebase)
        stats, truncated = budget.summarize(stats, output.max_elems, output.max_depth + 2)
        if truncated:
            warnings.add(WarnCode.TRUNCATED, "Thống kê giá trị lớn được tóm tắt.")
        running = sum(1 for s in samples if s.state == TargetState.RUNNING.value)
        if running and (len(wanted) > 1 or not all(s.atomic for s in samples)):
            warnings.add(WarnCode.NON_ATOMIC, "Các biến trong một mẫu không đọc nguyên tử.")
        span = (samples[-1].t_host_ms - samples[0].t_host_ms) if len(samples) > 1 else 0
        result: dict[str, Any] = {
            "samples": len(samples), "span_ms": round(span),
            "achieved_rate_hz": round((len(samples) - 1) * 1000 / span, 1) if span else None,
            "halted_samples": len(samples) - running, "stats": stats,
            "violations": outcome.violations[:30], "series_path": str(path)}
        stalled = timebase_stall(samples)
        if stalled >= STALL_REPORT_MS:
            result["timebase_stalled_ms"] = round(stalled)
            warnings.add(WarnCode.TIMEBASE_STALLED,
                         f"Timebase {sampling.timebase} đứng yên {round(stalled)} ms trong khi chip "
                         "đang chạy: chip kẹt trong ISR ưu tiên cao hoặc vòng lặp vô hạn, hoặc tick "
                         "đã tắt. Các số 'đứng yên theo giờ chip' của biến khác không còn ý nghĩa; "
                         "dùng diagnose_fault và call_stack (cần chip dừng).")
        errors: dict[str, str] = {}
        for sample in samples:
            errors.update(sample.errors)
        if errors:
            result["errors"] = errors
            if "OPTIMIZED_OUT" in errors.values():
                warnings.add(WarnCode.OPTIMIZED_OUT, "Có biến bị tối ưu mất.")
        if condition is not None:
            result["until"] = ({"hit": True, "snapshot": outcome.until_hit.to_dict()}
                               if outcome.until_hit else {"hit": False})
        if outcome.stopped_early:
            result["stopped_early"] = outcome.stopped_early
        return result

    def tool_snapshot(self, warnings, group: str | None = None, exprs: list[str] | None = None,
                      periph: list[str] | None = None) -> dict:
        wanted = self._exprs_for(exprs, group)
        registers = list(self.project.group(group).periph) if group else []
        registers += [p for p in (periph or []) if p not in registers]
        if not wanted and not registers:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Cần group, exprs hoặc periph", "")
        self._reading(warnings)
        result: dict[str, Any] = {}
        if wanted:
            result["values"] = self._read_many(wanted, warnings)
            values: dict[str, Any] = {}
            usable = [e for e in wanted if "error" not in result["values"][e]]
            try:
                rules, extra = self._rules_for(usable)
            except KdmError as exc:
                rules, extra = [], []
                result["rules_error"] = exc.to_dict()["error"]
            for text in {r.expr for r in rules}:
                try:
                    parsed = safe_expr.parse(text)
                    self.guard(parsed)
                    values[text] = self.backend.eval_expression(parsed).value
                except KdmError:
                    values[text] = None
            result["violations"] = RuleEngine(rules).instant(values)
            for violation in result["violations"]:
                self._log("rule_violation", **violation)
        if registers:
            try:
                result["periph"] = self._read_periph(warnings, registers)
            except KdmError as exc:
                result["periph"] = exc.to_dict()
        result["atomic"] = self._halted()
        return result

    # ------------------------------------------------------------ recorder

    def _start_recorder(self, group: str | None, rate_hz: float | None,
                        window_s: float | None) -> Recorder:
        settings = self.project.profile.recorder
        group = group or settings.group
        exprs = self._exprs_for(None, group)
        if not exprs:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Nhóm '{group}' không có biến", "")
        rate = rate_hz or settings.rate_hz
        window = window_s or settings.window_s
        limit = min(50.0, self.project.profile.sampling.max_rate_hz)
        if not 0 < rate <= limit or not 0 < window <= 3600:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"rate_hz phải trong (0, {limit:g}], window_s trong (0, 3600]", "")
        rules, rule_exprs = self._rules_for(exprs)
        engine = RuleEngine(rules, self.project.profile.sampling.timebase) if rules else None
        if self.recorder:
            self.recorder.stop()
        recorder = Recorder(lambda: self._sampler(exprs, None), group, exprs, rate, window,
                            engine, rule_exprs,
                            lambda v: self._log("rule_violation", source="recorder", **v),
                            self.clock)
        recorder.start()
        self.recorder = recorder
        return recorder

    def tool_recorder(self, warnings, action: str, group: str | None = None,
                      rate_hz: float | None = None, window_s: float | None = None) -> dict:
        if action not in ("start", "stop", "status", "dump"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "action: start/stop/status/dump", "")
        if action == "start":
            self._reading(warnings)
            return self._start_recorder(group, rate_hz, window_s).status()
        if self.recorder is None:
            if action == "status":
                return {"state": "stopped", "buffered": 0}
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Recorder chưa chạy",
                           'Gọi recorder(action="start") trước.')
        if action == "status":
            return self.recorder.status()
        if action == "stop":
            self.recorder.stop()
            return self.recorder.status()
        samples = self.recorder.snapshot()
        result = self.recorder.status()
        if not samples:
            return result
        path = self._series_path("dump")
        write_series(path, samples)
        output = self.project.profile.output
        stats = statistics(samples, self.recorder.exprs, self.project.profile.sampling.timebase)
        result["stats"], truncated = budget.summarize(stats, output.max_elems,
                                                      output.max_depth + 2)
        if truncated:
            warnings.add(WarnCode.TRUNCATED, "Thống kê giá trị lớn được tóm tắt.")
        result["violations"] = list(self.recorder.violations)[-30:]
        result["dump_path"] = str(path)
        self._log("recorder_dump", path=str(path), samples=len(samples))
        return result

    # ------------------------------------------------------------ baseline / journal

    def _raw_values(self, exprs: list[str], warnings: Warnings) -> dict[str, Any]:
        values = {}
        for text in exprs:
            expr = safe_expr.parse(text)
            self.guard(expr)
            read = self.backend.eval_expression(expr)
            if read.optimized_out:
                warnings.add(WarnCode.OPTIMIZED_OUT, f"'{text}' bị tối ưu mất.")
            values[text] = read.value
        if not self._halted():
            warnings.add(WarnCode.NON_ATOMIC, "Chip đang chạy: giá trị không cùng thời điểm.")
        return values

    def tool_baseline(self, warnings, action: str, name: str, group: str | None = None,
                      exprs: list[str] | None = None, tolerance_pct: float = 0.0) -> dict:
        if action not in ("save", "diff"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "action: save hoặc diff", "")
        directory = self.project.directory / ".kdm" / "baselines"
        wanted = self._exprs_for(exprs, group)
        record = baseline_store.load(directory, name) if action == "diff" else None
        if action == "save" and not wanted:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "save cần group hoặc exprs", "")
        self._reading(warnings)
        elf = self._elf()
        digest = elf.sha256 if elf else None
        if action == "save":
            values = self._raw_values(wanted, warnings)
            path = baseline_store.save(directory, name, values, digest)
            return {"saved": name, "count": len(values), "path": str(path)}
        if wanted:
            record = {**record, "values": {k: v for k, v in record["values"].items()
                                           if k in wanted}}
        current = self._raw_values(list(record["values"]), warnings)
        result: dict[str, Any] = {
            "baseline": name, "saved_at": record.get("saved_at"),
            "compared": len(record["values"]),
            "differences": baseline_store.diff(record, current, tolerance_pct)}
        if record.get("axf_sha256") != digest:
            result["axf_changed"] = ("Firmware đã đổi so với lúc lưu baseline: so sánh có thể "
                                     "không còn đúng.")
        return result

    def tool_journal(self, warnings, action: str, limit: int = 10, title: str = "",
                     symptom: str = "", evidence: str = "", root_cause: str = "",
                     fix: str = "", rule: str = "", status: str = "đề xuất, chờ duyệt") -> dict:
        path = self.project.directory / ".kdm" / "journal.md"
        if action == "read":
            return journal_store.read(path, limit)
        if action == "append":
            entry = journal_store.append(path, title, symptom, evidence, root_cause, fix, rule,
                                         status)
            return {"appended": entry, "path": str(path)}
        raise KdmError(ErrorCode.INVALID_ARGUMENT, "action: read hoặc append", "")

    # ------------------------------------------------------------ output / RTOS

    def tool_read_output(self, warnings, channel: str = "itm", since: float | None = None,
                         max_lines: int = 100) -> dict:
        if channel not in ("itm", "serial", "evtr"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "channel: itm/serial/evtr", "")
        backend = self._reading(warnings)
        lines = backend.read_output(channel, since, max(1, min(max_lines, 1000)))
        return {"channel": channel,
                "lines": [{"t": line.time, "text": line.text} for line in lines]}

    def tool_rtos_tasks(self, warnings) -> dict:
        backend = self._reading(warnings)
        return {"tasks": [{k: v for k, v in vars(task).items() if v is not None}
                          for task in backend.rtos_tasks()]}

    # ============================================================ tool mức control

    def _control(self, name: str, reason: str | None) -> SerializedBackend:
        self.project.safety.require_reason(reason, name)
        backend = self.require_backend()
        if backend.status().state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
        return backend

    def _position(self, result: dict) -> dict:
        status = self.backend.status()
        result["state"] = status.state.value
        if status.pc is not None:
            result["pc"] = _hex(status.pc)
            try:
                frame = self.backend.addr_to_line(status.pc)
            except KdmError:
                frame = None
            if frame:
                result.update({k: v for k, v in (("function", frame.function),
                                                 ("file", frame.file),
                                                 ("line", frame.line)) if v is not None})
        if self.project.safety.halt_warning and status.state == TargetState.HALTED:
            result["halt_warning"] = self.project.safety.halt_warning
        return result

    def tool_halt(self, warnings, reason: str | None = None) -> dict:
        backend = self._control("halt", reason)
        backend.halt()
        return self._position({})

    def tool_run(self, warnings, reason: str | None = None) -> dict:
        backend = self._control("run", reason)
        backend.run()
        return self._position({})

    def tool_step(self, warnings, count: int = 1, mode: str = "into",
                  reason: str | None = None) -> dict:
        if mode not in ("into", "over", "out", "instr") or not 1 <= count <= 1000:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           "mode: into/over/out/instr; count: 1..1000", "")
        backend = self._control("step", reason)
        self._require_halted()
        backend.step(mode, count)
        return self._position({"stepped": count, "mode": mode})

    def _resolve_location(self, text: str) -> int:
        """Chỉ nhận địa chỉ hex, 'file:dòng' hoặc tên hàm - không chuyển chuỗi tự do cho Keil."""
        value = (text or "").strip()
        if re.fullmatch(r"0x[0-9a-fA-F]{1,8}", value):
            return int(value, 16)
        match = _FILE_LINE_RE.fullmatch(value)
        if match:
            address = self.backend.line_to_addr(match.group(1), int(match.group(2)))
            if address is None:
                raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Dòng {value} không có mã máy", "")
            return address
        if _IDENT_RE.fullmatch(value):
            symbol = self._elf(required=True).find(value)
            if symbol and symbol.kind == "func":
                return symbol.address
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"Không có hàm '{value}' trong axf")
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"location không hợp lệ: '{value}'",
                       "Dùng tên hàm, 'file.c:dòng' hoặc địa chỉ 0x...")

    def tool_run_to(self, warnings, location: str, timeout_ms: int = 5000,
                    reason: str | None = None) -> dict:
        if not 1 <= timeout_ms <= 60000:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "timeout_ms: 1..60000", "")
        backend = self._control("run_to", reason)
        address = self._resolve_location(location)
        reached = backend.run_to(address, timeout_ms)
        if not reached:
            backend.halt()
        return self._position({"reached": reached, "target_addr": _hex(address)})

    def tool_reset(self, warnings, halt_after: bool = True, reason: str | None = None) -> dict:
        backend = self._control("reset", reason)
        result: dict[str, Any] = {}
        # Không mất bằng chứng: chẩn đoán và lưu báo cáo trước khi reset.
        try:
            report, path = self._diagnose()
        except KdmError as exc:
            raise KdmError(ErrorCode.BACKEND_ERROR,
                           f"Không kiểm tra được lỗi trước khi reset: {exc.message}",
                           "Reset bị huỷ để giữ bằng chứng. Người dùng có thể reset trong "
                           "Keil.") from exc
        if report["detected"]:
            result["fault_before_reset"] = {"fault_type": report["fault_type"],
                                            "report_path": path,
                                            "causes": report.get("causes", [])[:3]}
        backend.reset(halt_after)
        result["firmware_match"] = self.firmware(force=True).get("match")
        return self._position(result)

    def tool_breakpoint(self, warnings, action: str, kind: str = "exec",
                        location: str | None = None, expr: str | None = None,
                        condition: str | None = None, count: int = 1,
                        id: int | str | None = None,  # noqa: A002
                        reason: str | None = None) -> dict:
        if action not in ("set", "clear", "list"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "action: set/clear/list", "")
        backend = self._control("breakpoint", reason)

        def owned(bp) -> bool:
            return self.owned_breakpoints.get(bp.id) == (bp.kind, bp.address)

        def describe(bp) -> dict:
            out = {"id": bp.id, "kind": bp.kind, "addr": _hex(bp.address),
                   "owner": "kdm" if owned(bp) else "user"}
            for key in ("location", "condition"):
                if getattr(bp, key):
                    out[key] = getattr(bp, key)
            if bp.count != 1:
                out["count"] = bp.count
            return out

        if action == "list":
            return {"breakpoints": [describe(b) for b in backend.list_breakpoints()],
                    "comparators": self.project.chip().comparators(self.project.core,
                                                                   self._read32)}
        if action == "clear":
            current = backend.list_breakpoints()
            if id is None:
                raise KdmError(ErrorCode.INVALID_ARGUMENT, "clear cần id hoặc id='all'", "")
            if str(id) == "all":
                targets = [b for b in current if owned(b)]
            else:
                try:
                    wanted = int(id)
                except ValueError:
                    raise KdmError(ErrorCode.INVALID_ARGUMENT, "id phải là số hoặc 'all'",
                                   "") from None
                targets = [b for b in current if b.id == wanted]
                if not targets:
                    raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Không có breakpoint {wanted}", "")
                if not owned(targets[0]):
                    raise KdmError(ErrorCode.PERMISSION_DENIED,
                                   f"Breakpoint {wanted} không do KDM tạo",
                                   "KDM không xoá breakpoint của người dùng.")
            for bp in targets:
                backend.remove_breakpoint(bp.id)
                self.owned_breakpoints.pop(bp.id, None)
            return {"cleared": [b.id for b in targets],
                    "user_breakpoints_kept": sum(1 for b in current if b not in targets)}

        if kind not in ("exec", "read", "write", "access"):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "kind: exec/read/write/access", "")
        if count < 1:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "count >= 1", "")
        checked = None
        if condition:
            checked = safe_expr.parse(condition)
            self.guard(checked)  # Keil tính điều kiện ở mỗi lần chạm: không được đọc DR/FIFO
        if kind == "exec":
            if not location or expr:
                raise KdmError(ErrorCode.INVALID_ARGUMENT, "kind=exec cần location", "")
            address, size, label = self._resolve_location(location), 2, location
        else:
            if bool(expr) == bool(location):
                raise KdmError(ErrorCode.INVALID_ARGUMENT,
                               "Watchpoint cần đúng một trong expr hoặc location (0x...)", "")
            if expr:
                parsed = safe_expr.parse(expr)
                if not parsed.is_lvalue:
                    raise KdmError(ErrorCode.INVALID_ARGUMENT,
                                   "expr của watchpoint phải là biến/field/phần tử", "")
                self.guard(parsed, include_top=False)
                found = backend.address_of(parsed.node)
                if found is None:
                    raise KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                                   f"'{expr}' không có địa chỉ trong bộ nhớ", "")
                address, size, label = found[0], found[1], parsed.text
            else:
                address = parse_address(location)
                size, label = 4, location
            if size not in (1, 2, 4) or address % size:
                raise KdmError(ErrorCode.INVALID_ARGUMENT,
                               f"Watchpoint cần 1, 2 hoặc 4 byte căn hàng (đang {size} byte "
                               f"tại {_hex(address)})", "Theo dõi một field cụ thể.")
        limits = self.project.chip().comparators(self.project.core, self._read32)
        group = "breakpoint" if kind == "exec" else "watchpoint"
        used = sum(1 for b in backend.list_breakpoints()
                   if (b.kind == "exec") == (kind == "exec"))
        if used >= limits[group]:
            raise KdmError(ErrorCode.BACKEND_ERROR,
                           f"Hết comparator {group}: đang dùng {used}/{limits[group]}",
                           "Xoá bớt breakpoint (KDM chỉ xoá của KDM; người dùng tự xoá của "
                           "mình trong Keil).")
        bp = backend.add_breakpoint(kind, address, size, label, checked, count)
        self.owned_breakpoints[bp.id] = (bp.kind, bp.address)
        result = {"breakpoint": describe(bp),
                  "comparators_free": limits[group] - used - 1}
        if self.project.safety.halt_warning:
            result["halt_warning"] = self.project.safety.halt_warning
        return result

    def tool_build(self, warnings, target: str | None = None,
                   reason: str | None = None) -> dict:
        self.project.safety.require_reason(reason, "build")
        if target is not None and not re.fullmatch(r"[\w .+-]{1,64}", target):
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Tên target không hợp lệ", "")
        backend = self.require_backend()
        outcome = backend.build(target)
        parsed = build_output.parse(outcome.output)
        self._firmware = None
        # "warnings" của kết quả tool dành cho cảnh báo KDM nên đổi tên cảnh báo biên dịch.
        parsed["build_warnings"] = parsed.pop("warnings")
        result = {"ok": outcome.ok and parsed["error_count"] == 0, **parsed}
        if backend.status().state != TargetState.NOT_DEBUGGING:
            match = self.firmware(force=True).get("match")
            result["firmware_match"] = match
            if match is False:
                warnings.add(WarnCode.FIRMWARE_MISMATCH,
                             "axf mới khác Flash: người dùng cần nạp trong Keil.")
        self._log("build", ok=result["ok"], error_count=parsed["error_count"],
                  warning_count=parsed["warning_count"])
        return result

    # ============================================================ tool mức write

    def _tick_now(self) -> int | None:
        """Giá trị timebase (vd uwTick) lúc này, để gắn vào bản ghi ghi/dừng khẩn."""
        text = self.project.profile.sampling.timebase.strip()
        if not text:
            return None
        try:
            expr = safe_expr.parse(text)
            self.guard(expr)
            value = self.backend.eval_expression(expr).value
        except KdmError:
            return None
        return value & 0xFFFFFFFF if isinstance(value, int) and not isinstance(value, bool) \
            else None

    @staticmethod
    def _number_for(value: Any, info) -> int | float:
        """Giá trị client gửi -> số theo kiểu của biến. Ném ValueError nếu không hợp lệ."""
        if isinstance(value, bool):
            return int(value)
        if info.kind == "float":
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("float phải là số hữu hạn")
            return number
        if isinstance(value, str):
            return int(value.strip(), 0)
        if isinstance(value, (int, float)):
            return value
        raise ValueError(f"kiểu giá trị {type(value).__name__} không hợp lệ")

    def _resolve_write(self, expr: str, value: Any) -> dict:
        """Mọi kiểm tra TRƯỚC khi ghi một biến; chưa ghi gì. Địa chỉ và kiểu lấy theo DWARF + bảng
        symbol (cùng đường với read_vars), không dùng CALC_EXPRESSION để gán."""
        safety = self.project.safety
        parsed = safe_expr.parse(expr)
        if not parsed.is_lvalue:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "expr phải là biến/field/phần tử",
                           "Không ghi phép tính, ép kiểu hay lời gọi hàm.")
        safety.require_expr_allowed(parsed.text)
        backend = self.backend
        self.guard(parsed, include_top=False)
        location = backend.address_of(parsed.node)
        if location is None:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"'{expr}' không có địa chỉ trong RAM",
                           "Biến cục bộ/thanh ghi không ghi được; dùng lookup để tìm biến toàn cục.")
        address, size = location
        safety.check_write(address, size)
        before = backend.eval_expression(parsed)
        if before.optimized_out:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, f"'{expr}' bị tối ưu mất", "")
        info = backend.scalar_info(parsed.node)
        if info is None and before.source != "dwarf_mem":
            info = scalar(before.type)      # DWARF đã giải được mà trả None = bitfield/struct: từ chối
        if info is None or info.kind == "ptr" or info.size != size:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"Chỉ ghi biến số nguyên/float/enum/bool, '{expr}' có kiểu {before.type}",
                           "Không ghi struct, mảng nguyên khối, con trỏ hay bitfield: ghi từng "
                           "field/phần tử, hoặc dùng write_memory.")
        try:
            data = encode(self._number_for(value, info), info)
        except (ValueError, TypeError, OverflowError) as exc:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"Giá trị {value!r} không hợp lệ cho {before.type}: {exc}",
                           "Số nguyên đúng miền của kiểu (vd uint8 0..255), float hữu hạn.") from None
        return {"expr": parsed.text, "address": address, "size": size, "info": info,
                "data": data, "old": before.value, "type": before.type}

    def _commit_write(self, warnings: Warnings | None, plan: dict, reason: str,
                      source: str) -> dict:
        """Ghi bằng MỘT lần MEM_WRITE, đọc lại ngay, ghi log sự kiện "write"."""
        backend = self.backend
        address, size = plan["address"], plan["size"]
        backend.write_memory(address, plan["data"])
        self._check_address(address, size)
        raw = backend.read_memory(address, size)
        tick = self._tick_now()
        verified = raw == plan["data"]
        new = decode_scalar(raw, plan["info"])
        if not verified and warnings is not None:
            warnings.add(WarnCode.WRITE_NOT_VERIFIED,
                         f"Đọc lại '{plan['expr']}' khác giá trị vừa ghi: firmware có thể đã đổi/xoá "
                         "ngay sau đó (vd biến lệnh tự về 0) hoặc ghi không có tác dụng. Đánh giá "
                         "bằng kết quả quan sát được, đừng chỉ dựa vào verified.")
        self._log("write", tool=source, expr=plan["expr"], addr=_hex(address), size=size,
                  old=plan["old"], new=new, reason=reason, verified=verified, tick=tick)
        return {"expr": plan["expr"], "addr": _hex(address), "type": plan["type"], "size": size,
                "old_value": plan["old"], "new_value": new, "tick": tick, "verified": verified}

    def tool_write_var(self, warnings, expr: str, value, reason: str | None = None) -> dict:
        reason = self.project.safety.require_reason(reason, "write_var")
        self._reading(warnings)
        plan = self._resolve_write(expr, value)
        return self._commit_write(warnings, plan, reason, "write_var")

    def _require_inside_allowed(self, address: int, length: int) -> None:
        """Khi write_allow khác rỗng, write_memory chỉ được chạm vùng nhớ của các biến trong đó
        (không thì đường ghi theo địa chỉ thô vô hiệu hoá danh sách trắng)."""
        safety = self.project.safety
        if not safety.write_allow:
            return
        for text in safety.allow_bases():
            try:
                parsed = safe_expr.parse(text)
                self.guard(parsed, include_top=False)
                location = self.backend.address_of(parsed.node)
            except KdmError:
                continue
            if location and location[0] <= address and address + length <= location[0] + location[1]:
                return
        raise KdmError(ErrorCode.PERMISSION_DENIED,
                       f"0x{address:08X}..+{length} không thuộc biến nào trong safety.write_allow",
                       "write_memory chỉ ghi vào vùng nhớ của các biến được phép: "
                       + ", ".join(safety.write_allow[:8]))

    def tool_write_memory(self, warnings, addr, bytes: str,  # noqa: A002
                          reason: str | None = None) -> dict:
        safety = self.project.safety
        reason = safety.require_reason(reason, "write_memory")
        address = parse_address(addr)
        try:
            data = bytearray.fromhex(bytes.replace(" ", ""))
        except ValueError:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "bytes phải là chuỗi hex chẵn ký tự",
                           'Ví dụ "01 00 00 00".') from None
        if not 1 <= len(data) <= 256:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Mỗi lần ghi 1..256 byte", "")
        safety.check_write(address, len(data))
        backend = self._reading(warnings)
        self._require_inside_allowed(address, len(data))
        self._check_address(address, len(data))
        before = backend.read_memory(address, len(data))
        backend.write_memory(address, _bytes(data))
        after = backend.read_memory(address, len(data))
        tick = self._tick_now()
        verified = after == _bytes(data)
        if not verified:
            warnings.add(WarnCode.WRITE_NOT_VERIFIED,
                         "Đọc lại khác dữ liệu vừa ghi: firmware có thể đã đổi vùng này ngay sau đó.")
        self._log("write", tool="write_memory", addr=_hex(address), size=len(data),
                  old=before.hex(), new=after.hex(), reason=reason, verified=verified, tick=tick)
        return {"addr": _hex(address), "size": len(data), "old": before.hex(), "new": after.hex(),
                "tick": tick, "verified": verified}

    # ------------------------------------------------------------ dừng khẩn và test_step

    def _fire_estop(self, reason: str, source: str) -> dict:
        """Ghi lệnh dừng khẩn. Không qua _reading (không kiểm firmware, không hàng đợi tool): chỉ
        phân giải biến, kiểm vùng ghi, một MEM_WRITE và đọc lại."""
        safety = self.project.safety
        if safety.estop is None:
            raise KdmError(ErrorCode.NOT_SUPPORTED, "safety.estop chưa được cấu hình",
                           'Người dùng đặt estop = "app.cmd = 99" trong .kdm/profile.toml '
                           "(biến phải nằm trong write_allow nếu có).")
        target, number = safety.estop
        self.require_backend()
        plan = self._resolve_write(target.text, number)
        return self._commit_write(None, plan, reason, source)

    def tool_estop(self, warnings, reason: str | None = None) -> dict:
        reason = self.project.safety.require_reason(reason, "estop")
        result = self._fire_estop(reason, "estop")
        warnings.add(WarnCode.ESTOP_FIRED,
                     f"Đã ghi lệnh dừng khẩn ({self.project.safety.estop_text}).")
        result["command"] = self.project.safety.estop_text
        if not result["verified"]:
            result["note"] = ESTOP_NOTE
        return result

    def _try_estop(self, cause: str, warnings: Warnings) -> dict:
        """Dừng khẩn do test_step. Không ném lỗi: kết quả (kể cả thất bại) luôn đi vào báo cáo."""
        safety = self.project.safety
        try:
            done = self._fire_estop(f"test_step: {cause}", "test_step")
        except KdmError as exc:
            warnings.add(WarnCode.ESTOP_FAILED,
                         f"KHÔNG ghi được lệnh dừng khẩn ({exc.message}). Người dùng phải dừng "
                         "robot/thiết bị thủ công.")
            return {"fired": False, "cause": cause, "error": exc.to_dict()["error"]}
        warnings.add(WarnCode.ESTOP_FIRED,
                     f"Đã ghi lệnh dừng khẩn ({safety.estop_text}) vì {cause}.")
        report = {"fired": True, "cause": cause, "command": safety.estop_text,
                  "new_value": done["new_value"], "verified": done["verified"]}
        if not done["verified"]:
            report["note"] = ESTOP_NOTE
        return report

    STOP_SEVERITIES = ("critical", "error")
    MAX_TEST_WRITES = 16

    def tool_test_step(self, warnings, writes: list | None = None, wait_until: str | None = None,
                       timeout_ms: int = 10000, sample: list[str] | None = None,
                       interval_ms: int = 100, reason: str | None = None) -> dict:
        safety = self.project.safety
        reason = safety.require_reason(reason, "test_step")
        sampling = self.project.profile.sampling
        writes = list(writes or [])
        if not writes and not wait_until:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Cần writes hoặc wait_until", "")
        if len(writes) > self.MAX_TEST_WRITES:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Tối đa {self.MAX_TEST_WRITES} lần ghi", "")
        for index, item in enumerate(writes):
            if not isinstance(item, dict) or "expr" not in item or "value" not in item:
                raise KdmError(ErrorCode.INVALID_ARGUMENT,
                               f"writes[{index}] phải có dạng {{\"expr\": ..., \"value\": ...}}", "")
        minimum = 1000 / sampling.max_rate_hz
        if interval_ms < minimum:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"interval_ms tối thiểu {minimum:g} (max_rate_hz)", "")
        if not 0 < timeout_ms <= sampling.max_duration_s * 1000:
            raise KdmError(ErrorCode.INVALID_ARGUMENT,
                           f"timeout_ms phải trong 1..{sampling.max_duration_s * 1000:g}",
                           "Cần lâu hơn thì chia nhiều bước test_step.")
        sampled = list(dict.fromkeys(sample or []))
        if len(sampled) > MAX_EXPRS:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Tối đa {MAX_EXPRS} biểu thức sample", "")
        condition = safe_expr.parse(wait_until) if wait_until else None
        self._reading(warnings)

        # 1. Kiểm TẤT CẢ trước khi ghi bất cứ thứ gì: một lỗi thì không ghi lần nào.
        for index, item in enumerate(writes):
            try:
                self._resolve_write(str(item["expr"]), item["value"])
            except KdmError as exc:
                raise KdmError(exc.code, f"writes[{index}] ({item['expr']}): {exc.message}",
                               exc.hint) from None
        if condition is not None:
            self.guard(condition)
        # Luật mức error/critical luôn được theo dõi trong lúc chờ, kể cả biến không nằm trong sample.
        monitored = list(sampled)
        for rule in self.project.watch.rule:
            if (rule.severity in self.STOP_SEVERITIES and rule.kind != "expr"
                    and rule.expr not in monitored and len(monitored) < MAX_EXPRS):
                monitored.append(rule.expr)
        watching = condition is not None or bool(sampled)
        sampler = self._sampler(monitored, warnings) if watching else None
        rules, rule_exprs = self._rules_for(monitored) if watching else ([], [])
        engine = RuleEngine(rules, sampling.timebase) if rules else None

        # 2. Ghi lần lượt. Lỗi lúc đang ghi dở: dừng khẩn rồi báo, vì chuỗi test đã chạy một phần.
        results: list[dict] = []
        for index, item in enumerate(writes):
            try:
                plan = self._resolve_write(str(item["expr"]), item["value"])
                results.append(self._commit_write(warnings, plan, reason, "test_step"))
            except KdmError as exc:
                failure = exc.to_dict()["error"] | {"write_index": index}
                return {"status": "write_failed", "writes": results, "failure": failure,
                        "estop": self._try_estop("lỗi khi ghi", warnings) if results else None}

        # 3. Chờ điều kiện và lấy mẫu.
        outcome = None
        samples: list = []
        waited_ms = 0
        error = None
        if watching:
            started = self.clock()
            try:
                outcome = run_watch(sampler, interval_ms, timeout_ms, engine, rule_exprs, condition,
                                    self.sleep, self.clock, stop_on=self.STOP_SEVERITIES)
                samples = list(outcome.samples)
                if outcome.until_hit is not None:
                    samples.append(outcome.until_hit)      # mẫu thoả điều kiện thành mẫu cuối
            except KdmError as exc:
                error = exc.to_dict()["error"]
            waited_ms = round((self.clock() - started) * 1000)
        met = outcome is not None and outcome.until_hit is not None
        violations = outcome.violations if outcome else []
        fatal = [v for v in violations if v.get("severity") in self.STOP_SEVERITIES]
        cause, status = None, "ok"
        if fatal:
            cause, status = "vi phạm luật " + fatal[0]["rule"], "rule_violation"
        elif error is not None or (outcome and outcome.stopped_early and not met):
            cause, status = "lỗi khi lấy mẫu", "sampling_error"
        elif condition is not None and not met:
            cause, status = "hết giờ chờ", "timeout"
        for violation in violations:
            self._log("rule_violation", **violation)
        result: dict[str, Any] = {"status": status, "writes": results, "waited_ms": waited_ms,
                                  "samples": len(samples)}
        if condition is not None:
            result["condition_met"] = met
        if cause is not None:
            result["estop"] = self._try_estop(cause, warnings)
        if error is not None:
            result["sampling_error"] = error
        if outcome and outcome.stopped_early:
            result["stopped_early"] = outcome.stopped_early
        if samples:
            span = samples[-1].t_host_ms - samples[0].t_host_ms
            result["achieved_rate_hz"] = round((len(samples) - 1) * 1000 / span, 1) if span else None
            stats = statistics(samples, sampled, sampling.timebase) if sampled else {}
            output = self.project.profile.output
            result["stats"], truncated = budget.summarize(stats, output.max_elems,
                                                          output.max_depth + 2)
            if truncated:
                warnings.add(WarnCode.TRUNCATED, "Thống kê giá trị lớn được tóm tắt.")
            path = self._series_path("test_step")
            write_series(path, samples)
            result["series_path"] = str(path)
            last = outcome.until_hit if met else samples[-1]
            result["snapshot"] = last.to_dict()
            stalled = timebase_stall(samples)
            if stalled >= STALL_REPORT_MS:
                result["timebase_stalled_ms"] = round(stalled)
                warnings.add(WarnCode.TIMEBASE_STALLED,
                             f"Timebase {sampling.timebase} đứng yên {round(stalled)} ms khi chip "
                             "đang chạy: chip kẹt hoặc tick đã tắt.")
        result["violations"] = violations[:30]
        return result
