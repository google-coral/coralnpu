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

// vtfmm 0*inf raises NV. After the op drains, csrw fflags,zero must stick:
// a later frflags must read 0. The 3-way co-sim compares the frflags GPR.

#include <cstdint>

#include "vme_test_utils.h"

#define TE 16

uint32_t a[TE] __attribute__((aligned(64)));
uint32_t b[TE] __attribute__((aligned(64)));
volatile uint32_t result;

int main(int argc, char **argv) {
  for (uint32_t i = 0; i < TE; i++) {
    a[i] = 0x00000000u;  // 0.0
    b[i] = 0x7F800000u;  // +inf
  }
  // fp32 shape: SEW32/LMUL4, mtwiden=1, tk=1.
  vme_msetmtype(MtypeValue(TE, /*tk=*/1, /*mtwiden=*/1), /*vtype=*/0xD2);
  (void)vme_msettn(TE);
  asm volatile(".word %0" : : "i"(ZvtVtzeroWord(0)) : "memory");
  asm volatile(
      "vle32.v v8,  (%0)\n"
      "vle32.v v16, (%1)\n"
      :
      : "r"(&a[0]), "r"(&b[0])
      : "v8", "v9", "v10", "v11", "v16", "v17", "v18", "v19", "memory");

  uint32_t flags;
  uint32_t n = 200;
  asm volatile(
      ".word %2\n"        // vtfmm.tvv mt0, v8, v16  (0 * inf -> NV)
      "csrr t0, vxsat\n"  // vxsat reads stall until rvvIdle: drain
      "1: addi %1, %1, -1\n"
      "   bnez %1, 1b\n"  // let any in-flight pulse land
      "csrw fflags, zero\n"
      "csrr t0, vxsat\n"
      "frflags %0\n"  // expected 0x00; buggy RTL gives 0x10
      : "=r"(flags), "+r"(n)
      : "i"(ZvtMatmulFpWord(0))
      : "t0", "memory");
  result = flags;
  return flags == 0 ? 0 : 1;
}
