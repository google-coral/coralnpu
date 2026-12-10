#include "sw/opt/vme/fully_connected.h"

#include <cmath>
#include <cstdint>

#include "sw/opt/test/kernel_runner.h"
#include "sw/opt/test/test_util.h"
#include "tensorflow/lite/micro/kernels/fully_connected.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

using tflite::testing::CreatePerChannelQuantizedTensor;
using tflite::testing::CreateQuantizedTensor;
using tflite::testing::FloatArrayFromFloats;
using tflite::testing::IntArrayFromInts;

struct Case {
  int rows, depth, channels;
  bool per_channel, has_bias;
  TfLiteFusedActivation activation;
  int outer          = 1;  // input dims {outer, rows / outer, depth}
  bool keep_num_dims = false;
};

constexpr int kMaxTensor   = 96 * 1024;
constexpr int kMaxChannels = 512;

alignas(16) int8_t input[kMaxTensor];
alignas(16) int8_t filter[kMaxTensor];
alignas(16) int32_t bias[kMaxChannels];
alignas(16) int8_t expected[kMaxTensor];
alignas(16) int8_t actual[kMaxTensor];
// Size first, as TFLM's test helpers expect
float filter_scales[kMaxChannels + 1];
float bias_scales[kMaxChannels + 1];
int zero_points[kMaxChannels + 1];

int TestCase(Rng &rng, const Case &c) {
  const int input_size  = c.rows * c.depth;
  const int filter_size = c.channels * c.depth;
  const int output_size = c.rows * c.channels;
  if (input_size > kMaxTensor || filter_size > kMaxTensor || output_size > kMaxTensor ||
      c.channels > kMaxChannels) {
    Log("fully connected case larger than the test buffers\n");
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
  const int scales         = c.per_channel ? c.channels : 1;
  filter_scales[0] = bias_scales[0] = zero_points[0] = scales;
  for (int ch = 0; ch < scales; ++ch) {
    filter_scales[ch + 1] = std::exp2(-rng.Uniform(0, 160) / 10.0f) * output_scale / input_scale;
    bias_scales[ch + 1]   = input_scale * filter_scales[ch + 1];
    zero_points[ch + 1]   = 0;
  }
  for (int ch = 0; ch < c.channels; ++ch) {
    bias[ch] = static_cast<int32_t>(rng.Next()) >> rng.Uniform(12, 31);
  }

  int input_dims[]  = {3, c.outer, c.rows / c.outer, c.depth};
  int filter_dims[] = {2, c.channels, c.depth};
  int bias_dims[]   = {1, c.channels};
  int output_dims[] = {3, c.outer, c.rows / c.outer, c.channels};
  if (!c.keep_num_dims) {
    output_dims[0] = 2;
    output_dims[1] = c.rows;
    output_dims[2] = c.channels;
  }
  TfLiteAffineQuantization filter_quant, bias_quant;
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(input, IntArrayFromInts(input_dims), input_scale,
                            rng.Uniform(-128, 127)),
      c.per_channel
          ? CreatePerChannelQuantizedTensor(filter, IntArrayFromInts(filter_dims),
                                            FloatArrayFromFloats(filter_scales),
                                            IntArrayFromInts(zero_points), &filter_quant, 0)
          : CreateQuantizedTensor(filter, IntArrayFromInts(filter_dims), filter_scales[1], 0),
      c.per_channel ? CreatePerChannelQuantizedTensor(bias, IntArrayFromInts(bias_dims),
                                                      FloatArrayFromFloats(bias_scales),
                                                      IntArrayFromInts(zero_points), &bias_quant, 0)
                    : CreateQuantizedTensor(bias, IntArrayFromInts(bias_dims), bias_scales[1], 0),
      CreateQuantizedTensor(expected, IntArrayFromInts(output_dims), output_scale,
                            rng.Uniform(-128, 127)),
  };
  tensors[1].allocation_type = tensors[2].allocation_type = kTfLiteMmapRo;
  TfLiteFullyConnectedParams params                       = {};
  params.activation                                       = c.activation;
  params.quantized_bias_type                              = kTfLiteInt32;
  params.keep_num_dims                                    = c.keep_num_dims;

  Log("fully connected %dx%d -> %d, per-channel %d bias %d act %d outer %d keep dims %d: ", c.rows,
      c.depth, c.channels, c.per_channel, c.has_bias, c.activation, c.outer, c.keep_num_dims);
  int inputs[]  = {3, 0, 1, c.has_bias ? 2 : -1};
  int outputs[] = {1, 3};
  return CompareKernels(tflite::Register_FULLY_CONNECTED(),
                        coralnpu_v2::opt::vme::Register_FULLY_CONNECTED(), tensors,
                        IntArrayFromInts(inputs), IntArrayFromInts(outputs), &params, actual,
                        /*expect_faster=*/true);
}

}  // namespace

int main() {
  Rng rng(3);
  // Classifier heads, autoencoder and transformer-like layers, and tails
  const Case cases[] = {
      {1, 64, 10, false, true, kTfLiteActNone},
      {1, 640, 128, false, true, kTfLiteActRelu},
      {1, 27, 33, true, true, kTfLiteActNone},
      {5, 100, 70, false, false, kTfLiteActNone},
      {32, 64, 32, true, true, kTfLiteActRelu6},
      {33, 72, 50, true, false, kTfLiteActNone},
      {70, 13, 128, false, true, kTfLiteActNone},
      {128, 128, 512, true, true, kTfLiteActNone},
      // Few channels, in whole and partial blocks of 64 rows
      {64, 48, 16, true, true, kTfLiteActNone},
      {70, 40, 12, false, true, kTfLiteActRelu},
      // 3D inputs, with and without keeping their dimensions
      {40, 24, 40, true, true, kTfLiteActNone, 2, true},
      {40, 24, 40, false, true, kTfLiteActNone, 2, false},
      {66, 20, 33, true, false, kTfLiteActRelu, 3, false},
  };
  int failures = 0;
  for (const Case &c : cases) {
    failures += TestCase(rng, c);
  }
  const TfLiteFusedActivation activations[] = {kTfLiteActNone, kTfLiteActRelu, kTfLiteActRelu6,
                                               kTfLiteActReluN1To1};
  for (int i = 0; i < 30; ++i) {
    const Case c = {
        rng.Uniform(1, 70),  rng.Uniform(1, 300), rng.Uniform(1, 100),
        rng.Next() % 2 == 0, rng.Next() % 4 != 0, activations[rng.Next() % 4],
    };
    failures += TestCase(rng, c);
  }
  Log("fully_connected_test: %d failing cases\n", failures);
  return failures;
}
