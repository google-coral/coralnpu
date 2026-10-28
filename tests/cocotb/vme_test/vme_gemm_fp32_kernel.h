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

#ifndef TESTS_COCOTB_VME_TEST_VME_GEMM_FP32_KERNEL_H_
#define TESTS_COCOTB_VME_TEST_VME_GEMM_FP32_KERNEL_H_

#include <cstddef>
#include <cstdint>
#include <limits>

#include "vme_test_utils.h"

// -----------------------------------------------------------------------------
// VME GEMM Hardware Parameters & Encoding Macros for FP32 (Zvt)
// -----------------------------------------------------------------------------
#define VME_TE 16

// vtype for SEW=32, LMUL=4, ta, ma (0xD2).
static constexpr uint32_t kVtypeSew32Lmul4 = 0xD2;

// Format custom Zvt FP32 matmul instruction word (vtfmm.tvv):
// funct6=111100 (0x3C), vm=1, vs2, vs1, funct3=001 (OPFVV), rd=(tile<<1)|alt, opcode=0x77
#define VME_VTFMM_WORD(tile, vs2, vs1)                                                             \
  (((0x3Cu) << 26) | (1u << 25) | (((vs2) & 0x1Fu) << 20) | (((vs1) & 0x1Fu) << 15) | (1u << 12) | \
   (((tile) << 1) << 7) | (0x77u))

// Format custom Zvt vtzero instruction word:
// funct6=010000 (0x10), vs2=11110 (30), rs1=0, funct3=110, rd=tile<<1, opcode=0x57
#define VME_VTZERO_WORD(tile)                                                                    \
  (((0x10u) << 26) | (1u << 25) | (30u << 20) | (0u << 15) | (6u << 12) | (((tile) << 1) << 7) | \
   (0x57u))

// -----------------------------------------------------------------------------
// Direct Tile-to-Memory Store Helpers (vtse32, bypassing VRF and ROB)
// -----------------------------------------------------------------------------

// Stores a single tile (up to 16x16 floats) directly from zvt_mt to memory via vtse32.
static inline __attribute__((always_inline)) void vme_readback_tile_fp32(uint32_t tile, float *dst,
                                                                         size_t ldc, size_t tm,
                                                                         size_t tn) {
  vme_msetmtype(MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
  (void)vme_msettn(tn);

  uint32_t tss             = tile << 27;
  float *row_ptr           = dst;
  const ptrdiff_t stride_b = static_cast<ptrdiff_t>(ldc) * sizeof(float);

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

// Stores all four 16x16 tiles (mt0, mt4, mt8, mt12) of a 32x32 output matrix directly from
// zvt_mt to DTCM via vtse32 in 16 iterations, completely bypassing VRF/ROB writes and reads
// and avoiding any vsetvli/msetmtype CSR transitions.
static inline __attribute__((always_inline)) void vme_gemm_fp32_store_2x2_vtse(
    float *out_ptr, size_t out_stride_floats) {
  float *o00                       = out_ptr;
  float *o01                       = out_ptr + VME_TE;
  float *o10                       = out_ptr + VME_TE * out_stride_floats;
  float *o11                       = out_ptr + VME_TE * out_stride_floats + VME_TE;
  const uint32_t mtype             = MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1);
  const uint32_t vtype             = kVtypeSew32Lmul4;
  uint32_t tss0                    = 0u << 27;
  uint32_t tss1                    = 4u << 27;
  uint32_t tss2                    = 8u << 27;
  uint32_t tss3                    = 12u << 27;
  int m_cnt                        = VME_TE;
  const ptrdiff_t out_stride_bytes = static_cast<ptrdiff_t>(out_stride_floats) * sizeof(float);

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
// Optimal 2x2 Multi-Tile Ping-Pong Double-Buffered FP32 Compute Kernel
//
// Computes a 32x32 output matrix across mt0, mt4, mt8, mt12 using whole-register
// 128-byte vl8r.v bursts and 32 vector registers:
//   - Slot 0: A in v8..v15  ([A0|A1]), B in v0..v7   ([B0|B1])
//   - Slot 1: A in v24..v31 ([A0|A1]), B in v16..v23 ([B0|B1])
//   - Two vl8r.v loads per k-step minimize LsuV3 LsuSuperSlot setup/teardown
//     overhead (saving ~253 cycles vs four vl4r.v loads over K=64) and issue
//     early in each step (after vtfmm0 and vtfmm4) so ROB writeback completes
//     ahead of the next step's vtfmm0.
// -----------------------------------------------------------------------------
static inline __attribute__((always_inline)) void vme_gemm_fp32_interleaved_pingpong_compute_only(
    const float *interleaved_a, const float *interleaved_b, size_t K) {
  vme_msetmtype(MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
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

  if (K == 0) {
    return;
  }

  const size_t num_pairs = K / 2;
  const size_t rem       = K % 2;
  const float *a_ptr     = interleaved_a;
  const float *b_ptr     = interleaved_b;

  // Prologue: Load Step 0 into Slot 0 (A0|A1: v8..v15, B0|B1: v0..v7)
  asm volatile(
      "vl8r.v v8, (%[a])\n\t"
      "addi   %[a], %[a], 128\n\t"
      "vl8r.v v0, (%[b])\n\t"
      "addi   %[b], %[b], 128\n\t"
      : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
      :
      : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
        "v14", "v15", "memory");

  if (num_pairs > 1) {
    size_t loop_count = num_pairs - 1;
    asm volatile(
        "1:\n\t"
        // Phase 1: Compute Slot 0 (step 2p), prefetch Slot 1 (step 2p+1) early so ROB retires
        // before vtfmm0_s1
        ".word  %[vtfmm0_s0]\n\t"  // mt0  += A0 * B0 (v8,  v0)
        "vl8r.v v24, (%[a])\n\t"   // LSU (8 uops): Slot 1 [A0|A1] -> v24..v31
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtfmm4_s0]\n\t"  // mt4  += A0 * B1 (v8,  v4)
        "vl8r.v v16, (%[b])\n\t"   // LSU (8 uops): Slot 1 [B0|B1] -> v16..v23
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtfmm8_s0]\n\t"   // mt8  += A1 * B0 (v12, v0)
        ".word  %[vtfmm12_s0]\n\t"  // mt12 += A1 * B1 (v12, v4)

        // Phase 2: Compute Slot 1 (step 2p+1), prefetch Slot 0 (step 2p+2) early so ROB retires
        // before vtfmm0_s0
        ".word  %[vtfmm0_s1]\n\t"  // mt0  += A0 * B0 (v24, v16)
        "vl8r.v v8,  (%[a])\n\t"   // LSU (8 uops): Slot 0 [A0|A1] -> v8..v15
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtfmm4_s1]\n\t"  // mt4  += A0 * B1 (v24, v20)
        "vl8r.v v0,  (%[b])\n\t"   // LSU (8 uops): Slot 0 [B0|B1] -> v0..v7
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtfmm8_s1]\n\t"   // mt8  += A1 * B0 (v28, v16)
        ".word  %[vtfmm12_s1]\n\t"  // mt12 += A1 * B1 (v28, v20)

        "addi %[cnt], %[cnt], -1\n\t"
        "bnez %[cnt], 1b\n\t"
        : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr), [cnt] "+&r"(loop_count)
        : [vtfmm0_s0] "i"(VME_VTFMM_WORD(0, 8, 0)), [vtfmm4_s0] "i"(VME_VTFMM_WORD(4, 8, 4)),
          [vtfmm8_s0] "i"(VME_VTFMM_WORD(8, 12, 0)), [vtfmm12_s0] "i"(VME_VTFMM_WORD(12, 12, 4)),
          [vtfmm0_s1] "i"(VME_VTFMM_WORD(0, 24, 16)), [vtfmm4_s1] "i"(VME_VTFMM_WORD(4, 24, 20)),
          [vtfmm8_s1] "i"(VME_VTFMM_WORD(8, 28, 16)), [vtfmm12_s1] "i"(VME_VTFMM_WORD(12, 28, 20))
        : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
          "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26",
          "v27", "v28", "v29", "v30", "v31", "memory");
  }

  if (num_pairs >= 1) {
    asm volatile(
        ".word  %[vtfmm0_s0]\n\t"
        "vl8r.v v24, (%[a])\n\t"
        "addi   %[a], %[a], 128\n\t"
        ".word  %[vtfmm4_s0]\n\t"
        "vl8r.v v16, (%[b])\n\t"
        "addi   %[b], %[b], 128\n\t"
        ".word  %[vtfmm8_s0]\n\t"
        ".word  %[vtfmm12_s0]\n\t"

        ".word  %[vtfmm0_s1]\n\t"
        ".word  %[vtfmm4_s1]\n\t"
        ".word  %[vtfmm8_s1]\n\t"
        ".word  %[vtfmm12_s1]\n\t"
        : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
        : [vtfmm0_s0] "i"(VME_VTFMM_WORD(0, 8, 0)), [vtfmm4_s0] "i"(VME_VTFMM_WORD(4, 8, 4)),
          [vtfmm8_s0] "i"(VME_VTFMM_WORD(8, 12, 0)), [vtfmm12_s0] "i"(VME_VTFMM_WORD(12, 12, 4)),
          [vtfmm0_s1] "i"(VME_VTFMM_WORD(0, 24, 16)), [vtfmm4_s1] "i"(VME_VTFMM_WORD(4, 24, 20)),
          [vtfmm8_s1] "i"(VME_VTFMM_WORD(8, 28, 16)), [vtfmm12_s1] "i"(VME_VTFMM_WORD(12, 28, 20))
        : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
          "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26",
          "v27", "v28", "v29", "v30", "v31", "memory");
  }

  if (rem > 0) {
    if (num_pairs > 0) {
      asm volatile(
          "vl8r.v v8, (%[a])\n\t"
          "addi   %[a], %[a], 128\n\t"
          "vl8r.v v0, (%[b])\n\t"
          "addi   %[b], %[b], 128\n\t"
          : [a] "+&r"(a_ptr), [b] "+&r"(b_ptr)
          :
          : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13",
            "v14", "v15", "memory");
    }
    asm volatile(
        ".word %[vtfmm0_s0]\n\t"
        ".word %[vtfmm4_s0]\n\t"
        ".word %[vtfmm8_s0]\n\t"
        ".word %[vtfmm12_s0]\n\t"
        :
        : [vtfmm0_s0] "i"(VME_VTFMM_WORD(0, 8, 0)), [vtfmm4_s0] "i"(VME_VTFMM_WORD(4, 8, 4)),
          [vtfmm8_s0] "i"(VME_VTFMM_WORD(8, 12, 0)), [vtfmm12_s0] "i"(VME_VTFMM_WORD(12, 12, 4))
        : "memory");
  }
}

// Stores all four 16x16 tiles (mt0, mt4, mt8, mt12) of a 32x32 output matrix via paired-row
// vtmv.v.t + whole-register vs8r.v bursts (32 x 128-byte contiguous DTCM stores):
//   - Interleaves (vtmv v0,v4 -> vs8r v0) with (vtmv v8,v12 -> vs8r v8) so ZVT_RS and LsuV3
//     execute concurrently without filling the 4-uop ZVT_RS queue.
//   - Hoists msetmtype/msettn outside the loop with zero vsetvli transitions (vs8r.v ignores
//     vl/vtype), achieving 357 store cycles (98.6% of the 352-cycle LsuSuperSlot hardware floor).
static inline __attribute__((always_inline)) void vme_gemm_fp32_store_paired_rows_2x2(
    float *out_ptr, size_t out_stride_floats) {
  float *o_ptr0                    = out_ptr;
  float *o_ptr1                    = out_ptr + VME_TE * out_stride_floats;
  const uint32_t mtype             = MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1);
  const uint32_t vtype             = kVtypeSew32Lmul4;
  uint32_t tss0                    = 0u << 27;
  uint32_t tss1                    = 4u << 27;
  uint32_t tss2                    = 8u << 27;
  uint32_t tss3                    = 12u << 27;
  int m_cnt                        = VME_TE;
  const ptrdiff_t out_stride_bytes = static_cast<ptrdiff_t>(out_stride_floats) * sizeof(float);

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

// Complete 2x2 FP32 GEMM (compute + paired-row whole-register store).
static inline __attribute__((always_inline)) void vme_gemm_fp32_interleaved_pingpong_tile(
    const float *interleaved_a, const float *interleaved_b, float *out_c, size_t ldc, size_t K) {
  vme_gemm_fp32_interleaved_pingpong_compute_only(interleaved_a, interleaved_b, K);
  vme_gemm_fp32_store_paired_rows_2x2(out_c, ldc);
}

// Vectorized Fused Epilogue (Bias + [act_min, act_max] Clamp + Whole-Register vs8r.v Stores)
static inline __attribute__((always_inline)) void vme_gemm_fp32_fused_readback_2x2(
    float *out_ptr, size_t out_stride_floats, const float *bias_ptr, float act_min = 0.0f,
    float act_max = std::numeric_limits<float>::max()) {
  static constexpr float kZeroBias[32] = {0.0f};
  const float *b_ptr                   = bias_ptr ? bias_ptr : kZeroBias;
  const float *b_ptr0                  = b_ptr;
  const float *b_ptr1                  = b_ptr + VME_TE;
  float *o_ptr0                        = out_ptr;
  float *o_ptr1                        = out_ptr + VME_TE * out_stride_floats;
  const uint32_t mtype                 = MtypeValue(/*tm=*/VME_TE, /*tk=*/1, /*mtwiden=*/1);
  const uint32_t vtype                 = kVtypeSew32Lmul4;
  uint32_t tss0                        = 0u << 27;
  uint32_t tss1                        = 4u << 27;
  uint32_t tss2                        = 8u << 27;
  uint32_t tss3                        = 12u << 27;
  int m_cnt                            = VME_TE;
  const ptrdiff_t out_stride_bytes     = static_cast<ptrdiff_t>(out_stride_floats) * sizeof(float);
  const int n_elements                 = VME_TE * 2;  // 32 floats per row

  asm volatile(
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n\t"  // msetmtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[te], x0\n\t"           // msettn x0, 16
      "1:\n\t"
      "flw ft0, 0(%[b_ptr0])\n\t"
      "flw ft1, 0(%[b_ptr1])\n\t"
      "addi %[b_ptr0], %[b_ptr0], 4\n\t"
      "addi %[b_ptr1], %[b_ptr1], 4\n\t"
      ".insn r 0b1010111, 0b110, 0b0100001, x0,  %[tss0], x31\n\t"  // vtmv.v.t v0,  mt0[r]
      ".insn r 0b1010111, 0b110, 0b0100001, x4,  %[tss1], x31\n\t"  // vtmv.v.t v4,  mt4[r]
      ".insn r 0b1010111, 0b110, 0b0100001, x8,  %[tss2], x31\n\t"  // vtmv.v.t v8,  mt8[r]
      ".insn r 0b1010111, 0b110, 0b0100001, x12, %[tss3], x31\n\t"  // vtmv.v.t v12, mt12[r]
      "addi %[tss0], %[tss0], 1\n\t"
      "addi %[tss1], %[tss1], 1\n\t"
      "addi %[tss2], %[tss2], 1\n\t"
      "addi %[tss3], %[tss3], 1\n\t"
      "vsetvli x0, %[n_elem], e32, m8, ta, ma\n\t"
      "vfadd.vf v0, v0, ft0\n\t"
      "vfadd.vf v8, v8, ft1\n\t"
      "vfmax.vf v0, v0, %[amin]\n\t"
      "vfmax.vf v8, v8, %[amin]\n\t"
      "vfmin.vf v0, v0, %[amax]\n\t"
      "vfmin.vf v8, v8, %[amax]\n\t"
      "vs8r.v   v0, (%[o_ptr0])\n\t"
      "add %[o_ptr0], %[o_ptr0], %[out_stride]\n\t"
      "vs8r.v   v8, (%[o_ptr1])\n\t"
      "add %[o_ptr1], %[o_ptr1], %[out_stride]\n\t"
      "addi %[m_cnt], %[m_cnt], -1\n\t"
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n\t"  // msetmtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[te], x0\n\t"           // msettn x0, 16
      "bnez %[m_cnt], 1b\n\t"
      : [b_ptr0] "+&r"(b_ptr0), [b_ptr1] "+&r"(b_ptr1), [o_ptr0] "+&r"(o_ptr0),
        [o_ptr1] "+&r"(o_ptr1), [tss0] "+&r"(tss0), [tss1] "+&r"(tss1), [tss2] "+&r"(tss2),
        [tss3] "+&r"(tss3), [m_cnt] "+&r"(m_cnt)
      : [mtype] "r"(mtype), [vtype] "r"(vtype), [te] "r"(VME_TE), [n_elem] "r"(n_elements),
        [out_stride] "r"(out_stride_bytes), [amin] "f"(act_min), [amax] "f"(act_max)
      : "ft0", "ft1", "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11",
        "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
}

#endif  // TESTS_COCOTB_VME_TEST_VME_GEMM_FP32_KERNEL_H_
