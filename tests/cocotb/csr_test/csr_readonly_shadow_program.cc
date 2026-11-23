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

struct ShadowCsrResults {
  uint32_t cycle_lo;
  uint32_t cycle_hi;
  uint32_t instret_lo;
  uint32_t instret_hi;
  uint32_t live_cycle_delta;
  uint32_t live_instret_delta;
  uint32_t trap_count;
  uint32_t bad_mcause_mask;
  uint32_t post_trap_cycle_lo;
  uint32_t post_trap_instret_lo;
};

volatile ShadowCsrResults shadow_csr_results __attribute__((section(".data"))) = {};

extern "C" void shadow_trap_handler(void);
asm(".section .text\n"
    ".balign 4\n"
    ".global shadow_trap_handler\n"
    "shadow_trap_handler:\n"
    "  addi sp, sp, -16\n"
    "  sw t0, 0(sp)\n"
    "  sw t1, 4(sp)\n"
    "  sw t2, 8(sp)\n"
    "  la t0, shadow_csr_results\n"
    "  lw t1, 24(t0)\n"
    "  addi t1, t1, 1\n"
    "  sw t1, 24(t0)\n"
    "  csrr t2, mcause\n"
    "  li t1, 2\n"
    "  beq t2, t1, 1f\n"
    "  lw t1, 28(t0)\n"
    "  ori t1, t1, 1\n"
    "  sw t1, 28(t0)\n"
    "1:\n"
    "  csrr t1, mepc\n"
    "  addi t1, t1, 4\n"
    "  csrw mepc, t1\n"
    "  lw t0, 0(sp)\n"
    "  lw t1, 4(sp)\n"
    "  lw t2, 8(sp)\n"
    "  addi sp, sp, 16\n"
    "  mret\n");

int main(int argc, char **argv) {
  // 1. Freeze mcycle & minstret via mcountinhibit (0x320 = 0x5), write known 64-bit patterns,
  //    and read back through unprivileged read-only shadows (rdcycle[h], rdinstret[h]).
  uint32_t inhibit_both = 0x5u;
  uint32_t exp_cy_lo    = 0x55667788u;
  uint32_t exp_cy_hi    = 0x11223344u;
  uint32_t exp_ir_lo    = 0xddeeff00u;
  uint32_t exp_ir_hi    = 0x99aabbccu;

  asm volatile("csrw 0x320, %0" : : "r"(inhibit_both));
  asm volatile("csrw mcycle, %0" : : "r"(exp_cy_lo));
  asm volatile("csrw mcycleh, %0" : : "r"(exp_cy_hi));
  asm volatile("csrw minstret, %0" : : "r"(exp_ir_lo));
  asm volatile("csrw minstreth, %0" : : "r"(exp_ir_hi));

  uint32_t cy_lo = 0, cy_hi = 0, ir_lo = 0, ir_hi = 0;
  asm volatile("rdcycle %0" : "=r"(cy_lo));
  asm volatile("rdcycleh %0" : "=r"(cy_hi));
  asm volatile("rdinstret %0" : "=r"(ir_lo));
  asm volatile("rdinstreth %0" : "=r"(ir_hi));

  shadow_csr_results.cycle_lo   = cy_lo;
  shadow_csr_results.cycle_hi   = cy_hi;
  shadow_csr_results.instret_lo = ir_lo;
  shadow_csr_results.instret_hi = ir_hi;

  // 2. Unfreeze counters and verify live increments are visible through rdcycle / rdinstret.
  uint32_t c0 = 0, c1 = 0, i0 = 0, i1 = 0;
  asm volatile(
      "csrw 0x320, zero\n\t"
      "rdcycle %0\n\t"
      "rdinstret %2\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "rdcycle %1\n\t"
      "rdinstret %3\n\t"
      : "=r"(c0), "=r"(c1), "=r"(i0), "=r"(i1)
      :
      : "memory");
  shadow_csr_results.live_cycle_delta   = c1 - c0;
  shadow_csr_results.live_instret_delta = i1 - i0;

  // 3. Freeze again and verify writes to cycle/cycleh/instret/instreth AND reads of
  //    unimplemented time/timeh (0xc01/0xc81) trap with Illegal Instruction (mcause=2)
  //    without modifying mcycle/minstret.
  asm volatile("csrw 0x320, %0" : : "r"(inhibit_both));
  asm volatile("csrw mcycle, %0" : : "r"(exp_cy_lo));
  asm volatile("csrw minstret, %0" : : "r"(exp_ir_lo));

  uintptr_t handler_addr = reinterpret_cast<uintptr_t>(&shadow_trap_handler);
  asm volatile("csrw mtvec, %0" : : "r"(handler_addr));

  uint32_t dummy = 0xdeadbeefu;
  asm volatile("csrw 0xc00, %0" : : "r"(dummy) : "memory");          // CSRRW rs1!=0 -> trap 1
  asm volatile("csrrw %0, 0xc00, zero" : "=r"(dummy) : : "memory");  // CSRRW rs1=x0 -> trap 2
  asm volatile("csrrwi %0, 0xc02, 0" : "=r"(dummy) : : "memory");    // CSRRWI uimm=0 -> trap 3
  asm volatile("csrsi 0xc00, 1" : : : "memory");                     // CSRRSI uimm=1 -> trap 4
  asm volatile("csrw 0xc80, %0" : : "r"(dummy) : "memory");          // CSRRW cycleh -> trap 5
  asm volatile("csrw 0xc02, %0" : : "r"(dummy) : "memory");          // CSRRW instret -> trap 6
  asm volatile("csrci 0xc02, 1" : : : "memory");                     // CSRRCI uimm=1 -> trap 7
  asm volatile("csrw 0xc82, %0" : : "r"(dummy) : "memory");          // CSRRW instreth -> trap 8
  asm volatile("csrrsi %0, 0xc00, 0" : "=r"(cy_lo) : : "memory");    // CSRRSI uimm=0 -> NO trap
  asm volatile("csrrci %0, 0xc02, 0" : "=r"(ir_lo) : : "memory");    // CSRRCI uimm=0 -> NO trap
  asm volatile("rdtime %0" : "=r"(dummy) : : "memory");              // read time (0xc01) -> trap 9
  asm volatile("rdtimeh %0" : "=r"(dummy) : : "memory");  // read timeh (0xc81) -> trap 10

  asm volatile("rdcycle %0" : "=r"(cy_lo));
  asm volatile("rdinstret %0" : "=r"(ir_lo));
  shadow_csr_results.post_trap_cycle_lo   = cy_lo;
  shadow_csr_results.post_trap_instret_lo = ir_lo;

  asm volatile("csrw 0x320, zero");
  return 0;
}
