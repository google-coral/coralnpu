#include "sw/opt/vme/kernel_util.h"

#include <algorithm>
#include <cstring>

#include "sw/opt/rvv_opt.h"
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

// weights[c][k] is weights[c * channel_stride + k * depth_stride]
struct Strides {
  int channel, depth;
};

// Into zeroed groups, see PackedRhs
void PackWeights(const int8_t *__restrict weights, Strides stride, int channels, int depth,
                 int8_t *__restrict groups) {
  for (int c = 0; c < channels; ++c) {
    const int8_t *row = weights + c * stride.channel;
    int8_t *packed    = groups + c / 16 * 16 * PaddedDepth(depth) + c % 16;
    for (int k = 0; k < depth; ++k) {
      packed[16 * k] = row[k * stride.depth];
    }
  }
}

// sum((x + input_offset) * w) = sum(x * w) + input_offset * sum(w), so second term goes into bias
// and GEMM multiplies raw int8 inputs
void FoldZeroPoint(const int8_t *weights, Strides stride, int channels, int depth,
                   const int32_t *bias, int32_t input_offset, int32_t *__restrict folded) {
  for (int c = 0; c < channels; ++c) {
    const int8_t *row = weights + c * stride.channel;
    int32_t sum       = 0;
    for (int k = 0; k < depth; ++k) {
      sum += row[k * stride.depth];
    }
    folded[c] = (bias != nullptr ? bias[c] : 0) + input_offset * sum;
  }
}

}  // namespace

TfLiteStatus PrepareWeights(TfLiteContext *context, const int8_t *weights, bool transposed,
                            const int32_t *bias, int channels, int depth, int32_t input_zero_point,
                            const int32_t *multiplier, const int32_t *shift, bool per_channel,
                            bool pack, Weights *prepared) {
  const size_t copy_bytes =
      pack ? PaddedCols(channels) * PaddedDepth(depth) : RhsCopyBytes(channels, depth);
  auto *copy        = static_cast<int8_t *>(context->AllocatePersistentBuffer(context, copy_bytes));
  auto *folded_bias = static_cast<int32_t *>(
      context->AllocatePersistentBuffer(context, sizeof(int32_t) * channels));
  TF_LITE_ENSURE(context, copy != nullptr && folded_bias != nullptr);

  const Strides stride = transposed ? Strides{1, channels} : Strides{depth, 1};
  if (pack) {
    Memset(copy, 0, copy_bytes);
    PackWeights(weights, stride, channels, depth, copy);
    prepared->rhs = PackedRhs(copy, channels, PaddedDepth(depth));
  } else {
    prepared->rhs = PrepareRhs(weights, channels, depth, copy);
  }
  // TFLM's input offset is the negated zero point
  FoldZeroPoint(weights, stride, channels, depth, bias, -input_zero_point, folded_bias);
  prepared->params = {folded_bias, multiplier, shift};
  if (!per_channel) {
    // Requantize indexes multiplier and shift by channel, repeat per-tensor values
    auto *broadcast = static_cast<int32_t *>(
        context->AllocatePersistentBuffer(context, 2 * sizeof(int32_t) * channels));
    TF_LITE_ENSURE(context, broadcast != nullptr);
    std::fill_n(broadcast, channels, *multiplier);
    std::fill_n(broadcast + channels, channels, *shift);
    prepared->params.multiplier = broadcast;
    prepared->params.shift      = broadcast + channels;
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
