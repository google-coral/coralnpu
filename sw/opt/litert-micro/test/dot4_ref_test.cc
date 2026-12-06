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

// Spot checks for the dot-product reference model (issue #8, step 1):
// hand-computed values, the extreme sums, wrapping, operand signedness, and
// agreement with Spike's formulation (riscv/insns/vdot4a_common.h). The
// golden tests against the TFLite reference kernels are step 2.

#include "sw/opt/litert-micro/dot4_ref.h"

#include <cstdint>
#include <limits>
#include <random>

#include "gtest/gtest.h"

namespace coralnpu_v2::opt::litert_micro {
namespace {

// Spike's VQDOT, transcribed: unpack to int64 through the byte types, sum in
// uint64, keep the low 32 bits of vd + sum. TA is the vs2 byte type, TB the
// vs1/rs1 byte type.
template <typename TA, typename TB>
int32_t SpikeDot4(int32_t vd, uint32_t vs2, uint32_t b) {
  uint64_t sum = 0;
  for (int k = 0; k < 4; ++k) {
    const int64_t x = static_cast<TA>((vs2 >> (8 * k)) & 0xff);
    const int64_t y = static_cast<TB>((b >> (8 * k)) & 0xff);
    sum += static_cast<uint64_t>(x * y);
  }
  return static_cast<int32_t>((static_cast<uint64_t>(static_cast<uint32_t>(vd)) + sum) &
                              0xffffffff);
}

TEST(Dot4RefTest, HandComputed) {
  // (1, -2, 3, -4) . (5, 6, -7, 8) = 5 - 12 - 21 - 32 = -60
  EXPECT_EQ(Vdot4aRef(100, Dot4Pack(1, -2, 3, -4), Dot4Pack(5, 6, -7, 8)), 40);
  EXPECT_EQ(Vdot4aRef(0, 0, 0xffffffff), 0);
  // Byte order: byte 0 is the low byte.
  EXPECT_EQ(Vdot4aRef(0, 0x00000002, 0x00000003), 6);
  EXPECT_EQ(Vdot4aRef(0, 0x02000000, 0x03000000), 6);
  EXPECT_EQ(Vdot4aRef(0, 0x00000002, 0x03000000), 0);
}

TEST(Dot4RefTest, Signedness) {
  const uint32_t all_ff = 0xffffffff;  // -1 signed, 255 unsigned, in every byte
  const uint32_t ones   = Dot4Pack(1, 1, 1, 1);
  EXPECT_EQ(Vdot4aRef(0, all_ff, ones), -4);
  EXPECT_EQ(Vdot4auRef(0, all_ff, ones), 4 * 255);
  EXPECT_EQ(Vdot4asuRef(0, all_ff, ones), -4);       // vs2 signed
  EXPECT_EQ(Vdot4asuRef(0, ones, all_ff), 4 * 255);  // vs1 unsigned
  EXPECT_EQ(Vdot4ausRef(0, all_ff, ones), 4 * 255);  // vs2 unsigned
  EXPECT_EQ(Vdot4ausRef(0, ones, all_ff), -4);       // rs1 signed
}

TEST(Dot4RefTest, ExtremeSums) {
  const uint32_t min8  = Dot4Pack(-128, -128, -128, -128);
  const uint32_t max8  = Dot4Pack(127, 127, 127, 127);
  const uint32_t max_u = 0xffffffff;
  EXPECT_EQ(Vdot4aRef(0, min8, min8), 4 * 16384);
  EXPECT_EQ(Vdot4aRef(0, min8, max8), 4 * -16256);
  EXPECT_EQ(Vdot4auRef(0, max_u, max_u), 4 * 65025);
  EXPECT_EQ(Vdot4asuRef(0, min8, max_u), 4 * -32640);
  EXPECT_EQ(Vdot4ausRef(0, max_u, min8), 4 * -32640);
}

TEST(Dot4RefTest, AccumulatorWraps) {
  constexpr int32_t kMax = std::numeric_limits<int32_t>::max();
  constexpr int32_t kMin = std::numeric_limits<int32_t>::min();
  const uint32_t ones    = Dot4Pack(1, 1, 1, 1);
  const uint32_t neg     = Dot4Pack(-1, -1, -1, -1);
  EXPECT_EQ(Vdot4aRef(kMax, ones, ones), kMin + 3);
  EXPECT_EQ(Vdot4aRef(kMin, neg, ones), kMax - 3);
}

TEST(Dot4RefTest, MatchesSpikeFormulation) {
  std::mt19937 rng(8);
  std::uniform_int_distribution<uint32_t> word;
  for (int i = 0; i < 200000; ++i) {
    const int32_t vd = static_cast<int32_t>(word(rng));
    const uint32_t a = word(rng);
    const uint32_t b = word(rng);
    ASSERT_EQ(Vdot4aRef(vd, a, b), (SpikeDot4<int8_t, int8_t>(vd, a, b)));
    ASSERT_EQ(Vdot4auRef(vd, a, b), (SpikeDot4<uint8_t, uint8_t>(vd, a, b)));
    ASSERT_EQ(Vdot4asuRef(vd, a, b), (SpikeDot4<int8_t, uint8_t>(vd, a, b)));
    ASSERT_EQ(Vdot4ausRef(vd, a, b), (SpikeDot4<uint8_t, int8_t>(vd, a, b)));
  }
}

}  // namespace
}  // namespace coralnpu_v2::opt::litert_micro
