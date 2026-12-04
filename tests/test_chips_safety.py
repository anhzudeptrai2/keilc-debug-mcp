import pytest

from kdm.chips import get_chip
from kdm.chips.base import ChipProfile
from kdm.core.svd import load_svd
from kdm.errors import ErrorCode, KdmError
from kdm.safety import ReadGuard, Safety

from conftest import SVD


def test_auto_profile():
    assert get_chip("auto", "STM32F103C8").name == "stm32f1"
    assert get_chip("auto", "STM32F407VETx").name == "stm32f4"
    assert get_chip("auto", "NRF52").name == "generic-cortex-m"
    assert get_chip("auto", None).name == "generic-cortex-m"
    with pytest.raises(KdmError):
        get_chip("stm32zz", None)


def test_clock_gates():
    f1 = get_chip("stm32f1", None)
    assert (f1.clock_gate("USART1").address, f1.clock_gate("USART1").bit) == (0x40021018, 14)
    assert f1.clock_gate("TIM2").address == 0x4002101C
    assert f1.clock_gate("RCC") is None
    f4 = get_chip("stm32f4", None)
    assert (f4.clock_gate("GPIOD").address, f4.clock_gate("GPIOD").bit) == (0x40023830, 3)
    assert f4.clock_gate("USART2").bit == 17
    assert f4.clock_gate("OTG_FS_GLOBAL").bit == 7


def test_dbgmcu_decode():
    f1 = get_chip("stm32f1", None)
    status = f1.freeze_status(lambda a: (1 << 8) | 0b010)
    assert status["iwdg_frozen"] and not status["wwdg_frozen"]
    assert status["low_power_debug"] == {"sleep": False, "stop": True, "standby": False}
    f4 = get_chip("stm32f4", None)
    registers = {0xE0042004: 0, 0xE0042008: (1 << 12) | 1, 0xE004200C: 1}
    status = f4.freeze_status(registers.__getitem__)
    assert status["iwdg_frozen"] and {"TIM2", "TIM1"} <= set(status["frozen_on_halt"])


def test_watchdog_does_not_touch_wwdg_without_clock():
    f1 = get_chip("stm32f1", None)
    seen = []

    def read(address):
        seen.append(address)
        return 0

    assert f1.watchdog_status(read)["wwdg_active"] is False
    assert 0x40002C00 not in seen


def test_comparators():
    values = {0xE0002000: 0x60, 0xE0001000: 0x40000000}
    assert ChipProfile.comparators("m3", values.__getitem__)["breakpoint"] == 6

    def broken(address):
        raise KdmError(ErrorCode.BACKEND_ERROR, "x")

    assert ChipProfile.comparators("m0", broken) == {
        "breakpoint": 4, "watchpoint": 2, "source": "mặc định theo lõi"}


# ------------------------------------------------------------ mức quyền và vùng ghi

def test_levels():
    safety = Safety("read")
    for level in ("control", "write"):
        with pytest.raises(KdmError) as info:
            safety.require_level(level, "x")
        assert info.value.code == ErrorCode.PERMISSION_DENIED
    Safety("write").require_level("control", "x")
    with pytest.raises(KdmError):
        Safety("write").require_build()
    Safety("read", allow_build=True).require_build()


def test_reason_required():
    for reason in (None, "", "   ", "ok"):
        with pytest.raises(KdmError):
            Safety.require_reason(reason, "halt")
    assert Safety.require_reason(" kiểm tra treo ", "halt") == "kiểm tra treo"


@pytest.mark.parametrize("address,length", [
    (0x08000000, 4), (0x00000000, 4), (0x1FFFF800, 4), (0x40013804, 4), (0xE000ED0C, 4),
    (0xFFFFFFFC, 4)])
def test_forbidden_regions_even_if_configured(address, length):
    safety = Safety("write", write_regions=["0x00000000-0xFFFFFFFF"])
    with pytest.raises(KdmError) as info:
        safety.check_write(address, length)
    assert info.value.code == ErrorCode.OUT_OF_REGION


def test_write_regions():
    safety = Safety("write", write_regions=["0x20000000-0x20000FFF"])
    safety.check_write(0x20000FFC, 4)
    for address, length in [(0x20000FFD, 4), (0x20001000, 1), (0x1FFFFFFF, 2)]:
        with pytest.raises(KdmError):
            safety.check_write(address, length)
    with pytest.raises(KdmError):
        Safety("write").check_write(0x20000000, 4)
    with pytest.raises(KdmError):
        Safety("write", write_regions=["abc"])
    with pytest.raises(KdmError):
        Safety("write", write_regions=["0x20000010-0x20000000"])


# ------------------------------------------------------------ chặn đọc

@pytest.fixture
def guard():
    return ReadGuard(get_chip("stm32f1", None), load_svd(SVD))


@pytest.mark.parametrize("address,length", [
    (0x40013804, 4),      # USART1.DR theo tên, SVD không khai readAction
    (0x40013805, 1),      # một byte của DR
    (0x40013800, 16),     # khối chứa DR
    (0x40005000, 4),      # readAction thanh ghi
    (0x40005004, 4),      # readAction field
    (0x40005008, 4),      # *FIFO*
    (0x42270080, 4),      # bit-band alias: không có trong SVD
    (0x40012345, 1),      # không có trong SVD
    (0x50001000, 4),      # FIFO USB
    (0xE000E010, 4),      # SysTick CTRL
    (0xE000EDF0, 4),      # DHCSR
    (0x3FFFFFFC, 8),      # tràn từ RAM sang ngoại vi
])
def test_blocked_reads(guard, address, length):
    with pytest.raises(KdmError) as info:
        guard.check(address, length)
    assert info.value.code == ErrorCode.READ_SIDE_EFFECT
    guard.check(address, length, force=True)


@pytest.mark.parametrize("address,length", [
    (0x20000000, 4096), (0x08000000, 4096), (0x40013800, 4), (0x40013808, 8),
    (0x40000000, 2), (0xE000ED28, 4)])
def test_allowed_reads(guard, address, length):
    guard.check(address, length)


def test_extra_deny_and_allow():
    svd = load_svd(SVD)
    chip = get_chip("stm32f1", None)
    extra = ReadGuard(chip, svd, deny_extra=["USART1.SR"])
    assert extra.problems(0x40013800, 4)
    allowed = ReadGuard(chip, svd, allow=["USART1.DR"])
    assert not allowed.problems(0x40013804, 4)


def test_without_svd_peripheral_is_blocked():
    guard = ReadGuard(get_chip("stm32f1", None), None)
    assert guard.problems(0x40000000, 4)
    assert not guard.problems(0x20000000, 4)
