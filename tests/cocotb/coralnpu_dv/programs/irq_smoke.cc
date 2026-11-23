// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//    http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#include <stdint.h>

volatile uint32_t irq_enable __attribute__((section(".data"))) = 0;
volatile uint32_t irq_count                                    = 0;
volatile uint32_t irq_cause                                    = 0;

extern "C" {

__attribute__((interrupt)) void coralnpu_exception_handler(void) {
  uint32_t mcause;
  asm volatile("csrr %0, mcause" : "=r"(mcause));
  if ((mcause >> 31) == 0) {
    asm volatile("ebreak");
  }
  irq_cause = mcause;
  irq_count = irq_count + 1;
  asm volatile("csrc mie, %0" ::"r"((1u << 11) | (1u << 7) | (1u << 3)));
}

}  // extern "C"

int main() {
  asm volatile("csrs mie, %0" ::"r"(irq_enable));
  asm volatile("csrs mstatus, %0" ::"r"(1u << 3));
  asm volatile("wfi");
  while (irq_count == 0) {
  }
  asm volatile("csrc mstatus, %0" ::"r"(1u << 3));
  return 0;
}