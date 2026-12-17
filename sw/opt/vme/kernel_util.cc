#include "sw/opt/vme/kernel_util.h"

#include <riscv_vector.h>

#include <algorithm>
#include <cstring>

#include "tensorflow/lite/kernels/kernel_util.h"

namespace coralnpu_v2::opt::vme {

void *AllocateOpData(TfLiteContext *context, size_t bytes) {
  void *data = context->AllocatePersistentBuffer(context, bytes);
  if (data != nullptr) {
    memset(data, 0, bytes);
  }
  return data;
}

PrepareTensors::PrepareTensors(TfLiteContext *context, TfLiteNode *node)
    : node(node),
      micro_context(tflite::GetMicroContext(context)),
      input(micro_context->AllocateTempInputTensor(node, 0)),
      filter(micro_context->AllocateTempInputTensor(node, 1)),
      bias(micro_context->AllocateTempInputTensor(node, 2)),
      output(micro_context->AllocateTempOutputTensor(node, 0)) {}

PrepareTensors::~PrepareTensors() {
  for (TfLiteTensor *tensor : {input, filter, bias, output}) {
    if (tensor != nullptr) {
      micro_context->DeallocateTempTfLiteTensor(tensor);
    }
  }
}

bool PrepareTensors::Int8WithConstantWeights() const {
  bool supported = input->type == kTfLiteInt8 && filter->type == kTfLiteInt8 &&
                   tflite::IsConstantTensor(filter) &&
                   (bias == nullptr || tflite::IsConstantTensor(bias));
#ifdef USE_TFLM_COMPRESSION
  // TFLM compression may store weights in an unexpected format
  supported = supported && !micro_context->IsTensorCompressed(node, 1) &&
              !micro_context->IsTensorCompressed(node, 2);
#endif  // USE_TFLM_COMPRESSION
  return supported;
}

namespace {

// sum((x + input_offset) * w) = sum(x * w) + input_offset * sum(w), so second term goes into bias
// and GEMM multiplies raw int8 inputs
void FoldZeroPoint(const int8_t *weights, int channels, int depth, const int32_t *bias,
                   int32_t input_offset, int32_t *folded) {
  for (int c = 0; c < channels; ++c) {
    const int8_t *row = weights + c * depth;
    vint32m1_t sum    = __riscv_vmv_s_x_i32m1(0, 1);
    for (int k = 0; k < depth;) {
      const size_t vl = __riscv_vsetvl_e8m4(depth - k);
      // Sign-extend to int16 not int32 for m4 loads, then widening int32 reduce to avoid overflow
      const vint16m8_t row16 = __riscv_vsext_vf2_i16m8(__riscv_vle8_v_i8m4(row + k, vl), vl);
      sum                    = __riscv_vwredsum_vs_i16m8_i32m1(row16, sum, vl);
      k += vl;
    }
    folded[c] = (bias != nullptr ? bias[c] : 0) + input_offset * __riscv_vmv_x_s_i32m1_i32(sum);
  }
}

}  // namespace

TfLiteStatus PrepareWeights(TfLiteContext *context, const TfLiteTensor *filter,
                            const TfLiteTensor *bias, int channels, int depth,
                            int32_t input_zero_point, const int32_t *multiplier,
                            const int32_t *shift, bool per_channel, Weights *weights) {
  const size_t copy_bytes = RhsCopyBytes(channels, depth);
  void *copy = copy_bytes > 0 ? context->AllocatePersistentBuffer(context, copy_bytes) : nullptr;
  auto *folded_bias = static_cast<int32_t *>(
      context->AllocatePersistentBuffer(context, sizeof(int32_t) * channels));

  TF_LITE_ENSURE(context, (copy_bytes == 0 || copy != nullptr) && folded_bias != nullptr);
  // Zero-pad and copy weights if depth does not match
  // weights[channels][depth] -> rhs[PaddedCols(channels)][PaddedDepth(depth)]
  weights->rhs = PrepareRhs(filter->data.int8, channels, depth, static_cast<int8_t *>(copy));
  // TFLM's input offset is the negated zero point
  FoldZeroPoint(filter->data.int8, channels, depth, bias != nullptr ? bias->data.i32 : nullptr,
                -input_zero_point, folded_bias);
  weights->params = {folded_bias, multiplier, shift};
  if (!per_channel) {
    // Requantize indexes multiplier and shift by channel, repeat per-tensor values
    auto *broadcast = static_cast<int32_t *>(
        context->AllocatePersistentBuffer(context, 2 * sizeof(int32_t) * channels));
    TF_LITE_ENSURE(context, broadcast != nullptr);
    std::fill_n(broadcast, channels, *multiplier);
    std::fill_n(broadcast + channels, channels, *shift);
    weights->params.multiplier = broadcast;
    weights->params.shift      = broadcast + channels;
  }
  return kTfLiteOk;
}

Layout BlockLayout(int rows, int channels) {
  return channels <= 16 && rows > kBlockRows ? Layout::kTall : Layout::kGrid;
}

void GemmRows(Layout layout, const Lhs &lhs, int rows, const Weights &weights, int channels,
              const OutputStage &stage, int8_t *out) {
  // Rows fit one row group, so take 64 columns per block instead of leaving tiles idle
  if (rows <= 16) {
    layout = Layout::kWide;
  }
  for (int n0 = 0; n0 < channels; n0 += LayoutCols(layout)) {
    const int cols = std::min(LayoutCols(layout), channels - n0);
    GemmBlock(layout, lhs, rows, weights.rhs, n0, cols);
    Requantize(layout, rows, cols, weights.params, n0, stage, out + n0, channels);
  }
}

}  // namespace coralnpu_v2::opt::vme
