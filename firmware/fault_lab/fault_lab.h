/* Fault lab: firmware cố ý gây lỗi để kiểm chứng KDM (plan mục 10.3). */
#ifndef FAULT_LAB_H
#define FAULT_LAB_H

#include <stdint.h>

/* Đặt qua cửa sổ Watch của Keil (1..13) để gây lỗi tương ứng. */
extern volatile uint32_t g_fault_case;

void fault_lab_run(uint32_t fault_case);
void fault_lab_poll(void);    /* gọi trong vòng main */
void fault_lab_systick(void); /* gọi trong SysTick_Handler, trước hoặc sau uwTick++ */
void fault_lab_puts(const char *text); /* printf tối giản qua ITM cổng 0 */

#endif
