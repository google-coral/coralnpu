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
 * Verifies unsigned high-bit slide offsets (0xFFFFFFFF, such as from vfirst.m
 * on an all-zero mask) on vslidedown.vx and vstart clearing on out-of-range
 * vslideup.vx.
 */

.section .data
.align 16

.global vs2_init
.global vd_init
.global mask_init
.global slidedown_result
.global slidedown_masked_result
.global slideup_result
.global slideup_vstart_after
.global slideup_mstatus_vlmax
.global slideup_mstatus_vlmax_p1
.global slideup_mstatus_max

vs2_init:
    .word 0x11111111, 0x22222222, 0x33333333, 0x44444444

vd_init:
    .word 0xAAAAAAAA, 0xBBBBBBBB, 0xCCCCCCCC, 0xDDDDDDDD

mask_init:
    .word 0x0000000A, 0x00000000, 0x00000000, 0x00000000

slidedown_result:
    .word 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF

slidedown_masked_result:
    .word 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF

slideup_result:
    .word 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF, 0xDEADBEEF

slideup_vstart_after:
    .word 0xDEADBEEF

slideup_mstatus_vlmax:
    .word 0xDEADBEEF

slideup_mstatus_vlmax_p1:
    .word 0xDEADBEEF

slideup_mstatus_max:
    .word 0xDEADBEEF

.section .text
.global main
.option norelax

main:
    // Load mask (v0), source (v8), and initial destination values (v16..v18).
    vsetivli x0, 4, e32, m1, ta, ma
    la t0, mask_init
    vle32.v v0, (t0)
    la t0, vs2_init
    vle32.v v8, (t0)
    la t0, vd_init
    vle32.v v16, (t0)
    vle32.v v17, (t0)
    vle32.v v18, (t0)

    // Produce 0xFFFFFFFF in t1 (matching vfirst.m on an all-zero mask).
    li t1, -1

    // 1. Unmasked vslidedown.vx with offset 0xFFFFFFFF: all active elements -> 0.
    vsetivli x0, 4, e32, m1, ta, mu
    vslidedown.vx v16, v8, t1

    // 2. Masked vslidedown.vx (mu) with offset 0xFFFFFFFF: active (1, 3) -> 0,
    //    inactive (0, 2) preserve vd_init.
    vslidedown.vx v17, v8, t1, v0.t

    // 3. Out-of-range vslideup.vx must mark mstatus.VS Dirty (bits [10:9] = 11)
    //    for offset == VLMAX (4), VLMAX + 1 (5), and 0xFFFFFFFF, matching RTL
    //    and Spike, while leaving vd unchanged.
    li t4, 0x200
    csrc mstatus, t4
    li t1, 4
    vslideup.vx v18, v8, t1
    csrr t3, mstatus
    la t0, slideup_mstatus_vlmax
    sw t3, 0(t0)

    csrc mstatus, t4
    li t1, 5
    vslideup.vx v18, v8, t1
    csrr t3, mstatus
    la t0, slideup_mstatus_vlmax_p1
    sw t3, 0(t0)

    csrc mstatus, t4
    li t1, -1
    vslideup.vx v18, v8, t1
    csrr t3, mstatus
    la t0, slideup_mstatus_max
    sw t3, 0(t0)

    // 4. Out-of-range vslideup.vx with non-zero vstart: vd preserved, vstart -> 0.
    li t2, 2
    csrw vstart, t2
    vslideup.vx v18, v8, t1
    csrr t3, vstart
    la t0, slideup_vstart_after
    sw t3, 0(t0)

    // Store all vector results.
    vsetivli x0, 4, e32, m1, ta, ma
    la t0, slidedown_result
    vse32.v v16, (t0)
    la t0, slidedown_masked_result
    vse32.v v17, (t0)
    la t0, slideup_result
    vse32.v v18, (t0)

    li a0, 0
    ret
