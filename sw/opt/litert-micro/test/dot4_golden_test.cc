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

// Golden tests for the dot-product reference model (issue #8, step 2): a
// pointwise conv computed the way the planned vdot4a kernel will compute it,
// checked bit-exact against TFLite's reference_integer_ops::ConvPerChannel.
//
// The model mirrors the kernel's data layout and arithmetic:
//   - weights packed once as int8 [in_d / 4][out_d][4], so the 32-bit element
//     for output channel n and channel group g holds w[n][4g .. 4g + 3];
//   - the input offset folded into the bias: bias[n] + input_offset * sum(w[n]);
//   - inputs read four channels at a time as one little-endian 32-bit word,
//     the rs1 of vdot4a.vx;
//   - accumulation with Vdot4aRef, then TFLite's requantization and clamp.

#include <cstdint>
#include <cstring>
#include <random>
#include <vector>

#include "gtest/gtest.h"
#include "sw/opt/litert-micro/dot4_ref.h"
#include "tensorflow/lite/kernels/internal/common.h"
#include "tensorflow/lite/kernels/internal/reference/integer_ops/conv.h"
#include "tensorflow/lite/kernels/internal/types.h"

namespace coralnpu_v2::opt::litert_micro {
namespace {

struct Layer {
  int hw;     // input and output height = width (1x1, stride 1, no padding)
  int in_d;   // input channels
  int out_d;  // output channels
};

// The MobileNet v1 0.25 / 224 pointwise shapes (one row per distinct shape:
// layers 17-25 share one) and the 1x1 classifier, which runs through the same
// kernel.
constexpr Layer kMobileNetPointwise[] = {
    {112, 8, 16},  {56, 16, 32},   {56, 32, 32},  {28, 32, 64},  {28, 64, 64},
    {14, 64, 128}, {14, 128, 128}, {7, 128, 256}, {7, 256, 256}, {1, 256, 5},
};

struct Quant {
  int32_t input_offset;
  int32_t output_offset;
  int32_t act_min;
  int32_t act_max;
};

struct Tensors {
  std::vector<int8_t> input;   // NHWC, [hw * hw][in_d]
  std::vector<int8_t> filter;  // OHWI, [out_d][in_d]
  std::vector<int32_t> bias;   // [out_d]
  std::vector<int32_t> mult;   // per-channel Q31 multiplier
  std::vector<int32_t> shift;  // per-channel shift, TFLite convention
};

// The planned kernel for a whole layer, in scalar form.
std::vector<int8_t> Dot4Conv1x1(const Layer &l, const Quant &q, const Tensors &t) {
  const int pixels = l.hw * l.hw;
  const int groups = l.in_d / 4;

  // Prepare: pack the weights and fold the input offset into the bias.
  std::vector<uint32_t> packed(static_cast<size_t>(groups) * l.out_d);
  std::vector<int32_t> folded(l.out_d);
  for (int n = 0; n < l.out_d; ++n) {
    const int8_t *w = &t.filter[static_cast<size_t>(n) * l.in_d];
    int32_t sum     = 0;
    for (int c = 0; c < l.in_d; ++c)
      sum += w[c];
    for (int g = 0; g < groups; ++g)
      packed[static_cast<size_t>(g) * l.out_d + n] =
          Dot4Pack(w[4 * g], w[4 * g + 1], w[4 * g + 2], w[4 * g + 3]);
    folded[n] = t.bias[n] + q.input_offset * sum;
  }

  // Run: one vdot4a.vx per pixel, output channel and group of four channels.
  std::vector<int8_t> out(static_cast<size_t>(pixels) * l.out_d);
  for (int p = 0; p < pixels; ++p) {
    const int8_t *in = &t.input[static_cast<size_t>(p) * l.in_d];
    for (int n = 0; n < l.out_d; ++n) {
      int32_t acc = folded[n];
      for (int g = 0; g < groups; ++g) {
        uint32_t rs1;
        std::memcpy(&rs1, &in[4 * g], sizeof(rs1));  // lw: little endian
        acc = Vdot4aRef(acc, packed[static_cast<size_t>(g) * l.out_d + n], rs1);
      }
      int32_t y = tflite::MultiplyByQuantizedMultiplier(acc, t.mult[n], t.shift[n]);
      y += q.output_offset;
      y = y < q.act_min ? q.act_min : (y > q.act_max ? q.act_max : y);
      out[static_cast<size_t>(p) * l.out_d + n] = static_cast<int8_t>(y);
    }
  }
  return out;
}

std::vector<int8_t> TfliteConv1x1(const Layer &l, const Quant &q, const Tensors &t) {
  tflite::ConvParams params{};
  params.input_offset             = q.input_offset;
  params.output_offset            = q.output_offset;
  params.stride_width             = 1;
  params.stride_height            = 1;
  params.dilation_width_factor    = 1;
  params.dilation_height_factor   = 1;
  params.padding_values.width     = 0;
  params.padding_values.height    = 0;
  params.quantized_activation_min = q.act_min;
  params.quantized_activation_max = q.act_max;
  const int32_t in_dims[]         = {1, l.hw, l.hw, l.in_d};
  const int32_t f_dims[]          = {l.out_d, 1, 1, l.in_d};
  const int32_t b_dims[]          = {l.out_d};
  const int32_t out_dims[]        = {1, l.hw, l.hw, l.out_d};
  const tflite::RuntimeShape in_shape(4, in_dims);
  const tflite::RuntimeShape f_shape(4, f_dims);
  const tflite::RuntimeShape b_shape(1, b_dims);
  const tflite::RuntimeShape out_shape(4, out_dims);
  std::vector<int8_t> out(static_cast<size_t>(l.hw) * l.hw * l.out_d);
  tflite::reference_integer_ops::ConvPerChannel(params, t.mult.data(), t.shift.data(), in_shape,
                                                t.input.data(), f_shape, t.filter.data(), b_shape,
                                                t.bias.data(), out_shape, out.data());
  return out;
}

enum class Fill { kRandom, kAllMin, kMinTimesMax, kAlternating };

Tensors MakeTensors(const Layer &l, Fill fill, std::mt19937 &rng) {
  Tensors t;
  t.input.resize(static_cast<size_t>(l.hw) * l.hw * l.in_d);
  t.filter.resize(static_cast<size_t>(l.out_d) * l.in_d);
  std::uniform_int_distribution<int> i8(-128, 127);
  for (size_t i = 0; i < t.input.size(); ++i) {
    switch (fill) {
      case Fill::kRandom:
        t.input[i] = static_cast<int8_t>(i8(rng));
        break;
      case Fill::kAllMin:
      case Fill::kMinTimesMax:
        t.input[i] = -128;
        break;
      case Fill::kAlternating:
        t.input[i] = (i % 2) ? 127 : -128;
        break;
    }
  }
  for (size_t i = 0; i < t.filter.size(); ++i) {
    switch (fill) {
      case Fill::kRandom:
        t.filter[i] = static_cast<int8_t>(i8(rng));
        break;
      case Fill::kAllMin:
        t.filter[i] = -128;
        break;
      case Fill::kMinTimesMax:
        t.filter[i] = 127;
        break;
      case Fill::kAlternating:
        t.filter[i] = (i % 2) ? -128 : 127;
        break;
    }
  }
  // Per-channel requantization parameters in the ranges TFLite produces: a
  // Q31 multiplier in [2^30, 2^31) and a shift that mostly scales down.
  std::uniform_int_distribution<int32_t> bias(-(1 << 20), 1 << 20);
  std::uniform_int_distribution<int32_t> mult(1 << 30, INT32_MAX);
  std::uniform_int_distribution<int32_t> shift(-14, 1);
  t.bias.resize(l.out_d);
  t.mult.resize(l.out_d);
  t.shift.resize(l.out_d);
  for (int n = 0; n < l.out_d; ++n) {
    t.bias[n]  = bias(rng);
    t.mult[n]  = mult(rng);
    t.shift[n] = shift(rng);
  }
  return t;
}

// Offsets as TFLite int8 models use them: input_offset = -input_zero_point, in
// [-127, 128]. MobileNet's are input_offset 128 and output_offset -128; the
// others catch rounding and offset bugs that -128 would hide (see #7).
constexpr Quant kQuants[] = {
    {128, -128, -128, 127},  // MobileNet: input and output zero point -128
    {0, 0, -128, 127},       // symmetric
    {-127, 5, -128, 127},    // the other end of the input-offset range
    {37, -3, -100, 90},      // a clamp narrower than int8
};

struct Case {
  Layer layer;
  Quant quant;
  Fill fill;
};

int CompareLayer(const Case &c, std::mt19937 &rng) {
  const Tensors t                = MakeTensors(c.layer, c.fill, rng);
  const std::vector<int8_t> got  = Dot4Conv1x1(c.layer, c.quant, t);
  const std::vector<int8_t> want = TfliteConv1x1(c.layer, c.quant, t);
  int mismatches                 = 0;
  for (size_t i = 0; i < got.size(); ++i)
    mismatches += got[i] != want[i];
  return mismatches;
}

TEST(Dot4GoldenTest, MobileNetPointwiseShapesRandom) {
  std::mt19937 rng(8);
  for (const Layer &l : kMobileNetPointwise) {
    for (const Quant &q : kQuants) {
      EXPECT_EQ(CompareLayer({l, q, Fill::kRandom}, rng), 0)
          << "hw " << l.hw << " in_d " << l.in_d << " out_d " << l.out_d << " input_offset "
          << q.input_offset << " output_offset " << q.output_offset;
    }
  }
}

// Extreme values on small spatial sizes with the deepest reductions, so the
// accumulator reaches its largest magnitudes (in_d = 256: up to 256 * 255 * 128).
TEST(Dot4GoldenTest, ExtremeValues) {
  std::mt19937 rng(80);
  const Layer layers[] = {{2, 256, 16}, {3, 128, 8}, {4, 8, 16}};
  for (const Layer &l : layers) {
    for (const Quant &q : kQuants) {
      for (Fill f : {Fill::kAllMin, Fill::kMinTimesMax, Fill::kAlternating}) {
        EXPECT_EQ(CompareLayer({l, q, f}, rng), 0)
            << "in_d " << l.in_d << " fill " << static_cast<int>(f) << " input_offset "
            << q.input_offset;
      }
    }
  }
}

// The folded bias must equal TFLite's sum of (x + input_offset) * w for every
// input offset in the int8 range, here on the deepest MobileNet reduction.
TEST(Dot4GoldenTest, EveryInputOffset) {
  std::mt19937 rng(800);
  const Layer l{1, 256, 4};
  for (int32_t off = -127; off <= 128; ++off) {
    const Quant q{off, 0, -128, 127};
    ASSERT_EQ(CompareLayer({l, q, Fill::kRandom}, rng), 0) << "input_offset " << off;
  }
}

}  // namespace
}  // namespace coralnpu_v2::opt::litert_micro
