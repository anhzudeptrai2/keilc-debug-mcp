/* main cho bản build độc lập (không HAL), chạy clock mặc định HSI 8 MHz của STM32F1. */
#include "fault_lab.h"

#define REG32(address) (*(volatile uint32_t *)(address))
#define SYST_CSR REG32(0xE000E010u)
#define SYST_RVR REG32(0xE000E014u)
#define SYST_CVR REG32(0xE000E018u)

#ifndef CORE_CLOCK_HZ
#define CORE_CLOCK_HZ 8000000u
#endif
#define SYSTICK_HZ 10000u

volatile uint32_t uwTick;
static uint32_t s_subtick;

void SysTick_Handler(void)
{
    if (++s_subtick >= SYSTICK_HZ / 1000u) {
        s_subtick = 0u;
        uwTick++;
    }
    fault_lab_systick();
}

int fault_lab_main(void) /* khong dat ten main de armcc khong keo __main cua thu vien C */
{
    /* Bật clock TIM2 như một ứng dụng thật, để case 13 (tắt clock) có sự thay đổi để KDM thấy. */
    REG32(0x4002101Cu) |= 1u; /* RCC_APB1ENR bit 0 = TIM2EN */
    SYST_RVR = CORE_CLOCK_HZ / SYSTICK_HZ - 1u;
    SYST_CVR = 0u;
    SYST_CSR = 7u; /* clock lõi, ngắt, bật */
    for (;;) {
        fault_lab_poll();
    }
}
