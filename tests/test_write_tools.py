"""Tầng ghi (Phase 4, mức write): write_var, write_memory, estop, test_step, write_allow."""

import struct

import pytest

from kdm.errors import ErrorCode, KdmError
from kdm.project import PROFILE_PATH, Profile, ProjectContext, load_toml
from kdm.safety import Safety, parse_allow_entry, parse_estop

from conftest import error_code, make_project, warning_codes

REASON = "kiểm thử tầng ghi"
CMD = 0x20000104          # g_motor.state (uint8)  đóng vai biến lệnh app.cmd
RESULT = 0x20000102       # g_motor.rpm (uint16)   đóng vai kết quả app.result
REGIONS = 'write_regions = ["0x20000000-0x20000FFF"]'
ALLOW = 'write_allow = ["g_motor.state", "g_motor.rpm", "g_motor.duty", "g_float"]'
ESTOP = 'estop = "g_motor.state = 99"'
RULES_OFF = ""            # watch.toml không có luật: test_step không bị luật mặc định của WATCH cắt ngang


def setup(rig_factory, extra="", watch=RULES_OFF):
    return rig_factory(level="write", extra_safety=f"{REGIONS}\n{extra}", watch=watch)


def u16(rig, address):
    return int.from_bytes(rig.backend.peek(address, 2), "little")


def install_firmware(rig):
    """Firmware giả: nhận lệnh 11 ở CMD thì xoá lệnh, đặt RESULT=1 rồi sau 5 lần đọc đặt RESULT=2."""
    state = {"reads": 0}

    def firmware(backend):
        if backend.peek(CMD, 1)[0] == 11:
            backend.poke(CMD, b"\x00")
            backend.poke(RESULT, (1).to_bytes(2, "little"))
            state["reads"] = 0
        elif u16(rig, RESULT) == 1:
            state["reads"] += 1
            if state["reads"] >= 5:
                backend.poke(RESULT, (2).to_bytes(2, "little"))

    rig.backend.on_read.append(firmware)


# ------------------------------------------------------------ safety: write_allow, estop

def test_allow_entries():
    assert parse_allow_entry("app.cmd") == ("exact", "app.cmd")
    assert parse_allow_entry(" app.arr[2] ") == ("exact", "app.arr[2]")
    assert parse_allow_entry("app.*") == ("prefix", "app.")
    assert parse_allow_entry("mc.left.*") == ("prefix", "mc.left.")
    for bad in ("*", "app*", "f()", "app.cmd + 1", "app.*.x", "1abc.*", ""):
        with pytest.raises(KdmError) as caught:
            parse_allow_entry(bad)
        assert caught.value.code == ErrorCode.CONFIG_ERROR, bad


def test_allow_matching_and_bases():
    open_safety = Safety("write")
    assert open_safety.expr_allowed("anything") and open_safety.allow_bases() == []
    safety = Safety("write", write_allow=["app.cmd", "mc.*", "app.arr[1]"])
    assert safety.expr_allowed("app.cmd") and safety.expr_allowed("mc.state")
    assert safety.expr_allowed("mc.left.count") and safety.expr_allowed("app.arr[1]")
    for text in ("app.cmd2", "app", "mc", "app.arr[2]", "xmc.state", "*(uint8_t *)0x20000000"):
        assert not safety.expr_allowed(text), text
    assert safety.allow_bases() == ["app.cmd", "mc", "app.arr[1]"]
    with pytest.raises(KdmError) as caught:
        safety.require_expr_allowed("app.result")
    assert caught.value.code == ErrorCode.PERMISSION_DENIED and "app.cmd" in caught.value.hint


def test_estop_parsing():
    target, value = parse_estop("app.cmd = 99")
    assert target.text == "app.cmd" and value == 99
    assert parse_estop("a.b[2] = 0x10")[1] == 16 and parse_estop("g = -1.5")[1] == -1.5
    for bad in ("app.cmd", "app.cmd == 99", "app.cmd = x", "app.cmd = 1 + 2", "= 5",
                "p->x = 1", "*(uint8_t *)0x20000000 = 1", "app.cmd + 1 = 2", "a.b[i] = 3",
                "app.cmd >= 1", "app.cmd != 1"):
        with pytest.raises(KdmError) as caught:
            parse_estop(bad)
        assert caught.value.code == ErrorCode.CONFIG_ERROR, bad


def test_estop_must_be_in_allow_list():
    Safety("write", write_allow=["app.*"], estop="app.cmd = 99")
    with pytest.raises(KdmError) as caught:
        Safety("write", write_allow=["app.cmd"], estop="mc.state = 6")
    assert caught.value.code == ErrorCode.CONFIG_ERROR and "write_allow" in caught.value.message
    Safety("write", estop="whatever = 1")        # write_allow rỗng: không hạn chế


def test_profile_validates_write_keys(tmp_path):
    root = make_project(tmp_path, level="write",
                        extra_safety='write_allow = ["g_motor.state"]\nestop = "g_float = 1"')
    with pytest.raises(KdmError) as caught:
        ProjectContext(root)
    assert caught.value.code == ErrorCode.CONFIG_ERROR
    assert "safety" in caught.value.message and "write_allow" in caught.value.message
    (root / PROFILE_PATH).write_text(
        'schema_version = 2\n[safety]\nlevel = "write"\nwrite_allow = ["f()"]\n', encoding="utf-8")
    with pytest.raises(KdmError) as caught:
        load_toml(root / PROFILE_PATH, Profile)
    assert "write_allow" in caught.value.message


def test_profile_accepts_write_keys(tmp_path):
    root = make_project(tmp_path, level="write",
                        extra_safety=f'{REGIONS}\nwrite_allow = ["g_motor.*", "g_float"]\n{ESTOP}')
    safety = ProjectContext(root).safety
    assert safety.write_allow == ["g_motor.*", "g_float"]
    assert safety.estop_text == "g_motor.state = 99" and safety.estop[1] == 99


# ------------------------------------------------------------ write_var

def test_write_var_result_fields_and_single_word_write(rig_factory):
    rig = setup(rig_factory)
    result = rig.call("write_var", expr="g_loop_cnt", value=0x12345678, reason=REASON)
    assert result["expr"] == "g_loop_cnt" and result["addr"] == "0x20000004"
    assert result["type"] == "uint32_t" and result["size"] == 4
    assert result["old_value"] == 5 and result["new_value"] == 0x12345678
    assert result["verified"] is True and result["tick"] == 1000
    assert rig.backend.write_log == [(0x20000004, bytes.fromhex("78563412"))]   # MỘT lần ghi word


def test_write_var_types_and_ranges(rig_factory):
    rig = setup(rig_factory)
    assert rig.call("write_var", expr="g_motor.state", value=255, reason=REASON)["new_value"] == 255
    assert rig.call("write_var", expr="g_motor.state", value="0x10",
                    reason=REASON)["new_value"] == 16
    assert rig.call("write_var", expr="g_motor.err", value=-32768, reason=REASON)["new_value"] \
        == -32768
    assert rig.backend.peek(0x20000106, 2) == (-32768).to_bytes(2, "little", signed=True)
    result = rig.call("write_var", expr="g_float", value=2.25, reason=REASON)
    assert result["new_value"] == 2.25 and rig.backend.peek(0x20000140, 4) == struct.pack("<f", 2.25)
    assert rig.call("write_var", expr="g_float", value=5, reason=REASON)["new_value"] == 5.0
    count = len(rig.backend.write_log)
    for arguments in (dict(expr="g_motor.state", value=256), dict(expr="g_motor.state", value=-1),
                      dict(expr="g_motor.duty", value=65536), dict(expr="g_motor.err", value=32768),
                      dict(expr="g_motor.state", value=1.5), dict(expr="g_motor.state", value="x"),
                      dict(expr="g_float", value=float("nan")),
                      dict(expr="g_float", value=float("inf")), dict(expr="g_float", value="inf"),
                      dict(expr="g_float", value=1e60), dict(expr="g_float", value=None),
                      dict(expr="g_ptr", value=1), dict(expr="g_motor", value=1),
                      dict(expr="g_buf", value=1), dict(expr="g_motor.duty + 1", value=1)):
        result = rig.call("write_var", reason=REASON, **arguments)
        assert error_code(result) == "INVALID_ARGUMENT", (arguments, result)
    assert len(rig.backend.write_log) == count


def test_write_var_requires_reason_and_level(rig_factory):
    rig = setup(rig_factory)
    assert error_code(rig.call("write_var", expr="g_motor.state", value=1)) == "INVALID_ARGUMENT"
    assert error_code(rig.call("write_var", expr="g_motor.state", value=1, reason="x")) \
        == "INVALID_ARGUMENT"
    assert rig.backend.write_log == []


def test_write_var_reports_firmware_overwriting_the_value(rig_factory):
    rig = setup(rig_factory)
    install_firmware(rig)
    result = rig.call("write_var", expr="g_motor.state", value=11, reason=REASON)
    assert result["new_value"] == 0 and result["verified"] is False       # firmware đã xoá lệnh
    assert "WRITE_NOT_VERIFIED" in warning_codes(result)


def test_write_var_logs_write_event(rig_factory):
    rig = setup(rig_factory)
    rig.call("write_var", expr="g_motor.duty", value=7, reason=REASON)
    events = rig.call("read_log", event="write")
    text = str(events)
    assert "g_motor.duty" in text and "0x20000100" in text and REASON in text
    assert "'verified': True" in text and "'old': 500" in text and "'new': 7" in text


# ------------------------------------------------------------ write_allow

def test_write_allow_restricts_write_var(rig_factory):
    rig = setup(rig_factory, ALLOW)
    assert rig.call("write_var", expr="g_motor.duty", value=9, reason=REASON)["new_value"] == 9
    for expr in ("g_motor.err", "g_loop_cnt", "g_motor.duty + 0", "*(uint16_t *)0x20000100",
                 "g_buf[0]"):
        result = rig.call("write_var", expr=expr, value=1, reason=REASON)
        assert error_code(result) in ("PERMISSION_DENIED", "INVALID_ARGUMENT"), (expr, result)
    result = rig.call("write_var", expr="g_motor.err", value=1, reason=REASON)
    assert error_code(result) == "PERMISSION_DENIED" and "g_motor.duty" in result["error"]["hint"]
    assert len(rig.backend.write_log) == 1


def test_write_allow_prefix_pattern(rig_factory):
    rig = setup(rig_factory, 'write_allow = ["g_motor.*"]')
    for field in ("duty", "rpm", "state", "err"):
        assert "error" not in rig.call("write_var", expr=f"g_motor.{field}", value=1, reason=REASON)
    assert error_code(rig.call("write_var", expr="g_float", value=1, reason=REASON)) \
        == "PERMISSION_DENIED"


def test_write_allow_also_confines_write_memory(rig_factory):
    rig = setup(rig_factory, ALLOW)
    ok = rig.call("write_memory", addr="0x20000100", bytes="0a00", reason=REASON)    # g_motor.duty
    assert ok["new"] == "0a00" and ok["verified"] is True
    for address, data in (("0x20000102", "0100"), ("0x20000101", "0000"),    # rpm ok / vắt qua biên
                          ("0x20000300", "01"), ("0x20000004", "00000000")):
        got = rig.call("write_memory", addr=address, bytes=data, reason=REASON)
        if address == "0x20000102":
            assert "error" not in got                                          # g_motor.rpm
        else:
            assert error_code(got) == "PERMISSION_DENIED", (address, got)
    spans = [(a, len(d)) for a, d in rig.backend.write_log]
    assert spans == [(0x20000100, 2), (0x20000102, 2)]


def test_write_memory_prefix_allows_whole_struct(rig_factory):
    rig = setup(rig_factory, 'write_allow = ["g_motor.*"]')
    assert "error" not in rig.call("write_memory", addr="0x20000100", bytes="00" * 8, reason=REASON)
    assert error_code(rig.call("write_memory", addr="0x20000100", bytes="00" * 9,
                               reason=REASON)) == "PERMISSION_DENIED"


def test_forbidden_regions_still_refused_with_allow_list(rig_factory):
    rig = setup(rig_factory, 'write_allow = ["g_motor.*", "huart1.Instance"]')
    for address in ("0x40013804", "0x08000000", "0xE000ED0C", "0x1FFFF800"):
        assert error_code(rig.call("write_memory", addr=address, bytes="00", reason=REASON)) \
            == "OUT_OF_REGION"
    assert rig.backend.write_log == []


# ------------------------------------------------------------ estop

def test_estop_requires_configuration_and_reason(rig_factory):
    rig = setup(rig_factory)
    assert error_code(rig.call("estop", reason=REASON)) == "NOT_SUPPORTED"
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    assert error_code(rig.call("estop")) == "INVALID_ARGUMENT"
    assert rig.backend.write_log == []


def test_estop_writes_command(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    result = rig.call("estop", reason=REASON)
    assert result["new_value"] == 99 and result["command"] == "g_motor.state = 99"
    assert result["verified"] is True and "ESTOP_FIRED" in warning_codes(result)
    assert rig.backend.peek(CMD, 1) == b"\x63"
    assert "estop" in str(rig.call("read_log", event="write"))


def test_estop_needs_write_level(rig_factory):
    rig = rig_factory(level="control", extra_safety=f"{REGIONS}\n{ESTOP}")
    assert error_code(rig.call("estop", reason=REASON)) == "PERMISSION_DENIED"
    assert rig.backend.write_log == []


def test_estop_refused_outside_write_regions(rig_factory):
    rig = rig_factory(level="write", extra_safety='write_regions = ["0x20000800-0x20000FFF"]\n'
                                                 + ESTOP, watch=RULES_OFF)
    assert error_code(rig.call("estop", reason=REASON)) == "OUT_OF_REGION"
    assert rig.backend.write_log == []


# ------------------------------------------------------------ test_step

def test_test_step_success(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    install_firmware(rig)
    result = rig.call("test_step", reason=REASON,
                      writes=[{"expr": "g_motor.rpm", "value": 0}, {"expr": "g_motor.state", "value": 11}],
                      wait_until="g_motor.rpm == 2 || g_motor.rpm == 3", timeout_ms=10000,
                      sample=["g_motor.rpm", "g_motor.state"], interval_ms=100)
    assert result["status"] == "ok" and result["condition_met"] is True
    assert [w["expr"] for w in result["writes"]] == ["g_motor.rpm", "g_motor.state"]
    assert result["writes"][1]["verified"] is False            # firmware xoá lệnh ngay
    assert result["snapshot"]["values"]["g_motor.rpm"] == 2
    assert result["stats"]["g_motor.rpm"]["last"] == 2 and "estop" not in result
    assert result["samples"] >= 2 and result["waited_ms"] < 10000
    assert rig.backend.peek(CMD, 1) == b"\x00"                 # không dừng khẩn
    from pathlib import Path
    assert Path(result["series_path"]).is_file()


def test_test_step_timeout_fires_estop(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    result = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=1500,
                      sample=["g_motor.rpm"], interval_ms=100,
                      writes=[{"expr": "g_motor.duty", "value": 100}])
    assert result["status"] == "timeout" and result["condition_met"] is False
    assert result["estop"]["fired"] is True and result["estop"]["new_value"] == 99
    assert result["estop"]["cause"] == "hết giờ chờ"
    assert rig.backend.peek(CMD, 1) == b"\x63"
    assert "ESTOP_FIRED" in warning_codes(result)
    assert 1400 <= result["waited_ms"] <= 1800


def test_test_step_rule_violation_fires_estop(rig_factory):
    from conftest import WATCH
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}", watch=WATCH)
    rig.backend.poke(0x20000100, (5000).to_bytes(2, "little"))       # duty vượt luật duty-range
    result = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=5000,
                      sample=["g_motor.rpm"], interval_ms=100)
    assert result["status"] == "rule_violation"
    assert any(v["rule"] == "duty-range" for v in result["violations"])
    assert "duty-range" in result["estop"]["cause"] and result["estop"]["fired"] is True
    assert result["waited_ms"] < 1000 and "RULE_VIOLATION" in result["stopped_early"]
    assert rig.backend.peek(CMD, 1) == b"\x63"


def test_test_step_critical_rule_on_unsampled_variable(rig_factory):
    from conftest import WATCH
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}", watch=WATCH)      # loop-alive: g_loop_cnt đứng yên
    result = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=3000,
                      sample=["g_motor.rpm"], interval_ms=100)
    assert result["status"] == "rule_violation"
    assert any(v["rule"] == "loop-alive" and v["severity"] == "critical"
               for v in result["violations"])
    assert result["estop"]["fired"] is True


def test_test_step_without_estop_reports_it(rig_factory):
    rig = setup(rig_factory, ALLOW)
    result = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=500,
                      interval_ms=100)
    assert result["status"] == "timeout"
    assert result["estop"]["fired"] is False and "ESTOP_FAILED" in warning_codes(result)
    assert rig.backend.write_log == []


def test_test_step_validates_everything_before_writing(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    good = {"expr": "g_motor.duty", "value": 1}
    for bad, code in [({"expr": "g_motor.err", "value": 1}, "PERMISSION_DENIED"),
                      ({"expr": "g_motor.duty", "value": 70000}, "INVALID_ARGUMENT"),
                      ({"expr": "g_motor.duty = 3", "value": 1}, "UNSAFE_EXPR"),
                      ({"expr": "*(uint8_t *)0x40013804", "value": 1}, "PERMISSION_DENIED"),
                      ({"expr": "g_float"}, "INVALID_ARGUMENT"), ("khong phai dict", "INVALID_ARGUMENT")]:
        result = rig.call("test_step", reason=REASON, writes=[good, bad])
        assert error_code(result) == code, (bad, result)
        assert rig.backend.write_log == [], bad
    assert "writes[1]" in rig.call("test_step", reason=REASON, writes=[good, {"expr": "g_float", "value": "x"}])["error"]["message"]


def test_test_step_argument_checks(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    for arguments in (dict(), dict(writes=[]), dict(wait_until="g_float > 0", interval_ms=10),
                      dict(wait_until="g_float > 0", timeout_ms=0),
                      dict(wait_until="g_float > 0", timeout_ms=60001),
                      dict(wait_until="g_float > 0", sample=[f"g_float + {i}" for i in range(33)]),
                      dict(writes=[{"expr": "g_float", "value": 1}] * 17),
                      dict(wait_until="g_motor.duty = 5")):
        assert error_code(rig.call("test_step", reason=REASON, **arguments)) in (
            "INVALID_ARGUMENT", "UNSAFE_EXPR"), arguments
    assert error_code(rig.call("test_step", wait_until="g_float > 0")) == "INVALID_ARGUMENT"
    assert rig.backend.write_log == []


def test_test_step_writes_only(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    result = rig.call("test_step", reason=REASON, writes=[{"expr": "g_float", "value": 3.5}])
    assert result["status"] == "ok" and result["samples"] == 0 and "condition_met" not in result
    assert result["writes"][0]["new_value"] == 3.5 and "estop" not in result


def test_test_step_write_failure_midway_fires_estop(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    original = rig.backend.write_memory
    calls = []

    def flaky(address, data):
        calls.append(address)
        if len(calls) == 2:
            raise KdmError(ErrorCode.BACKEND_ERROR, "probe lỗi")
        original(address, data)

    rig.backend.write_memory = flaky
    result = rig.call("test_step", reason=REASON, wait_until="g_float > 100",
                      writes=[{"expr": "g_motor.duty", "value": 1},
                              {"expr": "g_float", "value": 1.0}])
    assert result["status"] == "write_failed" and result["failure"]["write_index"] == 1
    assert result["failure"]["code"] == "BACKEND_ERROR" and len(result["writes"]) == 1
    assert result["estop"]["cause"] == "lỗi khi ghi"          # estop lần 3 (calls[2]) ghi được
    assert calls[-1] == CMD


def test_test_step_first_write_failure_does_not_estop(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")

    def refuse(address, data):
        raise KdmError(ErrorCode.NOT_SUPPORTED, "probe không ghi được khi chip chạy")

    rig.backend.write_memory = refuse
    result = rig.call("test_step", reason=REASON, writes=[{"expr": "g_motor.duty", "value": 1}])
    assert result["status"] == "write_failed" and result["failure"]["code"] == "NOT_SUPPORTED"
    assert result["estop"] is None and result["writes"] == []


def test_test_step_sampling_error_fires_estop(rig_factory):
    from kdm.backends.base import TargetState
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")

    reads_after_write = []

    def go_away(backend):
        if backend.write_log:                  # chỉ sau khi đã ghi: lỗi xảy ra trong lúc chờ
            reads_after_write.append(1)
            if len(reads_after_write) > 6:     # bỏ qua đọc lại + tick của chính lần ghi
                backend.state = TargetState.NOT_DEBUGGING

    rig.backend.on_read.append(go_away)
    result = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=2000,
                      sample=["g_motor.rpm"], interval_ms=100,
                      writes=[{"expr": "g_motor.duty", "value": 3}])
    assert result["status"] in ("sampling_error", "timeout")
    assert result["estop"]["fired"] is False                  # NOT_DEBUGGING: lệnh dừng khẩn cũng không ghi được
    assert "ESTOP_FAILED" in warning_codes(result)


def test_test_step_needs_write_level_and_reason(rig_factory):
    rig = rig_factory(level="control", extra_safety=ESTOP)
    assert error_code(rig.call("test_step", reason=REASON,
                               writes=[{"expr": "g_float", "value": 1}])) == "PERMISSION_DENIED"
    rig = setup(rig_factory, ESTOP)
    assert error_code(rig.call("test_step", writes=[{"expr": "g_float", "value": 1}])) \
        == "INVALID_ARGUMENT"
    assert rig.backend.write_log == []


# ------------------------------------------------------------ kdm_status

def test_status_reports_write_settings(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    write = rig.call("kdm_status")["write"]
    assert write == {"enabled": True, "regions": ["0x20000000-0x20000FFF"],
                     "allow": ["g_motor.state", "g_motor.rpm", "g_motor.duty", "g_float"],
                     "estop": "g_motor.state = 99"}
    assert "write" in rig_factory().call("kdm_status")["disabled_levels"]
    off = rig_factory().call("kdm_status")["write"]
    assert off["enabled"] is False and off["allow"] == [] and off["estop"] is None


def test_estop_not_verified_carries_explanation(rig_factory):
    rig = setup(rig_factory, f"{ALLOW}\n{ESTOP}")
    rig.backend.on_read.append(lambda backend: backend.poke(CMD, b"\x00"))   # firmware xoá lệnh ngay
    result = rig.call("estop", reason=REASON)
    assert result["verified"] is False and "mc.state" in result["note"]
    stepped = rig.call("test_step", reason=REASON, wait_until="0 == 1", timeout_ms=300,
                       interval_ms=100)
    assert stepped["estop"]["verified"] is False and "note" in stepped["estop"]
