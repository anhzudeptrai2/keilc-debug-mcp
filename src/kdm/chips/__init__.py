"""Chip profile: tách phần riêng của hãng (DBGMCU, RCC) khỏi Cortex-M chung."""

from __future__ import annotations

from ..errors import ErrorCode, KdmError
from .base import ChipProfile
from .stm32f1 import Stm32F1
from .stm32f4 import Stm32F4

PROFILES = {cls.name: cls for cls in (ChipProfile, Stm32F1, Stm32F4)}


def get_chip(profile: str, device: str | None) -> ChipProfile:
    """profile "auto" chọn theo tên device; tên lạ trả lỗi cấu hình."""
    if profile != "auto":
        if profile not in PROFILES:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"chip.profile không hỗ trợ: {profile}",
                           "Chọn một trong: auto, " + ", ".join(PROFILES))
        return PROFILES[profile]()
    upper = (device or "").upper()
    if upper.startswith("STM32F1"):
        return Stm32F1()
    if upper.startswith("STM32F4"):
        return Stm32F4()
    return ChipProfile()
