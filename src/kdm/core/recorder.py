"""Flight recorder: luồng nền đọc một nhóm biến vào ring buffer (plan Phase 5)."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from ..backends.base import TargetState
from ..errors import ErrorCode, KdmError
from .sampler import Sample, Sampler

MAX_VIOLATIONS = 200


class Recorder:
    def __init__(self, make_sampler: Callable[[], Sampler], group: str, exprs: list[str],
                 rate_hz: float, window_s: float, engine=None, rule_exprs=None,
                 on_violation: Callable[[dict], None] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.make_sampler = make_sampler
        self.group = group
        self.exprs = exprs
        self.rate_hz = rate_hz
        self.window_s = window_s
        self.engine = engine
        self.rule_exprs = rule_exprs or []
        self.on_violation = on_violation
        self.clock = clock
        self.buffer: deque[Sample] = deque(maxlen=max(2, int(rate_hz * window_s)))
        self.violations: deque[dict] = deque(maxlen=MAX_VIOLATIONS)
        self.state = "stopped"
        self.last_error: str | None = None
        self.total = 0
        self._sampler: Sampler | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ vòng đời

    def start(self) -> None:
        if self.running:
            return
        try:
            self._sampler = self.make_sampler()  # lỗi biểu thức/quyền nổi lên ngay khi start
        except KdmError as exc:
            if exc.code not in (ErrorCode.NOT_DEBUGGING, ErrorCode.NOT_CONNECTED):
                raise
            self._sampler = None  # chưa vào debug session: luồng nền sẽ thử lại
        self._stop.clear()
        self.state = "recording"
        self._thread = threading.Thread(target=self._loop, name="kdm-recorder", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        self.state = "stopped"

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        period = 1 / self.rate_hz
        while not self._stop.is_set():
            started = self.clock()
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - luồng nền không được chết lặng
                self.state = "error"
                self.last_error = f"{type(exc).__name__}: {exc}"
            self._stop.wait(max(0.0, period - (self.clock() - started)))

    def tick(self) -> None:
        """Một chu kỳ. Chip halt thì tạm dừng ghi; mất debug session thì chờ rồi thử lại."""
        try:
            if self._sampler is None:
                self._sampler = self.make_sampler()
            status = self._sampler.backend.status()
            if status.state == TargetState.HALTED:
                self.state = "paused (chip halt)"
                if self.engine:
                    self.engine.pause()
                return
            sample = self._sampler.take()
        except KdmError as exc:
            self.last_error = f"{exc.code.value}: {exc.message}"
            self.state = "waiting"
            if exc.code in (ErrorCode.NOT_DEBUGGING, ErrorCode.NOT_CONNECTED):
                self._sampler = None  # địa chỉ có thể đổi khi vào debug lại
                if self.engine:
                    self.engine.pause()
            return
        self.state = "recording"
        self.last_error = None
        with self._lock:
            self.buffer.append(sample)
            self.total += 1
        if self.engine:
            values = dict(sample.values)
            for text, expr in self.rule_exprs:
                try:
                    values[text] = self._sampler.evaluate(expr)
                except KdmError:
                    values[text] = None
            for violation in self.engine.feed(values, sample.t_host_ms, sample.t_target_ms):
                self.violations.append(violation)
                if self.on_violation:
                    self.on_violation(violation)

    # ------------------------------------------------------------ đọc kết quả

    def snapshot(self) -> list[Sample]:
        with self._lock:
            return list(self.buffer)

    def status(self) -> dict:
        samples = self.snapshot()
        span = (samples[-1].t_host_ms - samples[0].t_host_ms) / 1000 if samples else 0
        result = {"state": self.state, "group": self.group, "rate_hz": self.rate_hz,
                  "window_s": self.window_s, "buffered": len(samples),
                  "buffered_span_s": round(span, 1), "total_samples": self.total,
                  "violations": len(self.violations)}
        if self.last_error:
            result["last_error"] = self.last_error
        return result
