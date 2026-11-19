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

#include <cstdint>

volatile uint32_t valid_words[3] = {0x11223344u, 0x99aabbccu, 0x40000000u};

extern "C" {
void isr_wrapper(void);

// a4 holds expected mepc, a3 holds expected mtval, a2 counts traps taken.
// s0, s1, and ft0 hold sentinel values that faulting loads must not overwrite.
__attribute__((naked, aligned(4))) void isr_wrapper(void) {
  asm volatile(
      "csrr t0, mcause \n"
      "li t1, 5 \n"
      "bne t0, t1, 1f \n"
      "csrr t0, mepc \n"
      "bne t0, a4, 1f \n"
      "csrr t1, mtval \n"
      "bne t1, a3, 1f \n"
      "li t1, 0x55aa1234 \n"
      "bne s0, t1, 1f \n"
      "li t1, 0xcafebabe \n"
      "bne s1, t1, 1f \n"
      "fmv.x.w t2, ft0 \n"
      "li t1, 0x3f800000 \n"
      "bne t2, t1, 1f \n"
      "addi a2, a2, 1 \n"
      "addi t0, t0, 4 \n"
      "csrw mepc, t0 \n"
      "mret \n"
      "1: ebreak \n");
}
}  // extern "C"

int main(int argc, char **argv) {
  asm volatile("csrw mtvec, %0" ::"rK"((uint32_t)(&isr_wrapper)));

  // Faulting scalar integer and floating-point loads must preserve their
  // destination registers and leave scoreboards clear for subsequent loads.
  asm volatile(
      "li a0, 0xA0000000 \n"
      "li a2, 0 \n"
      "li s0, 0x55aa1234 \n"
      "li s1, 0xcafebabe \n"
      "li t0, 0x3f800000 \n"
      "fmv.w.x ft0, t0 \n"

      "mv a3, a0 \n"
      "la a4, 2f \n"
      "2: lw s0, 0(a0) \n"
      "csrr zero, mcycle \n"

      "la a4, 3f \n"
      "3: lh s0, 0(a0) \n"
      "csrr zero, mcycle \n"

      "la a4, 4f \n"
      "4: lhu s0, 0(a0) \n"
      "csrr zero, mcycle \n"

      "la a4, 5f \n"
      "5: lb s0, 0(a0) \n"
      "csrr zero, mcycle \n"

      "la a4, 6f \n"
      "6: lbu s0, 0(a0) \n"
      "csrr zero, mcycle \n"

      // Cross-16B-line unaligned word load into s1.
      "addi a3, a0, 14 \n"
      "la a4, 7f \n"
      "7: lw s1, 14(a0) \n"
      "csrr zero, mcycle \n"

      // Floating-point word load into ft0.
      "mv a3, a0 \n"
      "la a4, 8f \n"
      "8: flw ft0, 0(a0) \n"
      "csrr zero, mcycle \n"

      "li t0, 7 \n"
      "bne a2, t0, 9f \n"
      "li t0, 0x55aa1234 \n"
      "bne s0, t0, 9f \n"
      "li t0, 0xcafebabe \n"
      "bne s1, t0, 9f \n"
      "fmv.x.w t1, ft0 \n"
      "li t0, 0x3f800000 \n"
      "bne t1, t0, 9f \n"

      // Verify subsequent valid loads into s0, s1, and ft0 complete cleanly.
      "lw s0, 0(%0) \n"
      "lw s1, 4(%0) \n"
      "flw ft0, 8(%0) \n"
      "li t0, 0x11223344 \n"
      "bne s0, t0, 9f \n"
      "li t0, 0x99aabbcc \n"
      "bne s1, t0, 9f \n"
      "fmv.x.w t1, ft0 \n"
      "li t0, 0x40000000 \n"
      "bne t1, t0, 9f \n"
      "j 10f \n"
      "9: ebreak \n"
      "10: \n"
      :
      : "r"(valid_words)
      : "a0", "a2", "a3", "a4", "s0", "s1", "t0", "t1", "t2", "ft0", "memory");

  return 0;
}
