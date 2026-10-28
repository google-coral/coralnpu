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

#ifndef TESTS_COCOTB_VME_TEST_VME_GEMM_INT8_KERNEL_H_
#define TESTS_COCOTB_VME_TEST_VME_GEMM_INT8_KERNEL_H_

#include <cstddef>
#include <cstdint>

#include "vme_test_utils.h"

// -----------------------------------------------------------------------------
// VME GEMM Hardware Parameters & Encoding Macros for INT8 (Zvt)
// -----------------------------------------------------------------------------
#define VME_TE   16
#define VME_KMAX 4

// vtype values: altfmt[8] | vma[7] | vta[6] | vsew[5:3] | vlmul[2:0].
static constexpr uint32_t kVtypeSew8Lmul1       = 0x0C0;  // altfmt=0 (unsigned B), SEW8, LMUL1
static constexpr uint32_t kVtypeSew8Lmul1Altfmt = 0x1C0;  // altfmt=1 (signed B),   SEW8, LMUL1
static constexpr uint32_t kVtypeSew32Lmul4      = 0x0D2;  // ta/ma, SEW32, LMUL4

// Format custom Zvt integer matmul instruction word (vtmmu.tvv / vtmms.tvv):
// funct6=111100 (0x3C), vm=1, vs2, vs1, funct3=000 (OPIVV), rd=(tile<<1)|signed_a, opcode=0x77
#define VME_VTMM_WORD(tile, vs2, vs1, signed_a)                                                    \
  (((0x3Cu) << 26) | (1u << 25) | (((vs2) & 0x1Fu) << 20) | (((vs1) & 0x1Fu) << 15) | (0u << 12) | \
   ((((tile) << 1) | ((signed_a) ? 1 : 0)) << 7) | (0x77u))

// Format custom Zvt vtzero instruction word:
// funct6=010000 (0x10), vs2=11110 (30), rs1=0, funct3=110, rd=tile<<1, opcode=0x57
#define VME_VTZERO_WORD(tile)                                                                    \
  (((0x10u) << 26) | (1u << 25) | (30u << 20) | (0u << 15) | (6u << 12) | (((tile) << 1) << 7) | \
   (0x57u))

// -----------------------------------------------------------------------------
// Direct Tile-to-Memory Store Helpers (vtse32, bypassing VRF and ROB)
// -----------------------------------------------------------------------------

// Stores a single tile (up to 16x16 int32 elements) directly from zvt_mt to memory via vtse32.
static inline __attribute__((always_inline)) void vme_readback_tile(uint32_t tile, int32_t *dst,
                                                                    size_t ldc, size_t tm,
                                                                    size_t tn) {
  vme_msetmtype(MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
  (void)vme_msettn(tn);

  uint32_t tss             = tile << 27;
  int32_t *row_ptr         = dst;
  const ptrdiff_t stride_b = static_cast<ptrdiff_t>(ldc) * sizeof(int32_t);

  for (size_t r = 0; r < tm; ++r) {
    asm volatile(
        ".insn r 0b0100111, 0b111, 0b0101001, zero, %[ptr], %[tss]\n\t"  // vtse32
        "addi %[tss], %[tss], 1\n\t"
        "add  %[ptr], %[ptr], %[stride]\n\t"
        : [ptr] "+&r"(row_ptr), [tss] "+&r"(tss)
        : [stride] "r"(stride_b)
        : "memory");
  }
}

// Stores all four 16x16 tiles (mt0, mt4, mt8, mt12) of a 32x32 int32 output matrix directly
// from zvt_mt to DTCM via vtse32 in 16 iterations, bypassing VRF/ROB writes and reads.
static inline __attribute__((always_inline)) void vme_gemm_int8_store_2x2_vtse(
    int32_t *out_ptr, size_t out_stride_elems) {
  int32_t *o00                     = out_ptr;
  int32_t *o01                     = out_ptr + VME_TE;
  int32_t *o10                     = out_ptr + VME_TE * out_stride_elems;
  int32_t *o11                     = out_ptr + VME_TE * out_stride_elems + VME_TE;
  const uint32_t mtype             = MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1);
  const uint32_t vtype             = kVtypeSew32Lmul4;
  uint32_t tss0                    = 0u << 27;
  uint32_t tss1                    = 4u << 27;
  uint32_t tss2                    = 8u << 27;
  uint32_t tss3                    = 12u << 27;
  int m_cnt                        = VME_TE;
  const ptrdiff_t out_stride_bytes = static_cast<ptrdiff_t>(out_stride_elems) * sizeof(int32_t);

  asm volatile(
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n\t"  // msetmtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[te], x0\n\t"           // msettn x0, 16
      "1:\n\t"
      ".insn r 0b0100111, 0b111, 0b0101001, zero, %[o00], %[tss0]\n\t"  // vtse32 mt0[r]
      "addi %[tss0], %[tss0], 1\n\t"
      "add  %[o00],  %[o00],  %[stride]\n\t"
      ".insn r 0b0100111, 0b111, 0b0101001, zero, %[o01], %[tss1]\n\t"  // vtse32 mt4[r]
      "addi %[tss1], %[tss1], 1\n\t"
      "add  %[o01],  %[o01],  %[stride]\n\t"
      ".insn r 0b0100111, 0b111, 0b0101001, zero, %[o10], %[tss2]\n\t"  // vtse32 mt8[r]
      "addi %[tss2], %[tss2], 1\n\t"
      "add  %[o10],  %[o10],  %[stride]\n\t"
      ".insn r 0b0100111, 0b111, 0b0101001, zero, %[o11], %[tss3]\n\t"  // vtse32 mt12[r]
      "addi %[tss3], %[tss3], 1\n\t"
      "add  %[o11],  %[o11],  %[stride]\n\t"
      "addi %[m_cnt], %[m_cnt], -1\n\t"
      "bnez %[m_cnt], 1b\n\t"
      : [o00] "+&r"(o00), [o01] "+&r"(o01), [o10] "+&r"(o10), [o11] "+&r"(o11), [tss0] "+&r"(tss0),
        [tss1] "+&r"(tss1), [tss2] "+&r"(tss2), [tss3] "+&r"(tss3), [m_cnt] "+&r"(m_cnt)
      : [mtype] "r"(mtype), [vtype] "r"(vtype), [te] "r"(VME_TE), [stride] "r"(out_stride_bytes)
      : "vl", "vtype", "memory");
}

// -----------------------------------------------------------------------------
// Optimal 2x2 Multi-Tile Ping-Pong Double-Buffered INT8 Compute Kernel
//
// Uses all 32 vector registers and Zvt's stride-2 EEW8 register addressing:
//   Slot 0: A in v0..v7   (A0 = v0,v2,v4,v6; A1 = v1,v3,v5,v7)
//           B in v8..v15  (B0 = v8,v10,v12,v14; B1 = v9,v11,v13,v15)
//   Slot 1: A in v16..v23 (A0 = v16,v18,v20,v22; A1 = v17,v19,v21,v23)
//           B in v24..v31 (B0 = v24,v26,v28,v30; B1 = v25,v27,v29,v31)
//
// Uses two 128-byte vl8r.v bursts per k=4 block (placed after vtmm0 and vtmm4)
// to minimize LsuV3 LsuSuperSlot setup/teardown overhead while retiring ROB
// writebacks ahead of the next block's vtmm0.
// -----------------------------------------------------------------------------
template <bool kSignedA = true>
static inline __attribute__((always_inline)) void vme_gemm_int8_interleaved_pingpong_compute_only(
    const void *interleaved_a, const void *interleaved_b, size_t K, bool signed_b = true) {
  const uint32_t vtype = signed_b ? kVtypeSew8Lmul1Altfmt : kVtypeSew8Lmul1;
  vme_msetmtype(MtypeValue(/*tm=*/VME_TE, /*tk=*/VME_KMAX, /*mtwiden=*/3), vtype);
  (void)vme_msettm(VME_TE);
  (void)vme_msettn(VME_TE);

  asm volatile(
      ".word %0\n\t"
      ".word %1\n\t"
      ".word %2\n\t"
      ".word %3\n\t"
      :
      : "i"(VME_VTZERO_WORD(0)), "i"(VME_VTZERO_WORD(4)), "i"(VME_VTZERO_WORD(8)),
        "i"(VME_VTZERO_WORD(12))
      : "memory");

  const size_t num_blocks = K / 4;
  if (num_blocks == 0) {
    return;
  }

  const uint8_t *a_ptr   = static_cast<const uint8_t *>(interleaved_a);
  const uint8_t *b_ptr   = static_cast<const uint8_t *>(interleaved_b);
  const size_t num_pairs = num_blocks / 2;
  const size_t rem       = num_blocks % 2;

  // Prologue: Load Block 0 into Slot 0 (A: v0..v7, B: v8..v15)
  asm volatile(
      "vl8r.v v0, (%[a])\n\t"
      "addi   %[a], %[a], 128\n\t"
      "vl8r.v v8, (%[b])\n\t"
      "addi   %[b], %[b], 128\n\t"
      : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
      :
      : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
        "v14", "v15", "memory");

  if (num_pairs > 1) {
    size_t loop_count = num_pairs - 1;
    asm volatile(
        "1:\n\t"
        // Phase 1: Compute Slot 0 (Block 2p), prefetch Slot 1 (Block 2p+1) early so ROB retires
        // before vtmm0_s1
        ".word  %[vtmm0_s0]\n\t"  // mt0  += A0 * B0 (v0, v8)
        "vl8r.v v16, (%[a])\n\t"  // LSU (8 uops): Slot 1 A -> v16..v23
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtmm4_s0]\n\t"  // mt4  += A0 * B1 (v0, v9)
        "vl8r.v v24, (%[b])\n\t"  // LSU (8 uops): Slot 1 B -> v24..v31
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtmm8_s0]\n\t"   // mt8  += A1 * B0 (v1, v8)
        ".word  %[vtmm12_s0]\n\t"  // mt12 += A1 * B1 (v1, v9)

        // Phase 2: Compute Slot 1 (Block 2p+1), prefetch Slot 0 (Block 2p+2) early so ROB retires
        // before vtmm0_s0
        ".word  %[vtmm0_s1]\n\t"  // mt0  += A0 * B0 (v16, v24)
        "vl8r.v v0,  (%[a])\n\t"  // LSU (8 uops): Slot 0 A -> v0..v7
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtmm4_s1]\n\t"  // mt4  += A0 * B1 (v16, v25)
        "vl8r.v v8,  (%[b])\n\t"  // LSU (8 uops): Slot 0 B -> v8..v15
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtmm8_s1]\n\t"   // mt8  += A1 * B0 (v17, v24)
        ".word  %[vtmm12_s1]\n\t"  // mt12 += A1 * B1 (v17, v25)

        "addi %[cnt], %[cnt], -1\n\t"
        "bnez %[cnt], 1b\n\t"
        : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr), [cnt] "+&r"(loop_count)
        : [vtmm0_s0] "i"(VME_VTMM_WORD(0, 0, 8, kSignedA)),
          [vtmm4_s0] "i"(VME_VTMM_WORD(4, 0, 9, kSignedA)),
          [vtmm8_s0] "i"(VME_VTMM_WORD(8, 1, 8, kSignedA)),
          [vtmm12_s0] "i"(VME_VTMM_WORD(12, 1, 9, kSignedA)),
          [vtmm0_s1] "i"(VME_VTMM_WORD(0, 16, 24, kSignedA)),
          [vtmm4_s1] "i"(VME_VTMM_WORD(4, 16, 25, kSignedA)),
          [vtmm8_s1] "i"(VME_VTMM_WORD(8, 17, 24, kSignedA)),
          [vtmm12_s1] "i"(VME_VTMM_WORD(12, 17, 25, kSignedA))
        : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
          "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26",
          "v27", "v28", "v29", "v30", "v31", "memory");
  }

  if (num_pairs >= 1) {
    asm volatile(
        ".word  %[vtmm0_s0]\n\t"
        "vl8r.v v16, (%[a])\n\t"
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtmm4_s0]\n\t"
        "vl8r.v v24, (%[b])\n\t"
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtmm8_s0]\n\t"
        ".word  %[vtmm12_s0]\n\t"

        ".word  %[vtmm0_s1]\n\t"
        ".word  %[vtmm4_s1]\n\t"
        ".word  %[vtmm8_s1]\n\t"
        ".word  %[vtmm12_s1]\n\t"
        : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
        : [vtmm0_s0] "i"(VME_VTMM_WORD(0, 0, 8, kSignedA)),
          [vtmm4_s0] "i"(VME_VTMM_WORD(4, 0, 9, kSignedA)),
          [vtmm8_s0] "i"(VME_VTMM_WORD(8, 1, 8, kSignedA)),
          [vtmm12_s0] "i"(VME_VTMM_WORD(12, 1, 9, kSignedA)),
          [vtmm0_s1] "i"(VME_VTMM_WORD(0, 16, 24, kSignedA)),
          [vtmm4_s1] "i"(VME_VTMM_WORD(4, 16, 25, kSignedA)),
          [vtmm8_s1] "i"(VME_VTMM_WORD(8, 17, 24, kSignedA)),
          [vtmm12_s1] "i"(VME_VTMM_WORD(12, 17, 25, kSignedA))
        : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
          "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26",
          "v27", "v28", "v29", "v30", "v31", "memory");
  }

  if (rem > 0) {
    if (num_pairs > 0) {
      asm volatile(
          "vl8r.v v0, (%[a])\n\t"
          "addi   %[a], %[a], 128\n\t"
          "vl8r.v v8, (%[b])\n\t"
          "addi   %[b], %[b], 128\n\t"
          : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
          :
          : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
            "v14", "v15", "memory");
    }
    asm volatile(
        ".word %[vtmm0_s0]\n\t"
        ".word %[vtmm4_s0]\n\t"
        ".word %[vtmm8_s0]\n\t"
        ".word %[vtmm12_s0]\n\t"
        :
        : [vtmm0_s0] "i"(VME_VTMM_WORD(0, 0, 8, kSignedA)),
          [vtmm4_s0] "i"(VME_VTMM_WORD(4, 0, 9, kSignedA)),
          [vtmm8_s0] "i"(VME_VTMM_WORD(8, 1, 8, kSignedA)),
          [vtmm12_s0] "i"(VME_VTMM_WORD(12, 1, 9, kSignedA))
        : "memory");
  }
}

// Stores all four 16x16 tiles (mt0, mt4, mt8, mt12) of a 32x32 int32 output matrix via paired-row
// vtmv.v.t + whole-register vs8r.v bursts (32 x 128-byte contiguous DTCM stores):
//   - Interleaves (vtmv v0,v4 -> vs8r v0) with (vtmv v8,v12 -> vs8r v8) so ZVT_RS and LsuV3
//     execute concurrently without filling the 4-uop ZVT_RS queue.
//   - Hoists msetmtype/msettn outside the loop with zero vsetvli transitions (vs8r.v ignores
//     vl/vtype), achieving 98.6% of the LsuSuperSlot hardware store floor.
static inline __attribute__((always_inline)) void vme_gemm_int8_store_paired_rows_2x2(
    int32_t *out_ptr, size_t out_stride_elems) {
  int32_t *o_ptr0                  = out_ptr;
  int32_t *o_ptr1                  = out_ptr + VME_TE * out_stride_elems;
  const uint32_t mtype             = MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1);
  const uint32_t vtype             = kVtypeSew32Lmul4;
  uint32_t tss0                    = 0u << 27;
  uint32_t tss1                    = 4u << 27;
  uint32_t tss2                    = 8u << 27;
  uint32_t tss3                    = 12u << 27;
  int m_cnt                        = VME_TE;
  const ptrdiff_t out_stride_bytes = static_cast<ptrdiff_t>(out_stride_elems) * sizeof(int32_t);

  asm volatile(
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n\t"  // msetmtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[te], x0\n\t"           // msettn x0, 16
      "1:\n\t"
      ".insn r 0b1010111, 0b110, 0b0100001, x0,  %[tss0], x31\n\t"  // vtmv.v.t v0,  mt0[r]
      ".insn r 0b1010111, 0b110, 0b0100001, x4,  %[tss1], x31\n\t"  // vtmv.v.t v4,  mt4[r]
      "addi %[tss0], %[tss0], 1\n\t"
      "addi %[tss1], %[tss1], 1\n\t"
      "vs8r.v v0, (%[o_ptr0])\n\t"
      "add    %[o_ptr0], %[o_ptr0], %[stride]\n\t"
      ".insn r 0b1010111, 0b110, 0b0100001, x8,  %[tss2], x31\n\t"  // vtmv.v.t v8,  mt8[r]
      ".insn r 0b1010111, 0b110, 0b0100001, x12, %[tss3], x31\n\t"  // vtmv.v.t v12, mt12[r]
      "addi %[tss2], %[tss2], 1\n\t"
      "addi %[tss3], %[tss3], 1\n\t"
      "vs8r.v v8, (%[o_ptr1])\n\t"
      "add    %[o_ptr1], %[o_ptr1], %[stride]\n\t"
      "addi %[m_cnt], %[m_cnt], -1\n\t"
      "bnez %[m_cnt], 1b\n\t"
      : [o_ptr0] "+&r"(o_ptr0), [o_ptr1] "+&r"(o_ptr1), [tss0] "+&r"(tss0), [tss1] "+&r"(tss1),
        [tss2] "+&r"(tss2), [tss3] "+&r"(tss3), [m_cnt] "+&r"(m_cnt)
      : [mtype] "r"(mtype), [vtype] "r"(vtype), [te] "r"(VME_TE), [stride] "r"(out_stride_bytes)
      : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
        "v14", "v15", "vl", "vtype", "memory");
}

// Complete 2x2 INT8 GEMM (compute + paired-row whole-register store).
static inline __attribute__((always_inline)) void vme_gemm_int8_interleaved_pingpong_tile(
    const void *interleaved_a, const void *interleaved_b, int32_t *out_c, size_t ldc, size_t K,
    bool signed_a = true, bool signed_b = true) {
  if (signed_a) {
    vme_gemm_int8_interleaved_pingpong_compute_only</*kSignedA=*/true>(interleaved_a, interleaved_b,
                                                                       K, signed_b);
  } else {
    vme_gemm_int8_interleaved_pingpong_compute_only</*kSignedA=*/false>(interleaved_a,
                                                                        interleaved_b, K, signed_b);
  }
  vme_gemm_int8_store_paired_rows_2x2(out_c, ldc);
}

#endif  // TESTS_COCOTB_VME_TEST_VME_GEMM_INT8_KERNEL_H_
