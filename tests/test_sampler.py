"""Lấy mẫu, thống kê, recorder; gồm case 8, 10, 11 của fault lab mô phỏng trên chip giả."""

import time

from kdm.backends.base import TargetState
from kdm.backends.fake import FakeBackend
from kdm.core.recorder import Recorder
from kdm.core.rules import RuleEngine
from kdm.core.sampler import Sampler, run_watch, statistics
from kdm.errors import ErrorCode, KdmError
from kdm.project import Rule
from kdm.safe_expr import parse

from conftest import FakeClock, target_spec


def make(exprs, clock=None, timebase="uwTick"):
    clock = clock or FakeClock()
    backend = FakeBackend(target_spec(), clock)
    sampler = Sampler(backend, [(e, parse(e)) for e in exprs],
                      parse(timebase) if timebase else None, 1000, clock=clock)
    return backend, sampler, clock


def run_chip(backend, clock, stalled=lambda t: False):
    """Mỗi lần ngủ: uwTick chạy theo thời gian; g_loop_cnt tăng trừ khi bị chặn."""
    start = clock()

    def advance(seconds):
        if backend.state != TargetState.RUNNING:
            return
        elapsed = clock() - start
        backend.set_value("uwTick", 1000 + int(elapsed * 1000))
        if not stalled(elapsed):
            backend.set_value("g_loop_cnt", int(elapsed * 1000) + 6)

    clock.on_sleep.append(advance)


def test_adjacent_variables_read_in_one_block():
    backend, sampler, _ = make(["rx_head", "rx_tail", "rx_overflow_cnt"])
    backend.read_log.clear()
    sample = sampler.take()
    assert sample.values == {"rx_head": 10, "rx_tail": 8, "rx_overflow_cnt": 0}
    # biến và timebase (uwTick) cùng nằm trong 1 KB: gộp thành MỘT lần đọc (30 ms mỗi lời gọi UVSC)
    assert backend.read_log == [(0x20000024, 0x44 + 4 - 0x24)]
    assert sample.t_target_ms == 1000 and sample.atomic is False


def test_dynamic_and_struct_expressions_use_eval():
    backend, sampler, _ = make(["*g_ptr", "g_motor", "huart1.Instance->SR", "g_float"])
    sample = sampler.take()
    assert sample.values["*g_ptr"] == 5
    assert sample.values["g_motor"]["duty"] == 500
    assert sample.values["g_float"] == 1.5
    backend.set_value("g_ptr", 0x20000044)               # con trỏ đổi đích
    assert sampler.take().values["*g_ptr"] == 1000


def test_atomic_only_for_single_word_or_halted():
    _, sampler, _ = make(["g_loop_cnt"])
    assert sampler.take().atomic is True
    backend, sampler, _ = make(["rx_head", "rx_tail"])
    backend.state = TargetState.HALTED
    assert sampler.take().atomic is True


def test_tick_wraps_and_reset():
    backend, sampler, _ = make(["g_loop_cnt"])
    backend.set_value("uwTick", 0xFFFFFFF0)
    first = sampler.take().t_target_ms
    backend.set_value("uwTick", 0x10)
    assert sampler.take().t_target_ms - first == 32
    backend.set_value("uwTick", 0x5)                     # lùi: chip reset
    assert sampler.take().t_target_ms - first == 32


def test_missing_timebase_reported():
    _, sampler, _ = make(["g_loop_cnt"], timebase="khong_co")
    assert sampler.timebase_error and sampler.take().t_target_ms is None


def test_watch_statistics_and_case8_stuck_loop():
    backend, sampler, clock = make(["g_loop_cnt", "uwTick"])
    run_chip(backend, clock, stalled=lambda t: t > 0.5)
    rules = [Rule(id="alive", expr="g_loop_cnt", kind="must_change", within_ms=200)]
    result = run_watch(sampler, 50, 2000, RuleEngine(rules, "uwTick"), sleep=clock.sleep,
                       clock=clock)
    assert len(result.samples) == 41
    stats = statistics(result.samples, ["g_loop_cnt", "uwTick"], "uwTick")
    assert stats["g_loop_cnt"]["longest_unchanged_target_ms"] >= 1400
    assert "longest_unchanged_target_ms" not in stats["uwTick"]
    assert [v["rule"] for v in result.violations] == ["alive"]
    # phát hiện trong vòng 1 giây kể từ khi treo (mốc "Xong khi" của Phase 5)
    assert result.violations[0]["t_host_ms"] <= 500 + 1000


def test_watch_until():
    backend, sampler, clock = make(["g_loop_cnt"])
    run_chip(backend, clock)
    result = run_watch(sampler, 100, 5000, until=parse("g_loop_cnt > 400"), sleep=clock.sleep,
                       clock=clock)
    assert result.until_hit.values["g_loop_cnt"] > 400
    assert len(result.samples) < 8


def test_watch_halted_samples_are_flagged_and_excluded():
    backend, sampler, clock = make(["g_loop_cnt"])
    run_chip(backend, clock)

    def user_halts(_):
        halted = 0.3 < clock() - 100.0 < 1.3
        backend.state = TargetState.HALTED if halted else TargetState.RUNNING

    clock.on_sleep.insert(0, user_halts)
    engine = RuleEngine([Rule(id="alive", expr="g_loop_cnt", kind="must_change",
                              within_ms=200)], "uwTick")
    result = run_watch(sampler, 100, 2000, engine, sleep=clock.sleep, clock=clock)
    assert any(s.state == "halted" for s in result.samples)
    assert result.violations == []
    assert statistics(result.samples, ["g_loop_cnt"])["g_loop_cnt"][
        "longest_unchanged_host_ms"] == 0


def test_watch_stops_cleanly_when_debug_session_ends():
    backend, sampler, clock = make(["g_loop_cnt"])

    def close(_):
        if clock() - 100.0 > 0.3:
            backend.state = TargetState.NOT_DEBUGGING

    clock.on_sleep.append(close)
    result = run_watch(sampler, 100, 2000, sleep=clock.sleep, clock=clock)
    assert result.stopped_early.startswith("NOT_DEBUGGING") and result.samples


def drive(recorder, clock, seconds, period):
    for _ in range(int(seconds / period)):
        clock.sleep(period)
        recorder.tick()


def make_recorder(exprs, rules, rate=20, window=5, timebase="uwTick", rule_exprs=None):
    clock = FakeClock()
    backend = FakeBackend(target_spec(), clock)

    def sampler():
        return Sampler(backend, [(e, parse(e)) for e in exprs], parse(timebase), 1000,
                       clock=clock)

    recorder = Recorder(sampler, "core", exprs, rate, window,
                        RuleEngine(rules, timebase), rule_exprs, clock=clock)
    return backend, recorder, clock


def test_case10_recorder_keeps_history_before_stall():
    rules = [Rule(id="alive", expr="g_loop_cnt", kind="must_change", within_ms=200)]
    backend, recorder, clock = make_recorder(["uwTick", "g_loop_cnt"], rules)
    run_chip(backend, clock, stalled=lambda t: 3.0 < t < 3.35)
    drive(recorder, clock, 4.0, 0.05)
    assert [v["rule"] for v in recorder.violations] == ["alive"]
    samples = recorder.snapshot()
    stats = statistics(samples, ["g_loop_cnt"])
    assert 250 <= stats["g_loop_cnt"]["longest_unchanged_target_ms"] <= 350
    assert samples[0].t_host_ms < 1000            # có lịch sử trước sự kiện


def test_recorder_ring_buffer_is_bounded():
    backend, recorder, clock = make_recorder(["g_loop_cnt"], [], rate=10, window=2)
    drive(recorder, clock, 10, 0.1)
    assert len(recorder.snapshot()) == 20 and recorder.total >= 99


def test_case11_torn_reads_do_not_raise_false_alarm():
    rules = [Rule(id="rx", expr="((rx_head - rx_tail) & 0x1FF) <= 256", kind="expr")]
    extra = [(rules[0].expr, parse(rules[0].expr))]
    backend, recorder, clock = make_recorder(["rx_head", "rx_tail"], rules, rule_exprs=extra)
    count = {"n": 0}

    def torn(_):
        count["n"] += 1
        bad = count["n"] % 5 in (0, 1)            # tối đa 2 mẫu xấu liên tiếp
        backend.set_value("rx_head", 400 if bad else 20)
        backend.set_value("rx_tail", 10)

    clock.on_sleep.append(torn)
    drive(recorder, clock, 10, 0.05)
    assert not recorder.violations
    clock.on_sleep.clear()
    backend.set_value("rx_head", 400)
    drive(recorder, clock, 0.5, 0.05)
    assert [v["rule"] for v in recorder.violations] == ["rx"]


def test_recorder_pauses_and_recovers():
    backend, recorder, clock = make_recorder(["g_loop_cnt"], [])
    drive(recorder, clock, 0.2, 0.05)
    backend.state = TargetState.HALTED
    before = recorder.total
    drive(recorder, clock, 0.2, 0.05)
    assert recorder.total == before and recorder.state.startswith("paused")
    backend.state = TargetState.NOT_DEBUGGING
    backend.fail = None
    drive(recorder, clock, 0.2, 0.05)
    assert recorder.state == "waiting" and "NOT_DEBUGGING" in recorder.last_error
    backend.state = TargetState.RUNNING
    drive(recorder, clock, 0.2, 0.05)
    assert recorder.state == "recording" and recorder.total > before


def test_recorder_thread_starts_and_stops():
    backend = FakeBackend(target_spec())
    recorder = Recorder(lambda: Sampler(backend, [("g_loop_cnt", parse("g_loop_cnt"))], None),
                        "core", ["g_loop_cnt"], 50, 1)
    recorder.start()
    deadline = time.monotonic() + 3
    while recorder.total < 3 and time.monotonic() < deadline:
        time.sleep(0.02)
    recorder.stop()
    assert recorder.total >= 3 and not recorder.running and recorder.state == "stopped"


def test_recorder_start_surfaces_errors():
    def broken():
        raise KdmError(ErrorCode.SYMBOL_NOT_FOUND, "x")

    recorder = Recorder(broken, "core", ["x"], 5, 1)
    try:
        recorder.start()
    except KdmError:
        pass
    else:
        raise AssertionError("phải ném lỗi")
    assert not recorder.running


def test_grouping_merges_within_a_kilobyte_but_never_beyond():
    from kdm.core.ctype import Scalar
    from kdm.core.sampler import MAX_BLOCK, _Item
    _, sampler, _ = make([], timebase=None)
    word = Scalar("uint", 4)

    def item(address):
        return _Item(f"v{address:x}", parse("g_loop_cnt"), address, word)

    sampler.items = [item(0x20000000), item(0x20000200), item(0x20000600), item(0x20000A00)]
    assert [(a, b) for a, b, _ in sampler._group()] == [
        (0x20000000, 0x20000204), (0x20000600, 0x20000604), (0x20000A00, 0x20000A04)]
    sampler.items = [item(0x20000000), item(0x200001F0), item(0x200003E0), item(0x200005D0)]
    groups = [(a, b) for a, b, _ in sampler._group()]
    assert groups == [(0x20000000, 0x200003E4), (0x200005D0, 0x200005D4)]
    assert all(b - a <= MAX_BLOCK for a, b in groups)


def test_typedef_and_enum_variables_join_the_block_read():
    """Tên kiểu lạ (typedef/enum) không được làm sampler đọc riêng 30 ms/lần."""
    from kdm.core.ctype import Scalar
    backend, _, _ = make(["rx_head"])
    backend.scalar_info = lambda node: Scalar("uint", 2)
    real_eval = backend.eval_expression

    def typedef_eval(expr):
        value = real_eval(expr)
        value.type = "rx_state_t"                    # scalar() không nhận ra
        return value
    backend.eval_expression = typedef_eval
    sampler = Sampler(backend, [("rx_head", parse("rx_head")), ("rx_tail", parse("rx_tail"))],
                      None)
    assert len(sampler.groups) == 1 and len(sampler.groups[0][2]) == 2
    backend.read_log.clear()
    sample = sampler.take()
    assert sample.values["rx_head"] == 10
    assert len([entry for entry in backend.read_log if entry[1] > 2]) == 1


def test_timebase_stall_is_measured_only_while_running():
    from kdm.core.sampler import Sample, timebase_stall

    def at(host, target, state="running"):
        return Sample(host, target, state, {})
    flowing = [at(i * 50, i * 50) for i in range(10)]
    assert timebase_stall(flowing) == 0
    stuck = [at(0, 100), at(50, 150), at(100, 150), at(150, 150), at(600, 150), at(650, 200)]
    assert timebase_stall(stuck) == 550                           # từ mẫu 50 đến 600
    halted = [at(0, 100), at(50, 100, "halted"), at(900, 100, "halted"), at(950, 100)]
    assert timebase_stall(halted) == 0                            # dừng chủ ý không phải treo
    assert timebase_stall([at(0, None), at(900, None)]) == 0      # không có timebase


def test_case8_run_reports_stalled_timebase_in_watch_samples():
    backend, sampler, clock = make(["g_loop_cnt"])
    run_chip(backend, clock, stalled=lambda t: t > 0.5)

    def freeze(seconds):
        if clock() - clock_start > 0.5:
            backend.set_value("uwTick", 1000 + 500)               # ISR chiếm CPU: tick cũng đứng
    clock_start = clock()
    clock.on_sleep.append(freeze)
    from kdm.core.sampler import run_watch, timebase_stall
    outcome = run_watch(sampler, 50, 2000, sleep=clock.sleep, clock=clock)
    assert timebase_stall(outcome.samples) >= 1400
