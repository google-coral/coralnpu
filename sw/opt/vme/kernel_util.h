// TFLM glue shared by the VME kernels
#ifndef SW_OPT_VME_KERNEL_UTIL_H_
#define SW_OPT_VME_KERNEL_UTIL_H_

#include "sw/opt/vme/gemm.h"
#include "tensorflow/lite/c/common.h"

namespace coralnpu_v2::opt::vme {

// Constant weights[channels][depth] with requantization params of their output channels
struct Weights {
  Rhs rhs;  // rhs.rows is null when VME path does not apply
  ChannelParams params;
};

// Zeroed persistent op data for TFLMRegistration::init
void *AllocateOpData(TfLiteContext *context, size_t bytes);

// Whether input and filter are int8, and filter and bias (may be null) constant and uncompressed,
// readable in Prepare
bool Int8WithConstantWeights(TfLiteContext *context, TfLiteNode *node, const TfLiteTensor *input,
                             const TfLiteTensor *filter, int filter_index, const TfLiteTensor *bias,
                             int bias_index);

// Reference is TFLM op data with output zero point and activation range, as OpDataConv
template <typename Reference>
OutputStage MakeOutputStage(const Reference &reference) {
  return {reference.output_zero_point, reference.output_activation_min,
          reference.output_activation_max};
}

// Pads weights for GemmBlock, folds zero point into bias, repeats per-tensor multiplier and shift
// weights[channels][depth] may be read in place so must outlive the op
// bias may be null
// multiplier and shift hold one entry per channel, or just one if !per_channel
TfLiteStatus PrepareWeights(TfLiteContext *context, const int8_t *weights, const int32_t *bias,
                            int channels, int depth, int32_t input_zero_point,
                            const int32_t *multiplier, const int32_t *shift, bool per_channel,
                            Weights *prepared);

// Layout of all blocks of an op with `rows` rows (output pixels or rows)
// kTall doubles lhs scratch, so only when grid blocks fill 16 columns and rows need several blocks
Layout BlockLayout(int rows, int channels);

// One block of at most LayoutRows(layout) rows x all channels into out[rows][channels]
// Blocks of at most 16 rows run as kWide
void GemmRows(Layout layout, const Lhs &lhs, int rows, const Weights &weights, int channels,
              const OutputStage &stage, int8_t *out);

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_KERNEL_UTIL_H_
