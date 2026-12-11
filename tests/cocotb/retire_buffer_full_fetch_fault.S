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

.section .extbss,"aw",@nobits
.balign 16

.global ext_scratch
ext_scratch:
    .space 16

.section .data
.balign 16

.global trap_info
trap_info:
    .word 0   // mcause
    .word 0   // mepc
    .word 0   // mtval
    .word 0   // saved_ra
    .word 0   // trap_count

.global prologue_saved
prologue_saved:
    .word 0

.global addi_result
addi_result:
    .word 0

.section .text
.global main
.option norelax

.balign 16
.global isr_wrapper
isr_wrapper:
    // Must be the very first instruction of the trap handler (no CRT prologue)
    // to catch a dropped fetch fault that triggers a delayed trapRetired flush.
    sw a1, 0(a0)
    la t6, trap_info
    csrr t4, mcause
    csrr t5, mepc
    sw t4, 0(t6)
    sw t5, 4(t6)
    csrr t4, mtval
    sw t4, 8(t6)
    sw ra, 12(t6)
    lw t4, 16(t6)
    addi t4, t4, 1
    sw t4, 16(t6)
    csrw mepc, ra
    mret

main:
    la t0, isr_wrapper
    csrw mtvec, t0

    la t2, ext_scratch  // External AXI scratch address
    li s1, 0xdeadbeef   // Value written to external AXI memory
    la a0, prologue_saved
    li a1, 0x55aa1234   // Sentinel written by isr_wrapper's first instruction
    li t3, 0x40000000   // Unmapped instruction fetch address
    li t0, 0            // Accumulator for the 14 addi instructions

    // Align to a 4-wide fetch bundle. The 14 dependent addi instructions
    // serialize behind sw, which holds ROB slot 0 for the 50-cycle external
    // AXI write delay without setting regfile.io.scoreboard.regd, allowing
    // sw + 14 addi + jalr to fill all 16 ROB slots (nEnqueued == 16, nSpace == 0).
.balign 16
    sw s1, 0(t2)

    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1
    addi t0, t0, 1

    // Slot 15 of the 16-entry RetirementBuffer (nEnqueued == 16, nSpace == 0).
    // Jumps to unmapped 0x40000000 to raise an instruction access fault while
    // the older external AXI store still occupies ROB slot 0.
    jalr ra, 0(t3)

.global after_jump
after_jump:
    la t6, addi_result
    sw t0, 0(t6)

test_done:
    wfi
