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

#include <cstddef>
#include <cstdint>

#include "tests/cocotb/vme_test/vme_gemm_fp32_kernel.h"

// 2x2 multi-tile ping-pong power characterization workload:
// 32x64x32 = 65,536 MACs (20 KB .data < 32 KB DTCM).
constexpr size_t kM                   = 32;
constexpr size_t kK                   = 64;
constexpr size_t kN                   = 32;
constexpr uint32_t kPrePostIdleCycles = 1000;

// Compile-time post-ReLU FP32 activation generator:
// - ~20% exact 0.0f sparsity (51 / 256 ~= 19.9%), modeling post-ReLU dead neurons.
// - Non-zero activations span (0.0f, 2.0f) using 24 uniform PRNG bits scaled by 2^-23,
//   exercising all 23 IEEE-754 mantissa bits and realistic exponent alignment shifts in fpnew_fma.
template <size_t N>
struct MLFp32ActivationBuffer {
  alignas(16) float data[N];
  consteval MLFp32ActivationBuffer(uint32_t seed) : data{} {
    uint32_t s = seed;
    for (size_t i = 0; i < N; ++i) {
      s ^= s << 13;
      s ^= s >> 17;
      s ^= s << 5;
      if ((s & 0xFFu) < 51u) {
        data[i] = 0.0f;
      } else {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        uint32_t u24 = (s >> 8) | 1u;  // Non-zero 24-bit significand in [1, 2^24 - 1]
        data[i]      = static_cast<float>(u24) * 0x1.0p-23f;
      }
    }
  }
};

// Compile-time symmetric FP32 weight generator:
// - ~20% exact 0.0f sparsity (51 / 256 ~= 19.9%), modeling pruned/sparse weights.
// - Non-zero weights are zero-mean symmetric in [-0.5f, +0.5f) with ~50% sign toggling
//   and full 23-bit IEEE-754 mantissa entropy.
template <size_t N>
struct MLFp32WeightBuffer {
  alignas(16) float data[N];
  consteval MLFp32WeightBuffer(uint32_t seed) : data{} {
    uint32_t s = seed;
    for (size_t i = 0; i < N; ++i) {
      s ^= s << 13;
      s ^= s >> 17;
      s ^= s << 5;
      if ((s & 0xFFu) < 51u) {
        data[i] = 0.0f;
      } else {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        int32_t s25 = static_cast<int32_t>(s) >> 7;  // [-2^24, 2^24 - 1]
        if (s25 == 0) {
          s25 = 1;
        }
        data[i] = static_cast<float>(s25) * 0x1.0p-25f;
      }
    }
  }
};

// Pre-populated in .data at compile time (0 simulation cycles spent initializing).
MLFp32ActivationBuffer<kK * kM> fp32_a __attribute__((section(".data"), used)){0x9E3779B9u};
MLFp32WeightBuffer<kK * kN> fp32_b __attribute__((section(".data"), used)){0x85EBCA6Bu};
alignas(16) float gemm_c[kM * kN] __attribute__((section(".data"), used)) = {};

volatile uint64_t bench_cycles __attribute__((section(".data"), used)) = 0;

static inline uint64_t read_mcycle() {
  uint32_t lo = 0, hi = 0, hi2 = 0;
  asm volatile(
      "1:\n"
      "  csrr %0, mcycleh\n"
      "  csrr %1, mcycle\n"
      "  csrr %2, mcycleh\n"
      "  bne  %0, %2, 1b\n"
      : "=r"(hi), "=r"(lo), "=r"(hi2));
  return (static_cast<uint64_t>(hi) << 32) | lo;
}

static inline void delay_cycles(uint32_t cycles) {
  uint64_t start = read_mcycle();
  while ((read_mcycle() - start) < cycles) {
    asm volatile("nop");
  }
}

int main() {
  // --- Phase 1: Pre-Test Quiescent Baseline (1,000 cycles) ---
  // Pure quiescent scalar loop prior to matrix kernel execution.
  delay_cycles(kPrePostIdleCycles);

  // Sample cycle counter outside the mcontext0 (0x7c0) PrimeTime window so 100% of
  // instructions inside the active power window belong to the VME GEMM kernel.
  const uint64_t t_start = read_mcycle();

  // --- Phase 2: Pure Compute Loop Window (mcontext0 = 0x3: bit 0 active_total, bit 1 compute) ---
  // Accumulates all 4 output tiles (mt0, mt4, mt8, mt12) concurrently across the entire K
  // dimension (65,536 MACs / 131,072 FLOPs) in hardware accumulator registers. Zero memory
  // writeback occurs here.
  asm volatile("csrw 0x7c0, %0" : : "r"(0x3) : "memory");

  vme_gemm_fp32_interleaved_pingpong_compute_only(fp32_a.data, fp32_b.data, kK);

  // --- Phase 3: DTCM Store / Writeback Window (mcontext0 = 0x5: bit 0 active_total, bit 2 store)
  // --- Writes back all 4 accumulated tiles (mt0, mt4, mt8, mt12) in a single batch to DTCM memory
  // using paired-row vtmv.v.t + vs8r.v bursts. Matrix arithmetic units are idle during this phase.
  asm volatile("csrw 0x7c0, %0" : : "r"(0x5) : "memory");

  vme_gemm_fp32_store_paired_rows_2x2(gemm_c, /*out_stride_floats=*/kN);

  // --- Phase 4: Quiescent Cooldown Window (mcontext0 = 0x0) ---
  // De-asserts trigger (mcontext0 = 0). Measures quiescent cooldown before clean pipeline halt.
  asm volatile("csrw 0x7c0, %0" : : "r"(0x0) : "memory");

  const uint64_t t_end = read_mcycle();
  bench_cycles         = t_end - t_start;

  // Post-Test Cooldown (1,000 cycles) & Clean Halt Exit
  delay_cycles(kPrePostIdleCycles);
  asm volatile(".word 0x08000073");  // mpause (halts pipeline and asserts io_halted)
  return 0;
}
