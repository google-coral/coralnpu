// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Regression test for vstart special behaviors (ratified RVV 1.0):
//   test_id == 1: vmv.s.x, vmv.x.s, and vfmv.s.f with vstart >= vl,
//                 0 < vstart < vl, and vl == 0
//   test_id == 2: Whole-register load/store (vl1re32.v, vs1r.v) with
//                 vstart >= evl (zero-element no-op per RVV 1.0 §7.9)
//   test_id == 3: Whole-register move (vmv1r.v, vmv2r.v) with vstart >= evl
//                 (zero-element no-op per RVV 1.0 §16.6)
//   test_id == 4: vadd.vv with vstart == VLMAX - 1 (partial update),
//                 vstart == VLMAX (no-op), and vstart == 32 at SEW=32, LMUL=m2
//                 (uop_vstart bit-truncation wrap-around regression)
//   test_id == 5: Legal vadd.vv with vl <= vstart < VLMAX under REDUCE_LMUL=1
//                 (e32, m2, vl=2, vstart=5)

#include <stdint.h>

extern "C" {

volatile uint32_t test_id __attribute__((section(".data")))     = 1;
volatile uint32_t trap_count __attribute__((section(".data")))  = 0;
volatile uint32_t trap_mcause __attribute__((section(".data"))) = 0;

uint32_t result_words[32] __attribute__((section(".data"), aligned(16))) = {};
uint32_t mem_buf[16] __attribute__((section(".data"), aligned(16)))      = {
    0x11111111U, 0x22222222U, 0x33333333U, 0x44444444U, 0x55555555U, 0x66666666U,
    0x77777777U, 0x88888888U, 0x99999999U, 0xAAAAAAAAU, 0xBBBBBBBBU, 0xCCCCCCCCU,
    0xDDDDDDDDU, 0xEEEEEEEEU, 0xFFFFFFFFU, 0x01020304U,
};
uint32_t dst_buf[16] __attribute__((section(".data"), aligned(16))) = {
    0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U,
    0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U,
    0x55555555U, 0x55555555U, 0x55555555U, 0x55555555U,
};

}  // extern "C"

asm(R"(
  .pushsection .text
  .p2align 2
  .global vstart_special_trap_handler
vstart_special_trap_handler:
  addi sp, sp, -16
  sw   t0, 0(sp)
  sw   t1, 4(sp)
  sw   t2, 8(sp)

  la   t0, trap_count
  lw   t1, 0(t0)
  addi t1, t1, 1
  sw   t1, 0(t0)

  csrr t1, mcause
  la   t0, trap_mcause
  sw   t1, 0(t0)

  csrw vstart, zero

  csrr t1, mepc
  addi t1, t1, 4
  csrw mepc, t1

  lw   t0, 0(sp)
  lw   t1, 4(sp)
  lw   t2, 8(sp)
  addi sp, sp, 16
  mret
  .popsection
)");

namespace {

inline void ClearTrapState() {
  trap_count  = 0;
  trap_mcause = 0;
  asm volatile("csrw vstart, zero");
}

// Test 1: vmv.s.x, vmv.x.s, and vfmv.s.f (RVV 1.0 §16.1–16.2).
// result_words layout (3 words each: value, post_vstart, traps):
//   [0..2]:   1a vmv.s.x  e32,m1,vl=4,vstart=4 (vstart == vl == VLMAX)
//   [3..5]:   1b vmv.s.x  e32,m1,vl=2,vstart=2
//   [6..8]:   1c vmv.s.x  e32,m1,vl=4,vstart=1
//   [9..11]:  1d vmv.s.x  e32,m1,vl=0,vstart=0
//   [12..14]: 1e vmv.x.s  e32,m1,vl=4,vstart=4
//   [15..17]: 1f vmv.x.s  e32,m1,vl=0,vstart=0
//   [18..20]: 1g vfmv.s.f e32,m1,vl=4,vstart=4
//   [21..23]: 1h vfmv.s.f e32,m1,vl=4,vstart=1
//   [24..26]: 1i vfmv.s.f e32,m1,vl=0,vstart=0
void RunTestScalarMoves() {
  uint32_t out_elem = 0;
  uint32_t post_vs  = 0;

  // 1a: vmv.s.x with e32, m1, vl=4, vstart=4 (vstart == vl == VLMAX).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv.s.x v8, t2 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "v8", "vl", "vtype");
  result_words[0] = out_elem;
  result_words[1] = post_vs;
  result_words[2] = trap_count;

  // 1b: vmv.s.x with vl=2, vstart=2 (vstart == vl < VLMAX).
  ClearTrapState();
  asm volatile(
      "li t0, 2 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "li t1, 2 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv.s.x v8, t2 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "v8", "vl", "vtype");
  result_words[3] = out_elem;
  result_words[4] = post_vs;
  result_words[5] = trap_count;

  // 1c: vmv.s.x with vl=4, vstart=1 (0 < vstart < vl, elem 0 is prestart).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "li t1, 1 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv.s.x v8, t2 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "v8", "vl", "vtype");
  result_words[6] = out_elem;
  result_words[7] = post_vs;
  result_words[8] = trap_count;

  // 1d: vmv.s.x with vl=0, vstart=0.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t0, 0 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t2, 0x33333333 \n\t"
      "vmv.s.x v8, t2 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "v8", "vl", "vtype");
  result_words[9]  = out_elem;
  result_words[10] = post_vs;
  result_words[11] = trap_count;

  // 1e: vmv.x.s executes even when vstart >= vl (e32, m1, vl=4, vstart=4).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      "csrr %[pvs], vstart \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "vl", "vtype");
  result_words[12] = out_elem;
  result_words[13] = post_vs;
  result_words[14] = trap_count;

  // 1f: vmv.x.s executes even when vl == 0.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t0, 0 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      "csrr %[pvs], vstart \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "vl", "vtype");
  result_words[15] = out_elem;
  result_words[16] = post_vs;
  result_words[17] = trap_count;

  // 1g: vfmv.s.f with vl=4, vstart=4.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "fmv.w.x ft0, t2 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vfmv.s.f v8, ft0 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "ft0", "v8", "vl", "vtype");
  result_words[18] = out_elem;
  result_words[19] = post_vs;
  result_words[20] = trap_count;

  // 1h: vfmv.s.f with vl=4, vstart=1.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "fmv.w.x ft0, t2 \n\t"
      "li t1, 1 \n\t"
      "csrw vstart, t1 \n\t"
      "vfmv.s.f v8, ft0 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "ft0", "v8", "vl", "vtype");
  result_words[21] = out_elem;
  result_words[22] = post_vs;
  result_words[23] = trap_count;

  // 1i: vfmv.s.f with vl=0, vstart=0.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.s.x v8, t1 \n\t"
      "li t2, 0x33333333 \n\t"
      "fmv.w.x ft0, t2 \n\t"
      "li t0, 0 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "vfmv.s.f v8, ft0 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "t2", "ft0", "v8", "vl", "vtype");
  result_words[24] = out_elem;
  result_words[25] = post_vs;
  result_words[26] = trap_count;
}

// Test 2: Whole-register and unit-stride load/store with vstart >= evl/vl (RVV 1.0 §5.4, §7.9).
// result_words layout:
//   [0..2]:   2a vl1re32.v vstart=4 (evl=4):               v8[0], post_vstart, traps
//   [3..5]:   2b vs1r.v    vstart=16 (evl=16):             dst_buf[0], post_vstart, traps
//   [6..8]:   2c vl1re32.v vstart=5 (> evl=4):             v8[0], post_vstart, traps
//   [9..11]:  2d vl1re32.v vstart=64, unmapped addr:       v8[0], post_vstart, traps
//   [12..14]: 2e vle32.v   e32,m1,vl=2,vstart=3:           v8[0], post_vstart, traps
//   [15..17]: 2f vle32.v   e32,m1,vl=4,vstart=64,unmapped: v8[0], post_vstart, traps
void RunTestWholeRegLdSt() {
  uint32_t out_elem = 0;
  uint32_t post_vs  = 0;

  // 2a: vl1re32.v with vstart=4 (evl=4) must not modify v8 and clears vstart.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vl1re32.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      : [ptr] "r"(mem_buf)
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[0] = out_elem;
  result_words[1] = post_vs;
  result_words[2] = trap_count;

  // 2b: vs1r.v with vstart=16 (evl=16) must not modify dst_buf and clears vstart.
  dst_buf[0] = 0x55555555U;
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 16 \n\t"
      "csrw vstart, t1 \n\t"
      "vs1r.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      : [pvs] "=&r"(post_vs)
      : [ptr] "r"(dst_buf)
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[3] = dst_buf[0];
  result_words[4] = post_vs;
  result_words[5] = trap_count;

  // 2c: vl1re32.v with vstart=5 (> evl=4) must not assert/deadlock in Lsu.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 5 \n\t"
      "csrw vstart, t1 \n\t"
      "vl1re32.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      : [ptr] "r"(mem_buf)
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[6] = out_elem;
  result_words[7] = post_vs;
  result_words[8] = trap_count;

  // 2d: vl1re32.v with vstart=64 (>= evl=4) on an unmapped address must not
  //     wrap startCell modulo 256 or issue a faulting bus read.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 64 \n\t"
      "csrw vstart, t1 \n\t"
      "vl1re32.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      : [ptr] "r"(reinterpret_cast<const uint32_t *>(0xA0000000U))
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[9]  = out_elem;
  result_words[10] = post_vs;
  result_words[11] = trap_count;

  // 2e: vle32.v with e32,m1,vl=2,vstart=3 (endCell=8 < startCell=12 < unreachableCell=16)
  //     must not overlap isPreStart and isTail in MuxUpTo1H.
  ClearTrapState();
  asm volatile(
      "li t0, 2 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 3 \n\t"
      "csrw vstart, t1 \n\t"
      "vle32.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      : [ptr] "r"(mem_buf)
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[12] = out_elem;
  result_words[13] = post_vs;
  result_words[14] = trap_count;

  // 2f: vle32.v with e32,m1,vl=4,vstart=64 on an unmapped address must not wrap
  //     normalStartCell modulo 256 or issue a faulting bus read.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 64 \n\t"
      "csrw vstart, t1 \n\t"
      "vle32.v v8, (%[ptr]) \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[elem], v8 \n\t"
      : [elem] "=&r"(out_elem), [pvs] "=&r"(post_vs)
      : [ptr] "r"(reinterpret_cast<const uint32_t *>(0xA0000000U))
      : "t0", "t1", "v8", "vl", "vtype", "memory");
  result_words[15] = out_elem;
  result_words[16] = post_vs;
  result_words[17] = trap_count;
}

// Test 3: Whole-register move (vmv1r.v, vmv2r.v) with vstart >= evl (RVV 1.0 §16.6 no-op).
// result_words layout:
//   [0..2]: 3a vmv1r.v SEW=32, vstart=4 (evl=4):   v8[0], post_vstart, traps
//   [3..6]: 3b vmv2r.v SEW=32, vstart=32 (evl=8):  v8[0], v9[0], post_vstart, traps
void RunTestWholeRegMove() {
  uint32_t v8_elem = 0;
  uint32_t v9_elem = 0;
  uint32_t post_vs = 0;

  // 3a: vmv1r.v with SEW=32, vstart=4 == evl.
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 0x33333333 \n\t"
      "vmv.v.x v9, t1 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv1r.v v8, v9 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[e8], v8 \n\t"
      : [e8] "=&r"(v8_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "v9", "vl", "vtype");
  result_words[0] = v8_elem;
  result_words[1] = post_vs;
  result_words[2] = trap_count;

  // 3b: vmv2r.v with SEW=32, vstart=32 >= evl=8 (also exercises uop_vstart truncation).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 0x44444444 \n\t"
      "vmv.v.x v9, t1 \n\t"
      "li t1, 0x33333333 \n\t"
      "vmv.v.x v10, t1 \n\t"
      "vmv.v.x v11, t1 \n\t"
      "li t1, 32 \n\t"
      "csrw vstart, t1 \n\t"
      "vmv2r.v v8, v10 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[e8], v8 \n\t"
      "vmv.x.s %[e9], v9 \n\t"
      : [e8] "=&r"(v8_elem), [e9] "=&r"(v9_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "v9", "v10", "v11", "vl", "vtype");
  result_words[3] = v8_elem;
  result_words[4] = v9_elem;
  result_words[5] = post_vs;
  result_words[6] = trap_count;
}

// Test 4: vadd.vv with vstart == VLMAX-1, vstart == VLMAX, and vstart == 32 wrap-around.
// result_words layout:
//   [0..5]:   4a e32,m1,vl=4,vstart=3:  v8[0..3], post_vstart, traps
//   [6..11]:  4b e32,m1,vl=4,vstart=4:  v8[0..3], post_vstart, traps
//   [12..15]: 4c e32,m2,vl=8,vstart=32: v8[0], v9[0], post_vstart, traps
void RunTestVstartGeVlmax() {
  uint32_t post_vs = 0;
  uint32_t v8_elem = 0;
  uint32_t v9_elem = 0;

  // 4a: vstart = 3 == VLMAX - 1 (partial update: v8[0..2]=1, v8[3]=5).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "vmv.v.i v8, 1 \n\t"
      "vmv.v.i v9, 2 \n\t"
      "vmv.v.i v10, 3 \n\t"
      "li t1, 3 \n\t"
      "csrw vstart, t1 \n\t"
      "vadd.vv v8, v9, v10 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vse32.v v8, (%[out]) \n\t"
      : [pvs] "=&r"(post_vs)
      : [out] "r"(&result_words[0])
      : "t0", "t1", "v8", "v9", "v10", "vl", "vtype", "memory");
  result_words[4] = post_vs;
  result_words[5] = trap_count;

  // 4b: vadd.vv with e32, m1, vl=4, vstart=4 == VLMAX (no-op).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x11111111 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "vmv.v.i v9, 2 \n\t"
      "vmv.v.i v10, 3 \n\t"
      "li t1, 4 \n\t"
      "csrw vstart, t1 \n\t"
      "vadd.vv v8, v9, v10 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vse32.v v8, (%[out]) \n\t"
      : [pvs] "=&r"(post_vs)
      : [out] "r"(&result_words[6])
      : "t0", "t1", "v8", "v9", "v10", "vl", "vtype", "memory");
  result_words[10] = post_vs;
  result_words[11] = trap_count;

  // 4c: e32, m2, vl=8, vstart=32 (bit-truncation wrap-around regression:
  //     uop_vstart must not wrap to 0 and corrupt v9).
  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x11111111 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 0x22222222 \n\t"
      "vmv.v.x v9, t1 \n\t"
      "li t0, 8 \n\t"
      "vsetvli x0, t0, e32, m2, ta, ma \n\t"
      "vmv.v.i v10, 3 \n\t"
      "vmv.v.i v12, 4 \n\t"
      "li t1, 32 \n\t"
      "csrw vstart, t1 \n\t"
      "vadd.vv v8, v10, v12 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[e8], v8 \n\t"
      "vmv.x.s %[e9], v9 \n\t"
      : [e8] "=&r"(v8_elem), [e9] "=&r"(v9_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "v9", "v10", "v11", "v12", "v13", "vl", "vtype");
  result_words[12] = v8_elem;
  result_words[13] = v9_elem;
  result_words[14] = post_vs;
  result_words[15] = trap_count;
}

// Test 5: Legal vadd.vv with vl <= vstart < VLMAX under REDUCE_LMUL=1:
// e32, m2 (VLMAX=8), vl=2 (reduced_lmul=m1 -> uop_index_max=0), vstart=5 (uop_vstart_raw=1).
// result_words layout:
//   [0..3]: v8[0], v9[0], post_vstart, traps
void RunTestLegalReduceLmulVstart() {
  uint32_t post_vs = 0;
  uint32_t v8_elem = 0;
  uint32_t v9_elem = 0;

  ClearTrapState();
  asm volatile(
      "li t0, 4 \n\t"
      "vsetvli x0, t0, e32, m1, ta, ma \n\t"
      "li t1, 0x55555555 \n\t"
      "vmv.v.x v8, t1 \n\t"
      "li t1, 0x66666666 \n\t"
      "vmv.v.x v9, t1 \n\t"
      "li t0, 2 \n\t"
      "vsetvli x0, t0, e32, m2, ta, ma \n\t"
      "vmv.v.i v10, 2 \n\t"
      "vmv.v.i v12, 3 \n\t"
      "li t1, 5 \n\t"
      "csrw vstart, t1 \n\t"
      "vadd.vv v8, v10, v12 \n\t"
      "csrr %[pvs], vstart \n\t"
      "vmv.x.s %[e8], v8 \n\t"
      "vmv.x.s %[e9], v9 \n\t"
      : [e8] "=&r"(v8_elem), [e9] "=&r"(v9_elem), [pvs] "=&r"(post_vs)
      :
      : "t0", "t1", "v8", "v9", "v10", "v11", "v12", "v13", "vl", "vtype");
  result_words[0] = v8_elem;
  result_words[1] = v9_elem;
  result_words[2] = post_vs;
  result_words[3] = trap_count;
}

}  // namespace

int main() {
  asm volatile(
      "la t0, vstart_special_trap_handler \n\t"
      "csrw mtvec, t0 \n\t"
      :
      :
      : "t0");

  switch (test_id) {
    case 1:
      RunTestScalarMoves();
      break;
    case 2:
      RunTestWholeRegLdSt();
      break;
    case 3:
      RunTestWholeRegMove();
      break;
    case 4:
      RunTestVstartGeVlmax();
      break;
    case 5:
      RunTestLegalReduceLmulVstart();
      break;
    default:
      break;
  }
  return 0;
}
