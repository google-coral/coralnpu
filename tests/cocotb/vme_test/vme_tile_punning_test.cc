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
//
// Directed tests for Zvt tile punning (TEW=8/16/32 cross-width aliasing)
// and partial-dimension vtzero (including tk == 0) across TEW=8 and TEW=16.

#include <riscv_vector.h>
#include <stddef.h>
#include <stdint.h>

#include "vme_test_utils.h"

extern "C" {

// Up to 4 physical TEW=8 tiles (4 * 256 = 1024 bytes) for input/output buffers.
// out_buf holds up to 4 views (2048 bytes):
//   [0..511]    : view 0 (e.g., EEW16 row readback, 512 bytes)
//   [512..1023] : view 1 (e.g., EEW16 col readback, 512 bytes)
//   [1024..2047]: view 2 (e.g., EEW32 row readback, 1024 bytes)
alignas(16) uint8_t in_buf[1024] __attribute__((section(".data")))  = {};
alignas(16) uint8_t out_buf[2048] __attribute__((section(".data"))) = {};

uint32_t trap_count  = 0;
uint32_t last_mcause = 0;

__attribute__((interrupt)) void isr_handler(void) {
  trap_count++;
  uint32_t mcause_val;
  asm volatile("csrr %[mcause_val], mcause" : [mcause_val] "=r"(mcause_val));
  last_mcause = mcause_val;

  uint32_t mepc_val;
  asm volatile("csrr %[mepc_val], mepc" : [mepc_val] "=r"(mepc_val));
  mepc_val += 4;
  asm volatile("csrw mepc, %[mepc_val]" ::[mepc_val] "r"(mepc_val));
}

static inline uint32_t make_tss(uint32_t tile, uint32_t pattern, uint32_t slice) {
  return ((tile & 0xFu) << 27) | ((pattern & 1u) << 24) | (slice & 0xFu);
}

static __attribute__((noinline)) void vme_configure_dim(uint32_t tm, uint32_t tk, uint32_t mtwiden,
                                                        uint32_t sew_code, uint32_t tn) {
  uint32_t mtype = MtypeValue(tm, tk, mtwiden);
  uint32_t vtype = 0xC0u | ((sew_code & 0x7u) << 3);
  asm volatile(
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype] \n"  // msetmtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[tn], x0 \n"           // msettn
      :
      : [mtype] "r"(mtype), [vtype] "r"(vtype), [tn] "r"(tn)
      : "vl", "vtype");
}

static __attribute__((noinline)) void vtle8_slices(uint32_t tile, uint32_t pattern,
                                                   const uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss       = make_tss(tile, pattern, s);
    const uint8_t *ptr = buf + s * 16;
    asm volatile(".insn r 0b0000111, 0b111, 0b0001001, zero, %[ptr], %[tss] \n"  // vtle8
                 :
                 : [ptr] "r"(ptr), [tss] "r"(tss), "m"(*(const uint8_t(*)[16])ptr));
  }
}

static __attribute__((noinline)) void vtse8_slices(uint32_t tile, uint32_t pattern, uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss = make_tss(tile, pattern, s);
    uint8_t *ptr = buf + s * 16;
    asm volatile(".insn r 0b0100111, 0b111, 0b0001001, zero, %[ptr], %[tss] \n"  // vtse8
                 : "=m"(*(uint8_t(*)[16])ptr)
                 : [ptr] "r"(ptr), [tss] "r"(tss));
  }
}

static __attribute__((noinline)) void vtle16_slices(uint32_t tile, uint32_t pattern,
                                                    const uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss       = make_tss(tile, pattern, s);
    const uint8_t *ptr = buf + s * 32;
    asm volatile(".insn r 0b0000111, 0b111, 0b0011001, zero, %[ptr], %[tss] \n"  // vtle16
                 :
                 : [ptr] "r"(ptr), [tss] "r"(tss), "m"(*(const uint8_t(*)[32])ptr));
  }
}

static __attribute__((noinline)) void vtse16_slices(uint32_t tile, uint32_t pattern, uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss = make_tss(tile, pattern, s);
    uint8_t *ptr = buf + s * 32;
    asm volatile(".insn r 0b0100111, 0b111, 0b0011001, zero, %[ptr], %[tss] \n"  // vtse16
                 : "=m"(*(uint8_t(*)[32])ptr)
                 : [ptr] "r"(ptr), [tss] "r"(tss));
  }
}

static __attribute__((noinline)) void vtse32_slices(uint32_t tile, uint32_t pattern, uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss = make_tss(tile, pattern, s);
    uint8_t *ptr = buf + s * 64;
    asm volatile(".insn r 0b0100111, 0b111, 0b0101001, zero, %[ptr], %[tss] \n"  // vtse32
                 : "=m"(*(uint8_t(*)[64])ptr)
                 : [ptr] "r"(ptr), [tss] "r"(tss));
  }
}

static __attribute__((noinline)) void vtmv_vt_e16_slices(uint32_t tile, uint32_t pattern,
                                                         uint8_t *buf) {
  for (uint32_t s = 0; s < 16; ++s) {
    uint32_t tss = make_tss(tile, pattern, s);
    uint8_t *ptr = buf + s * 32;
    asm volatile(
        ".insn r 0b1010111, 0b110, 0b0100001, x4, %[tss], x31 \n"  // vtmv.v.t
        "vse16.v v4, (%[ptr]) \n"
        : "=m"(*(uint8_t(*)[32])ptr)
        : [ptr] "r"(ptr), [tss] "r"(tss)
        : "v4", "v5");
  }
}

// -----------------------------------------------------------------------------
// Subtest 1: Write mt0..mt3 via vtle8 rows, read back as TEW=16 rows, TEW=16
// cols, and TEW=32 rows to verify Zvt cross-TEW punning aliasing.
// -----------------------------------------------------------------------------
VME_SUBTEST(test_punning_e8_row_to_e16_e32) {
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  for (uint32_t t = 0; t < 4; ++t) {
    vtle8_slices(t, /*pattern=*/0, in_buf + t * 256);
  }

  // Read mt0 (physical mt0..mt1) via vtse16 rows -> out_buf[0..511] and cols -> out_buf[512..1023]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtse16_slices(/*tile=*/0, /*pattern=*/0, out_buf);
  vtse16_slices(/*tile=*/0, /*pattern=*/1, out_buf + 512);

  // Read mt0 (physical mt0..mt3) via vtse32 rows -> out_buf[1024..2047]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/2, /*tn=*/16);
  vtse32_slices(/*tile=*/0, /*pattern=*/0, out_buf + 1024);
}

// -----------------------------------------------------------------------------
// Subtest 2: Write mt0..mt3 via vtle8 cols (and exercise vtmv.t.v/vtmv.v.t on
// EEW8), then read back via vtse8 rows, vtse16 rows, and vtse32 rows.
// -----------------------------------------------------------------------------
VME_SUBTEST(test_punning_e8_col_to_e16_e32) {
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  // Exercise vtmv.t.v column write path for mt0 (mtype already has SEW8/LMUL1/vl=16).
  for (uint32_t c = 0; c < 16; ++c) {
    uint32_t tss       = make_tss(/*tile=*/0, /*pattern=*/1, c);
    const uint8_t *ptr = in_buf + c * 16;
    asm volatile(
        "vle8.v v4, (%[ptr]) \n"
        ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x4 \n"  // vtmv.t.v
        :
        : [ptr] "r"(ptr), [tss] "r"(tss), "m"(*(const uint8_t(*)[16])ptr)
        : "v4");
  }
  for (uint32_t t = 1; t < 4; ++t) {
    vtle8_slices(t, /*pattern=*/1, in_buf + t * 256);
  }

  // Read mt0 via vtmv.v.t rows -> out_buf[0..255]
  for (uint32_t r = 0; r < 16; ++r) {
    uint32_t tss = make_tss(/*tile=*/0, /*pattern=*/0, r);
    uint8_t *ptr = out_buf + r * 16;
    asm volatile(
        ".insn r 0b1010111, 0b110, 0b0100001, x4, %[tss], x31 \n"  // vtmv.v.t
        "vse8.v v4, (%[ptr]) \n"
        : "=m"(*(uint8_t(*)[16])ptr)
        : [ptr] "r"(ptr), [tss] "r"(tss)
        : "v4");
  }

  // Read mt0 via vtse16 rows -> out_buf[512..1023]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtse16_slices(/*tile=*/0, /*pattern=*/0, out_buf + 512);

  // Read mt0 via vtse32 rows -> out_buf[1024..2047]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/2, /*tn=*/16);
  vtse32_slices(/*tile=*/0, /*pattern=*/0, out_buf + 1024);
}

// -----------------------------------------------------------------------------
// Subtest 3: Write mt0 (EEW16 rows via vtmv.t.v, exercising RVVI mtIdxVld) and
// mt2 (EEW16 cols via vtle16), then read back via vtse8 rows/cols and vtse32.
// -----------------------------------------------------------------------------
VME_SUBTEST(test_punning_e16_to_e8_e32) {
  // Write mt0 (physical mt0..mt1) via vtmv.t.v EEW16 rows (mtype has SEW16/LMUL2/vl=16)
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  for (uint32_t r = 0; r < 16; ++r) {
    const uint8_t *ptr = in_buf + r * 32;
    uint32_t tss       = make_tss(/*tile=*/0, /*pattern=*/0, r);
    asm volatile(
        "vle16.v v4, (%[ptr]) \n"
        ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x4 \n"  // vtmv.t.v
        :
        : [ptr] "r"(ptr), [tss] "r"(tss), "m"(*(const uint8_t(*)[32])ptr)
        : "v4", "v5");
  }

  // Write mt2 (physical mt2..mt3) via vtle16 cols from in_buf[512..1023]
  vtle16_slices(/*tile=*/2, /*pattern=*/1, in_buf + 512);

  // Read physical mt0..mt1 via vtse8 rows -> out_buf[0..511] and mt2..mt3 cols ->
  // out_buf[512..1023]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  for (uint32_t t = 0; t < 2; ++t) {
    vtse8_slices(t, /*pattern=*/0, out_buf + t * 256);
    vtse8_slices(t + 2, /*pattern=*/1, out_buf + 512 + t * 256);
  }

  // Read mt0 (physical mt0..mt3) via vtse32 rows -> out_buf[1024..2047]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/2, /*tn=*/16);
  vtse32_slices(/*tile=*/0, /*pattern=*/0, out_buf + 1024);
}

// -----------------------------------------------------------------------------
// Subtest 4: Partial-dimension vtzero (tm=11, tn=9, tk=0) at EEW8 and EEW16.
// Crosses the TE/2=8 half-tile boundary and verifies vtzero ignores tk == 0.
// -----------------------------------------------------------------------------
VME_SUBTEST(test_vtzero_partial_e8_e16) {
  // Pre-fill mt0 (EEW8) from in_buf[0..255]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  vtle8_slices(/*tile=*/0, /*pattern=*/0, in_buf);
  // vtzero mt0 with tm=11, tn=9, tk=0 at EEW8 (SEW=8, mtwiden=1)
  vme_configure_dim(/*tm=*/11, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/9);
  asm volatile(".word %0 \n" ::"i"(ZvtVtzeroWord(/*tile=*/0)) : "memory");

  // Store full mt0 via vtse8 rows -> out_buf[0..255]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  vtse8_slices(/*tile=*/0, /*pattern=*/0, out_buf);

  // Pre-fill mt4 (physical mt4..mt5, EEW16) from in_buf[256..767]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtle16_slices(/*tile=*/4, /*pattern=*/0, in_buf + 256);
  // vtzero mt4 with tm=11, tn=9, tk=0 at EEW16 (SEW=16, mtwiden=1)
  vme_configure_dim(/*tm=*/11, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/9);
  asm volatile(".word %0 \n" ::"i"(ZvtVtzeroWord(/*tile=*/4)) : "memory");

  // Store full mt4 via vtse16 rows -> out_buf[512..1023]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtse16_slices(/*tile=*/4, /*pattern=*/0, out_buf + 512);
}

// -----------------------------------------------------------------------------
// Subtest 5: Partial-vl (tn=11) and nonzero-vstart (vstart=3) writes across
// EEW8 row/col (vtle8), EEW16 row (vtle16), and EEW16 col (vtmv.t.v), plus
// EEW16 vtmv.v.t row and col readback, verifying Zvt bodyTn lane masks.
// -----------------------------------------------------------------------------
VME_SUBTEST(test_punning_partial_vl_vstart_e8_e16) {
  // Pre-fill mt0 (EEW8) from in_buf[0..255]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  vtle8_slices(/*tile=*/0, /*pattern=*/0, in_buf);

  // Overwrite mt0 row 9 and col 5 with vstart=3, tn=11 (crosses TE/2=8 boundary).
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/11);
  {
    uint32_t tss_row9  = make_tss(/*tile=*/0, /*pattern=*/0, /*slice=*/9);
    const uint8_t *ptr = in_buf + 256;
    asm volatile(
        "csrw vstart, %[vs] \n"
        ".insn r 0b0000111, 0b111, 0b0001001, zero, %[ptr], %[tss] \n"  // vtle8 row
        :
        : [vs] "r"(3u), [ptr] "r"(ptr), [tss] "r"(tss_row9), "m"(*(const uint8_t(*)[16])ptr));
  }
  {
    uint32_t tss_col5  = make_tss(/*tile=*/0, /*pattern=*/1, /*slice=*/5);
    const uint8_t *ptr = in_buf + 272;
    asm volatile(
        "csrw vstart, %[vs] \n"
        ".insn r 0b0000111, 0b111, 0b0001001, zero, %[ptr], %[tss] \n"  // vtle8 col
        :
        : [vs] "r"(3u), [ptr] "r"(ptr), [tss] "r"(tss_col5), "m"(*(const uint8_t(*)[16])ptr));
  }

  // Store full mt0 via vtse8 rows -> out_buf[0..255]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/0, /*tn=*/16);
  vtse8_slices(/*tile=*/0, /*pattern=*/0, out_buf);

  // Pre-fill mt2 (physical mt2..mt3, EEW16) from in_buf[512..1023]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtle16_slices(/*tile=*/2, /*pattern=*/0, in_buf + 512);

  // Overwrite mt2 row 9 via vtle16 and col 6 via vtmv.t.v with vstart=3, tn=11.
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/11);
  {
    uint32_t tss_row9  = make_tss(/*tile=*/2, /*pattern=*/0, /*slice=*/9);
    const uint8_t *ptr = in_buf + 288;
    asm volatile(
        "csrw vstart, %[vs] \n"
        ".insn r 0b0000111, 0b111, 0b0011001, zero, %[ptr], %[tss] \n"  // vtle16 row
        :
        : [vs] "r"(3u), [ptr] "r"(ptr), [tss] "r"(tss_row9), "m"(*(const uint8_t(*)[32])ptr));
  }
  {
    uint32_t tss_col6  = make_tss(/*tile=*/2, /*pattern=*/1, /*slice=*/6);
    const uint8_t *ptr = in_buf + 320;
    asm volatile(
        "vle16.v v4, (%[ptr]) \n"
        "csrw vstart, %[vs] \n"
        ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x4 \n"  // vtmv.t.v col
        :
        : [vs] "r"(3u), [ptr] "r"(ptr), [tss] "r"(tss_col6), "m"(*(const uint8_t(*)[32])ptr)
        : "v4", "v5");
  }

  // Read full mt2 via vtmv.v.t rows -> out_buf[512..1023] and cols -> out_buf[1024..1535]
  vme_configure_dim(/*tm=*/16, /*tk=*/0, /*mtwiden=*/1, /*sew_code=*/1, /*tn=*/16);
  vtmv_vt_e16_slices(/*tile=*/2, /*pattern=*/0, out_buf + 512);
  vtmv_vt_e16_slices(/*tile=*/2, /*pattern=*/1, out_buf + 1024);
}

volatile test_func_t test_fn __attribute__((section(".data"))) = nullptr;

static void run_and_check_standalone(test_func_t fn) {
  for (uint32_t i = 0; i < 2048; ++i) {
    out_buf[i] = 0;
  }
  fn();
  // Load all 2048 bytes of out_buf into vector registers so 3-way RVVI
  // lockstep verifies every byte across RTL, MPACT, and Spike.
  size_t vl = __riscv_vsetvl_e32m4(16);
  for (uint32_t offset = 0; offset < 2048; offset += 64) {
    vuint32m4_t v_chk =
        __riscv_vle32_v_u32m4(reinterpret_cast<const uint32_t *>(out_buf + offset), vl);
    asm volatile("" : : "vr"(v_chk) : "memory");
  }
}

int main(int argc, char **argv) {
  asm volatile("csrw mtvec, %[isr]" ::[isr] "r"(&isr_handler));

  trap_count  = 0;
  last_mcause = 0;

  if (test_fn != nullptr) {
    test_fn();
  } else {
    for (uint32_t i = 0; i < 1024; ++i) {
      // Nonzero deterministic pattern so every element is distinguishable.
      uint8_t v = static_cast<uint8_t>(((i * 37u + 13u) ^ (i >> 2)) | 1u);
      in_buf[i] = v;
    }
    for (const test_func_t *fn = __start_vme_subtests; fn < __stop_vme_subtests; ++fn) {
      run_and_check_standalone(*fn);
    }
  }

  return trap_count != 0 ? 1 : 0;
}

}  // extern "C"
