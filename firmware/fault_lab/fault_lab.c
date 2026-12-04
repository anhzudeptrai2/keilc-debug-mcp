/* Fault lab: firmware cố ý gây lỗi để kiểm chứng KDM (plan mục 10.3).
 * Chỉ dùng thanh ghi trực tiếp nên ghép được vào project HAL hoặc build độc lập.
 * Build ở -O0 để đệ quy và phép chia không bị tối ưu mất.
 * KHÔNG chạy trên board đang điều khiển tải thật.
 */
#include "fault_lab.h"

#define REG32(address) (*(volatile uint32_t *)(address))
#define REG8(address) (*(volatile uint8_t *)(address))

#define SCB_CCR REG32(0xE000ED14u)
#define SCB_CPACR REG32(0xE000ED88u)
#define NVIC_ISER0 REG32(0xE000E100u)
#define NVIC_ISPR0 REG32(0xE000E200u)
#define NVIC_IPR(n) REG8(0xE000E400u + (n))
#define ITM_PORT0_U32 REG32(0xE0000000u)
#define ITM_PORT0_U8 REG8(0xE0000000u)
#define ITM_TER REG32(0xE0000E00u)
#define ITM_TCR REG32(0xE0000E80u)

/* STM32F1: RCC_APB1ENR, bit 0 = TIM2EN. Đổi nếu dùng dòng chip khác. */
#ifndef FAULT_LAB_RCC_APB1ENR
#define FAULT_LAB_RCC_APB1ENR 0x4002101Cu
#endif
/* Địa chỉ không ánh xạ trên chip đang dùng (case 3). */
#ifndef FAULT_BAD_ADDRESS
#define FAULT_BAD_ADDRESS 0x30000000u
#endif
#define EXTI0_IRQ_NUMBER 6u

extern volatile uint32_t uwTick; /* HAL hoặc main_standalone.c định nghĩa */

volatile uint32_t g_fault_case;
volatile uint32_t g_loop_cnt;
volatile uint32_t g_sys_state;
volatile uint32_t g_sink;
struct {
    volatile uint8_t buf[16];
    volatile uint32_t value; /* canary: luật must_not_change trên g_canary.value */
} g_canary = {{0}, 0xC0DECAFEu};
volatile uint16_t rx_head;
volatile uint16_t rx_tail;
volatile uint32_t rx_overflow_cnt;

static volatile uint32_t s_stall_enabled;
static volatile uint32_t s_rx_stress;
static uint32_t s_stall_at;
static uint32_t s_random = 0x1234567u;
static uint8_t s_unaligned_buffer[8];

void fault_lab_puts(const char *text)
{
    while (*text) {
        if ((ITM_TCR & 1u) && (ITM_TER & 1u)) {
            while (ITM_PORT0_U32 == 0u) {
            }
            ITM_PORT0_U8 = (uint8_t)*text;
        }
        text++;
    }
}

static void delay_ms(uint32_t ms)
{
    uint32_t start = uwTick;
    while (uwTick - start < ms) {
    }
}

static void dummy_function(void)
{
    g_sink++;
}

static void case_null_call(void)
{
    void (*volatile pointer)(void) = 0;
    pointer(); /* case 1: gọi con trỏ hàm NULL */
}

static void case_thumb_bit(void)
{
    void (*volatile pointer)(void) = (void (*)(void))((uint32_t)dummy_function & ~1u);
    pointer(); /* case 2: mất bit Thumb */
}

static void case_bad_read(void)
{
    g_sink = REG32(FAULT_BAD_ADDRESS); /* case 3: bus fault chính xác */
}

static void case_divide_by_zero(void)
{
    volatile int32_t zero = 0;
    volatile int32_t hundred = 100;
    SCB_CCR |= 1u << 4;                   /* DIV_0_TRP */
    g_sink = (uint32_t)(hundred / zero);  /* case 4: chia cho 0 */
}

/* LDRD không căn hàng LUÔN gây UsageFault UNALIGNED. Đo trên STM32F103 thật (Cortex-M3 r2p0):
 * LDR/STR thường không căn hàng KHÔNG bị bắt dù CCR.UNALIGN_TRP = 1, nên phải dùng LDRD. */
#if defined(__CC_ARM)
static __asm uint32_t ldrd_low(uint32_t address)
{
    LDRD r1, r2, [r0]
    MOV  r0, r1
    BX   lr
}
#else
static uint32_t ldrd_low(uint32_t address)
{
    uint32_t low, high;
    __asm volatile("ldrd %0, %1, [%2]" : "=&r"(low), "=&r"(high) : "r"(address));
    return low;
}
#endif

static void case_unaligned(void)
{
    SCB_CCR |= 1u << 3; /* UNALIGN_TRP (LDRD fault kể cả khi tắt; bật để thử cả hai) */
    g_sink = ldrd_low((uint32_t)(s_unaligned_buffer + 1)); /* case 5: đọc không căn hàng */
}

static uint32_t recurse(uint32_t depth)
{
    volatile uint32_t pad[16];
    pad[0] = depth;
    if (depth == 0xFFFFFFFFu) {
        return 0u;
    }
    return recurse(depth + 1u) + pad[0]; /* case 6: tràn stack */
}

static void case_fpu_disabled(void)
{
#if defined(__TARGET_FPU_VFP) || (defined(__ARM_FP) && __ARM_FP)
    volatile float value = 1.5f;
    SCB_CPACR &= ~(0xFu << 20); /* tắt CP10/CP11 */
    __asm("dsb");
    __asm("isb");
    value = value * 2.0f; /* case 7: NOCP */
    g_sink = (uint32_t)value;
#else
    fault_lab_puts("case 7 can FPU\r\n");
#endif
}

void EXTI0_IRQHandler(void)
{
    for (;;) {
        /* case 8: vòng lặp vô hạn trong ISR ưu tiên cao nhất */
    }
}

static void case_isr_loop(void)
{
    NVIC_IPR(EXTI0_IRQ_NUMBER) = 0u;
    NVIC_ISER0 = 1u << EXTI0_IRQ_NUMBER;
    NVIC_ISPR0 = 1u << EXTI0_IRQ_NUMBER;
}

static void case_overflow_canary(void)
{
    volatile uint32_t count = sizeof(g_canary.buf) + 4u;
    uint32_t i;
    for (i = 0; i < count; i++) {
        g_canary.buf[i] = 0xAAu; /* case 9: ghi tràn sang canary */
    }
}

void fault_lab_run(uint32_t fault_case)
{
    g_sys_state = fault_case;
    switch (fault_case) {
    case 1: case_null_call(); break;
    case 2: case_thumb_bit(); break;
    case 3: case_bad_read(); break;
    case 4: case_divide_by_zero(); break;
    case 5: case_unaligned(); break;
    case 6: g_sink = recurse(0u); break;
    case 7: case_fpu_disabled(); break;
    case 8: case_isr_loop(); break;
    case 9: case_overflow_canary(); break;
    case 10: /* main thỉnh thoảng bị chặn ~300 ms */
        s_stall_enabled = 1u;
        s_stall_at = uwTick + 5000u;
        break;
    case 11: s_rx_stress = 1u; break; /* head/tail đổi liên tục trong ISR */
    case 13: REG32(FAULT_LAB_RCC_APB1ENR) &= ~1u; break; /* tắt clock TIM2 */
    default: break; /* case 12: build lại mà không nạp, không cần code */
    }
}

void fault_lab_poll(void)
{
    g_loop_cnt++;
    if (g_fault_case != 0u) {
        uint32_t selected = g_fault_case;
        g_fault_case = 0u;
        fault_lab_puts("fault lab: chay case\r\n");
        fault_lab_run(selected);
    }
    if (s_stall_enabled && (int32_t)(uwTick - s_stall_at) >= 0) {
        delay_ms(300u);
        s_random = s_random * 1103515245u + 12345u;
        s_stall_at = uwTick + 20000u + (s_random >> 16) % 20000u;
    }
    if (s_rx_stress && rx_tail != rx_head) {
        rx_tail = (uint16_t)((rx_tail + 1u) & 0x1FFu);
    }
}

void fault_lab_systick(void)
{
    if (s_rx_stress) {
        if (((rx_head - rx_tail) & 0x1FF) < 256) {
            rx_head = (uint16_t)((rx_head + 1u) & 0x1FFu);
        } else {
            rx_overflow_cnt++;
        }
    }
}
