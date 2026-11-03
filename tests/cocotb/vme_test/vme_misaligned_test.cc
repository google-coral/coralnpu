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

#include <riscv_vector.h>

#include <cstdint>

#include "vme_test_utils.h"

extern "C" {

alignas(16) uint8_t in_buf[256] __attribute__((section(".data")));
alignas(16) uint8_t out_buf[256] __attribute__((section(".data")));

volatile uint32_t trap_count __attribute__((section(".data")))   = 0;
volatile uint32_t last_mcause __attribute__((section(".data")))  = 0;
volatile uint32_t last_mtval __attribute__((section(".data")))   = 0;
volatile uint32_t last_mepc __attribute__((section(".data")))    = 0;
volatile uint32_t fail_mask __attribute__((section(".data")))    = 0;
volatile uint32_t fail_subtest __attribute__((section(".data"))) = 0xFFFFFFFFu;
volatile uint32_t subtests_run __attribute__((section(".data"))) = 0;

// Recoverable trap handler: captures mcause/mtval/mepc, increments trap_count,
// advances mepc past the 4-byte faulting instruction, and returns via mret.
__attribute__((interrupt)) void isr_handler(void) {
  uint32_t mcause, mtval, mepc;
  asm volatile(
      "csrr %[mcause], mcause\n"
      "csrr %[mtval], mtval\n"
      "csrr %[mepc], mepc\n"
      : [mcause] "=r"(mcause), [mtval] "=r"(mtval), [mepc] "=r"(mepc));
  last_mcause = mcause;
  last_mtval  = mtval;
  last_mepc   = mepc;
  trap_count  = trap_count + 1;
  mepc += 4;
  asm volatile("csrw mepc, %0" : : "r"(mepc));
}

static inline void record_failure(uint32_t id) {
  if (fail_subtest == 0xFFFFFFFFu) {
    fail_subtest = id;
  }
  fail_mask = fail_mask | (1u << (id & 31u));
}

static void init_buffers() {
  for (int i = 0; i < 128; ++i) {
    in_buf[i]  = static_cast<uint8_t>((i * 7 + 0x11) & 0xFF);
    out_buf[i] = 0xA5u;
  }
}

// -----------------------------------------------------------------------------
// 1. Misaligned vtle16.v (row & col) -> mcause = 4, mtval = addr, tile untouched, mret recovers
// -----------------------------------------------------------------------------
VME_SUBTEST(test_vtle16_misaligned) {
  init_buffers();
  uint32_t mtype = (16 << 10) | 2;
  uint32_t vtype = 0xC0u | (1u << 3) | 1u;  // e16, m2
  uint32_t tn    = 16;

  for (int col = 0; col <= 1; ++col) {
    uint32_t sub_id = col ? 1u : 0u;
    uint32_t tss    = col ? (1u << 24) : 0u;
    // Pre-fill tile slice 0 with sentinel 0x55AA via vtmv.t.v
    size_t vl                             = __riscv_vsetvl_e16m2(16);
    register vuint16m2_t v_sent asm("v8") = __riscv_vmv_v_x_u16m2(0x55AAu, vl);
    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x8\n"  // vtmv.t.v
        :
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [tss] "r"(tss), "vr"(v_sent)
        : "vl", "vtype");

    uintptr_t bad_addr = reinterpret_cast<uintptr_t>(in_buf) + 1u;
    uint32_t prev      = trap_count;
    last_mcause        = 0;
    last_mtval         = 0;
    asm volatile(".insn r 0b0000111, 0b111, 0b0011001, zero, %[addr], %[tss]\n"  // vtle16
                 :
                 : [addr] "r"(bad_addr), [tss] "r"(tss)
                 : "memory");

    // Read back tile slice 0 to verify it stayed 0x55AA (untouched by misaligned load!)
    register vuint16m2_t v_check asm("v12");
    asm volatile(".insn r 0b1010111, 0b110, 0b0100001, x12, %[tss], x31\n"  // vtmv.v.t
                 : "=vr"(v_check)
                 : [tss] "r"(tss));
    uint16_t check_words[16];
    __riscv_vse16_v_u16m2(check_words, v_check, vl);

    bool ok = (trap_count == prev + 1u) && (last_mcause == 4u) &&
              (last_mtval == static_cast<uint32_t>(bad_addr));
    for (int i = 0; i < 16; ++i) {
      if (check_words[i] != 0x55AAu) {
        ok = false;
      }
    }

    // Verify aligned vtle16 succeeds cleanly right after mret recovery!
    uintptr_t good_addr = reinterpret_cast<uintptr_t>(in_buf) + 2u;
    uint32_t prev2      = trap_count;
    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        ".insn r 0b0000111, 0b111, 0b0011001, zero, %[addr], %[tss]\n"
        ".insn r 0b1010111, 0b110, 0b0100001, x12, %[tss], x31\n"
        : "=vr"(v_check)
        :
        [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [addr] "r"(good_addr), [tss] "r"(tss)
        : "vl", "vtype", "memory");
    __riscv_vse16_v_u16m2(check_words, v_check, __riscv_vsetvl_e16m2(16));
    if (trap_count != prev2) {
      ok = false;
    }
    const uint16_t *expected = reinterpret_cast<const uint16_t *>(in_buf + 2);
    for (int i = 0; i < 16; ++i) {
      if (check_words[i] != expected[i]) {
        ok = false;
      }
    }

    subtests_run = subtests_run + 1u;
    if (!ok) {
      record_failure(sub_id);
    }
  }
}

// -----------------------------------------------------------------------------
// 2. Misaligned vtle32.v (offsets +1, +2, +3) -> mcause = 4, mtval = addr
// -----------------------------------------------------------------------------
VME_SUBTEST(test_vtle32_misaligned) {
  init_buffers();
  uint32_t mtype = (16 << 10) | 1;
  uint32_t vtype = 0xC0u | (2u << 3) | 2u;  // e32, m4
  uint32_t tn    = 16;

  for (uint32_t off = 1; off <= 3; ++off) {
    uint32_t sub_id = 1u + off;  // 2, 3, 4
    uint32_t tss    = (off == 2) ? (1u << 24) : 0u;

    size_t vl                             = __riscv_vsetvl_e32m4(16);
    register vuint32m4_t v_sent asm("v8") = __riscv_vmv_v_x_u32m4(0xCAFEBABEu, vl);
    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x8\n"
        :
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [tss] "r"(tss), "vr"(v_sent)
        : "vl", "vtype");

    uintptr_t bad_addr = reinterpret_cast<uintptr_t>(in_buf) + off;
    uint32_t prev      = trap_count;
    last_mcause        = 0;
    last_mtval         = 0;
    asm volatile(".insn r 0b0000111, 0b111, 0b0101001, zero, %[addr], %[tss]\n"  // vtle32
                 :
                 : [addr] "r"(bad_addr), [tss] "r"(tss)
                 : "memory");

    register vuint32m4_t v_check asm("v12");
    asm volatile(".insn r 0b1010111, 0b110, 0b0100001, x12, %[tss], x31\n"
                 : "=vr"(v_check)
                 : [tss] "r"(tss));
    uint32_t check_words[16];
    __riscv_vse32_v_u32m4(check_words, v_check, vl);

    bool ok = (trap_count == prev + 1u) && (last_mcause == 4u) &&
              (last_mtval == static_cast<uint32_t>(bad_addr));
    for (int i = 0; i < 16; ++i) {
      if (check_words[i] != 0xCAFEBABEu) {
        ok = false;
      }
    }

    subtests_run = subtests_run + 1u;
    if (!ok) {
      record_failure(sub_id);
    }
  }
}

// -----------------------------------------------------------------------------
// 3. Misaligned vtse16.v & vtse32.v -> mcause = 6, mtval = addr, memory untouched,
//    no zvt 4-uop deadlock, and subsequent aligned vtse succeeds!
// -----------------------------------------------------------------------------
VME_SUBTEST(test_vtse16_and_vtse32_misaligned) {
  init_buffers();

  // 3a. vtse16 at out_buf + 1 (row & col) -> sub_id 5, 6
  {
    uint32_t mtype = (16 << 10) | 2;
    uint32_t vtype = 0xC0u | (1u << 3) | 1u;
    uint32_t tn    = 16;
    for (int col = 0; col <= 1; ++col) {
      init_buffers();
      uint32_t sub_id = 5u + col;
      uint32_t tss    = col ? (1u << 24) : 0u;
      size_t vl       = __riscv_vsetvl_e16m2(16);
      register vuint16m2_t v_in asm("v8") =
          __riscv_vle16_v_u16m2(reinterpret_cast<const uint16_t *>(in_buf), vl);
      uintptr_t bad_addr = reinterpret_cast<uintptr_t>(out_buf) + 1u;
      uint32_t prev      = trap_count;
      last_mcause        = 0;
      last_mtval         = 0;

      asm volatile(
          ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
          ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
          ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x8\n"
          ".insn r 0b0100111, 0b111, 0b0011001, zero, %[addr], %[tss]\n"  // vtse16
          :
          : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [addr] "r"(bad_addr),
            [tss] "r"(tss), "vr"(v_in)
          : "vl", "vtype", "memory");

      bool ok = (trap_count == prev + 1u) && (last_mcause == 6u) &&
                (last_mtval == static_cast<uint32_t>(bad_addr));
      for (int i = 0; i < 128; ++i) {
        if (out_buf[i] != 0xA5u) {
          ok = false;
        }
      }

      // Subsequent aligned vtse16 must succeed cleanly!
      uintptr_t good_addr = reinterpret_cast<uintptr_t>(out_buf) + 4u;
      uint32_t prev2      = trap_count;
      asm volatile(
          ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
          ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
          ".insn r 0b0100111, 0b111, 0b0011001, zero, %[addr], %[tss]\n"
          :
          : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [addr] "r"(good_addr),
            [tss] "r"(tss)
          : "vl", "vtype", "memory");
      if (trap_count != prev2) {
        ok = false;
      }
      for (int i = 0; i < 32; ++i) {
        if (out_buf[4 + i] != in_buf[i]) {
          ok = false;
        }
      }

      subtests_run = subtests_run + 1u;
      if (!ok) {
        record_failure(sub_id);
      }
    }
  }

  // 3b. vtse32 (4 uops!) at out_buf + 1, +2, +3 -> sub_id 7, 8, 9
  {
    uint32_t mtype = (16 << 10) | 1;
    uint32_t vtype = 0xC0u | (2u << 3) | 2u;
    uint32_t tn    = 16;
    for (uint32_t off = 1; off <= 3; ++off) {
      init_buffers();
      uint32_t sub_id = 6u + off;  // 7, 8, 9
      uint32_t tss    = (off == 3) ? (1u << 24) : 0u;
      size_t vl       = __riscv_vsetvl_e32m4(16);
      register vuint32m4_t v_in asm("v8") =
          __riscv_vle32_v_u32m4(reinterpret_cast<const uint32_t *>(in_buf), vl);
      uintptr_t bad_addr = reinterpret_cast<uintptr_t>(out_buf) + off;
      uint32_t prev      = trap_count;
      last_mcause        = 0;
      last_mtval         = 0;

      asm volatile(
          ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
          ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
          ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x8\n"
          ".insn r 0b0100111, 0b111, 0b0101001, zero, %[addr], %[tss]\n"  // vtse32
          :
          : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [addr] "r"(bad_addr),
            [tss] "r"(tss), "vr"(v_in)
          : "vl", "vtype", "memory");

      bool ok = (trap_count == prev + 1u) && (last_mcause == 6u) &&
                (last_mtval == static_cast<uint32_t>(bad_addr));
      for (int i = 0; i < 128; ++i) {
        if (out_buf[i] != 0xA5u) {
          ok = false;
        }
      }

      // Subsequent aligned vtse32 must succeed cleanly (proving all 4 uops of the
      // trapped vtse32 were flushed out of zvt / u_vmelsu_rs)!
      uintptr_t good_addr = reinterpret_cast<uintptr_t>(out_buf) + 8u;
      uint32_t prev2      = trap_count;
      asm volatile(
          ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
          ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
          ".insn r 0b0100111, 0b111, 0b0101001, zero, %[addr], %[tss]\n"
          :
          : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [addr] "r"(good_addr),
            [tss] "r"(tss)
          : "vl", "vtype", "memory");
      if (trap_count != prev2) {
        ok = false;
      }
      for (int i = 0; i < 64; ++i) {
        if (out_buf[8 + i] != in_buf[i]) {
          ok = false;
        }
      }

      subtests_run = subtests_run + 1u;
      if (!ok) {
        record_failure(sub_id);
      }
    }
  }
}

// -----------------------------------------------------------------------------
// 4. Edge cases (Zvt §1.1.6):
//    - vtle8 / vtse8 at odd addresses (base + 1, +2, +3): MUST NOT trap!
//    - vtle16/vtle32/vtse16/vtse32 at misaligned base + 1 when vl == 0: MUST NOT trap!
//    - vtle16/vtse32 at misaligned base + 1 when vstart >= tn: MUST NOT trap!
//    - vtle16/vtle32/vtse32 with 0 < vstart < tn at misaligned base: MUST trap with
//      mtval == base + vstart * elem_bytes!
// -----------------------------------------------------------------------------
VME_SUBTEST(test_vme_alignment_edge_cases) {
  init_buffers();

  // 4a (sub_id 10): vtle8 & vtse8 at odd address (+1) MUST NOT trap and transfer 16B!
  {
    uint32_t mtype    = (16 << 10) | 3;
    uint32_t vtype    = 0xC0u;
    uint32_t tn       = 16;
    uint32_t tss      = 0;
    uintptr_t odd_in  = reinterpret_cast<uintptr_t>(in_buf) + 1u;
    uintptr_t odd_out = reinterpret_cast<uintptr_t>(out_buf) + 3u;
    uint32_t prev     = trap_count;

    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        ".insn r 0b0000111, 0b111, 0b0001001, zero, %[in_p], %[tss]\n"   // vtle8
        ".insn r 0b0100111, 0b111, 0b0001001, zero, %[out_p], %[tss]\n"  // vtse8
        :
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [in_p] "r"(odd_in),
          [out_p] "r"(odd_out), [tss] "r"(tss)
        : "vl", "vtype", "memory");

    bool ok = (trap_count == prev) && (out_buf[0] == 0xA5u) && (out_buf[2] == 0xA5u) &&
              (out_buf[19] == 0xA5u);
    for (int i = 0; i < 16; ++i) {
      if (out_buf[3 + i] != in_buf[1 + i]) {
        ok = false;
      }
    }
    subtests_run = subtests_run + 1u;
    if (!ok) {
      record_failure(10u);
    }
  }

  // 4b (sub_id 11): vl == 0 misaligned vtle16/vtle32/vtse16/vtse32 MUST NOT trap!
  {
    init_buffers();
    uint32_t mtype    = (16 << 10) | 1;
    uint32_t vtype    = 0xC0u | (2u << 3) | 2u;
    uint32_t zero_tn  = 0;
    uint32_t tss      = 0;
    uintptr_t bad_in  = reinterpret_cast<uintptr_t>(in_buf) + 1u;
    uintptr_t bad_out = reinterpret_cast<uintptr_t>(out_buf) + 1u;
    uint32_t prev     = trap_count;

    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        ".insn r 0b0000111, 0b111, 0b0011001, zero, %[in_p], %[tss]\n"   // vtle16 (vl=0)
        ".insn r 0b0000111, 0b111, 0b0101001, zero, %[in_p], %[tss]\n"   // vtle32 (vl=0)
        ".insn r 0b0100111, 0b111, 0b0011001, zero, %[out_p], %[tss]\n"  // vtse16 (vl=0)
        ".insn r 0b0100111, 0b111, 0b0101001, zero, %[out_p], %[tss]\n"  // vtse32 (vl=0)
        :
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(zero_tn), [in_p] "r"(bad_in),
          [out_p] "r"(bad_out), [tss] "r"(tss)
        : "vl", "vtype", "memory");

    bool ok = (trap_count == prev);
    for (int i = 0; i < 64; ++i) {
      if (out_buf[i] != 0xA5u) {
        ok = false;
      }
    }
    subtests_run = subtests_run + 1u;
    if (!ok) {
      record_failure(11u);
    }
  }

  // 4c (sub_id 12): vstart >= tn (tn=4, vstart=4 and vstart=6) misaligned MUST NOT trap, resets
  // vstart=0!
  {
    init_buffers();
    uint32_t mtype    = (16 << 10) | 1;
    uint32_t vtype    = 0xC0u | (2u << 3) | 2u;
    uint32_t tn       = 4;
    uint32_t vs4      = 4;
    uint32_t vs6      = 6;
    uint32_t tss      = 0;
    uintptr_t bad_in  = reinterpret_cast<uintptr_t>(in_buf) + 1u;
    uintptr_t bad_out = reinterpret_cast<uintptr_t>(out_buf) + 2u;
    uint32_t prev     = trap_count;
    uint32_t post_vs1 = 99u, post_vs2 = 99u;

    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        "csrw vstart, %[vs4]\n"
        ".insn r 0b0000111, 0b111, 0b0011001, zero, %[in_p], %[tss]\n"  // vtle16 (vstart=4 >= tn=4)
        "csrr %[pvs1], vstart\n"
        "csrw vstart, %[vs6]\n"
        ".insn r 0b0100111, 0b111, 0b0101001, zero, %[out_p], %[tss]\n"  // vtse32 (vstart=6 >=
                                                                         // tn=4)
        "csrr %[pvs2], vstart\n"
        : [pvs1] "=r"(post_vs1), [pvs2] "=r"(post_vs2)
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [vs4] "r"(vs4), [vs6] "r"(vs6),
          [in_p] "r"(bad_in), [out_p] "r"(bad_out), [tss] "r"(tss)
        : "vl", "vtype", "memory");

    bool ok      = (trap_count == prev) && (post_vs1 == 0u) && (post_vs2 == 0u);
    subtests_run = subtests_run + 1u;
    if (!ok) {
      record_failure(12u);
    }
  }

  // 4d (sub_id 13): 0 < vstart < tn misaligned vtle16 & vtse32 MUST trap with mtval = base + vstart
  // * elem_bytes!
  {
    init_buffers();
    uint32_t mtype    = (16 << 10) | 1;
    uint32_t vtype    = 0xC0u | (2u << 3) | 2u;
    uint32_t tn       = 8;
    uint32_t vs3      = 3;
    uint32_t vs2      = 2;
    uint32_t tss      = 0;
    uintptr_t bad_in  = reinterpret_cast<uintptr_t>(in_buf) + 1u;
    uintptr_t bad_out = reinterpret_cast<uintptr_t>(out_buf) + 3u;

    uint32_t prev1 = trap_count;
    asm volatile(
        ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"
        ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0\n"
        "csrw vstart, %[vs3]\n"
        ".insn r 0b0000111, 0b111, 0b0011001, zero, %[in_p], %[tss]\n"  // vtle16: mtval = bad_in +
                                                                        // 3*2
        :
        : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn), [vs3] "r"(vs3), [in_p] "r"(bad_in),
          [tss] "r"(tss)
        : "vl", "vtype", "memory");
    bool ok1 = (trap_count == prev1 + 1u) && (last_mcause == 4u) &&
               (last_mtval == static_cast<uint32_t>(bad_in + 3u * 2u));

    uint32_t prev2 = trap_count;
    asm volatile(
        "csrw vstart, %[vs2]\n"
        ".insn r 0b0100111, 0b111, 0b0101001, zero, %[out_p], %[tss]\n"  // vtse32: mtval = bad_out
                                                                         // + 2*4
        :
        : [vs2] "r"(vs2), [out_p] "r"(bad_out), [tss] "r"(tss)
        : "memory");
    bool ok2 = (trap_count == prev2 + 1u) && (last_mcause == 6u) &&
               (last_mtval == static_cast<uint32_t>(bad_out + 2u * 4u));

    subtests_run = subtests_run + 1u;
    if (!(ok1 && ok2)) {
      record_failure(13u);
    }
  }
}

volatile test_func_t test_fn __attribute__((section(".data"))) = nullptr;

int main() {
  trap_count   = 0;
  last_mcause  = 0;
  last_mtval   = 0;
  last_mepc    = 0;
  fail_mask    = 0;
  fail_subtest = 0xFFFFFFFFu;
  subtests_run = 0;

  asm volatile("csrw mtvec, %[isr]" : : [isr] "r"((uintptr_t)(&isr_handler)));

  if (test_fn != nullptr) {
    test_fn();
  } else {
    for (const test_func_t *fn = __start_vme_subtests; fn < __stop_vme_subtests; ++fn) {
      (*fn)();
    }
  }

  return 0;
}

}  // extern "C"
