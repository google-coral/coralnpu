#include "sw/opt/vme/fully_connected.h"

#include <algorithm>

#include "sw/opt/rvv_opt.h"
#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/kernel_util.h"
#include "tensorflow/lite/kernels/kernel_util.h"
#include "tensorflow/lite/micro/kernels/fully_connected.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"
#include "tensorflow/lite/micro/micro_utils.h"

namespace coralnpu_v2::opt::vme {

namespace {

struct OpData {
  // First member so reference prepare and invoke cast user_data to OpDataFullyConnected
  tflite::OpDataFullyConnected reference;
  int32_t output_shift;  // of all channels if per-tensor, int in reference
  Weights weights;
  Layout layout;
  int scratch_index;  // lhs rows of a block, empty if Eval copies none
};

void *Init(TfLiteContext *context, const char *, size_t) {
  return AllocateOpData(context, sizeof(OpData));
}

// GemmBlock reads rows of padded depth, blocks of more than 16 in groups of 16
bool NeedsCopy(int depth, int block_rows) {
  return depth != PaddedDepth(depth) || block_rows != PaddedRows(block_rows);
}

template <bool kPackWeights>
TfLiteStatus Prepare(TfLiteContext *context, TfLiteNode *node) {
  TF_LITE_ENSURE_OK(context, tflite::Register_FULLY_CONNECTED().prepare(context, node));
  auto *data = static_cast<OpData *>(node->user_data);
  const PrepareTensors tensors(context, node);
  const TfLiteTensor *filter = tensors.filter;

  // Reference prepare already checked input and output types match
  // Use optimized path only for int8 input, zero filter zero point, and constant weights and bias
  if (data->reference.filter_zero_point == 0 && tensors.Int8WithConstantWeights()) {
    const int depth        = filter->dims->data[1];
    const int channels     = filter->dims->data[0];
    const bool per_channel = data->reference.is_per_channel;
    data->output_shift     = data->reference.output_shift;
    TF_LITE_ENSURE_STATUS(
        PrepareWeights(context, filter->data.int8, /*transposed=*/false,
                       tensors.bias != nullptr ? tensors.bias->data.i32 : nullptr, channels, depth,
                       data->reference.input_zero_point,
                       per_channel ? data->reference.per_channel_output_multiplier
                                   : &data->reference.output_multiplier,
                       per_channel ? data->reference.per_channel_output_shift : &data->output_shift,
                       per_channel, kPackWeights, &data->weights));
    const int rows        = tflite::NumElements(tensors.input) / depth;
    data->layout          = BlockLayout(rows, channels);
    const int block_size  = LayoutRows(data->layout);
    const int copied_rows =  // only the last block can be partial
        NeedsCopy(depth, rows % block_size) ? std::min(block_size, PaddedRows(rows)) : 0;
    TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(
        context, copied_rows * PaddedDepth(depth), &data->scratch_index));
  }
  return kTfLiteOk;
}

TfLiteStatus Eval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const OpData *>(node->user_data);
  if (data.weights.rhs.rows == nullptr) {  // fallback to reference implementation
    return tflite::Register_FULLY_CONNECTED().invoke(context, node);
  }

  // On the stack as op data may be in slow external memory and int8 stores force reloads of it
  const Weights weights = data.weights;
  const Layout layout   = data.layout;
  const TfLiteEvalTensor *input =
      tflite::micro::GetEvalInput(context, node, tflite::kFullyConnectedInputTensor);
  const TfLiteEvalTensor *filter =
      tflite::micro::GetEvalInput(context, node, tflite::kFullyConnectedWeightsTensor);
  TfLiteEvalTensor *output =
      tflite::micro::GetEvalOutput(context, node, tflite::kFullyConnectedOutputTensor);
  const TfLiteIntArray &output_dims = *output->dims;
  const int channels                = output_dims.data[output_dims.size - 1];
  const int rows                    = tflite::ElementCount(output_dims) / channels;
  const int depth                   = filter->dims->data[1];
  const int padded_depth            = PaddedDepth(depth);

  auto *lhs_buffer = static_cast<int8_t *>(context->GetScratchBuffer(context, data.scratch_index));
  const OutputStage stage = MakeOutputStage(data.reference);
  const int8_t *in        = tflite::micro::GetTensorData<int8_t>(input);
  int8_t *out             = tflite::micro::GetTensorData<int8_t>(output);

  const int block_size = LayoutRows(layout);
  for (int m0 = 0; m0 < rows; m0 += block_size) {
    const int block_rows = std::min(block_size, rows - m0);
    const int8_t *lhs    = in + m0 * depth;
    int lhs_stride       = depth;
    if (NeedsCopy(depth, block_rows)) {
      // Repack input to match GemmBlock layout, copy so partial tail does not read past input
      for (int r = 0; r < block_rows; ++r) {
        // Bytes read past depth are ignored as corresponding weights are zero
        Memcpy(lhs_buffer + r * padded_depth, lhs + r * depth, depth);
      }
      lhs        = lhs_buffer;
      lhs_stride = padded_depth;
    }
    const Lhs block = ContiguousLhs(lhs, block_rows, lhs_stride, padded_depth / kDepthAlign);
    GemmRows(layout, block, block_rows, weights, channels, stage, out + m0 * channels);
  }
  return kTfLiteOk;
}

}  // namespace

TFLMRegistration Register_FULLY_CONNECTED(bool pack_weights) {
  TFLMRegistration registration = tflite::Register_FULLY_CONNECTED();
  registration.init             = Init;
  registration.prepare          = pack_weights ? Prepare<true> : Prepare<false>;
  registration.invoke           = Eval;
  return registration;
}

}  // namespace coralnpu_v2::opt::vme
