"""diagnose_fault trên dump thanh ghi giả; handler và stack lấy từ axf fault lab thật."""

import json

import pytest

from kdm.backends.base import TargetState
from kdm.backends.fake import FakeBackend
from kdm.core import fault
from kdm.core.elf import load_elf
from kdm.errors import ErrorCode, KdmError
from kdm.store import fault_report

from conftest import AXF, FIXTURES, target_spec

CASES = json.loads((FIXTURES / "fault_cases.json").read_text(encoding="utf-8"))["cases"]
ELF = load_elf(AXF)
HANDLER = ELF.find("HardFault_Handler").address
CALLER = ELF.find("fault_lab_run").address
STACK_LOW, STACK_TOP = ELF.stack_bounds()
FLASH = [(0x08000000, 0x0800FFFF)]
RAM = [(0x20000000, 0x20004FFF)]


def words(*values) -> bytes:
    return b"".join(v.to_bytes(4, "little") for v in values)


def faulted(cfsr=0, hfsr=0, ipsr=3, bfar=0, mmfar=0, frame_pc=CALLER + 10,
            frame_lr=CALLER + 9, frame_xpsr=0x01000000, exc_return=0xFFFFFFF9,
            handler_pc=HANDLER, sp=STACK_TOP - 0x40, frame_offset=0, spec_extra=None):
    spec = target_spec()
    spec.update(spec_extra or {})
    backend = FakeBackend(spec)
    for address, value in ((0xE000ED28, cfsr), (0xE000ED2C, hfsr), (0xE000ED34, mmfar),
                           (0xE000ED38, bfar)):
        backend.poke(address, words(value))
    frame = words(0x11, 0x22, 0x33, 0x44, 0x1212, frame_lr, frame_pc, frame_xpsr)
    backend.poke(sp + frame_offset, frame)
    psp = bool(exc_return & 4)
    backend.registers = {"PC": handler_pc, "LR": exc_return, "xPSR": 0x01000000 | ipsr,
                         "MSP": STACK_TOP - 0x20 if psp else sp,
                         "PSP": sp if psp else 0x20000400, "SP": sp}
    backend.state = TargetState.HALTED
    return backend


def run(backend, **options):
    options.setdefault("core", "m3")
    options.setdefault("device", "STM32F103C8")
    return fault.diagnose(backend, elf=ELF, flash_ranges=FLASH, ram_ranges=RAM, **options)


def titles(report):
    return " | ".join(c["title"] for c in report["causes"])


@pytest.mark.parametrize("case", CASES, ids=[c["bit"] for c in CASES])
def test_golden_bits(case):
    backend = faulted(cfsr=int(case["CFSR"], 16), hfsr=int(case["HFSR"], 16),
                      ipsr=case["ipsr"], bfar=int(case.get("BFAR", "0"), 16),
                      mmfar=int(case.get("MMFAR", "0"), 16))
    report = run(backend)
    assert report["detected"] is True
    assert report["fault_type"] == case["type"]
    assert case["bit"] in {b["name"] for b in report["bits"]}
    assert case["top"] in report["causes"][0]["title"]
    assert report["causes"][0]["evidence"] and report["causes"][0]["next_check"]


def test_table_covers_every_bit():
    names = {row[0] for row in fault.CFSR_BITS + fault.HFSR_BITS}
    assert names == {case["bit"] for case in CASES}


def test_null_function_pointer():
    report = run(faulted(cfsr=1 << 17, hfsr=1 << 30, frame_pc=0, frame_xpsr=0))
    assert report["causes"][0]["title"] == "Gọi con trỏ hàm NULL"
    assert any("địa chỉ 0" in note for note in report["notes"])      # STM32: NULL đọc được Flash
    assert report["lr"]["function"] == "fault_lab_run"
    assert report["pc"]["address"] == "0x00000000"
    assert report["stack"]["confident"] is True
    assert report["call_stack"] if "call_stack" in report else True


def test_missing_thumb_bit_names_the_even_code_address():
    """Case 2 của fault lab: nhảy tới đầu hàm bằng địa chỉ chẵn (bit Thumb bị mất)."""
    report = run(faulted(cfsr=1 << 17, hfsr=1 << 30, frame_pc=CALLER + 10))
    top = report["causes"][0]
    assert top["title"].startswith("INVSTATE") and "thiếu bit Thumb" in top["title"]
    assert any("chẵn" in line for line in top["evidence"])
    assert "INVSTATE" not in titles(report).replace(top["title"], "")     # không lặp lại cùng bit
    assert report["causes"][0]["next_check"].startswith("Xem lời gọi qua con trỏ")


def test_halted_inside_an_isr_without_flags_points_at_the_handler():
    """Case 8 của fault lab: không có fault, nhưng chip dừng trong ISR chiếm CPU."""
    backend = faulted(ipsr=22, handler_pc=CALLER + 20)           # IRQ6 (EXTI0), không phải fault handler
    report = run(backend)
    assert report["detected"] is False
    assert report["in_isr"]["ipsr"] == 22 and report["in_isr"]["vector"] == "IRQ6"
    assert any("handler ngoại lệ IRQ6" in note and "chiếm CPU" in note for note in report["notes"])
    systick = run(faulted(ipsr=15, handler_pc=CALLER + 20))
    assert systick["in_isr"]["vector"] == "SysTick"
    thread = run(faulted(ipsr=0, handler_pc=CALLER + 20))
    assert "in_isr" not in thread and thread["detected"] is False


def test_null_data_pointer():
    report = run(faulted(cfsr=(1 << 9) | (1 << 15), hfsr=1 << 30, bfar=4))
    assert "NULL" in report["causes"][0]["title"] and "0x4" in report["causes"][0]["title"]


def test_stack_overflow_detected_from_sp():
    report = run(faulted(cfsr=1 << 12, hfsr=1 << 30, sp=STACK_LOW - 0x40))
    assert report["causes"][0]["title"].startswith("Tràn stack chính")
    assert "STKERR" not in titles(report).replace("Tràn stack chính", "")


def test_corrupted_pc():
    report = run(faulted(cfsr=1 << 8, hfsr=1 << 30, frame_pc=0xFFFFFFFE))
    assert "không hợp lệ" in report["causes"][0]["title"]
    odd = run(faulted(cfsr=1 << 16, hfsr=1 << 30, frame_pc=CALLER + 11))
    assert "không hợp lệ" in odd["causes"][0]["title"]


def test_c_handler_frame_is_guessed_and_flagged():
    sp = STACK_TOP - 0x80
    backend = faulted(cfsr=1 << 25, hfsr=1 << 30, handler_pc=CALLER + 20, sp=sp,
                      frame_offset=8)
    backend.poke(sp, words(0x20000400, 0xFFFFFFF9))       # handler push {r7, lr}
    report = run(backend)
    assert report["stack_frame"]["PC"] == f"0x{CALLER + 10:08X}"
    assert report["stack"]["confident"] is False
    assert any("Không chắc chắn" in text for text in report["limitations"])


def test_psp_frame_with_rtos_task():
    tasks = [{"name": "idle", "state": "ready"}, {"name": "uart", "state": "Running"}]
    report = run(faulted(cfsr=1 << 25, hfsr=1 << 30, exc_return=0xFFFFFFFD, sp=0x20000600,
                         handler_pc=CALLER + 20, spec_extra={"tasks": tasks}))
    assert report["exc_return"]["stack"] == "PSP"
    assert report["stack"]["confident"] is True
    assert report["rtos_task"] == "uart"


@pytest.mark.parametrize("exc_return,xpsr,size", [
    (0xFFFFFFF9, 0x01000000, 0x20), (0xFFFFFFF9, 0x01000200, 0x24),
    (0xFFFFFFE9, 0x01000000, 0x68), (0xFFFFFFE9, 0x01000200, 0x6C)])
def test_pre_fault_sp(exc_return, xpsr, size):
    sp = STACK_TOP - 0x100
    report = run(faulted(cfsr=1 << 25, hfsr=1 << 30, exc_return=exc_return, sp=sp,
                         frame_xpsr=xpsr))
    assert int(report["stack"]["pre_fault_sp"], 16) == sp + size


def test_lr_not_exc_return():
    backend = faulted(cfsr=1 << 25, hfsr=1 << 30)
    backend.registers["LR"] = CALLER + 5
    report = run(backend)
    assert "stack_frame" not in report
    assert any("EXC_RETURN" in text for text in report["limitations"])


def test_keil_call_stack_and_source_and_firmware_note():
    stack = [{"addr": hex(CALLER + 10), "function": "fault_lab_run", "file": "fault_lab.c",
              "line": 150}]
    backend = faulted(cfsr=1 << 25, hfsr=1 << 30, spec_extra={
        "call_stack": stack, "lines": {hex(CALLER + 10): ["fault_lab_run", "fault_lab.c", 99]}})
    report = run(backend, source=lambda file, line: [f"{file}:{line}"], firmware_match=False)
    assert report["call_stack"][0]["function"] == "fault_lab_run"
    assert report["pc"]["line"] == 99 and report["source"] == ["fault_lab.c:99"]
    assert report["notes"][0].startswith("FIRMWARE_MISMATCH")
    assert not any("địa chỉ 0" in note for note in report["notes"]), "ghi chú NULL chỉ khi có nghi NULL"


def test_running_with_sticky_flags():
    backend = faulted(cfsr=1 << 9, hfsr=1 << 30)
    backend.state = TargetState.RUNNING
    report = run(backend)
    assert report["detected"] and report["fault_type"] == "BusFault"
    assert "stack_frame" not in report and any("halt" in n for n in report["notes"])


def test_running_clean():
    backend = FakeBackend(target_spec())
    report = run(backend)
    assert report["detected"] is False and report["causes"] == []


def test_halted_without_fault():
    backend = FakeBackend(target_spec())
    backend.state = TargetState.HALTED
    backend.registers = {"PC": CALLER, "LR": CALLER + 1, "xPSR": 0x01000000, "MSP": STACK_TOP}
    assert run(backend)["detected"] is False


def test_cortex_m0_has_no_fault_registers():
    backend = faulted(frame_pc=CALLER + 10, spec_extra={
        "disassembly": {f"0x{CALLER + 10:08X}": ["LDR r0,[r1]"]}})
    backend.read_log.clear()
    report = run(backend, core="m0")
    assert report["detected"] and "registers" not in report
    assert report["disassembly"] == ["LDR r0,[r1]"]
    assert not any(a == 0xE000ED28 for a, _ in backend.read_log)
    assert any("M0" in text for text in report["limitations"])


def test_not_debugging():
    backend = FakeBackend({"state": "not_debugging"})
    with pytest.raises(KdmError) as info:
        fault.diagnose(backend)
    assert info.value.code == ErrorCode.NOT_DEBUGGING


def test_report_files(tmp_path):
    report = run(faulted(cfsr=(1 << 9) | (1 << 15), hfsr=1 << 30, bfar=0x30000000))
    first, markdown = fault_report.save(tmp_path, report)
    second, _ = fault_report.save(tmp_path, report)
    assert first != second and first.name.endswith("_hardfault.json")
    assert json.loads(first.read_text(encoding="utf-8"))["fault_type"] == "HardFault"
    text = markdown.read_text(encoding="utf-8")
    assert "PRECISERR" in text and "Nguyên nhân khả nghi" in text
