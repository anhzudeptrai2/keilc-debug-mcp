"""STM32F1 (RM0008): RCC enable, DBGMCU freeze, watchdog."""

from __future__ import annotations

from .base import ChipProfile, ClockGate, Read32, bits_to_flags

RCC = 0x40021000
AHBENR, APB2ENR, APB1ENR, CSR = RCC + 0x14, RCC + 0x18, RCC + 0x1C, RCC + 0x24
DBGMCU_CR = 0xE0042004
WWDG_CR = 0x40002C00

_AHB = {"DMA1": 0, "DMA2": 1, "CRC": 6, "FSMC": 8, "SDIO": 10, "OTG_FS": 12}
_APB2 = {"AFIO": 0, "GPIOA": 2, "GPIOB": 3, "GPIOC": 4, "GPIOD": 5, "GPIOE": 6, "GPIOF": 7,
         "GPIOG": 8, "ADC1": 9, "ADC2": 10, "TIM1": 11, "SPI1": 12, "TIM8": 13,
         "USART1": 14, "ADC3": 15, "TIM9": 19, "TIM10": 20, "TIM11": 21}
_APB1 = {"TIM2": 0, "TIM3": 1, "TIM4": 2, "TIM5": 3, "TIM6": 4, "TIM7": 5, "TIM12": 6,
         "TIM13": 7, "TIM14": 8, "WWDG": 11, "SPI2": 14, "SPI3": 15, "USART2": 17,
         "USART3": 18, "UART4": 19, "UART5": 20, "I2C1": 21, "I2C2": 22, "USB": 23,
         "CAN1": 25, "CAN": 25, "CAN2": 26, "BKP": 27, "PWR": 28, "DAC": 29, "DAC1": 29}

_DBG_BITS = {0: "DBG_SLEEP", 1: "DBG_STOP", 2: "DBG_STANDBY", 8: "DBG_IWDG_STOP",
             9: "DBG_WWDG_STOP", 10: "DBG_TIM1_STOP", 11: "DBG_TIM2_STOP",
             12: "DBG_TIM3_STOP", 13: "DBG_TIM4_STOP", 14: "DBG_CAN1_STOP",
             15: "DBG_I2C1_SMBUS_TIMEOUT", 16: "DBG_I2C2_SMBUS_TIMEOUT",
             17: "DBG_TIM8_STOP", 18: "DBG_TIM5_STOP", 19: "DBG_TIM6_STOP",
             20: "DBG_TIM7_STOP", 21: "DBG_CAN2_STOP"}


class Stm32F1(ChipProfile):
    name = "stm32f1"
    # FIFO của USB OTG FS (dòng connectivity) không nằm trong SVD: đọc là pop dữ liệu.
    extra_side_effect_ranges = [(0x50001000, 0x5001FFFF, "FIFO USB OTG FS")]

    def clock_gate(self, peripheral: str) -> ClockGate | None:
        name = peripheral.upper()
        if name.startswith("OTG_FS"):
            name = "OTG_FS"
        for table, register, address in ((_AHB, "RCC_AHBENR", AHBENR),
                                         (_APB2, "RCC_APB2ENR", APB2ENR),
                                         (_APB1, "RCC_APB1ENR", APB1ENR)):
            if name in table:
                return ClockGate(register, address, table[name])
        return None

    def freeze_status(self, read32: Read32) -> dict:
        value = read32(DBGMCU_CR)
        return {"supported": True, "DBGMCU_CR": f"0x{value:08X}",
                "flags": bits_to_flags(value, _DBG_BITS),
                "iwdg_frozen": bool(value >> 8 & 1), "wwdg_frozen": bool(value >> 9 & 1),
                "low_power_debug": {"sleep": bool(value & 1), "stop": bool(value >> 1 & 1),
                                    "standby": bool(value >> 2 & 1)}}

    def watchdog_status(self, read32: Read32) -> dict:
        lsi_ready = bool(read32(CSR) >> 1 & 1)
        wwdg = False
        if read32(APB1ENR) >> 11 & 1:
            wwdg = bool(read32(WWDG_CR) >> 7 & 1)
        return {"supported": True,
                # IWDG không có bit trạng thái đọc được; LSI chạy là dấu hiệu gián tiếp.
                "iwdg_possibly_active": lsi_ready,
                "iwdg_evidence": "RCC_CSR.LSIRDY=1 (IWDG hoặc RTC đang dùng LSI)" if lsi_ready else "",
                "wwdg_active": wwdg}
