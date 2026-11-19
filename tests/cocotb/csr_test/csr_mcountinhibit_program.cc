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

struct McountinhibitResults {
  uint32_t reset_val;
  uint32_t warl_val;
  uint32_t cy_inhibit_lo;
  uint32_t cy_inhibit_hi;
  uint32_t ir_delta_during_cy_inhibit;
  uint32_t ir_delta_during_ir_inhibit;
  uint32_t cy_delta_during_ir_inhibit;
  uint32_t resume_cy_delta;
  uint32_t resume_ir_delta;
};

McountinhibitResults mcountinhibit_results __attribute__((section(".data"))) = {};

int main(int argc, char **argv) {
  uint32_t val = 0;

  // 1. Read reset value of mcountinhibit (0x320).
  asm volatile("csrr %0, 0x320" : "=r"(val));
  mcountinhibit_results.reset_val = val;

  // 2. Write all ones and verify WARL legalization (only CY bit 0 and IR bit 2).
  uint32_t all_ones = 0xffffffffu;
  asm volatile("csrw 0x320, %0" : : "r"(all_ones));
  asm volatile("csrr %0, 0x320" : "=r"(val));
  mcountinhibit_results.warl_val = val;

  // 3. Inhibit CY only (bit 0 = 1, bit 2 = 0): mcycle must freeze across wrap boundary,
  //    while minstret continues incrementing.
  uint32_t cy_only = 0x1u;
  uint32_t wrap_lo = 0xfffffffeu;
  uint32_t wrap_hi = 0x00000007u;
  uint32_t ir0 = 0, ir1 = 0, cy_lo = 0, cy_hi = 0;
  asm volatile(
      "csrw 0x320, %4\n\t"
      "csrw mcycle, %5\n\t"
      "csrw mcycleh, %6\n\t"
      "csrr %0, minstret\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "csrr %1, minstret\n\t"
      "csrr %2, mcycle\n\t"
      "csrr %3, mcycleh\n\t"
      : "=r"(ir0), "=r"(ir1), "=r"(cy_lo), "=r"(cy_hi)
      : "r"(cy_only), "r"(wrap_lo), "r"(wrap_hi)
      : "memory");
  mcountinhibit_results.cy_inhibit_lo              = cy_lo;
  mcountinhibit_results.cy_inhibit_hi              = cy_hi;
  mcountinhibit_results.ir_delta_during_cy_inhibit = ir1 - ir0;

  // 4. Inhibit IR only (bit 2 = 1, bit 0 = 0): minstret must freeze while mcycle advances.
  uint32_t ir_only = 0x4u;
  uint32_t cy0 = 0, cy1 = 0;
  asm volatile(
      "csrw 0x320, %4\n\t"
      "csrr %0, minstret\n\t"
      "csrr %2, mcycle\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "csrr %1, minstret\n\t"
      "csrr %3, mcycle\n\t"
      : "=r"(ir0), "=r"(ir1), "=r"(cy0), "=r"(cy1)
      : "r"(ir_only)
      : "memory");
  mcountinhibit_results.ir_delta_during_ir_inhibit = ir1 - ir0;
  mcountinhibit_results.cy_delta_during_ir_inhibit = cy1 - cy0;

  // 5. Clear mcountinhibit (0x0): both mcycle and minstret resume incrementing.
  asm volatile(
      "csrw 0x320, zero\n\t"
      "csrr %0, minstret\n\t"
      "csrr %2, mcycle\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "nop\n\t"
      "csrr %1, minstret\n\t"
      "csrr %3, mcycle\n\t"
      : "=r"(ir0), "=r"(ir1), "=r"(cy0), "=r"(cy1)
      :
      : "memory");
  mcountinhibit_results.resume_ir_delta = ir1 - ir0;
  mcountinhibit_results.resume_cy_delta = cy1 - cy0;

  return 0;
}
