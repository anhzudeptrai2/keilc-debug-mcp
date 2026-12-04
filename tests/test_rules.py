import pytest

from kdm.core.rules import RuleEngine, default_consecutive
from kdm.project import Rule


def rule(**fields):
    fields.setdefault("id", "r")
    fields.setdefault("expr", "x")
    return Rule(**fields)


def feed(engine, values, step_ms=100, target=True, expr="x"):
    out = []
    for index, value in enumerate(values):
        now = index * step_ms
        out += engine.feed({expr: value}, now, now if target else None)
    return out


@pytest.mark.parametrize("fields,good,bad", [
    (dict(kind="range", min=0, max=10), 10, 11),
    (dict(kind="equals", value=0), 0, 1),
    (dict(kind="not_equals", value=0), 1, 0),
    (dict(kind="bits_clear", mask=0x6), 0x9, 0x2),
    (dict(kind="bits_set", mask=0x6), 0x7, 0x2),
])
def test_value_rules(fields, good, bad):
    engine = RuleEngine([rule(**fields)])
    found = feed(engine, [good, bad, bad, good, bad])
    assert [v["value"] for v in found] == [bad, bad]    # một lần cho mỗi đợt sai
    assert RuleEngine([rule(**fields)]).instant({"x": good}) == []
    assert RuleEngine([rule(**fields)]).instant({"x": bad})[0]["confirmed"]


def test_expr_rule_needs_three_consecutive():
    r = rule(kind="expr", expr="a < b")
    assert default_consecutive(r) == 3
    engine = RuleEngine([r])
    assert feed(engine, [0, 0, 1, 0, 0, 1], expr="a < b") == []
    assert len(feed(engine, [0, 0, 0, 0], expr="a < b")) == 1
    instant = engine.instant({"a < b": 0})[0]
    assert instant["confirmed"] is False and "watch" in instant["note"]


def test_must_change():
    r = rule(kind="must_change", within_ms=200)
    assert feed(RuleEngine([r]), [1, 2, 3, 4, 5]) == []
    found = feed(RuleEngine([r]), [1, 1, 1, 1, 1, 1])
    assert len(found) == 1 and found[0]["t_host_ms"] == 300


def test_must_change_on_timebase_uses_host_time():
    r = rule(kind="must_change", within_ms=200)
    engine = RuleEngine([r], timebase="x")
    found = []
    for index in range(6):
        found += engine.feed({"x": 7}, index * 100, 7)     # tick đứng yên
    assert len(found) == 1


def test_must_change_when_timebase_stalls_too():
    r = rule(kind="must_change", within_ms=200)
    engine = RuleEngine([r], timebase="uwTick")
    found = []
    for index in range(8):
        found += engine.feed({"x": 7}, index * 100, 1000)  # cả timebase cũng đứng
    assert len(found) == 1 and "timebase" in found[0]["detail"]


def test_must_change_ignores_slow_host():
    """Máy tính chậm nhưng chip mới chạy 10 ms: không được báo."""
    r = rule(kind="must_change", within_ms=200)
    engine = RuleEngine([r], timebase="uwTick")
    assert engine.feed({"x": 1}, 0, 0) == []
    assert engine.feed({"x": 1}, 300, 150) == []


def test_pause_resets_timers_but_keeps_canary():
    engine = RuleEngine([rule(kind="must_change", within_ms=200),
                         rule(id="c", expr="c", kind="must_not_change")])
    engine.feed({"x": 1, "c": 5}, 0, 0)
    engine.pause()
    assert engine.feed({"x": 1, "c": 5}, 10000, 10000) == []
    engine.pause()
    found = engine.feed({"x": 2, "c": 6}, 10100, 10100)
    assert [v["rule"] for v in found] == ["c"]


def test_max_rate():
    r = rule(kind="max_rate", per_s=50)
    assert feed(RuleEngine([r]), [0, 4, 8]) == []           # 40/s
    assert len(feed(RuleEngine([r]), [0, 10, 20])) == 1     # 100/s


def test_missing_and_non_numeric_values_ignored():
    engine = RuleEngine([rule(kind="range", min=0, max=1)])
    assert engine.feed({"x": None}, 0) == []
    assert engine.feed({}, 1) == []
    assert engine.feed({"x": {"a": 1}}, 2) == []
