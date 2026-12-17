#include "sw/opt/vme/test/kernel_runner.h"

#include "tensorflow/lite/micro/micro_context.h"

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
