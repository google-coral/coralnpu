// tflite::micro::KernelRunner with a caller-provided arena, as its own holds only 10 KB
#ifndef SW_OPT_TEST_KERNEL_RUNNER_H_
#define SW_OPT_TEST_KERNEL_RUNNER_H_

#include <cstddef>
#include <cstdint>

#include "tensorflow/lite/c/builtin_op_data.h"
#include "tensorflow/lite/micro/arena_allocator/single_arena_buffer_allocator.h"
#include "tensorflow/lite/micro/fake_micro_context.h"
#include "tensorflow/lite/micro/micro_common.h"
#include "tensorflow/lite/micro/mock_micro_graph.h"

constexpr TfLitePadding kPaddings[]            = {kTfLitePaddingSame, kTfLitePaddingValid};
constexpr TfLiteFusedActivation kActivations[] = {kTfLiteActNone, kTfLiteActRelu, kTfLiteActRelu6,
                                                  kTfLiteActReluN1To1};

class KernelRunner {
 public:
  KernelRunner(const TFLMRegistration &registration, TfLiteTensor *tensors, TfLiteIntArray *inputs,
               TfLiteIntArray *outputs, const void *builtin_data, uint8_t *arena,
               size_t arena_bytes);
  TfLiteStatus InitAndPrepare();
  TfLiteStatus Invoke();

 private:
  void ClearBufferApi();

  const TFLMRegistration &registration_;
  tflite::SingleArenaBufferAllocator *allocator_;
  tflite::MockMicroGraph mock_micro_graph_;
  tflite::FakeMicroContext fake_micro_context_;
  TfLiteContext context_ = {};
  TfLiteNode node_       = {};
};

// Runs reference, then optimized with output redirected to actual, and compares int8 outputs
// Outputs may differ by up to tolerance
// expect_faster also fails optimized runs not faster than reference, ruling out silent fallbacks
// extra_persistent_bytes is how much more persistent arena than reference optimized may use, a
// model sized for the reference fails to allocate otherwise
// Returns 1 on failure
int CompareKernels(const TFLMRegistration &reference, const TFLMRegistration &optimized,
                   TfLiteTensor *tensors, TfLiteIntArray *inputs, TfLiteIntArray *outputs,
                   const void *builtin_data, int8_t *actual, bool expect_faster, int tolerance = 0,
                   int extra_persistent_bytes = INT32_MAX);

#endif  // SW_OPT_TEST_KERNEL_RUNNER_H_
