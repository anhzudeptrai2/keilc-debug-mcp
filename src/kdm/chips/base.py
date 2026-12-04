"""Phần chung của Cortex-M: SCB, DWT, giới hạn comparator, danh sách chặn đọc."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

SCB = {
    "CFSR": 0xE000ED28, "HFSR": 0xE000ED2C, "DFSR": 0xE000ED30, "MMFAR": 0xE000ED34,
    "BFAR": 0xE000ED38, "AFSR": 0xE000ED3C, "SHCSR": 0xE000ED24, "CCR": 0xE000ED14,
}
DWT_CTRL = 0xE0001000
FP_CTRL = 0xE0002000

PERIPHERAL_REGION = (0x40000000, 0x5FFFFFFF)

# Đọc các địa chỉ này làm đổi trạng thái chip (cờ tự xoá khi đọc).
CORE_SIDE_EFFECT_RANGES = [
    (0xE000E010, 0xE000E013, "SysTick CTRL (đọc xoá COUNTFLAG)"),
    (0xE000EDF0, 0xE000EDF3, "DHCSR (đọc xoá S_RESET_ST/S_RETIRE_ST)"),
]

# Plan mục 7.3: thanh ghi dữ liệu và FIFO. Nhiều SVD không khai báo readAction.
DEFAULT_DENY = [
    "USART*.DR", "USART*.RDR", "UART*.DR", "UART*.RDR", "LPUART*.DR", "LPUART*.RDR",
    "SPI*.DR", "SPI*.RXDR*", "I2C*.DR", "I2C*.RXDR", "ADC*.DR",
    "SDIO.DR", "SDMMC*.DR", "*.*FIFO*", "*OTG*.*GRXSTSP*", "*.GRXSTSP*",
]

# (breakpoint, watchpoint) khi không đọc được từ chip.
COMPARATOR_DEFAULTS = {"m0": (4, 2), "m0plus": (4, 2), "m3": (6, 4), "m4": (6, 4),
                       "m7": (8, 4), "m33": (8, 4)}

Read32 = Callable[[int], int]


@dataclass(frozen=True)
class ClockGate:
    register: str
    address: int
    bit: int


class ChipProfile:
    name = "generic-cortex-m"
    deny_patterns: list[str] = DEFAULT_DENY
    extra_side_effect_ranges: list[tuple[int, int, str]] = []

    @property
    def side_effect_ranges(self) -> list[tuple[int, int, str]]:
        return CORE_SIDE_EFFECT_RANGES + self.extra_side_effect_ranges

    def clock_gate(self, peripheral: str) -> ClockGate | None:
        """Bit enable clock của ngoại vi; None = không biết."""
        return None

    def freeze_status(self, read32: Read32) -> dict:
        return {"supported": False,
                "note": "Chip profile này không có thông tin debug freeze."}

    def watchdog_status(self, read32: Read32) -> dict:
        return {"supported": False}

    @staticmethod
    def comparators(core: str | None, read32: Read32) -> dict:
        """Số comparator breakpoint/watchpoint, đọc từ chip, dự phòng theo lõi."""
        default_bp, default_wp = COMPARATOR_DEFAULTS.get(core or "", (4, 2))
        result = {"breakpoint": default_bp, "watchpoint": default_wp, "source": "mặc định theo lõi"}
        try:
            fp = read32(FP_CTRL)
            dwt = read32(DWT_CTRL)
        except Exception:  # noqa: BLE001 - chip có thể không cho đọc
            return result
        code = ((fp >> 4) & 0xF) | (((fp >> 12) & 0x7) << 4)
        watch = (dwt >> 28) & 0xF
        if code:
            result["breakpoint"] = code
            result["source"] = "FP_CTRL/DWT_CTRL"
        if watch:
            result["watchpoint"] = watch
            result["source"] = "FP_CTRL/DWT_CTRL"
        return result


def bits_to_flags(value: int, names: dict[int, str]) -> dict[str, bool]:
    return {name: bool(value >> bit & 1) for bit, name in sorted(names.items())}
