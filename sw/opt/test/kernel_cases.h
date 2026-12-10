// Cases of the ops with weights, random data unless noted
// Each function compares optimized with TFLM's reference kernel and returns 1 on failure
#ifndef SW_OPT_TEST_KERNEL_CASES_H_
#define SW_OPT_TEST_KERNEL_CASES_H_

#include <cstdint>

#include "sw/opt/test/test_util.h"
#include "tensorflow/lite/c/builtin_op_data.h"
#include "tensorflow/lite/micro/micro_common.h"

struct ConvCase {
  int batches, in_h, in_w, in_c, out_c;
  int filter_h, filter_w, stride_h, stride_w, dilation_h, dilation_w;
  TfLitePadding padding;
  TfLiteFusedActivation activation;
  bool constant_weights = true;  // kernels fall back to reference otherwise
  bool has_bias         = true;
  bool per_channel      = true;
  bool left_shift       = false;  // first channel scales up
  int groups            = 1;
};

int TestConv(Rng &rng, const ConvCase &c, const TFLMRegistration &optimized, bool expect_faster,
             int tolerance = 0, int extra_persistent_bytes = INT32_MAX);

// Shapes that every CONV_2D kernel runs, tests decide what to expect of each
using ConvTest = int (*)(Rng &rng, const ConvCase &c);
int TestConvShapes(Rng &rng, ConvTest test);
int TestRandomConvs(Rng &rng, int count, ConvTest test);

struct DepthwiseConvCase {
  int batches, in_h, in_w, in_c, multiplier;
  int filter_h, filter_w, stride_h, stride_w, dilation;
  TfLitePadding padding;
  TfLiteFusedActivation activation;
  bool has_bias   = true;
  int min_weight  = -127;   // TFLite's quantization avoids -128
  bool extreme    = false;  // inputs are all -128 and weights all min_weight
  bool left_shift = false;  // first channel scales up
};

int TestDepthwiseConv(Rng &rng, const DepthwiseConvCase &c, const TFLMRegistration &optimized,
                      bool expect_faster, int tolerance);

// Same for DEPTHWISE_CONV_2D, fixed shapes, then random ones with one input channel
int TestDepthwiseShapes(Rng &rng, int (*test)(Rng &rng, const DepthwiseConvCase &c));

struct FullyConnectedCase {
  int rows, depth, channels;
  bool per_channel, has_bias;
  TfLiteFusedActivation activation;
  int outer              = 1;  // input dims {outer, rows / outer, depth}
  bool keep_num_dims     = false;
  int extreme_zero_point = 0;  // of the input, -128 or 127 for the largest accumulators
};

int TestFullyConnected(Rng &rng, const FullyConnectedCase &c, const TFLMRegistration &optimized,
                       bool expect_faster);

// Same for FULLY_CONNECTED
int TestFullyConnectedShapes(Rng &rng, int (*test)(Rng &rng, const FullyConnectedCase &c));

#endif  // SW_OPT_TEST_KERNEL_CASES_H_
