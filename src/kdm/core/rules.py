"""Luật kiểm tra theo watch.toml (plan mục 3.3).

Mỗi mẫu đưa vào gồm giá trị theo từng biểu thức, thời gian trên chip (t_target_ms,
có thể None) và thời gian máy tính (t_host_ms). Luật thời gian tính theo chip, trừ khi
đặt trên chính biến timebase hoặc timebase gần như đứng yên.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..project import Rule

VALUE_KINDS = ("range", "equals", "not_equals", "bits_clear", "bits_set", "expr")


def default_consecutive(rule: Rule) -> int:
    """Luật `expr` đọc nhiều biến không nguyên tử nên mặc định cần sai 3 mẫu liên tiếp."""
    if rule.consecutive is not None:
        return rule.consecutive
    return 3 if rule.kind == "expr" else 1


def holds(rule: Rule, value: Any) -> bool | None:
    """Điều kiện của luật một-mẫu: True = đạt, False = sai, None = không đánh giá được."""
    if not isinstance(value, (int, float)):
        return None
    if rule.kind == "range":
        return rule.min <= value <= rule.max
    if rule.kind == "equals":
        return value == rule.value
    if rule.kind == "not_equals":
        return value != rule.value
    if rule.kind == "bits_clear":
        return int(value) & rule.mask == 0
    if rule.kind == "bits_set":
        return int(value) & rule.mask == rule.mask
    if rule.kind == "expr":
        return bool(value)
    return None


def describe(rule: Rule) -> str:
    if rule.kind == "range":
        return f"phải trong [{rule.min:g}, {rule.max:g}]"
    if rule.kind == "equals":
        return f"phải bằng {rule.value}"
    if rule.kind == "not_equals":
        return f"phải khác {rule.value}"
    if rule.kind == "bits_clear":
        return f"bit mask 0x{rule.mask:X} phải bằng 0"
    if rule.kind == "bits_set":
        return f"bit mask 0x{rule.mask:X} phải bằng 1"
    if rule.kind == "must_change":
        return f"phải đổi trong {rule.within_ms:g} ms"
    if rule.kind == "must_not_change":
        return "không được đổi"
    if rule.kind == "max_rate":
        return f"đổi tối đa {rule.per_s:g}/s"
    return "biểu thức phải đúng"


@dataclass
class _State:
    failures: int = 0
    reported: bool = False
    first_value: Any = None
    last_value: Any = None
    has_value: bool = False
    since_target: float | None = None
    since_host: float = 0.0
    last_target: float | None = None
    last_host: float = 0.0


class RuleEngine:
    def __init__(self, rules: list[Rule], timebase: str = ""):
        self.rules = list(rules)
        self.timebase = timebase.strip()
        self._states = {rule.id: _State() for rule in self.rules}

    def pause(self) -> None:
        """Chip đang dừng: xoá mốc thời gian để thời gian halt không bị tính."""
        for state in self._states.values():
            state.has_value = False        # giá trị đầu của must_not_change vẫn được giữ
            state.failures = 0
            state.reported = False

    def instant(self, values: dict[str, Any]) -> list[dict]:
        """Đánh giá tức thời cho snapshot. Luật cần nhiều mẫu được đánh dấu confirmed=false."""
        out = []
        for rule in self.rules:
            if rule.kind not in VALUE_KINDS or rule.expr not in values:
                continue
            if holds(rule, values[rule.expr]) is False:
                item = self._violation(rule, values[rule.expr])
                item["confirmed"] = default_consecutive(rule) <= 1
                if not item["confirmed"]:
                    item["note"] = (f"Cần sai {default_consecutive(rule)} mẫu liên tiếp mới "
                                    "kết luận: dùng watch.")
                out.append(item)
        return out

    def feed(self, values: dict[str, Any], t_host_ms: float,
             t_target_ms: float | None = None) -> list[dict]:
        """Nạp một mẫu, trả các vi phạm MỚI (mỗi đợt sai chỉ báo một lần)."""
        out = []
        for rule in self.rules:
            if rule.expr not in values or values[rule.expr] is None:
                continue
            value = values[rule.expr]
            state = self._states[rule.id]
            if rule.kind in VALUE_KINDS:
                found = self._value_rule(rule, state, value)
            elif rule.kind == "must_change":
                found = self._must_change(rule, state, value, t_host_ms, t_target_ms)
            elif rule.kind == "must_not_change":
                found = self._must_not_change(rule, state, value)
            else:
                found = self._max_rate(rule, state, value, t_host_ms, t_target_ms)
            if found is not None:
                found["t_host_ms"] = round(t_host_ms, 1)
                if t_target_ms is not None:
                    found["t_target_ms"] = round(t_target_ms, 1)
                out.append(found)
        return out

    @staticmethod
    def _violation(rule: Rule, value: Any, detail: str = "") -> dict:
        item = {"rule": rule.id, "expr": rule.expr, "value": value,
                "severity": rule.severity, "expected": describe(rule)}
        if rule.hint:
            item["hint"] = rule.hint
        if detail:
            item["detail"] = detail
        return item

    def _streak(self, rule: Rule, state: _State, failed: bool, value: Any,
                detail: str = "") -> dict | None:
        if not failed:
            state.failures = 0
            state.reported = False
            return None
        state.failures += 1
        if state.failures >= default_consecutive(rule) and not state.reported:
            state.reported = True
            return self._violation(rule, value, detail)
        return None

    def _value_rule(self, rule, state, value):
        result = holds(rule, value)
        if result is None:
            return None
        return self._streak(rule, state, not result, value)

    def _must_change(self, rule, state, value, t_host, t_target):
        use_target = rule.expr != self.timebase and t_target is not None
        if not state.has_value or value != state.last_value:
            state.has_value, state.last_value = True, value
            state.since_host = t_host
            state.since_target = t_target
            state.reported = False
            return None
        if state.reported:
            return None
        host_elapsed = t_host - state.since_host
        detail = ""
        if use_target and state.since_target is not None:
            elapsed = t_target - state.since_target
            if elapsed < rule.within_ms / 2 and host_elapsed > 2 * rule.within_ms:
                # Timebase gần như đứng (vd kẹt trong ISR ưu tiên cao hơn SysTick).
                elapsed = host_elapsed
                detail = f"timebase cũng gần như đứng; tính theo giờ máy tính {elapsed:.0f} ms"
        else:
            elapsed = host_elapsed
        if elapsed > rule.within_ms:
            state.reported = True
            return self._violation(rule, value, detail or f"đứng yên {elapsed:.0f} ms")
        return None

    def _must_not_change(self, rule, state, value):
        if not state.has_value:
            if state.first_value is None:
                state.first_value = value
            state.has_value = True
        changed = value != state.first_value
        return self._streak(rule, state, changed, value,
                            f"giá trị đầu {state.first_value}" if changed else "")

    def _max_rate(self, rule, state, value, t_host, t_target):
        if not isinstance(value, (int, float)):
            return None
        use_target = rule.expr != self.timebase and t_target is not None
        previous, had = state.last_value, state.has_value
        previous_target, previous_host = state.last_target, state.last_host
        state.has_value, state.last_value = True, value
        state.last_target, state.last_host = t_target, t_host
        if not had:
            return None
        if use_target and previous_target is not None and t_target > previous_target:
            seconds = (t_target - previous_target) / 1000
        else:
            seconds = (t_host - previous_host) / 1000
        if seconds <= 0:
            return None
        rate = abs(value - previous) / seconds
        return self._streak(rule, state, rate > rule.per_s, value, f"tốc độ {rate:.1f}/s")
