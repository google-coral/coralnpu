/*
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/*
 * Verifies WFI wakeup directly enters the trap handler when mstatus.MIE = 1
 * (recording mepc = after_wfi, mcause = 0x8000000b, mtval = 0, MPIE = 1,
 * MIE = 0) and executes non-BRU instructions at after_wfi only after mret.
 * Also reused to verify DM haltreq during WFI with mstatus.MIE = 1 halts at
 * after_wfi without taking the trap handler.
 */
    .section .data
    .align 16

    .global trap_info
trap_info:
    .word 0 // +0: mcause
    .word 0 // +4: mepc
    .word 0 // +8: mtval
    .word 0 // +12: mstatus inside ISR

    .global isr_ran
isr_ran:
    .word 0

    .global result_after_wfi
result_after_wfi:
    .word 0

    .global mstatus_after_wfi
mstatus_after_wfi:
    .word 0

    .section .text
    .option norelax
    .global main
    .global isr_handler
    .global after_wfi

    .balign 4
isr_handler:
    la t3, trap_info
    csrr t4, mcause
    sw t4, 0(t3)
    csrr t4, mepc
    sw t4, 4(t3)
    csrr t4, mtval
    sw t4, 8(t3)
    csrr t4, mstatus
    sw t4, 12(t3)

    la t3, isr_ran
    lw t4, 0(t3)
    addi t4, t4, 1
    sw t4, 0(t3)
    mret

    .balign 4
main:
    la t0, isr_handler
    csrw mtvec, t0

    // Poison mtval before WFI to confirm interrupt trap clears it to 0.
    li t0, 0xdeadbeef
    csrw mtval, t0

    // Preload data addresses so after_wfi contains only straight-line non-BRU instructions.
    la s0, isr_ran
    la s1, result_after_wfi
    la s2, mstatus_after_wfi

    // Issue multi-cycle x0-destination float and div ops right before WFI to verify WFI
    // waits for coreIdle before sleeping (no lost wakeup pulse when IRQ arrives).
    li t1, 0x3fc00000 // 1.5f
    fmv.w.x f1, t1
    li t1, 1000
    li t2, 7

    // Enable mie.MEIE (bit 11) and mstatus.MIE (bit 3).
    li t0, 0x800
    csrs mie, t0
    li t0, 0x8
    csrs mstatus, t0

    fcvt.w.s x0, f1, rne
    div x0, t1, t2
    wfi

after_wfi:
    lw t0, 0(s0)
    sw t0, 0(s1)
    csrr t1, mstatus
    sw t1, 0(s2)
    .word 0x08000073 // mpause
