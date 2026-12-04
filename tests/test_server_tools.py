"""Gọi tool qua service với backend giả: format, mã lỗi, cảnh báo, an toàn."""

import json
from pathlib import Path

import pytest

from kdm.backends.base import Breakpoint, TargetState
from kdm.service import ALL_TOOLS, KdmService

from conftest import error_code, make_project, target_spec, warning_codes

DR = 0x40013804
CONTROL = dict(level="control", extra_safety='halt_warning = "PWM motor van xuat"')
WRITE = dict(level="write", extra_safety='write_regions = ["0x20000000-0x20000FFF"]')
REASON = "kiểm tra theo yêu cầu"


def touched(backend, address) -> bool:
    return any(a <= address < a + n for a, n in backend.read_log)


def set_fault(backend, cfsr=(1 << 9) | (1 << 15), hfsr=1 << 30):
    backend.poke(0xE000ED28, cfsr.to_bytes(4, "little"))
    backend.poke(0xE000ED2C, hfsr.to_bytes(4, "little"))


def halt_state(backend):
    backend.state = TargetState.HALTED
    backend.registers = {"PC": 0x080001C2, "LR": 0x080001C3, "xPSR": 0x01000000,
                         "MSP": 0x20000400, "SP": 0x20000400, "R0": 7, "BASEPRI": 0}


# ------------------------------------------------------------ kdm_status

def test_status(rig):
    result = rig.call("kdm_status")
    assert result["connected"] is True and result["state"] == "running"
    assert result["firmware_match"] is True
    assert result["chip_profile"] == "stm32f1" and result["core"] == "m3"
    assert result["optimization"]["level"] == "-O0"
    assert "control" in result["disabled_levels"]
    assert result["uvision_project"]["target"] == "Debug"
    assert {"LOW_POWER_DEBUG_OFF"} <= warning_codes(result)
    assert "PROJECT_MISMATCH" not in warning_codes(result)


def test_status_firmware_mismatch(rig):
    rig.backend.poke(0x08000004, bytes(4))
    result = rig.call("kdm_status")
    assert result["firmware_match"] is False
    assert "FIRMWARE_MISMATCH" in warning_codes(result)
    assert "FIRMWARE_MISMATCH" in warning_codes(rig.call("read_vars", exprs=["g_loop_cnt"]))


def test_status_project_mismatch(rig_factory):
    spec = target_spec()
    spec["project"] = {"uvprojx": "C:/khac/other.uvprojx", "target": "Debug"}
    rig = rig_factory(spec=spec)
    assert "PROJECT_MISMATCH" in warning_codes(rig.call("kdm_status"))


def test_status_fault_and_watchdog(rig):
    set_fault(rig.backend)
    rig.backend.poke(0x40021024, (2).to_bytes(4, "little"))      # LSIRDY
    result = rig.call("kdm_status")
    assert result["state"] == "fault" and result["core_state"] == "running"
    assert "PRECISERR" in result["fault_flags"]
    assert "WATCHDOG_ACTIVE" in warning_codes(result)


def test_status_not_debugging(rig):
    rig.backend.state = TargetState.NOT_DEBUGGING
    result = rig.call("kdm_status")
    assert result["state"] == "not_debugging" and "Ctrl" not in result.get("pc", "")
    assert error_code(rig.call("read_vars", exprs=["g_loop_cnt"])) == "NOT_DEBUGGING"


def test_uvsc_backend_reports_missing_keil(tmp_path):
    from kdm.backends.uvsc import UvscBackend
    root = make_project(tmp_path)
    missing = tmp_path / "khong-co-keil"           # không đụng tới Keil thật của máy đang chạy test
    service = KdmService(cwd=root, env={},
                         backend_factory=lambda p: UvscBackend(keil_dir=str(missing)))
    status = service.call("kdm_status", {})
    assert status["connected"] is False
    assert status["connect_error"]["code"] == "NOT_CONNECTED"
    assert "Keil" in status["connect_error"]["message"]
    assert error_code(service.call("read_vars", {"exprs": ["x"]})) == "NOT_CONNECTED"
    service.close()


def test_no_project(tmp_path):
    service = KdmService(cwd=tmp_path, env={})
    assert error_code(service.call("kdm_status", {})) == "CONFIG_ERROR"
    assert len(service.enabled_tools()) == 16


def test_project_dir_argument(tmp_path):
    root = make_project(tmp_path / "p")
    empty = tmp_path / "empty"
    empty.mkdir()
    service = KdmService(cwd=empty, env={},
                         backend_factory=lambda p: __import__("kdm").backends.fake.FakeBackend(
                             target_spec(root)))
    result = service.call("kdm_status", {"project_dir": str(root)})
    assert result["connected"] and result["project"] == "demo"
    service.close()


def test_bad_arguments(rig):
    assert error_code(rig.call("read_vars")) == "INVALID_ARGUMENT"
    assert error_code(rig.call("read_vars", exprs=["x"], thua=1)) == "INVALID_ARGUMENT"
    assert error_code(rig.call("khong_co")) == "INVALID_ARGUMENT"


# ------------------------------------------------------------ đọc

def test_read_vars_types(rig):
    result = rig.call("read_vars", exprs=["g_motor", "g_float", "g_ptr", "g_motor.err"])
    values = result["values"]
    assert values["g_motor"]["value"] == {"duty": 500, "rpm": 1200, "state": 2, "err": -3}
    assert values["g_motor"]["addr"] == "0x20000100" and values["g_motor"]["size"] == 8
    assert values["g_float"]["value"] == 1.5
    assert values["g_ptr"]["value"] == "0x20000004"
    assert values["g_motor.err"]["type"] == "int16_t"
    assert "NON_ATOMIC" in warning_codes(result)
    hex_result = rig.call("read_vars", exprs=["g_motor.err"], fmt="hex")
    assert hex_result["values"]["g_motor.err"]["value"] == "0xFFFD"
    binary = rig.call("read_vars", exprs=["g_motor.state"], fmt="bin")
    assert binary["values"]["g_motor.state"]["value"] == "0b00000010"


def test_single_aligned_word_is_atomic(rig):
    result = rig.call("read_vars", exprs=["g_loop_cnt"])
    assert result["values"]["g_loop_cnt"]["atomic"] is True
    assert "NON_ATOMIC" not in warning_codes(result)


def test_large_array_is_summarised(rig):
    result = rig.call("read_vars", exprs=["g_buf"])
    value = result["values"]["g_buf"]["value"]
    assert value["length"] == 1024 and "TRUNCATED" in warning_codes(result)


def test_optimized_out(rig):
    result = rig.call("read_vars", exprs=["opt_var"])
    assert result["values"]["opt_var"]["optimized_out"] is True
    assert "OPTIMIZED_OUT" in warning_codes(result)


def test_read_errors(rig):
    assert error_code(rig.call("read_vars", exprs=["nope"])) == "SYMBOL_NOT_FOUND"
    assert error_code(rig.call("read_vars", exprs=["g_loop_cnt = 1"])) == "UNSAFE_EXPR"
    assert error_code(rig.call("read_vars", exprs=["g_loop_cnt++"])) == "UNSAFE_EXPR"
    mixed = rig.call("read_vars", exprs=["g_loop_cnt", "nope"])
    assert mixed["values"]["nope"]["error"]["code"] == "SYMBOL_NOT_FOUND"
    assert rig.backend.write_log == []


@pytest.mark.parametrize("expr", [
    "huart1.Instance->DR", "*huart1.Instance", "huart1.Instance[0]",
    "*(uint32_t *)0x40013804", "((USART_TypeDef *)0x40013800)->DR",
    "*(uint32_t *)0x40013804 + 1", "g_motor.duty + huart1.Instance->DR",
])
def test_expression_cannot_reach_data_register(rig, expr):
    result = rig.call("read_vars", exprs=[expr])
    assert error_code(result) == "READ_SIDE_EFFECT", result
    assert not touched(rig.backend, DR)


@pytest.mark.parametrize("expr", [
    "huart1.Instance->SR", "&huart1.Instance->DR", "huart1.Instance", "sizeof(*huart1.Instance)"])
def test_harmless_peripheral_expressions(rig, expr):
    result = rig.call("read_vars", exprs=[expr])
    assert "error" not in result, result
    assert not touched(rig.backend, DR)


def test_read_memory(rig):
    result = rig.call("read_memory", addr="0x20000024", length=8, width=16)
    assert result["dump"] == ["0x20000024: 000A 0008 0000 0000"]
    assert error_code(rig.call("read_memory", addr="0x20000001", length=4)) == \
        "INVALID_ARGUMENT"
    assert error_code(rig.call("read_memory", addr="0x20000000", length=5000)) == \
        "INVALID_ARGUMENT"
    assert error_code(rig.call("read_memory", addr="zz", length=4)) == "INVALID_ARGUMENT"
    blocked = rig.call("read_memory", addr="0x40013800", length=16)
    assert error_code(blocked) == "READ_SIDE_EFFECT" and not touched(rig.backend, DR)
    assert error_code(rig.call("read_memory", addr="0x90000000", length=4)) == "BACKEND_ERROR"


def test_read_memory_large_is_truncated(rig):
    result = rig.call("read_memory", addr="0x20000000", length=4096)
    assert "TRUNCATED" in warning_codes(result)
    assert len(json.dumps(result, ensure_ascii=False).encode()) < 8192 + 1024


def test_read_registers(rig):
    assert error_code(rig.call("read_registers")) == "TARGET_RUNNING"
    set_fault(rig.backend)
    result = rig.call("read_registers", set="fault")
    assert result["fault"]["CFSR"] == "0x00008200"
    assert {b["name"] for b in result["fault_bits"]} == {"PRECISERR", "FORCED"}
    halt_state(rig.backend)
    result = rig.call("read_registers", set="all")
    assert result["core"]["R0"] == "0x00000007" and result["core"]["PC"] == "0x080001C2"


def test_read_periph(rig):
    rig.backend.poke(0x40000000, (1).to_bytes(2, "little"))
    result = rig.call("read_periph", names=["TIM2.CR1"])
    entry = result["registers"]["TIM2.CR1"]
    assert entry["raw"] == "0x0001" and entry["clock_enabled"] is True
    assert entry["fields"][0]["meaning"] == "Enabled"
    assert "PERIPH_CLOCK_OFF" not in warning_codes(result)


def test_read_periph_data_register_blocked(rig_factory):
    rig = rig_factory()
    assert error_code(rig.call("read_periph", names=["USART1.DR"])) == "READ_SIDE_EFFECT"
    whole = rig.call("read_periph", names=["USART1"])
    assert "USART1.SR" in whole["registers"] and "USART1.DR" not in whole["registers"]
    assert whole["blocked"][0]["register"] == "USART1.DR"
    assert not touched(rig.backend, DR)
    denied = rig.call("read_periph", names=["USART1.DR"], force=True, reason=REASON)
    assert error_code(denied) == "PERMISSION_DENIED" and not touched(rig.backend, DR)


def test_read_periph_force_needs_reason_and_level(rig_factory):
    rig = rig_factory(level="control")
    assert error_code(rig.call("read_periph", names=["USART1.DR"], force=True)) == \
        "INVALID_ARGUMENT"
    result = rig.call("read_periph", names=["USART1.DR"], force=True, reason=REASON)
    assert result["registers"]["USART1.DR"]["raw"] == "0x0000005A"


def test_read_periph_clock_off_and_write_only(rig):
    result = rig.call("read_periph", names=["TIM3.ARR"])
    assert "PERIPH_CLOCK_OFF" in warning_codes(result)
    assert result["registers"]["TIM3.ARR"]["clock_enabled"] is False
    assert "TIM2.EGR (chỉ ghi)" in rig.call("read_periph", names=["TIM2"])["skipped"]


def test_lookup(rig):
    result = rig.call("lookup", symbol="g_loop_cnt")["symbols"][0]
    assert result["addr"] == "0x20000004" and result["type"] == "uint32_t"
    assert result["section"] == "RW_IRAM1"
    matches = rig.call("lookup", pattern="rx_", kind="var")["matches"]
    assert {"rx_head", "rx_tail"} <= {m["name"] for m in matches}
    assert rig.call("lookup", addr="0x080001C2")["function"] == "fault_lab_run"
    assert rig.call("lookup", file_line="fault_lab.c:150")["addr"] == "0x080001C2"
    assert error_code(rig.call("lookup")) == "INVALID_ARGUMENT"
    assert error_code(rig.call("lookup", symbol="a", pattern="b")) == "INVALID_ARGUMENT"
    assert error_code(rig.call("lookup", symbol="zzz")) == "SYMBOL_NOT_FOUND"


def test_session_log(rig):
    rig.call("read_vars", exprs=["g_loop_cnt"])
    events = rig.call("read_log", limit=100)["events"]
    kinds = [e["event"] for e in events]
    assert "session_start" in kinds and "tool_call" in kinds
    start = next(e for e in events if e["event"] == "session_start")
    assert start["device"] == "STM32F103C8" and start["axf"]["sha256"]
    assert start["firmware_match"] is True and "git" in start
    call = next(e for e in events if e.get("tool") == "read_vars")
    assert call["target"]["state"] == "running" and "t_target_ms" in call["target"]
    assert call["error"] is None and call["duration_ms"] >= 0
    only = rig.call("read_log", tool="read_vars")["events"]
    assert only and all(e["tool"] == "read_vars" for e in only)


def test_user_state_change_is_logged(rig):
    rig.call("read_vars", exprs=["g_loop_cnt"])
    rig.backend.state = TargetState.HALTED
    rig.call("read_vars", exprs=["g_loop_cnt"])
    events = rig.call("read_log", event="target_state_change")["events"]
    assert events[-1]["state"] == "halted"


def test_output_budget(rig_factory):
    rig = rig_factory(extra="[output]\nmax_bytes = 1024")
    result = rig.call("read_periph", names=["TIM2", "TIM3"])
    assert "TRUNCATED" in warning_codes(result)
    assert len(json.dumps(result, ensure_ascii=False).encode()) < 1024 + 1500


# ------------------------------------------------------------ quyền

def test_enabled_tools_by_level(rig_factory):
    assert len(rig_factory().service.enabled_tools()) == 16
    assert len(rig_factory(level="control").service.enabled_tools()) == 22
    assert len(rig_factory(level="write").service.enabled_tools()) == 26
    full = rig_factory(level="write", extra_safety="allow_build = true")
    assert set(full.service.enabled_tools()) == set(ALL_TOOLS) and len(ALL_TOOLS) == 27
    only_build = rig_factory(extra_safety="allow_build = true").service.enabled_tools()
    assert "build" in only_build and "halt" not in only_build


@pytest.mark.parametrize("tool,arguments", [
    ("halt", {}), ("run", {}), ("step", {}), ("run_to", {"location": "main"}), ("reset", {}),
    ("breakpoint", {"action": "list"}), ("build", {}),
    ("write_var", {"expr": "g_loop_cnt", "value": 1}),
    ("test_step", {"writes": [{"expr": "g_loop_cnt", "value": 1}]}), ("estop", {}),
    ("write_memory", {"addr": "0x20000000", "bytes": "00"})])
def test_read_level_blocks_everything_else(rig, tool, arguments):
    rig.call("kdm_status")
    result = rig.call(tool, reason=REASON, **arguments)
    assert error_code(result) == "PERMISSION_DENIED", result
    assert rig.backend.state == TargetState.RUNNING and rig.backend.write_log == []


def test_control_level_cannot_write(rig_factory):
    rig = rig_factory(level="control")
    result = rig.call("write_var", expr="g_loop_cnt", value=1, reason=REASON)
    assert error_code(result) == "PERMISSION_DENIED" and rig.backend.write_log == []


def test_profile_reload_changes_level(rig):
    assert error_code(rig.call("halt", reason=REASON)) == "PERMISSION_DENIED"
    path = rig.root / ".kdm" / "profile.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('"read"', '"control"'),
                    encoding="utf-8")
    assert rig.call("halt", reason=REASON)["state"] == "halted"
    path.write_text("schema_version = 1\n", encoding="utf-8")
    assert error_code(rig.call("run", reason=REASON)) == "CONFIG_ERROR"
    assert rig.backend.state == TargetState.HALTED


# ------------------------------------------------------------ điều khiển

def test_control_flow(rig_factory):
    rig = rig_factory(**CONTROL)
    assert error_code(rig.call("halt")) == "INVALID_ARGUMENT"
    assert error_code(rig.call("step", reason=REASON)) == "TARGET_RUNNING"
    result = rig.call("halt", reason=REASON)
    assert result["state"] == "halted" and result["halt_warning"] == "PWM motor van xuat"
    rig.backend.registers["PC"] = 0x080001C0
    assert rig.call("step", reason=REASON)["function"] == "fault_lab_run"
    assert error_code(rig.call("step", count=0, reason=REASON)) == "INVALID_ARGUMENT"
    assert rig.call("run", reason=REASON)["state"] == "running"
    reached = rig.call("run_to", location="fault_lab_run", reason=REASON)
    assert reached["reached"] is True and reached["line"] == 150
    assert rig.call("run_to", location="fault_lab.c:150", reason=REASON)["reached"]
    log = rig.call("read_log", tool="halt")["events"]
    assert log[-1]["args"]["reason"] == REASON


def test_run_to_timeout_halts(rig_factory):
    spec = target_spec()
    spec["unreachable"] = ["0x08000100"]
    rig = rig_factory(spec=spec, level="control")
    result = rig.call("run_to", location="0x08000100", timeout_ms=10, reason=REASON)
    assert result["reached"] is False and result["state"] == "halted"


@pytest.mark.parametrize("location", [
    "main; LOAD x", "reset", "g_loop_cnt", "x.c:abc", "0x123456789", "a()", ""])
def test_location_is_validated(rig_factory, location):
    rig = rig_factory(level="control")
    result = rig.call("run_to", location=location, reason=REASON)
    assert error_code(result) in ("INVALID_ARGUMENT", "SYMBOL_NOT_FOUND"), result
    assert rig.backend.state == TargetState.RUNNING


def test_reset_saves_evidence_first(rig_factory):
    rig = rig_factory(level="control")
    set_fault(rig.backend)
    result = rig.call("reset", reason=REASON)
    report = Path(result["fault_before_reset"]["report_path"])
    assert report.is_file() and "PRECISERR" in report.read_text(encoding="utf-8")
    assert result["state"] == "halted" and result["firmware_match"] is True
    clean = rig.call("reset", halt_after=False, reason=REASON)
    assert "fault_before_reset" not in clean and clean["state"] == "running"


def test_breakpoints_only_clear_own(rig_factory):
    spec = target_spec()
    spec["breakpoints"] = [{"id": 0, "kind": "exec", "address": "0x08000100"}]
    rig = rig_factory(spec=spec, level="control")
    first = rig.call("breakpoint", action="set", location="fault_lab_run", reason=REASON)
    assert first["breakpoint"]["owner"] == "kdm"
    watch = rig.call("breakpoint", action="set", kind="write", expr="g_motor.duty",
                     condition="g_motor.duty > 10", count=2, reason=REASON)
    assert watch["breakpoint"]["addr"] == "0x20000100" and watch["comparators_free"] == 3
    listed = rig.call("breakpoint", action="list", reason=REASON)
    assert [b["owner"] for b in listed["breakpoints"]] == ["user", "kdm", "kdm"]
    refused = rig.call("breakpoint", action="clear", id=0, reason=REASON)
    assert error_code(refused) == "PERMISSION_DENIED"
    cleared = rig.call("breakpoint", action="clear", id="all", reason=REASON)
    assert cleared["cleared"] == [1, 2]
    assert [b.id for b in rig.backend.breakpoints] == [0]


def test_breakpoint_reused_id_is_treated_as_user(rig_factory):
    rig = rig_factory(level="control")
    mine = rig.call("breakpoint", action="set", location="fault_lab_run",
                    reason=REASON)["breakpoint"]["id"]
    # người dùng xoá trong Keil rồi đặt breakpoint khác trùng id
    rig.backend.breakpoints = [Breakpoint(mine, "exec", 0x08000200)]
    assert rig.call("breakpoint", action="clear", id="all", reason=REASON)["cleared"] == []
    assert len(rig.backend.breakpoints) == 1


def test_watchpoint_rules(rig_factory):
    rig = rig_factory(level="control")

    def attempt(**arguments):
        return rig.call("breakpoint", action="set", kind="write", reason=REASON, **arguments)

    assert error_code(attempt(expr="g_motor")) == "INVALID_ARGUMENT"       # 8 byte
    assert error_code(attempt(expr="g_loop_cnt + 1")) == "INVALID_ARGUMENT"
    assert error_code(attempt(expr="g_loop_cnt = 1")) == "UNSAFE_EXPR"
    assert error_code(attempt()) == "INVALID_ARGUMENT"
    assert error_code(attempt(location="0x20000002")) == "INVALID_ARGUMENT"
    assert error_code(attempt(expr="opt_var")) == "SYMBOL_NOT_FOUND"
    for offset in range(4):
        assert "breakpoint" in attempt(location=hex(0x20000200 + offset * 4))
    full = attempt(location="0x20000300")
    assert error_code(full) == "BACKEND_ERROR" and "comparator" in full["error"]["message"]


def test_call_stack(rig_factory):
    spec = target_spec()
    spec["call_stack"] = [{"addr": "0x080001C2", "function": "fault_lab_run",
                           "locals": {"i": 3}}]
    rig = rig_factory(spec=spec)
    assert error_code(rig.call("call_stack")) == "TARGET_RUNNING"
    halt_state(rig.backend)
    assert "locals" not in rig.call("call_stack")["frames"][0]
    assert rig.call("call_stack", locals=True)["frames"][0]["locals"] == {"i": 3}


def test_diagnose_fault_tool(rig):
    assert rig.call("diagnose_fault")["detected"] is False
    set_fault(rig.backend)
    result = rig.call("diagnose_fault")
    assert result["detected"] and result["fault_type"] == "BusFault"
    assert Path(result["report_path"]).with_suffix(".md").is_file()
    events = rig.call("read_log", event="fault_detected")["events"]
    assert events[-1]["fault_type"] == "BusFault"


# ------------------------------------------------------------ ghi

def test_write_var(rig_factory):
    rig = rig_factory(**WRITE)
    result = rig.call("write_var", expr="g_motor.duty", value=100, reason=REASON)
    assert (result["old_value"], result["new_value"]) == (500, 100) and result["verified"]
    assert rig.call("write_var", expr="g_motor.err", value="-7", reason=REASON)["new_value"] == -7
    assert rig.call("write_var", expr="g_float", value=2.25, reason=REASON)["new_value"] == 2.25
    count = len(rig.backend.write_log)
    for arguments, code in [
        (dict(expr="g_motor.duty", value=70000), "INVALID_ARGUMENT"),
        (dict(expr="g_motor", value=1), "INVALID_ARGUMENT"),
        (dict(expr="g_motor.duty + 1", value=1), "INVALID_ARGUMENT"),
        (dict(expr="huart1.Instance->BRR", value=1), "OUT_OF_REGION"),
        (dict(expr="*(uint32_t *)0x08000000", value=1), "OUT_OF_REGION"),
        (dict(expr="*(uint32_t *)0xE000ED0C", value=1), "OUT_OF_REGION"),
        (dict(expr="*(uint32_t *)0x20002000", value=1), "OUT_OF_REGION"),
        (dict(expr="g_motor.duty", value="abc"), "INVALID_ARGUMENT")]:
        assert error_code(rig.call("write_var", reason=REASON, **arguments)) == code, arguments
    assert len(rig.backend.write_log) == count


def test_write_memory(rig_factory):
    rig = rig_factory(**WRITE)
    result = rig.call("write_memory", addr="0x20000200", bytes="de ad be ef", reason=REASON)
    assert (result["old"], result["new"]) == ("00000000", "deadbeef")
    for address, data, code in [("0x40013804", "00", "OUT_OF_REGION"),
                                ("0x08000000", "00", "OUT_OF_REGION"),
                                ("0x20000200", "abc", "INVALID_ARGUMENT"),
                                ("0x20000200", "", "INVALID_ARGUMENT")]:
        got = rig.call("write_memory", addr=address, bytes=data, reason=REASON)
        assert error_code(got) == code
    assert len(rig.backend.write_log) == 1


# ------------------------------------------------------------ watch, snapshot, recorder

def test_watch(rig):
    def advance(seconds):
        rig.backend.set_value("uwTick", 1000 + int((rig.clock() - 100) * 1000))

    rig.clock.on_sleep.append(advance)
    result = rig.call("watch", exprs=["g_loop_cnt", "uwTick"], interval_ms=50,
                      duration_ms=1000)
    assert result["samples"] == 21 and result["achieved_rate_hz"] == 20.0
    assert result["stats"]["g_loop_cnt"]["changes"] == 0
    assert [v["rule"] for v in result["violations"]] == ["loop-alive"]
    assert Path(result["series_path"]).read_text(encoding="utf-8").count("\n") == 21
    assert "NON_ATOMIC" in warning_codes(result)
    assert rig.call("read_log", event="rule_violation")["matched"] == 1


def test_watch_reports_stalled_timebase(rig):
    def advance(seconds):
        elapsed = rig.clock() - 100
        rig.backend.set_value("uwTick", 1000 + int(min(elapsed, 0.3) * 1000))   # tick đứng từ 0,3 s

    rig.clock.on_sleep.append(advance)
    stalled = rig.call("watch", exprs=["g_loop_cnt", "uwTick"], interval_ms=50, duration_ms=2000)
    assert stalled["timebase_stalled_ms"] >= 1500
    assert "TIMEBASE_STALLED" in warning_codes(stalled)
    rig.clock.on_sleep.clear()
    rig.clock.on_sleep.append(lambda s: rig.backend.set_value(
        "uwTick", 5000 + int((rig.clock() - 100) * 1000)))
    healthy = rig.call("watch", exprs=["g_loop_cnt", "uwTick"], interval_ms=50, duration_ms=1000)
    assert "timebase_stalled_ms" not in healthy and "TIMEBASE_STALLED" not in warning_codes(healthy)


def test_watch_limits_and_until(rig):
    for arguments in (dict(interval_ms=10), dict(duration_ms=120000), dict(exprs=[])):
        arguments.setdefault("exprs", ["g_loop_cnt"])
        assert error_code(rig.call("watch", **arguments)) == "INVALID_ARGUMENT"
    assert error_code(rig.call("watch", group="khong")) == "INVALID_ARGUMENT"
    assert error_code(rig.call("watch", exprs=["g_loop_cnt"], until="g_loop_cnt=1")) == \
        "UNSAFE_EXPR"
    assert error_code(rig.call("watch", exprs=["huart1.Instance->DR"])) == "READ_SIDE_EFFECT"
    hit = rig.call("watch", exprs=["g_loop_cnt"], until="g_loop_cnt == 5")
    assert hit["until"]["hit"] is True and hit["samples"] == 1


def test_watch_timebase_missing(rig_factory):
    rig = rig_factory(extra='[sampling]\ntimebase = ""')
    result = rig.call("watch", group="core", duration_ms=200)
    assert "TIMEBASE_HOST" in warning_codes(result)


def test_snapshot(rig):
    rig.backend.set_value("g_motor.duty", 1200)
    result = rig.call("snapshot", group="motor")
    assert result["values"]["g_motor.duty"]["value"] == 1200
    assert result["periph"]["registers"]["TIM2.CR1"]
    assert [v["rule"] for v in result["violations"]] == ["duty-range"]
    assert result["atomic"] is False
    uart = rig.call("snapshot", group="uart")
    assert uart["violations"] == []
    assert error_code(rig.call("snapshot")) == "INVALID_ARGUMENT"
    only = rig.call("snapshot", periph=["USART1.DR"])
    assert only["periph"]["error"]["code"] == "READ_SIDE_EFFECT"


def test_recorder_tool(rig):
    assert rig.call("recorder", action="status")["state"] == "stopped"
    assert error_code(rig.call("recorder", action="dump")) == "INVALID_ARGUMENT"
    started = rig.call("recorder", action="start", rate_hz=20, window_s=5)
    assert started["group"] == "core"
    for _ in range(5):
        rig.clock.sleep(0.05)
        rig.service.recorder.tick()
    dump = rig.call("recorder", action="dump")
    assert dump["buffered"] >= 5 and Path(dump["dump_path"]).is_file()
    assert "g_loop_cnt" in dump["stats"]
    assert rig.call("recorder", action="stop")["state"] == "stopped"
    assert error_code(rig.call("recorder", action="start", rate_hz=100)) == "INVALID_ARGUMENT"


def test_recorder_autostart(rig_factory):
    rig = rig_factory(extra="[recorder]\nenabled = true")
    rig.call("kdm_status")
    assert rig.service.recorder is not None
    rig.service.close()
    assert rig.service.recorder is None


# ------------------------------------------------------------ baseline, journal, output, build

def test_baseline(rig):
    saved = rig.call("baseline", action="save", name="idle_ok", group="motor")
    assert saved["count"] == 2
    assert rig.call("baseline", action="diff", name="idle_ok")["differences"] == []
    rig.backend.set_value("g_motor.duty", 900)
    differences = rig.call("baseline", action="diff", name="idle_ok")["differences"]
    assert differences == [{"expr": "g_motor.duty", "baseline": 500, "current": 900,
                            "delta": 400}]
    assert rig.call("baseline", action="diff", name="idle_ok",
                    tolerance_pct=100)["differences"] == []
    path = Path(saved["path"])
    record = json.loads(path.read_text(encoding="utf-8"))
    record["axf_sha256"] = "khac"
    path.write_text(json.dumps(record), encoding="utf-8")
    assert "axf_changed" in rig.call("baseline", action="diff", name="idle_ok")
    assert error_code(rig.call("baseline", action="save", name="../x", group="motor")) == \
        "INVALID_ARGUMENT"
    assert error_code(rig.call("baseline", action="diff", name="chua_co")) == \
        "INVALID_ARGUMENT"


def test_journal(rig):
    assert rig.call("journal", action="read")["total"] == 0
    assert error_code(rig.call("journal", action="append", title="x")) == "INVALID_ARGUMENT"
    rig.call("journal", action="append", title="HardFault DMA", symptom="treo",
             evidence="BFAR", root_cause="CNDTR sai", fix="uart.c:88", rule="rx-buf-bound")
    result = rig.call("journal", action="read")
    assert result["total"] == 1 and "CNDTR sai" in result["entries"][0]


def test_output_and_rtos(rig_factory):
    plain = rig_factory()
    assert error_code(plain.call("read_output")) == "NOT_SUPPORTED"
    assert error_code(plain.call("rtos_tasks")) == "NOT_SUPPORTED"
    spec = target_spec()
    spec["output"] = {"itm": [{"t": 1.0, "text": "boot"}, {"t": 2.0, "text": "ok"}]}
    spec["tasks"] = [{"name": "idle", "state": "running", "priority": 0}]
    rig = rig_factory(spec=spec)
    assert [l["text"] for l in rig.call("read_output", since=1.0)["lines"]] == ["ok"]
    assert rig.call("rtos_tasks")["tasks"][0] == {"name": "idle", "state": "running",
                                                  "priority": 0}


def test_build(rig_factory):
    spec = target_spec()
    spec["build_output"] = ('main.c(5): error:  #20: x undefined\n'
                            'main.c(9): warning:  #1: y\n"a.axf" - 1 Error(s), 1 Warning(s).\n')
    rig = rig_factory(spec=spec, extra_safety="allow_build = true")
    assert error_code(rig.call("build")) == "INVALID_ARGUMENT"
    result = rig.call("build", reason=REASON)
    assert result["ok"] is False and result["errors"][0]["line"] == 5
    assert result["build_warnings"][0]["line"] == 9 and result["firmware_match"] is True
    assert error_code(rig.call("build", target="x\"; LOAD", reason=REASON)) == \
        "INVALID_ARGUMENT"


# ------------------------------------------------------------ đường đọc gián tiếp

def test_watch_rule_cannot_reach_data_register_after_pointer_changes(rig_factory):
    watch = ('[[rule]]\nid = "p"\nexpr = "*g_ptr + 0"\nkind = "range"\nmin = 0\n'
             'max = 100000\n')
    rig = rig_factory(watch=watch)
    rig.clock.on_sleep.append(lambda _: rig.backend.set_value("g_ptr", DR))
    rig.call("watch", exprs=["g_ptr"], duration_ms=300)
    assert not touched(rig.backend, DR)


def test_watch_pointer_target_changes_during_sampling(rig):
    rig.clock.on_sleep.append(lambda _: rig.backend.set_value("g_ptr", DR))
    result = rig.call("watch", exprs=["*g_ptr"], duration_ms=300)
    assert result["errors"]["*g_ptr"] == "READ_SIDE_EFFECT"
    assert not touched(rig.backend, DR)


def test_breakpoint_condition_is_guarded(rig_factory):
    rig = rig_factory(level="control")
    result = rig.call("breakpoint", action="set", location="fault_lab_run",
                      condition="huart1.Instance->DR == 1", reason=REASON)
    assert error_code(result) == "READ_SIDE_EFFECT" and rig.backend.breakpoints == []


def test_timebase_pointing_at_data_register_is_not_read(rig_factory):
    rig = rig_factory(extra='[sampling]\ntimebase = "*(uint32_t *)0x40013804"')
    rig.call("read_vars", exprs=["g_loop_cnt"])
    result = rig.call("watch", exprs=["g_loop_cnt"], duration_ms=100)
    assert "TIMEBASE_HOST" in warning_codes(result)
    assert not touched(rig.backend, DR)


def test_diagnose_never_reads_peripheral_through_corrupt_sp(rig):
    set_fault(rig.backend)
    halt_state(rig.backend)
    rig.backend.registers.update({"xPSR": 0x01000003, "LR": 0xFFFFFFF9, "MSP": DR - 4})
    result = rig.call("diagnose_fault")
    assert not touched(rig.backend, DR)
    assert "Stack pointer" in result["causes"][0]["title"]


def test_recorder_autostart_before_debug_session(rig_factory):
    rig = rig_factory(extra="[recorder]\nenabled = true")
    rig.backend.state = TargetState.NOT_DEBUGGING
    rig.call("kdm_status")
    assert rig.service.recorder is not None
    rig.backend.state = TargetState.RUNNING
    rig.service.recorder.tick()
    assert rig.service.recorder.total >= 1


def test_neighbouring_variables_come_from_one_block_read(rig):
    rig.backend.read_log.clear()
    result = rig.call("read_vars", exprs=["rx_head", "rx_tail", "rx_overflow_cnt",
                                          "g_motor.duty"])
    values = result["values"]
    assert values["rx_head"]["source"] == "block_read" and values["rx_head"]["value"] == 10
    assert values["g_motor.duty"]["source"] == "block_read"      # cùng 1 KB: một lần đọc
    # Các lần đọc 2 B là bước dò kiểu; dữ liệu thật đến từ đúng MỘT khối trải từ rx_head tới duty.
    blocks = [entry for entry in rig.backend.read_log
              if entry[1] > 8 and 0x20000000 <= entry[0] < 0x40000000]
    assert blocks == [(0x20000024, 0x102 - 0x24)]
    snapshot = rig.call("snapshot", group="uart")
    assert snapshot["values"]["rx_tail"] == {**values["rx_tail"]}
