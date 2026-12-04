; Startup tối giản cho bản build độc lập (cú pháp armasm).
; Giữ tên Stack_Mem / __initial_sp và handler mặc định "B ." như startup của Keil.

                PRESERVE8
                THUMB

Stack_Size      EQU     0x400

                AREA    STACK, NOINIT, READWRITE, ALIGN=3
Stack_Mem       SPACE   Stack_Size
__initial_sp

                AREA    RESET, DATA, READONLY
                EXPORT  __Vectors
                IMPORT  SysTick_Handler
                IMPORT  EXTI0_IRQHandler

__Vectors       DCD     __initial_sp
                DCD     Reset_Handler
                DCD     NMI_Handler
                DCD     HardFault_Handler
                DCD     MemManage_Handler
                DCD     BusFault_Handler
                DCD     UsageFault_Handler
                DCD     0, 0, 0, 0
                DCD     SVC_Handler
                DCD     DebugMon_Handler
                DCD     0
                DCD     PendSV_Handler
                DCD     SysTick_Handler
                DCD     Default_Handler         ; IRQ0
                DCD     Default_Handler
                DCD     Default_Handler
                DCD     Default_Handler
                DCD     Default_Handler
                DCD     Default_Handler         ; IRQ5
                DCD     EXTI0_IRQHandler        ; IRQ6

                AREA    |.text|, CODE, READONLY

Reset_Handler   PROC
                EXPORT  Reset_Handler
                IMPORT  fault_lab_main
                IMPORT  |Load$$RW_IRAM1$$Base|
                IMPORT  |Image$$RW_IRAM1$$Base|
                IMPORT  |Image$$RW_IRAM1$$Length|
                IMPORT  |Image$$RW_IRAM1$$ZI$$Base|
                IMPORT  |Image$$RW_IRAM1$$ZI$$Limit|
                LDR     r0, =|Load$$RW_IRAM1$$Base|
                LDR     r1, =|Image$$RW_IRAM1$$Base|
                LDR     r2, =|Image$$RW_IRAM1$$Length|
CopyLoop        CMP     r2, #0
                BEQ     ZeroInit
                LDRB    r3, [r0], #1
                STRB    r3, [r1], #1
                SUBS    r2, r2, #1
                B       CopyLoop
ZeroInit        LDR     r1, =|Image$$RW_IRAM1$$ZI$$Base|
                LDR     r2, =|Image$$RW_IRAM1$$ZI$$Limit|
                MOVS    r3, #0
ZeroLoop        CMP     r1, r2
                BHS     CallMain
                STRB    r3, [r1], #1
                B       ZeroLoop
CallMain        BL      fault_lab_main
                B       .
                ENDP

NMI_Handler     PROC
                EXPORT  NMI_Handler             [WEAK]
                B       .
                ENDP
HardFault_Handler PROC
                EXPORT  HardFault_Handler       [WEAK]
                B       .
                ENDP
MemManage_Handler PROC
                EXPORT  MemManage_Handler       [WEAK]
                B       .
                ENDP
BusFault_Handler PROC
                EXPORT  BusFault_Handler        [WEAK]
                B       .
                ENDP
UsageFault_Handler PROC
                EXPORT  UsageFault_Handler      [WEAK]
                B       .
                ENDP
SVC_Handler     PROC
                EXPORT  SVC_Handler             [WEAK]
                B       .
                ENDP
DebugMon_Handler PROC
                EXPORT  DebugMon_Handler        [WEAK]
                B       .
                ENDP
PendSV_Handler  PROC
                EXPORT  PendSV_Handler          [WEAK]
                B       .
                ENDP
Default_Handler PROC
                B       .
                ENDP

                ALIGN
                END
