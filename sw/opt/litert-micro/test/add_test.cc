#include "sw/opt/litert-micro/add.h"

#include <cmath>
#include <cstdint>

#include "sw/opt/test/kernel_runner.h"
#include "sw/opt/test/test_util.h"
#include "tensorflow/lite/micro/kernels/add.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

using tflite::testing::CreateQuantizedTensor;
using tflite::testing::IntArrayFromInts;

constexpr int kMaxSize = 16 * 1024;

alignas(16) int8_t input1[kMaxSize];
alignas(16) int8_t input2[kMaxSize];
alignas(16) int8_t expected[kMaxSize];
alignas(16) int8_t actual[kMaxSize];

float Scale(Rng &rng) { return std::exp2(-rng.Uniform(0, 70) / 10.0f); }

// size elements, or input2 of one element broadcast to all of them
// ties halves the sum, so odd sums are rounding ties
int TestCase(Rng &rng, int size, bool broadcast, TfLiteFusedActivation activation,
             bool ties = false) {
  for (int i = 0; i < size; ++i) {
    input1[i] = rng.Int8();
    input2[i] = rng.Int8();
  }
  int dims[]             = {1, size};
  int single_dims[]      = {1, 1};
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(input1, IntArrayFromInts(dims), ties ? 0.5f : Scale(rng),
                            rng.Uniform(-128, 127)),
      CreateQuantizedTensor(input2, IntArrayFromInts(broadcast ? single_dims : dims),
                            ties ? 0.5f : Scale(rng), rng.Uniform(-128, 127)),
      CreateQuantizedTensor(expected, IntArrayFromInts(dims), ties ? 1.0f : Scale(rng),
                            rng.Uniform(-128, 127)),
  };
  TfLiteAddParams params = {};
  params.activation      = activation;

  Log("add %d broadcast %d act %d ties %d: ", size, broadcast, activation, ties);
  int inputs[]  = {2, 0, 1};
  int outputs[] = {1, 2};
  return CompareKernels(tflite::Register_ADD(), coralnpu_v2::opt::litert_micro::Register_ADD(),
                        tensors, IntArrayFromInts(inputs), IntArrayFromInts(outputs), &params,
                        actual, /*expect_faster=*/!broadcast && size >= 16);
}

}  // namespace

int main() {
  Rng rng(5);
  const TfLiteFusedActivation activations[] = {kTfLiteActNone, kTfLiteActRelu, kTfLiteActRelu6,
                                               kTfLiteActReluN1To1};
  int failures                              = 0;
  // ResNet-8's residual adds, vector tails, negative rounding ties and a broadcast fallback
  for (const int size : {16384, 8192, 4096, 1, 15, 16, 17, 1000}) {
    failures += TestCase(rng, size, false, activations[rng.Next() % 4]);
  }
  failures += TestCase(rng, 4096, false, kTfLiteActNone, /*ties=*/true);
  failures += TestCase(rng, 100, true, kTfLiteActNone);
  for (int i = 0; i < 40; ++i) {
    failures += TestCase(rng, rng.Uniform(1, 2000), false, activations[rng.Next() % 4]);
  }
  Log("add_test: %d failing cases\n", failures);
  return failures;
}
