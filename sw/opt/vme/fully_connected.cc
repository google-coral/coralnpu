#include "sw/opt/vme/fully_connected.h"

#include <algorithm>

#include "sw/opt/rvv_opt.h"
#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/kernel_util.h"
#include "tensorflow/lite/kernels/kernel_util.h"
#include "tensorflow/lite/micro/kernels/fully_connected.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"
#include "tensorflow/lite/micro/micro_context.h"

namespace coralnpu_v2::opt::vme {
namespace {

struct OpData {
  // First member so reference prepare and invoke cast user_data to OpDataFullyConnected
  tflite::OpDataFullyConnected reference;
  Weights weights;
  Layout layout;
  int scratch_index;  // LayoutRows(layout) lhs rows, or a single row
};

void *Init(TfLiteContext *context, const char *, size_t) {
  return AllocateOpData(context, sizeof(OpData));
}

TfLiteStatus Prepare(TfLiteContext *context, TfLiteNode *node) {
  TF_LITE_ENSURE_OK(context, tflite::Register_FULLY_CONNECTED().prepare(context, node));
  auto *data                          = static_cast<OpData *>(node->user_data);
  tflite::MicroContext *micro_context = tflite::GetMicroContext(context);
  TfLiteTensor *input =
      micro_context->AllocateTempInputTensor(node, tflite::kFullyConnectedInputTensor);
  TfLiteTensor *filter =
      micro_context->AllocateTempInputTensor(node, tflite::kFullyConnectedWeightsTensor);
  TfLiteTensor *bias =
      micro_context->AllocateTempInputTensor(node, tflite::kFullyConnectedBiasTensor);

  // Reference prepare already checked input and output types match
  // Use optimized path only for int8 input, zero filter zero point, and constant weights and bias
  if (data->reference.filter_zero_point == 0 &&
      Int8WithConstantWeights(context, node, input, filter, tflite::kFullyConnectedWeightsTensor,
                              bias, tflite::kFullyConnectedBiasTensor)) {
    const int depth        = filter->dims->data[1];
    const int channels     = filter->dims->data[0];
    const bool per_channel = data->reference.is_per_channel;
    const int32_t shift    = data->reference.output_shift;
    TF_LITE_ENSURE_STATUS(
        PrepareWeights(context, filter->data.int8, bias != nullptr ? bias->data.i32 : nullptr,
                       channels, depth, data->reference.input_zero_point,
                       per_channel ? data->reference.per_channel_output_multiplier
                                   : &data->reference.output_multiplier,
                       per_channel ? data->reference.per_channel_output_shift : &shift, per_channel,
                       &data->weights));
    const int rows         = tflite::NumElements(input) / depth;
    data->layout           = BlockLayout(rows, channels);
    const int scratch_rows = rows == 1 ? 1 : LayoutRows(data->layout);
    TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(
        context, scratch_rows * PaddedDepth(depth), &data->scratch_index));
  }

  micro_context->DeallocateTempTfLiteTensor(input);
  micro_context->DeallocateTempTfLiteTensor(filter);
  if (bias != nullptr) {
    micro_context->DeallocateTempTfLiteTensor(bias);
  }
  return kTfLiteOk;
}

TfLiteStatus Eval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const OpData *>(node->user_data);
  if (data.weights.rhs.rows == nullptr) {  // fallback to reference implementation
    return tflite::Register_FULLY_CONNECTED().invoke(context, node);
  }

  const TfLiteEvalTensor *input =
      tflite::micro::GetEvalInput(context, node, tflite::kFullyConnectedInputTensor);
  const TfLiteEvalTensor *filter =
      tflite::micro::GetEvalInput(context, node, tflite::kFullyConnectedWeightsTensor);
  TfLiteEvalTensor *output =
      tflite::micro::GetEvalOutput(context, node, tflite::kFullyConnectedOutputTensor);
  const tflite::RuntimeShape output_shape = tflite::micro::GetTensorShape(output);
  const int last                          = output_shape.DimensionsCount() - 1;
  const int rows                          = tflite::FlatSizeSkipDim(output_shape, last);
  const int channels                      = output_shape.Dims(last);
  const int depth                         = tflite::micro::GetTensorShape(filter).Dims(1);
  const int padded_depth                  = PaddedDepth(depth);

  auto *lhs_buffer = static_cast<int8_t *>(context->GetScratchBuffer(context, data.scratch_index));
  const OutputStage stage = MakeOutputStage(data.reference);
  const int8_t *in        = tflite::micro::GetTensorData<int8_t>(input);
  int8_t *out             = tflite::micro::GetTensorData<int8_t>(output);

  const int block_size = LayoutRows(data.layout);
  for (int m0 = 0; m0 < rows; m0 += block_size) {
    const int block_rows = std::min(block_size, rows - m0);
    const int8_t *lhs    = in + m0 * depth;
    int lhs_stride       = depth;
    // GemmBlock reads rows of padded depth, blocks of more than 16 in groups of 16
    if (depth != padded_depth || (block_rows > 16 && block_rows % 16 != 0)) {
      // repack input to match GemmBlock layout, copy so partial tail does not read past input
      for (int r = 0; r < block_rows; ++r) {
        // bytes read past depth are ignored as corresponding weights are zero
        Memcpy(lhs_buffer + r * padded_depth, lhs + r * depth, depth);
      }
      lhs        = lhs_buffer;
      lhs_stride = padded_depth;
    }
    const Lhs block = ContiguousLhs(lhs, block_rows, lhs_stride, padded_depth / kDepthAlign);
    GemmRows(data.layout, block, block_rows, data.weights, channels, stage, out + m0 * channels);
  }
  return kTfLiteOk;
}

}  // namespace

TFLMRegistration Register_FULLY_CONNECTED() {
  TFLMRegistration registration = tflite::Register_FULLY_CONNECTED();
  registration.init             = Init;
  registration.prepare          = Prepare;
  registration.invoke           = Eval;
  return registration;
}

}  // namespace coralnpu_v2::opt::vme
