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

extern "C" {
void isr_wrapper(void);

// a4 holds expected mepc, a3 holds expected mtval (faulting instruction word),
// a2 counts traps taken, and s0 holds a sentinel that must not be overwritten.
__attribute__((naked, aligned(4))) void isr_wrapper(void) {
  asm volatile(
      "csrr t0, mcause \n"
      "li t1, 2 \n"
      "bne t0, t1, 1f \n"
      "csrr t0, mepc \n"
      "bne t0, a4, 1f \n"
      "csrr t1, mtval \n"
      "bne t1, a3, 1f \n"
      "li t1, 0x55aa1234 \n"
      "bne s0, t1, 1f \n"
      "addi a2, a2, 1 \n"
      "addi t0, t0, 4 \n"
      "csrw mepc, t0 \n"
      "mret \n"
      "1: ebreak \n");
}
}  // extern "C"

int main(int argc, char **argv) {
  asm volatile("csrw mtvec, %0" ::"rK"((uint32_t)(&isr_wrapper)));

  // Accessing debug-mode CSRs (0x7b0..0x7b3) from M-mode must raise an
  // illegal-instruction exception (mcause = 2) with mtval = inst.
  asm volatile(
      "li a2, 0 \n"
      "li s0, 0x55aa1234 \n"
      "li t2, 0x12345678 \n"

      // dcsr (0x7b0): csrrs s0, 0x7b0, zero (0x7b002473); csrrw zero, 0x7b0, t2 (0x7b039073)
      "la a4, 2f \n"
      "lw a3, 0(a4) \n"
      "2: .insn i 0x73, 0x2, s0, zero, 0x7b0 \n"
      "la a4, 3f \n"
      "lw a3, 0(a4) \n"
      "3: .insn i 0x73, 0x1, zero, t2, 0x7b0 \n"

      // dpc (0x7b1): csrrs s0, 0x7b1, zero; csrrw zero, 0x7b1, t2
      "la a4, 4f \n"
      "lw a3, 0(a4) \n"
      "4: .insn i 0x73, 0x2, s0, zero, 0x7b1 \n"
      "la a4, 5f \n"
      "lw a3, 0(a4) \n"
      "5: .insn i 0x73, 0x1, zero, t2, 0x7b1 \n"

      // dscratch0 (0x7b2): csrrs s0, 0x7b2, zero; csrrw zero, 0x7b2, t2
      "la a4, 6f \n"
      "lw a3, 0(a4) \n"
      "6: .insn i 0x73, 0x2, s0, zero, 0x7b2 \n"
      "la a4, 7f \n"
      "lw a3, 0(a4) \n"
      "7: .insn i 0x73, 0x1, zero, t2, 0x7b2 \n"

      // dscratch1 (0x7b3): csrrs s0, 0x7b3, zero; csrrci zero, 0x7b3, 1
      "la a4, 8f \n"
      "lw a3, 0(a4) \n"
      "8: .insn i 0x73, 0x2, s0, zero, 0x7b3 \n"
      "la a4, 9f \n"
      "lw a3, 0(a4) \n"
      "9: .insn i 0x73, 0x7, zero, x1, 0x7b3 \n"

      "li t0, 8 \n"
      "bne a2, t0, 10f \n"
      "li t0, 0x55aa1234 \n"
      "bne s0, t0, 10f \n"
      "j 11f \n"
      "10: ebreak \n"
      "11: \n"
      :
      :
      : "a2", "a3", "a4", "s0", "t0", "t1", "t2", "memory");

  return 0;
}
