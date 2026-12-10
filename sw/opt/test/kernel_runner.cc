#include "sw/opt/test/kernel_runner.h"

#include "sw/opt/test/test_util.h"
#include "tensorflow/lite/micro/micro_context.h"
#include "tensorflow/lite/micro/micro_utils.h"

namespace {

alignas(16) uint8_t arena[256 * 1024];

bool Run(const TFLMRegistration &registration, TfLiteTensor *tensors, TfLiteIntArray *inputs,
         TfLiteIntArray *outputs, const void *builtin_data, uint32_t *instructions) {
  KernelRunner runner(registration, tensors, inputs, outputs, builtin_data, arena, sizeof(arena));
  if (runner.InitAndPrepare() != kTfLiteOk) {
    return false;
  }
  const uint32_t start = Instret();
  const bool ok        = runner.Invoke() == kTfLiteOk;
  *instructions        = Instret() - start;
  return ok;
}

}  // namespace

KernelRunner::KernelRunner(const TFLMRegistration &registration, TfLiteTensor *tensors,
                           TfLiteIntArray *inputs, TfLiteIntArray *outputs,
                           const void *builtin_data, uint8_t *arena, size_t arena_bytes)
    : registration_(registration),
      allocator_(tflite::SingleArenaBufferAllocator::Create(arena, arena_bytes)),
      mock_micro_graph_(allocator_),
      fake_micro_context_(tensors, allocator_, &mock_micro_graph_) {
  context_.impl_         = &fake_micro_context_;
  context_.ReportError   = tflite::MicroContextReportOpError;
  context_.GetTensor     = tflite::MicroContextGetTensor;
  context_.GetEvalTensor = tflite::MicroContextGetEvalTensor;
  node_.inputs           = inputs;
  node_.outputs          = outputs;
  node_.builtin_data     = const_cast<void *>(builtin_data);
}

void KernelRunner::ClearBufferApi() {
  context_.GetScratchBuffer            = nullptr;
  context_.GetExternalContext          = nullptr;
  context_.AllocatePersistentBuffer    = nullptr;
  context_.RequestScratchBufferInArena = nullptr;
}

TfLiteStatus KernelRunner::InitAndPrepare() {
  ClearBufferApi();
  context_.AllocatePersistentBuffer    = tflite::MicroContextAllocatePersistentBuffer;
  node_.user_data                      = registration_.init(&context_, nullptr, 0);
  context_.RequestScratchBufferInArena = tflite::MicroContextRequestScratchBufferInArena;
  context_.GetExternalContext          = tflite::MicroContextGetExternalContext;
  TF_LITE_ENSURE_STATUS(registration_.prepare(&context_, &node_));
  TF_LITE_ENSURE(&context_, fake_micro_context_.IsAllTempTfLiteTensorDeallocated());
  return kTfLiteOk;
}

TfLiteStatus KernelRunner::Invoke() {
  ClearBufferApi();
  context_.GetScratchBuffer = tflite::MicroContextGetScratchBuffer;
  TF_LITE_ENSURE_STATUS(registration_.invoke(&context_, &node_));
  TF_LITE_ENSURE(&context_, fake_micro_context_.IsAllTempTfLiteTensorDeallocated());
  return kTfLiteOk;
}

int CompareKernels(const TFLMRegistration &reference, const TFLMRegistration &optimized,
                   TfLiteTensor *tensors, TfLiteIntArray *inputs, TfLiteIntArray *outputs,
                   const void *builtin_data, int8_t *actual, bool expect_faster, int tolerance) {
  TfLiteTensor &output            = tensors[outputs->data[0]];
  const int8_t *expected          = output.data.int8;
  uint32_t reference_instructions = 0;
  uint32_t optimized_instructions = 0;
  if (!Run(reference, tensors, inputs, outputs, builtin_data, &reference_instructions)) {
    Log("reference failed\n");
    return 1;
  }
  output.data.int8 = actual;
  if (!Run(optimized, tensors, inputs, outputs, builtin_data, &optimized_instructions)) {
    Log("optimized kernel failed\n");
    return 1;
  }
  Log("%lu -> %lu instructions\n", static_cast<unsigned long>(reference_instructions),
      static_cast<unsigned long>(optimized_instructions));
  const int mismatches =
      CountMismatches(actual, expected, tflite::ElementCount(*output.dims), tolerance);
  const bool fell_back = expect_faster && optimized_instructions >= reference_instructions;
  if (fell_back) {
    Log("  optimized kernel not faster than reference\n");
  }
  return mismatches != 0 || fell_back;
}
