// tflite::micro::KernelRunner with a caller-provided arena, as its own holds only 10 KB
#ifndef SW_OPT_VME_TEST_KERNEL_RUNNER_H_
#define SW_OPT_VME_TEST_KERNEL_RUNNER_H_

#include <cstddef>
#include <cstdint>

#include "tensorflow/lite/micro/arena_allocator/single_arena_buffer_allocator.h"
#include "tensorflow/lite/micro/fake_micro_context.h"
#include "tensorflow/lite/micro/micro_common.h"
#include "tensorflow/lite/micro/mock_micro_graph.h"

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

#endif  // SW_OPT_VME_TEST_KERNEL_RUNNER_H_
