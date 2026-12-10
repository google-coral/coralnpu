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
 * Verifies M-mode interrupt priority (MEI > MSI > MTI), level-sensitive entry
 * ordering once per source after mret, and straight-line non-BRU interrupt
 * entry (no branch instructions in main).
 */
    .section .data
    .align 16

    .global irq_count
irq_count:
    .word 0

    .global count_at_after_wfi
count_at_after_wfi:
    .word 0

    .global count_at_straight_line
count_at_straight_line:
    .word 0

    .global irq_causes
irq_causes:
    .space 32

    .global irq_mepcs
irq_mepcs:
    .space 32

    .global irq_fflags
irq_fflags:
    .space 32

    .section .text
    .option norelax
    .global main
    .global isr_handler
    .global after_wfi
    .global after_csrs_start
    .global after_csrs

    .balign 4
isr_handler:
    la t3, irq_count
    lw t4, 0(t3)
    slli t5, t4, 2

    la t6, irq_causes
    add t6, t6, t5
    csrr t3, mcause
    sw t3, 0(t6)

    la t6, irq_mepcs
    add t6, t6, t5
    csrr t5, mepc
    sw t5, 0(t6)

    slli t5, t4, 2
    la t6, irq_fflags
    add t6, t6, t5
    csrr t5, fflags
    sw t5, 0(t6)

    addi t4, t4, 1
    la t6, irq_count
    sw t4, 0(t6)

    // Clear only this cause's bit in mie before mret so remaining pending IRQs fire in priority order.
    andi t5, t3, 0xf
    li t6, 1
    sll t6, t6, t5
    csrc mie, t6
    mret

    .balign 4
main:
    la t0, isr_handler
    csrw mtvec, t0

    la s0, irq_count
    la s1, count_at_after_wfi
    la s2, count_at_straight_line
    li s3, 0x800

    // Preload 1.5f for straight-line x0-dest fcvt test after WFI.
    li t1, 0x3fc00000
    fmv.w.x f1, t1

    // Enable mie.{MEIE, MTIE, MSIE} (bits 11, 7, 3) and mstatus.MIE (bit 3).
    li t0, 0x888
    csrs mie, t0
    li t0, 0x8
    csrs mstatus, t0

    wfi

after_wfi:
    // Record how many traps ran before executing straight-line post-WFI code.
    lw t0, 0(s0)
    sw t0, 0(s1)

    // Re-enable MEIE while external irq line remains asserted across straight-line code.
    // Keep csrs and fcvt.w.s in the same 16-byte fetch packet so fcvt dispatches before mie takes effect.
    csrwi fflags, 0
    .balign 16
    csrs mie, s3
after_csrs_start:
    fcvt.w.s x0, f1, rne
    nop
    nop
    nop
    nop
after_csrs:
    lw t0, 0(s0)
    sw t0, 0(s2)
    .word 0x08000073 // mpause
