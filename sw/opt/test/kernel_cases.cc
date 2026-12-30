#include "sw/opt/test/kernel_cases.h"

#include <algorithm>
#include <cmath>

#include "sw/opt/test/kernel_runner.h"
#include "tensorflow/lite/kernels/padding.h"
#include "tensorflow/lite/micro/kernels/conv.h"
#include "tensorflow/lite/micro/kernels/depthwise_conv.h"
#include "tensorflow/lite/micro/kernels/fully_connected.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

constexpr int kRandomZeroPoint = INT32_MAX;

using tflite::testing::CreatePerChannelQuantizedTensor;
using tflite::testing::CreateQuantizedTensor;
using tflite::testing::FloatArrayFromFloats;
using tflite::testing::IntArrayFromInts;

constexpr int kMaxTensor   = 96 * 1024;
constexpr int kMaxChannels = 512;
constexpr int kGuard       = 1024;  // bytes around the output that must stay untouched

alignas(16) int8_t input[kMaxTensor];
alignas(16) int8_t filter[kMaxTensor + 16];
alignas(16) int32_t bias[kMaxChannels];
alignas(16) int8_t expected[kMaxTensor];
alignas(16) int8_t actual[kGuard + kMaxTensor + kGuard];
// Size first, as TFLM's test helpers expect
float filter_scales[kMaxChannels + 1];
float bias_scales[kMaxChannels + 1];
int zero_points[kMaxChannels + 1];

// What a case needs besides the op's parameters
struct Data {
  int *input_dims, *filter_dims, *output_dims;  // size first, last output dimension is channels
  int filter_axis       = 0;                    // of the channels
  bool per_channel      = true;
  bool has_bias         = true;
  bool null_bias_input  = true;  // else ops without bias have one input less
  bool constant_weights = true;
  int min_weight        = -128;
  bool extreme          = false;  // all inputs are extreme_input and all weights min_weight
  int extreme_input     = -128;
  bool clamps           = false;  // outputs, by an activation
  bool left_shift       = false;  // first channel scales up
  int min_right_shift   = 0;      // of the others, in tenths
  int max_right_shift   = 160;
  int min_bias_shift    = 12;  // of random 32-bit values
  int input_zero_point  = kRandomZeroPoint;
  bool expect_faster    = true;
  int tolerance         = 0;
  int persistent_bytes  = INT32_MAX;
};

int Size(const int *dims) {
  int size = 1;
  for (int i = 1; i <= dims[0]; ++i) {
    size *= dims[i];
  }
  return size;
}

int Compare(Rng &rng, const Data &d, const TFLMRegistration &reference,
            const TFLMRegistration &optimized, const void *params) {
  const int channels = d.output_dims[d.output_dims[0]];
  if (std::max({Size(d.input_dims), Size(d.filter_dims), Size(d.output_dims)}) > kMaxTensor ||
      channels > kMaxChannels) {
    Log("larger than the test buffers\n");
    return 1;
  }
  std::generate_n(input, Size(d.input_dims),
                  [&] { return d.extreme ? d.extreme_input : rng.Int8(); });
  // Models only align filters to 4 bytes
  int8_t *weights = filter + rng.Uniform(0, 15);
  std::generate_n(weights, Size(d.filter_dims),
                  [&] { return d.extreme ? d.min_weight : rng.Uniform(d.min_weight, 127); });
  std::generate_n(bias, channels, [&] {
    return static_cast<int32_t>(rng.Next()) >> rng.Uniform(d.min_bias_shift, 31);
  });

  // Effective scales from 2^-16 to almost 1 are right shifts, and 1 is a left shift of 0
  const float input_scale  = 0.05f;
  const float output_scale = 0.1f;
  const int scales         = d.per_channel ? channels : 1;
  filter_scales[0] = bias_scales[0] = zero_points[0] = scales;
  for (int ch = 1; ch <= scales; ++ch) {
    const float effective =
        d.left_shift && ch == 1
            ? 2.0f
            : std::exp2(-rng.Uniform(d.min_right_shift, d.max_right_shift) / 10.0f);
    filter_scales[ch] = effective * output_scale / input_scale;
    bias_scales[ch]   = input_scale * filter_scales[ch];
    zero_points[ch]   = 0;
  }
  // Both ends of the range in a third of the cases each. Activations clamp outputs to the zero
  // point, so a high one would make all of them equal and hide wrong sums
  const auto zero_point = [&](int highest) {
    const int random[] = {-128, highest, rng.Uniform(-128, highest)};
    return random[rng.Next() % 3];
  };

  int bias_dims[] = {1, channels};
  TfLiteAffineQuantization filter_quant, bias_quant;
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(
          input, IntArrayFromInts(d.input_dims), input_scale,
          d.input_zero_point == kRandomZeroPoint ? zero_point(127) : d.input_zero_point),
      CreatePerChannelQuantizedTensor(weights, IntArrayFromInts(d.filter_dims),
                                      FloatArrayFromFloats(filter_scales),
                                      IntArrayFromInts(zero_points), &filter_quant, d.filter_axis),
      CreatePerChannelQuantizedTensor(bias, IntArrayFromInts(bias_dims),
                                      FloatArrayFromFloats(bias_scales),
                                      IntArrayFromInts(zero_points), &bias_quant, 0),
      CreateQuantizedTensor(expected, IntArrayFromInts(d.output_dims), output_scale,
                            zero_point(d.clamps ? 0 : 127)),
  };
  // Fully connected reads per-tensor scales here
  tensors[1].params.scale = filter_scales[1];
  tensors[2].params.scale = bias_scales[1];
  if (d.constant_weights) {
    tensors[1].allocation_type = tensors[2].allocation_type = kTfLiteMmapRo;
  }
  int inputs[]  = {d.has_bias || d.null_bias_input ? 3 : 2, 0, 1, d.has_bias ? 2 : -1};
  int outputs[] = {1, 3};
  int8_t *end   = actual + kGuard + Size(d.output_dims);
  std::fill_n(actual, kGuard, 99);
  std::fill_n(end, kGuard, 99);
  const int failed   = CompareKernels(reference, optimized, tensors, IntArrayFromInts(inputs),
                                      IntArrayFromInts(outputs), params, actual + kGuard,
                                      d.expect_faster, d.tolerance, d.persistent_bytes);
  const auto touched = [](int8_t value) { return value != 99; };
  if (std::any_of(actual, actual + kGuard, touched) || std::any_of(end, end + kGuard, touched)) {
    Log("  wrote outside the output\n");
    return 1;
  }
  return failed;
}

// Filter rows or columns inside the image, the reference skips others
int Inside(int image, int filter, int dilation) {
  return std::min(filter, (image - 1) / dilation + 1);
}

// Setup costs more than this many multiplications take
constexpr int kFewMultiplications = 1000;

}  // namespace

int TestConv(Rng &rng, const ConvCase &c, const TFLMRegistration &optimized, bool expect_faster,
             int tolerance, int extra_persistent_bytes) {
  const int out_h = tflite::ComputeOutSize(c.padding, c.in_h, c.filter_h, c.stride_h, c.dilation_h);
  const int out_w = tflite::ComputeOutSize(c.padding, c.in_w, c.filter_w, c.stride_w, c.dilation_w);
  // Random shapes can be smaller than the filter
  if (out_h <= 0 || out_w <= 0) {
    return 0;
  }
  Log("conv %dx%dx%dx%d -> %d, filter %dx%d stride %dx%d dilation %dx%d padding %d act %d bias %d "
      "per-channel %d: ",
      c.batches, c.in_h, c.in_w, c.in_c, c.out_c, c.filter_h, c.filter_w, c.stride_h, c.stride_w,
      c.dilation_h, c.dilation_w, c.padding, c.activation, c.has_bias, c.per_channel);

  int input_dims[]              = {4, c.batches, c.in_h, c.in_w, c.in_c};
  int filter_dims[]             = {4, c.out_c, c.filter_h, c.filter_w, c.in_c / c.groups};
  int output_dims[]             = {4, c.batches, out_h, out_w, c.out_c};
  TfLiteConvParams params       = {};
  params.padding                = c.padding;
  params.stride_height          = c.stride_h;
  params.stride_width           = c.stride_w;
  params.dilation_height_factor = c.dilation_h;
  params.dilation_width_factor  = c.dilation_w;
  params.activation             = c.activation;
  params.quantized_bias_type    = kTfLiteInt32;
  Data data                     = {input_dims, filter_dims, output_dims};
  data.per_channel              = c.per_channel;
  data.clamps                   = c.activation != kTfLiteActNone;
  data.has_bias                 = c.has_bias;
  data.constant_weights         = c.constant_weights;
  data.left_shift               = c.left_shift;
  const int multiplications     = out_h * out_w * Inside(c.in_h, c.filter_h, c.dilation_h) *
                              Inside(c.in_w, c.filter_w, c.dilation_w) * filter_dims[4] * c.out_c;
  data.expect_faster    = expect_faster && multiplications >= kFewMultiplications;
  data.tolerance        = tolerance;
  data.persistent_bytes = extra_persistent_bytes;
  return Compare(rng, data, tflite::Register_CONV_2D(), optimized, &params);
}

int TestDepthwiseConv(Rng &rng, const DepthwiseConvCase &c, const TFLMRegistration &optimized,
                      bool expect_faster, int tolerance) {
  const int out_h = tflite::ComputeOutSize(c.padding, c.in_h, c.filter_h, c.stride_h, c.dilation);
  const int out_w = tflite::ComputeOutSize(c.padding, c.in_w, c.filter_w, c.stride_w, c.dilation);
  const int out_c = c.in_c * c.multiplier;
  if (out_h <= 0 || out_w <= 0) {
    return 0;
  }
  Log("depthwise %dx%dx%dx%d x%d, filter %dx%d stride %dx%d dilation %d padding %d act %d "
      "bias %d: ",
      c.batches, c.in_h, c.in_w, c.in_c, c.multiplier, c.filter_h, c.filter_w, c.stride_h,
      c.stride_w, c.dilation, c.padding, c.activation, c.has_bias);

  int input_dims[]                 = {4, c.batches, c.in_h, c.in_w, c.in_c};
  int filter_dims[]                = {4, 1, c.filter_h, c.filter_w, out_c};
  int output_dims[]                = {4, c.batches, out_h, out_w, out_c};
  TfLiteDepthwiseConvParams params = {};
  params.padding                   = c.padding;
  params.stride_height             = c.stride_h;
  params.stride_width              = c.stride_w;
  params.dilation_height_factor    = c.dilation;
  params.dilation_width_factor     = c.dilation;
  params.depth_multiplier          = c.multiplier;
  params.activation                = c.activation;
  Data data                        = {input_dims, filter_dims, output_dims, /*filter_axis=*/3};
  data.clamps                      = c.activation != kTfLiteActNone;
  data.has_bias                    = c.has_bias;
  data.null_bias_input             = false;  // TFLM's kernels count inputs to find the bias
  data.min_weight                  = c.min_weight;
  data.extreme                     = c.extreme;
  data.left_shift                  = c.left_shift;
  data.min_right_shift             = 1;  // the 3x3 kernel leaves others to the general one
  const int multiplications        = out_h * out_w * Inside(c.in_h, c.filter_h, c.dilation) *
                              Inside(c.in_w, c.filter_w, c.dilation) * out_c;
  data.expect_faster = expect_faster && multiplications >= kFewMultiplications;
  data.tolerance     = tolerance;
  return Compare(rng, data, tflite::Register_DEPTHWISE_CONV_2D(), optimized, &params);
}

int TestFullyConnected(Rng &rng, const FullyConnectedCase &c, const TFLMRegistration &optimized,
                       bool expect_faster) {
  Log("fully connected %dx%d -> %d, per-channel %d bias %d act %d outer %d keep dims %d: ", c.rows,
      c.depth, c.channels, c.per_channel, c.has_bias, c.activation, c.outer, c.keep_num_dims);

  int input_dims[]                  = {3, c.outer, c.rows / c.outer, c.depth};
  int filter_dims[]                 = {2, c.channels, c.depth};
  int kept_dims[]                   = {3, c.outer, c.rows / c.outer, c.channels};
  int flat_dims[]                   = {2, c.rows, c.channels};
  TfLiteFullyConnectedParams params = {};
  params.activation                 = c.activation;
  params.quantized_bias_type        = kTfLiteInt32;
  params.keep_num_dims              = c.keep_num_dims;

  Data data        = {input_dims, filter_dims, c.keep_num_dims ? kept_dims : flat_dims};
  data.per_channel = c.per_channel;
  data.clamps      = c.activation != kTfLiteActNone;
  data.has_bias    = c.has_bias;
  if (c.extreme_zero_point != 0) {
    data.extreme          = true;
    data.extreme_input    = c.extreme_zero_point > 0 ? -128 : 127;
    data.input_zero_point = c.extreme_zero_point;
  } else if (!c.per_channel) {
    // One scale for all outputs, which hides wrong sums if they are clamped or nearly the same
    data.min_right_shift = 65 + static_cast<int>(5 * std::log2(c.depth));
    data.max_right_shift = data.min_right_shift + 20;
    data.min_bias_shift  = 18;
  }
  data.expect_faster = expect_faster;
  return Compare(rng, data, tflite::Register_FULLY_CONNECTED(), optimized, &params);
}

int TestFullyConnectedShapes(Rng &rng, int (*test)(Rng &rng, const FullyConnectedCase &c)) {
  const FullyConnectedCase cases[] = {
      // Classifiers, autoencoder and transformer-like layers
      {1, 64, 10, false, true, kTfLiteActNone},
      {1, 640, 128, false, true, kTfLiteActRelu},
      {32, 64, 32, true, true, kTfLiteActRelu6},
      {128, 128, 512, true, true, kTfLiteActNone},
      // Depths around vector lengths
      {1, 1, 1, false, true, kTfLiteActNone},
      {1, 15, 3, false, true, kTfLiteActNone},
      {2, 129, 5, false, true, kTfLiteActReluN1To1},
      {1, 27, 33, true, true, kTfLiteActNone},
      // Blocks of up to 64 rows: read in place, or the last one copied
      {16, 64, 40, false, true, kTfLiteActNone},
      {40, 64, 40, true, true, kTfLiteActNone},
      {17, 64, 40, true, true, kTfLiteActNone},
      {3, 12, 40, true, true, kTfLiteActNone},
      {5, 100, 70, false, false, kTfLiteActNone},
      {33, 72, 50, true, false, kTfLiteActNone},
      {70, 13, 128, false, true, kTfLiteActNone},
      // Few channels, in whole and partial blocks of 64 rows
      {64, 48, 16, true, true, kTfLiteActNone},
      {70, 40, 12, false, true, kTfLiteActRelu},
      // Partial groups of 16 channels with whole ones in front and without
      {1, 64, 15, true, true, kTfLiteActNone},
      {1, 64, 49, true, true, kTfLiteActNone},
      {32, 64, 17, false, true, kTfLiteActNone},
      {64, 64, 1, true, true, kTfLiteActNone},
      // 3D inputs, with and without keeping their dimensions
      {40, 24, 40, true, true, kTfLiteActNone, 2, true},
      {66, 20, 33, false, false, kTfLiteActRelu, 3, false},
      // Accumulators far beyond the output range
      {1, 640, 4, false, true, kTfLiteActNone, 1, false, 127},
      {1, 640, 4, false, true, kTfLiteActNone, 1, false, -128},
  };
  int failures = 0;
  for (const FullyConnectedCase &c : cases) {
    failures += test(rng, c);
  }
  for (int i = 0; i < 30; ++i) {
    const FullyConnectedCase c = {
        rng.Uniform(1, 70),  rng.Uniform(1, 300), rng.Uniform(1, 100),
        rng.Next() % 2 == 0, rng.Next() % 4 != 0, kActivations[rng.Next() % 4],
    };
    failures += test(rng, c);
  }
  return failures;
}
