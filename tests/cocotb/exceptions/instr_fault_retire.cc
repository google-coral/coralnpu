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

volatile uint32_t prologue_saved   = 0;
volatile uint32_t prologue_saved_2 = 0;
volatile uint32_t dtcm_scratch     = 0;

extern "C" {
void isr_wrapper(void);

// Starts with a non-CSR store (matching a standard interrupt handler register
// save prologue) to verify that retiring an instruction access fault does not
// flush the first instructions of the trap handler or discard the jump's link.
__attribute__((naked, aligned(16))) void isr_wrapper(void) {
  asm volatile(
      "sw a1, 0(a0) \n"
      "addi a2, a2, 1 \n"
      "csrr t0, mcause \n"
      "li t1, 1 \n"
      "bne t0, t1, 1f \n"
      "csrr t0, mepc \n"
      "li t1, 0x40000000 \n"
      "bne t0, t1, 1f \n"
      "csrr t0, mtval \n"
      "bne t0, t1, 1f \n"
      "bne ra, a4, 1f \n"
      "csrw mepc, ra \n"
      "mret \n"
      "1: ebreak \n");
}
}  // extern "C"

int main(int argc, char **argv) {
  asm volatile("csrw mtvec, %0" ::"rK"((uint32_t)(&isr_wrapper)));

  asm volatile(
      // Case 1: direct jalr to unmapped 0x40000000 with immediate ISR prologue
      // store.
      "mv a0, %0 \n"
      "li a1, 0x55aa1234 \n"
      "li a2, 0 \n"
      "li ra, 0 \n"
      "li t2, 0x40000000 \n"
      "la a4, 2f \n"
      "jalr ra, 0(t2) \n"
      "2: \n"
      "li t0, 1 \n"
      "bne a2, t0, 3f \n"
      "lw t0, 0(a0) \n"
      "bne t0, a1, 3f \n"
      // Case 2: second fetch fault after mret preceded by a DTCM store and a
      // serialized addi chain (verifying consecutive fetch-fault recovery).
      "mv a0, %1 \n"
      "li a1, 0xa55a4321 \n"
      "mv t3, %2 \n"
      "li t4, 0xcafebabe \n"
      "li t5, 0 \n"
      "la a4, 5f \n"
      ".balign 16 \n"
      "sw t4, 0(t3) \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "addi t5, t5, 1 \n"
      "jalr ra, 0(t2) \n"
      "5: \n"
      "li t0, 2 \n"
      "bne a2, t0, 3f \n"
      "lw t0, 0(a0) \n"
      "bne t0, a1, 3f \n"
      "lw t0, 0(t3) \n"
      "bne t0, t4, 3f \n"
      "li t0, 14 \n"
      "bne t5, t0, 3f \n"
      "j 4f \n"
      "3: ebreak \n"
      "4: \n"
      :
      : "r"(&prologue_saved), "r"(&prologue_saved_2), "r"(&dtcm_scratch)
      : "ra", "a0", "a1", "a2", "a4", "t0", "t1", "t2", "t3", "t4", "t5", "memory");

  return (prologue_saved == 0x55aa1234 && prologue_saved_2 == 0xa55a4321 &&
          dtcm_scratch == 0xcafebabe)
             ? 0
             : 1;
}
