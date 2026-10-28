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

#include "tests/cocotb/vme_test/vme_gemm_int8_kernel.h"

// 2x2 multi-tile ping-pong power characterization workload:
// 32x256x32 = 262,144 MACs (20 KB .data < 32 KB DTCM).
constexpr size_t kM                   = 32;
constexpr size_t kK                   = 256;
constexpr size_t kN                   = 32;
constexpr uint32_t kPrePostIdleCycles = 1000;

// Compile-time quantized INT8 activation generator:
// - ~20% exact 0 sparsity (51 / 256 ~= 19.9%), modeling quantized post-activation sparsity.
// - Non-zero values follow a bell-like (triangular) distribution over [-32, +127], modeling
//   asymmetric quantized activations while exercising signed A extension in vtmms.tvv.
template <size_t N>
struct MLInt8ActivationBuffer {
  alignas(16) int8_t data[N];
  consteval MLInt8ActivationBuffer(uint32_t seed) : data{} {
    uint32_t s = seed;
    for (size_t i = 0; i < N; ++i) {
      s ^= s << 13;
      s ^= s >> 17;
      s ^= s << 5;
      if ((s & 0xFFu) < 51u) {
        data[i] = 0;
      } else {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        uint32_t u0 = s & 0xFFu;
        uint32_t u1 = (s >> 8) & 0xFFu;
        int32_t val = static_cast<int32_t>((u0 + u1) * 159u / 510u) - 32;
        data[i]     = static_cast<int8_t>(val == 0 ? 1 : val);
      }
    }
  }
};

// Compile-time symmetric INT8 weight generator:
// - ~20% exact 0 sparsity (51 / 256 ~= 19.9%), modeling pruned/quantized zero weights.
// - Non-zero weights follow a zero-mean symmetric triangular distribution over [-127, +127]
//   (matching TFLite Micro symmetric per-channel int8 weight quantization via altfmt=1).
template <size_t N>
struct MLInt8WeightBuffer {
  alignas(16) int8_t data[N];
  consteval MLInt8WeightBuffer(uint32_t seed) : data{} {
    uint32_t s = seed;
    for (size_t i = 0; i < N; ++i) {
      s ^= s << 13;
      s ^= s >> 17;
      s ^= s << 5;
      if ((s & 0xFFu) < 51u) {
        data[i] = 0;
      } else {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        int32_t b0  = static_cast<int32_t>(s & 0x7Fu);
        int32_t b1  = static_cast<int32_t>((s >> 8) & 0x7Fu);
        int32_t val = b0 - b1;
        data[i]     = static_cast<int8_t>(val == 0 ? 1 : val);
      }
    }
  }
};

// Pre-populated in .data at compile time (0 simulation cycles spent initializing).
MLInt8ActivationBuffer<kK * kM> interleaved_a __attribute__((section(".data"), used)){0x9E3779B9u};
MLInt8WeightBuffer<kK * kN> interleaved_b __attribute__((section(".data"), used)){0x85EBCA6Bu};
alignas(16) int32_t gemm_c[kM * kN] __attribute__((section(".data"), used)) = {};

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
  // dimension (262,144 MACs) in hardware accumulator registers. Zero memory writeback occurs here.
  asm volatile("csrw 0x7c0, %0" : : "r"(0x3) : "memory");

  vme_gemm_int8_interleaved_pingpong_compute_only</*kSignedA=*/true>(
      interleaved_a.data, interleaved_b.data, kK, /*signed_b=*/true);

  // --- Phase 3: DTCM Store / Writeback Window (mcontext0 = 0x5: bit 0 active_total, bit 2 store)
  // --- Writes back all 4 accumulated tiles (mt0, mt4, mt8, mt12) in a single batch to DTCM memory
  // using paired-row vtmv.v.t + vs8r.v bursts. Matrix arithmetic units are idle during this phase.
  asm volatile("csrw 0x7c0, %0" : : "r"(0x5) : "memory");

  vme_gemm_int8_store_paired_rows_2x2(gemm_c, /*out_stride_elems=*/kN);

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
