"""Lấy mẫu biến theo thời gian (watch/recorder): gộp đọc, t_target, thống kê."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..backends.base import TargetState
from ..errors import ErrorCode, KdmError
from ..safe_expr import Index, Member, Node, Num, SafeExpr, Ident, reads
from .ctype import Scalar, decode, scalar

RAM_REGION = (0x20000000, 0x3FFFFFFF)
# Mỗi lời gọi UVSC tốn ~30 ms bất kể kích thước (4 byte hay 1024 byte đều 30,7 ms; đo trên uVision
# 5.31), nên gộp mọi biến SRAM trong vòng 1 KB vào MỘT lần MEM_READ để đạt 20 Hz. Phần đọc thừa ở
# giữa vẫn là SRAM (chỉ gộp địa chỉ trong RAM_REGION nên không chạm thanh ghi có tác dụng phụ).
MAX_GAP = 512
MAX_BLOCK = 1024

Guard = Callable[[SafeExpr], None]


def is_static_path(node: Node) -> bool:
    """Địa chỉ cố định: biến, field qua '.', chỉ số hằng (không đi qua con trỏ)."""
    if isinstance(node, Ident):
        return True
    if isinstance(node, Member):
        return not node.arrow and is_static_path(node.obj)
    if isinstance(node, Index):
        return isinstance(node.index, Num) and is_static_path(node.obj)
    return False


@dataclass
class _Item:
    text: str
    expr: SafeExpr
    address: int | None = None
    info: Scalar | None = None


@dataclass
class Sample:
    t_host_ms: float
    t_target_ms: float | None
    state: str
    values: dict[str, Any]
    errors: dict[str, str] = field(default_factory=dict)
    atomic: bool = False

    def to_dict(self) -> dict:
        result = {"t_host_ms": round(self.t_host_ms, 1), "state": self.state,
                  "values": self.values, "atomic": self.atomic}
        if self.t_target_ms is not None:
            result["t_target_ms"] = round(self.t_target_ms, 1)
        if self.errors:
            result["errors"] = self.errors
        return result


class Sampler:
    """Chuẩn bị một lần (kiểm tra an toàn, tra địa chỉ), sau đó lấy mẫu nhanh."""

    def __init__(self, backend, exprs: list[tuple[str, SafeExpr]], timebase: SafeExpr | None,
                 timebase_hz: float = 1000, guard: Guard | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.backend = backend
        self.timebase = timebase
        self.timebase_hz = timebase_hz
        self.guard = guard
        self.clock = clock
        self.origin = clock()
        self._ticks_total = 0
        self._last_tick: int | None = None
        self.timebase_error: str | None = None
        self.items = [self._prepare(text, expr) for text, expr in exprs]
        self.time_item = None
        if timebase is not None:
            try:
                self.time_item = self._prepare("__timebase__", timebase)
                value = backend.eval_expression(timebase)
                if value.optimized_out or not isinstance(value.value, int):
                    raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, "timebase không phải số nguyên")
            except KdmError as exc:
                self.timebase_error = exc.message
                self.time_item = None
        self.groups = self._group()

    def _prepare(self, text: str, expr: SafeExpr) -> _Item:
        if self.guard:
            self.guard(expr)
        item = _Item(text, expr)
        # Chỉ gộp đọc cho biến vô hướng ở địa chỉ cố định trong SRAM.
        if is_static_path(expr.node) and all(is_static_path(n) for n, _ in reads(expr.node)):
            try:
                location = self.backend.address_of(expr.node)
                value = self.backend.eval_expression(expr)
            except KdmError:
                return item
            # Tên kiểu lạ (typedef, enum): hỏi backend, nó biết kiểu thật theo DWARF.
            info = scalar(value.type) or self.backend.scalar_info(expr.node)
            if (location and info and info.size == location[1]
                    and RAM_REGION[0] <= location[0] <= RAM_REGION[1]):
                item.address, item.info = location[0], info
        return item

    def _group(self) -> list[tuple[int, int, list[_Item]]]:
        fixed = [i for i in self.items + ([self.time_item] if self.time_item else [])
                 if i.address is not None]
        fixed.sort(key=lambda i: i.address)
        groups: list[tuple[int, int, list[_Item]]] = []
        for item in fixed:
            end = item.address + item.info.size
            if groups:
                start, stop, members = groups[-1]
                if item.address - stop <= MAX_GAP and max(stop, end) - start <= MAX_BLOCK:
                    members.append(item)
                    groups[-1] = (start, max(stop, end), members)
                    continue
            groups.append((item.address, end, [item]))
        return groups

    def _read_all(self) -> tuple[dict[str, Any], dict[str, str]]:
        values: dict[str, Any] = {}
        errors: dict[str, str] = {}
        grouped: set[int] = set()
        for start, stop, members in self.groups:
            try:
                block = self.backend.read_memory(start, stop - start)
            except KdmError as exc:
                if exc.code == ErrorCode.NOT_DEBUGGING:
                    raise
                continue  # đọc từng biểu thức ở dưới
            for item in members:
                offset = item.address - start
                values[item.text] = decode(block[offset:offset + item.info.size], item.info)
                grouped.add(id(item))
        pending = self.items + ([self.time_item] if self.time_item else [])
        for item in pending:
            if id(item) in grouped:
                continue
            try:
                if self.guard and item.address is None:
                    self.guard(item.expr)  # con trỏ có thể đã đổi đích
                result = self.backend.eval_expression(item.expr)
                if result.optimized_out:
                    errors[item.text] = "OPTIMIZED_OUT"
                values[item.text] = result.value
            except KdmError as exc:
                if exc.code == ErrorCode.NOT_DEBUGGING:
                    raise
                errors[item.text] = exc.code.value
                values[item.text] = None
        return values, errors

    def _target_ms(self, tick: Any) -> float | None:
        if not isinstance(tick, int):
            return None
        tick &= 0xFFFFFFFF
        if self._last_tick is not None:
            delta = (tick - self._last_tick) & 0xFFFFFFFF
            # Lùi lại = chip reset: không cộng, tránh nhảy 49 ngày.
            if delta <= 0x7FFFFFFF:
                self._ticks_total += delta
        else:
            self._ticks_total = tick
        self._last_tick = tick
        return self._ticks_total * 1000 / self.timebase_hz

    def evaluate(self, expr: SafeExpr) -> Any:
        """Tính một biểu thức phụ (luật, until). Kiểm an toàn mỗi lần vì con trỏ có thể đổi."""
        if self.guard:
            self.guard(expr)
        return self.backend.eval_expression(expr).value

    def take(self) -> Sample:
        state = self.backend.status().state
        if state == TargetState.NOT_DEBUGGING:
            raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
        t_host = (self.clock() - self.origin) * 1000
        values, errors = self._read_all()
        target = None
        if self.time_item:
            target = self._target_ms(values.pop("__timebase__", None))
            errors.pop("__timebase__", None)
        halted = state == TargetState.HALTED
        single_word = (len(self.items) == 1 and self.items[0].address is not None
                       and self.items[0].info.size <= 4
                       and self.items[0].address % self.items[0].info.size == 0)
        return Sample(t_host, target, state.value, values, errors, halted or single_word)


def statistics(samples: list[Sample], exprs: list[str], timebase: str = "") -> dict[str, dict]:
    """min/max/trung bình/số lần đổi/đầu-cuối và khoảng đứng yên dài nhất khi chip chạy."""
    result = {}
    for expr in exprs:
        series = [(s, s.values.get(expr)) for s in samples if s.values.get(expr) is not None]
        if not series:
            result[expr] = {"samples": 0}
            continue
        values = [v for _, v in series]
        entry: dict[str, Any] = {"samples": len(values), "first": values[0], "last": values[-1],
                                 "changes": sum(1 for a, b in zip(values, values[1:]) if a != b)}
        if all(isinstance(v, (int, float)) for v in values):
            entry.update(min=min(values), max=max(values),
                         mean=round(sum(values) / len(values), 3))
        longest_target = longest_host = 0.0
        anchor = None
        previous = None
        for sample, value in series:
            if sample.state != TargetState.RUNNING.value:
                anchor = None
                continue
            if anchor is None or value != previous:
                anchor = sample
            else:
                longest_host = max(longest_host, sample.t_host_ms - anchor.t_host_ms)
                if sample.t_target_ms is not None and anchor.t_target_ms is not None:
                    longest_target = max(longest_target, sample.t_target_ms - anchor.t_target_ms)
            previous = value
        entry["longest_unchanged_host_ms"] = round(longest_host)
        if expr != timebase and any(s.t_target_ms is not None for s, _ in series):
            entry["longest_unchanged_target_ms"] = round(longest_target)
        result[expr] = entry
    return result


def timebase_stall(samples: list[Sample]) -> float:
    """Khoảng (ms đồng hồ máy) dài nhất mà timebase của chip đứng yên trong khi chip đang chạy.
    Lớn bất thường = chip treo, kẹt trong ISR ưu tiên cao hoặc tick đã tắt (case 8)."""
    longest = 0.0
    anchor = None
    previous = None
    for sample in samples:
        if sample.state != TargetState.RUNNING.value or sample.t_target_ms is None:
            anchor = None
            continue
        if anchor is None or sample.t_target_ms != previous:
            anchor = sample
        else:
            longest = max(longest, sample.t_host_ms - anchor.t_host_ms)
        previous = sample.t_target_ms
    return longest


def write_series(path: Path, samples: list[Sample]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for sample in samples:
            handle.write(json.dumps(sample.to_dict(), ensure_ascii=False, default=str) + "\n")


@dataclass
class WatchResult:
    samples: list[Sample]
    violations: list[dict]
    until_hit: Sample | None
    stopped_early: str | None


def run_watch(sampler: Sampler, interval_ms: float, duration_ms: float, engine=None,
              rule_exprs: list[tuple[str, SafeExpr]] | None = None,
              until: SafeExpr | None = None,
              sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic,
              stop_on: tuple[str, ...] = ()) -> WatchResult:
    """Vòng lấy mẫu. `rule_exprs` là các luật kind=expr cần Keil tính thêm ở mỗi mẫu. `stop_on`:
    các mức severity mà một vi phạm luật phải dừng vòng lấy mẫu ngay (test_step dùng để dừng khẩn)."""
    start = clock()
    samples: list[Sample] = []
    violations: list[dict] = []
    until_hit = None
    stopped = None
    index = 0
    while True:
        try:
            sample = sampler.take()
        except KdmError as exc:
            if not samples:
                raise
            stopped = f"{exc.code.value}: {exc.message}"
            break
        samples.append(sample)
        if engine is not None:
            if sample.state == TargetState.RUNNING.value:
                values = dict(sample.values)
                for text, expr in rule_exprs or []:
                    try:
                        values[text] = sampler.evaluate(expr)
                    except KdmError:
                        values[text] = None
                fresh = engine.feed(values, sample.t_host_ms, sample.t_target_ms)
                violations += fresh
                fatal = [v for v in fresh if v.get("severity") in stop_on]
                if fatal:
                    stopped = f"RULE_VIOLATION: {fatal[0]['rule']} ({fatal[0]['severity']})"
                    break
            else:
                engine.pause()
        if until is not None:
            try:
                if sampler.evaluate(until):
                    until_hit = sampler.take()
                    break
            except KdmError as exc:
                stopped = f"{exc.code.value}: {exc.message}"
                break
        index += 1
        next_time = start + index * interval_ms / 1000
        if (next_time - start) * 1000 > duration_ms:
            break
        delay = next_time - clock()
        if delay > 0:
            sleep(delay)
        elif clock() - start > duration_ms / 1000:
            break
    return WatchResult(samples, violations, until_hit, stopped)
