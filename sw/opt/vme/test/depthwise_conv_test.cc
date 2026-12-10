#include "sw/opt/litert-micro/depthwise_conv.h"

#include <cmath>
#include <cstdint>

#include "sw/opt/vme/conv.h"
#include "sw/opt/vme/test/kernel_runner.h"
#include "sw/opt/vme/test/test_util.h"
#include "tensorflow/lite/kernels/padding.h"
#include "tensorflow/lite/micro/kernels/depthwise_conv.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

using tflite::testing::CreatePerChannelQuantizedTensor;
using tflite::testing::CreateQuantizedTensor;
using tflite::testing::FloatArrayFromFloats;
using tflite::testing::IntArrayFromInts;

struct Case {
  int batches, in_h, in_w, in_c, multiplier;
  int filter_h, filter_w, stride_h, stride_w, dilation;
  TfLitePadding padding;
  TfLiteFusedActivation activation;
  bool has_bias = true;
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
         const TfLiteDepthwiseConvParams &params, uint32_t *instructions) {
  // TFLM's depthwise kernels count inputs to find the bias
  int inputs[]  = {has_bias ? 3 : 2, 0, 1, 2};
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
  const int out_h = tflite::ComputeOutSize(c.padding, c.in_h, c.filter_h, c.stride_h, c.dilation);
  const int out_w = tflite::ComputeOutSize(c.padding, c.in_w, c.filter_w, c.stride_w, c.dilation);
  const int out_c = c.in_c * c.multiplier;
  const int input_size  = c.batches * c.in_h * c.in_w * c.in_c;
  const int filter_size = c.filter_h * c.filter_w * out_c;
  const int output_size = c.batches * out_h * out_w * out_c;
  // Random shapes can be smaller than the filter
  if (out_h <= 0 || out_w <= 0) {
    return 0;
  }
  if (input_size > kMaxTensor || filter_size > kMaxTensor || output_size > kMaxTensor ||
      out_c > kMaxChannels) {
    Log("depthwise case larger than the test buffers\n");
    return 1;
  }

  for (int i = 0; i < input_size; ++i) {
    input[i] = rng.Int8();
  }
  for (int i = 0; i < filter_size; ++i) {
    filter[i] = rng.Int8();
  }
  const float input_scale  = 0.05f;
  const float output_scale = 0.1f;
  filter_scales[0] = bias_scales[0] = zero_points[0] = out_c;
  for (int ch = 0; ch < out_c; ++ch) {
    filter_scales[ch + 1] = std::exp2(-rng.Uniform(0, 120) / 10.0f) * output_scale / input_scale;
    bias_scales[ch + 1]   = input_scale * filter_scales[ch + 1];
    zero_points[ch + 1]   = 0;
    bias[ch]              = static_cast<int32_t>(rng.Next()) >> rng.Uniform(12, 31);
  }

  int input_dims[]  = {4, c.batches, c.in_h, c.in_w, c.in_c};
  int filter_dims[] = {4, 1, c.filter_h, c.filter_w, out_c};
  int bias_dims[]   = {1, out_c};
  int output_dims[] = {4, c.batches, out_h, out_w, out_c};
  TfLiteAffineQuantization filter_quant, bias_quant;
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(input, IntArrayFromInts(input_dims), input_scale,
                            rng.Uniform(-128, 127)),
      CreatePerChannelQuantizedTensor(filter, IntArrayFromInts(filter_dims),
                                      FloatArrayFromFloats(filter_scales),
                                      IntArrayFromInts(zero_points), &filter_quant, 3),
      CreatePerChannelQuantizedTensor(bias, IntArrayFromInts(bias_dims),
                                      FloatArrayFromFloats(bias_scales),
                                      IntArrayFromInts(zero_points), &bias_quant, 0),
      CreateQuantizedTensor(expected, IntArrayFromInts(output_dims), output_scale,
                            rng.Uniform(-128, 127)),
  };
  tensors[1].allocation_type = tensors[2].allocation_type = kTfLiteMmapRo;
  TfLiteDepthwiseConvParams params                        = {};
  params.padding                                          = c.padding;
  params.stride_height                                    = c.stride_h;
  params.stride_width                                     = c.stride_w;
  params.dilation_height_factor                           = c.dilation;
  params.dilation_width_factor                            = c.dilation;
  params.depth_multiplier                                 = c.multiplier;
  params.activation                                       = c.activation;

  Log("depthwise %dx%dx%dx%d x%d, filter %dx%d stride %dx%d dilation %d padding %d act %d "
      "bias %d: ",
      c.batches, c.in_h, c.in_w, c.in_c, c.multiplier, c.filter_h, c.filter_w, c.stride_h,
      c.stride_w, c.dilation, c.padding, c.activation, c.has_bias);
  const bool vme                  = c.in_c == 1;
  uint32_t reference_instructions = 0;
  uint32_t vme_instructions       = 0;
  if (!Run(vme ? tflite::Register_DEPTHWISE_CONV_2D()
               : coralnpu_v2::opt::litert_micro::Register_DEPTHWISE_CONV_2D(),
           tensors, c.has_bias, params, &reference_instructions)) {
    Log("reference failed\n");
    return 1;
  }
  tensors[3].data.int8 = actual;
  if (!Run(coralnpu_v2::opt::vme::Register_DEPTHWISE_CONV_2D(), tensors, c.has_bias, params,
           &vme_instructions)) {
    Log("VME failed\n");
    return 1;
  }
  Log("%lu -> %lu instructions\n", static_cast<unsigned long>(reference_instructions),
      static_cast<unsigned long>(vme_instructions));
  const int mismatches = CountMismatches(actual, expected, output_size);
  // Rules out silently taking the fallback with one input channel
  const bool fell_back = vme && vme_instructions >= reference_instructions;
  if (fell_back) {
    Log("  VME kernel not faster than the reference\n");
  }
  return mismatches != 0 || fell_back;
}

}  // namespace

int main() {
  Rng rng(4);
  // Person detection's first layer, multipliers below and above a block, dilation, no bias, and
  // sw/opt fallbacks with several input channels
  const Case cases[] = {
      {1, 96, 96, 1, 8, 3, 3, 2, 2, 1, kTfLitePaddingSame, kTfLiteActRelu6},
      {1, 20, 20, 1, 16, 3, 3, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 12, 12, 1, 40, 3, 3, 1, 1, 1, kTfLitePaddingSame, kTfLiteActNone, false},
      {2, 9, 7, 1, 3, 5, 5, 2, 2, 2, kTfLitePaddingValid, kTfLiteActNone},
      {1, 10, 10, 8, 1, 3, 3, 1, 1, 1, kTfLitePaddingSame, kTfLiteActRelu},
      {1, 8, 8, 4, 2, 3, 3, 2, 2, 1, kTfLitePaddingSame, kTfLiteActNone},
  };
  int failures = 0;
  for (const Case &c : cases) {
    failures += TestCase(rng, c);
  }
  const TfLitePadding paddings[]            = {kTfLitePaddingSame, kTfLitePaddingValid};
  const TfLiteFusedActivation activations[] = {kTfLiteActNone, kTfLiteActRelu, kTfLiteActRelu6,
                                               kTfLiteActReluN1To1};
  for (int i = 0; i < 20; ++i) {
    const Case c = {
        rng.Uniform(1, 2),        rng.Uniform(1, 16),
        rng.Uniform(1, 16),       1,
        rng.Uniform(1, 40),       rng.Uniform(1, 5),
        rng.Uniform(1, 5),        rng.Uniform(1, 3),
        rng.Uniform(1, 3),        rng.Uniform(1, 2),
        paddings[rng.Next() % 2], activations[rng.Next() % 4],
    };
    failures += TestCase(rng, c);
  }
  Log("depthwise_conv_test: %d failing cases\n", failures);
  return failures;
}
