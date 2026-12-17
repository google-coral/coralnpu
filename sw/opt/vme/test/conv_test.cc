#include "sw/opt/vme/conv.h"

#include <cmath>
#include <cstdint>

#include "sw/opt/vme/test/kernel_runner.h"
#include "sw/opt/vme/test/test_util.h"
#include "tensorflow/lite/kernels/padding.h"
#include "tensorflow/lite/micro/kernels/conv.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

using tflite::testing::CreatePerChannelQuantizedTensor;
using tflite::testing::CreateQuantizedTensor;
using tflite::testing::FloatArrayFromFloats;
using tflite::testing::IntArrayFromInts;

struct Case {
  int batches, in_h, in_w, in_c, out_c;
  int filter_h, filter_w, stride_h, stride_w, dilation_h, dilation_w;
  TfLitePadding padding;
  TfLiteFusedActivation activation;
  bool constant_weights = true;  // otherwise the VME kernel falls back to the reference
  bool has_bias         = true;
  bool per_channel      = true;
};

constexpr int kMaxTensor   = 64 * 1024;
constexpr int kMaxChannels = 128;

alignas(16) int8_t input[kMaxTensor];
alignas(16) int8_t filter[kMaxTensor];
alignas(16) int32_t bias[kMaxChannels];
alignas(16) int8_t expected[kMaxTensor];
alignas(16) int8_t actual[kMaxTensor];
alignas(16) uint8_t arena[256 * 1024];
// Size first, as TFLM's test helpers expect
float filter_scales[kMaxChannels + 1];
float bias_scales[kMaxChannels + 1];
int zero_points[kMaxChannels + 1];

bool Run(const TFLMRegistration &registration, TfLiteTensor *tensors, bool has_bias,
         const TfLiteConvParams &params, uint32_t *instructions) {
  int inputs[]  = {3, 0, 1, has_bias ? 2 : -1};
  int outputs[] = {1, 3};
  KernelRunner runner(registration, tensors, IntArrayFromInts(inputs), IntArrayFromInts(outputs),
                      &params, arena, sizeof(arena));
  if (runner.InitAndPrepare() != kTfLiteOk) {
    return false;
  }
  const uint32_t start = Instret();
  const bool ok        = runner.Invoke() == kTfLiteOk;
  *instructions        = Instret() - start;
  return ok;
}

int TestCase(Rng &rng, const Case &c) {
  const int out_h = tflite::ComputeOutSize(c.padding, c.in_h, c.filter_h, c.stride_h, c.dilation_h);
  const int out_w = tflite::ComputeOutSize(c.padding, c.in_w, c.filter_w, c.stride_w, c.dilation_w);
  const int input_size  = c.batches * c.in_h * c.in_w * c.in_c;
  const int filter_size = c.out_c * c.filter_h * c.filter_w * c.in_c;
  const int output_size = c.batches * out_h * out_w * c.out_c;
  // Random shapes can be smaller than the filter
  if (out_h <= 0 || out_w <= 0) {
    return 0;
  }
  if (input_size > kMaxTensor || filter_size > kMaxTensor || output_size > kMaxTensor ||
      c.out_c > kMaxChannels) {
    Log("conv case larger than the test buffers\n");
    return 1;
  }

  for (int i = 0; i < input_size; ++i) {
    input[i] = rng.Int8();
  }
  for (int i = 0; i < filter_size; ++i) {
    filter[i] = rng.Int8();
  }
  // Effective scales from 2^-16 to 1 cover right shifts and the left shift of 0
  const float input_scale  = 0.05f;
  const float output_scale = 0.1f;
  const int scales         = c.per_channel ? c.out_c : 1;
  filter_scales[0] = bias_scales[0] = zero_points[0] = scales;
  for (int ch = 0; ch < scales; ++ch) {
    const float effective = std::exp2(-rng.Uniform(0, 160) / 10.0f);
    filter_scales[ch + 1] = effective * output_scale / input_scale;
    bias_scales[ch + 1]   = input_scale * filter_scales[ch + 1];
    zero_points[ch + 1]   = 0;
  }
  for (int ch = 0; ch < c.out_c; ++ch) {
    bias[ch] = static_cast<int32_t>(rng.Next()) >> rng.Uniform(12, 31);
  }

  int input_dims[]  = {4, c.batches, c.in_h, c.in_w, c.in_c};
  int filter_dims[] = {4, c.out_c, c.filter_h, c.filter_w, c.in_c};
  int bias_dims[]   = {1, c.out_c};
  int output_dims[] = {4, c.batches, out_h, out_w, c.out_c};
  TfLiteAffineQuantization filter_quant, bias_quant;
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(input, IntArrayFromInts(input_dims), input_scale,
                            rng.Uniform(-128, 127)),
      CreatePerChannelQuantizedTensor(filter, IntArrayFromInts(filter_dims),
                                      FloatArrayFromFloats(filter_scales),
                                      IntArrayFromInts(zero_points), &filter_quant, 0),
      CreatePerChannelQuantizedTensor(bias, IntArrayFromInts(bias_dims),
                                      FloatArrayFromFloats(bias_scales),
                                      IntArrayFromInts(zero_points), &bias_quant, 0),
      CreateQuantizedTensor(expected, IntArrayFromInts(output_dims), output_scale,
                            rng.Uniform(-128, 127)),
  };
  if (c.constant_weights) {
    tensors[1].allocation_type = tensors[2].allocation_type = kTfLiteMmapRo;
  }
  TfLiteConvParams params       = {};
  params.padding                = c.padding;
  params.stride_height          = c.stride_h;
  params.stride_width           = c.stride_w;
  params.dilation_height_factor = c.dilation_h;
  params.dilation_width_factor  = c.dilation_w;
  params.activation             = c.activation;
  params.quantized_bias_type    = kTfLiteInt32;

  Log("conv %dx%dx%dx%d -> %d, filter %dx%d stride %dx%d dilation %dx%d padding %d act %d bias %d "
      "per-channel %d: ",
      c.batches, c.in_h, c.in_w, c.in_c, c.out_c, c.filter_h, c.filter_w, c.stride_h, c.stride_w,
      c.dilation_h, c.dilation_w, c.padding, c.activation, c.has_bias, c.per_channel);
  uint32_t reference_instructions = 0;
  uint32_t vme_instructions       = 0;
  if (!Run(tflite::Register_CONV_2D(), tensors, c.has_bias, params, &reference_instructions)) {
    Log("reference failed\n");
    return 1;
  }
  tensors[3].data.int8 = actual;
  if (!Run(coralnpu_v2::opt::vme::Register_CONV_2D(), tensors, c.has_bias, params,
           &vme_instructions)) {
    Log("VME failed\n");
    return 1;
  }
  Log("%lu -> %lu instructions\n", static_cast<unsigned long>(reference_instructions),
      static_cast<unsigned long>(vme_instructions));
  const int mismatches = CountMismatches(actual, expected, output_size);
  // Rules out silently taking the reference fallback on shapes the VME kernel should handle
  const bool fell_back = c.constant_weights && vme_instructions >= reference_instructions;
  if (fell_back) {
    Log("  VME kernel not faster than the reference\n");
  }
  return mismatches != 0 || fell_back;
}

}  // namespace

int main() {
  Rng rng(2);
  // ResNet-8, DS-CNN and MobileNet-like layers, odd shapes and tails
  const Case cases[] = {
      {1, 32, 32, 3, 16, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 32, 32, 16, 16, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 32, 32, 16, 32, 3, 3, 2, 2, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 32, 32, 16, 32, 1, 1, 2, 2, 1, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 8, 8, 64, 64, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 49, 10, 1, 64, 10, 4, 2, 2, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 8, 8, 16, 32, 1, 1, 1, 1, 1, 1, kTfLitePaddingValid, kTfLiteActRelu6},
      {1, 7, 7, 24, 48, 1, 1, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 6, 6, 12, 40, 1, 1, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 12, 12, 8, 8, 5, 5, 1, 1, 2, 2, kTfLitePaddingValid, kTfLiteActReluN1To1},
      {2, 6, 5, 9, 20, 3, 3, 1, 1, 1, 1, kTfLitePaddingValid, kTfLiteActNone},
      {1, 9, 9, 7, 33, 4, 4, 3, 2, 1, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 1, 1, 100, 10, 1, 1, 1, 1, 1, 1, kTfLitePaddingValid, kTfLiteActNone},
      {1, 8, 8, 16, 32, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone, false},
      // Blocks alternating between in-place windows and im2col, in-place windows without padding
      {1, 24, 24, 8, 24, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 33, 33, 8, 16, 3, 3, 2, 2, 1, 1, kTfLitePaddingValid, kTfLiteActNone},
      // Dilation on one axis, in-place windows with dilated rows and im2col of dilated columns
      {1, 12, 32, 8, 8, 3, 3, 1, 1, 2, 1, kTfLitePaddingSame, kTfLiteActNone},
      {1, 10, 12, 8, 16, 3, 3, 1, 1, 1, 2, kTfLitePaddingValid, kTfLiteActNone},
      // Batches on in-place 1x1 rows with whole and partial blocks, no bias, per-tensor scales
      {2, 8, 8, 16, 40, 1, 1, 1, 1, 1, 1, kTfLitePaddingValid, kTfLiteActNone},
      {3, 6, 6, 16, 40, 1, 1, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 8, 8, 16, 32, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu, true, false},
      {1, 8, 8, 16, 32, 3, 3, 1, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone, true, true, false},
  };
  int failures = 0;
  for (const Case &c : cases) {
    failures += TestCase(rng, c);
  }
  const TfLitePadding paddings[]            = {kTfLitePaddingSame, kTfLitePaddingValid};
  const TfLiteFusedActivation activations[] = {kTfLiteActNone, kTfLiteActRelu, kTfLiteActRelu6,
                                               kTfLiteActReluN1To1};
  for (int i = 0; i < 40; ++i) {
    const Case c = {
        rng.Uniform(1, 2),           rng.Uniform(1, 12), rng.Uniform(1, 12),
        rng.Uniform(1, 24),          rng.Uniform(1, 48), rng.Uniform(1, 5),
        rng.Uniform(1, 5),           rng.Uniform(1, 3),  rng.Uniform(1, 3),
        rng.Uniform(1, 2),           rng.Uniform(1, 2),  paddings[rng.Next() % 2],
        activations[rng.Next() % 4],
    };
    failures += TestCase(rng, c);
  }
  Log("conv_test: %d failing cases\n", failures);
  return failures;
}
