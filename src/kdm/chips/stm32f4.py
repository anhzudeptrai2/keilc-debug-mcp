"""STM32F4 (RM0090): RCC enable, DBGMCU freeze, watchdog."""

from __future__ import annotations

from .base import ChipProfile, ClockGate, Read32, bits_to_flags

RCC = 0x40023800
AHB1ENR, AHB2ENR, AHB3ENR = RCC + 0x30, RCC + 0x34, RCC + 0x38
APB1ENR, APB2ENR, CSR = RCC + 0x40, RCC + 0x44, RCC + 0x74
DBGMCU_CR, DBGMCU_APB1_FZ, DBGMCU_APB2_FZ = 0xE0042004, 0xE0042008, 0xE004200C
WWDG_CR = 0x40002C00

_AHB1 = {**{f"GPIO{chr(ord('A') + i)}": i for i in range(11)},
         "CRC": 12, "DMA1": 21, "DMA2": 22, "ETHERNET_MAC": 25, "OTG_HS": 29}
_AHB2 = {"DCMI": 0, "CRYP": 4, "HASH": 5, "RNG": 6, "OTG_FS": 7}
_AHB3 = {"FSMC": 0, "FMC": 0}
_APB1 = {"TIM2": 0, "TIM3": 1, "TIM4": 2, "TIM5": 3, "TIM6": 4, "TIM7": 5, "TIM12": 6,
         "TIM13": 7, "TIM14": 8, "WWDG": 11, "SPI2": 14, "SPI3": 15, "USART2": 17,
         "USART3": 18, "UART4": 19, "UART5": 20, "I2C1": 21, "I2C2": 22, "I2C3": 23,
         "CAN1": 25, "CAN2": 26, "PWR": 28, "DAC": 29, "UART7": 30, "UART8": 31}
_APB2 = {"TIM1": 0, "TIM8": 1, "USART1": 4, "USART6": 5, "ADC1": 8, "ADC2": 9, "ADC3": 10,
         "SDIO": 11, "SPI1": 12, "SPI4": 13, "SYSCFG": 14, "TIM9": 16, "TIM10": 17,
         "TIM11": 18, "SPI5": 20, "SPI6": 21}

_CR_BITS = {0: "DBG_SLEEP", 1: "DBG_STOP", 2: "DBG_STANDBY"}
_APB1_FZ = {0: "TIM2", 1: "TIM3", 2: "TIM4", 3: "TIM5", 4: "TIM6", 5: "TIM7", 6: "TIM12",
            7: "TIM13", 8: "TIM14", 10: "RTC", 11: "WWDG", 12: "IWDG", 21: "I2C1_SMBUS",
            22: "I2C2_SMBUS", 23: "I2C3_SMBUS", 25: "CAN1", 26: "CAN2"}
_APB2_FZ = {0: "TIM1", 1: "TIM8", 16: "TIM9", 17: "TIM10", 18: "TIM11"}


class Stm32F4(ChipProfile):
    name = "stm32f4"
    extra_side_effect_ranges = [
        (0x50001000, 0x5001FFFF, "FIFO USB OTG FS"),
        (0x40041000, 0x4005FFFF, "FIFO USB OTG HS"),
    ]

    def clock_gate(self, peripheral: str) -> ClockGate | None:
        name = peripheral.upper()
        if name.startswith(("OTG_FS", "OTG_HS")):
            name = name[:6]
        if name == "ADC_COMMON" or name == "C_ADC":
            name = "ADC1"
        for table, register, address in ((_AHB1, "RCC_AHB1ENR", AHB1ENR),
                                         (_AHB2, "RCC_AHB2ENR", AHB2ENR),
                                         (_AHB3, "RCC_AHB3ENR", AHB3ENR),
                                         (_APB1, "RCC_APB1ENR", APB1ENR),
                                         (_APB2, "RCC_APB2ENR", APB2ENR)):
            if name in table:
                return ClockGate(register, address, table[name])
        return None

    def freeze_status(self, read32: Read32) -> dict:
        cr = read32(DBGMCU_CR)
        apb1 = read32(DBGMCU_APB1_FZ)
        apb2 = read32(DBGMCU_APB2_FZ)
        frozen = [name for bit, name in {**_APB1_FZ}.items() if apb1 >> bit & 1]
        frozen += [name for bit, name in _APB2_FZ.items() if apb2 >> bit & 1]
        return {"supported": True, "DBGMCU_CR": f"0x{cr:08X}",
                "DBGMCU_APB1_FZ": f"0x{apb1:08X}", "DBGMCU_APB2_FZ": f"0x{apb2:08X}",
                "flags": bits_to_flags(cr, _CR_BITS), "frozen_on_halt": frozen,
                "iwdg_frozen": bool(apb1 >> 12 & 1), "wwdg_frozen": bool(apb1 >> 11 & 1),
                "low_power_debug": {"sleep": bool(cr & 1), "stop": bool(cr >> 1 & 1),
                                    "standby": bool(cr >> 2 & 1)}}

    def watchdog_status(self, read32: Read32) -> dict:
        lsi_ready = bool(read32(CSR) >> 1 & 1)
        wwdg = False
        if read32(APB1ENR) >> 11 & 1:
            wwdg = bool(read32(WWDG_CR) >> 7 & 1)
        return {"supported": True, "iwdg_possibly_active": lsi_ready,
                "iwdg_evidence": "RCC_CSR.LSIRDY=1 (IWDG hoặc RTC đang dùng LSI)" if lsi_ready else "",
                "wwdg_active": wwdg}
