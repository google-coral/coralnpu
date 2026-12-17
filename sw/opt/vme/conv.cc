#include "sw/opt/vme/conv.h"

#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/rvv_opt.h"
#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/kernel_util.h"
#include "tensorflow/lite/micro/kernels/conv.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"
#include "tensorflow/lite/micro/micro_context.h"

namespace coralnpu_v2::opt::vme {
namespace {

// Output pixels as GEMM rows
struct Geometry {
  int in_h, in_w, in_c;
  int out_h, out_w;
  int filter_h, filter_w;
  int stride_h, stride_w;
  int dilation_h, dilation_w;
  int pad_h, pad_w;        // top and left
  int padded_h, padded_w;  // in_h and in_w unless padded
  // Windows read from zero-point padded copy if they reach outside image or Im2col reads past it
  // Reads need no bounds checks
  bool padded;
  // Filter rows are whole kDepthAlign steps, GemmBlock can read windows in place
  bool aligned_runs;
  int lhs_stride;  // Im2col rows with room for last gather spilling past depth, 0 if unused

  int Depth() const { return filter_h * filter_w * in_c; }
  // Contiguous input bytes per filter row, one pixel with dilation
  int RunBytes() const { return dilation_w == 1 ? filter_w * in_c : in_c; }
  size_t PaddedBytes() const {
    return padded ? static_cast<size_t>(padded_h) * padded_w * in_c + kDepthAlign : 0;
  }
  // Offset of output pixel p's window in (padded) input
  int Window(int p) const {
    return (p / out_w * stride_h * padded_w + p % out_w * stride_w) * in_c;
  }
  // Whether output pixels [p, p + 16) are in one output row
  bool InRow(int p) const { return p % out_w + 16 <= out_w; }
  // Whether GemmBlock can read windows of output pixels [p, p + rows) in place, each 16-pixel
  // group within one output row
  bool ReadsInPlace(int p, int rows) const {
    if (!aligned_runs || rows % 16 != 0) {
      return false;
    }
    for (int g = 0; g < rows; g += 16) {
      if (!InRow(p + g)) {
        return false;
      }
    }
    return true;
  }
};

struct OpData {
  // First member so tflite::ConvPrepare and reference kernel cast user_data to OpDataConv
  tflite::OpDataConv reference;
  Weights weights;
  Geometry geometry;
  Layout layout;
  int scratch_index;  // LayoutRows(layout) lhs rows, then padded input
};

Geometry MakeGeometry(const TfLiteIntArray *input, const TfLiteIntArray *filter,
                      const TfLiteIntArray *output, const TfLiteConvParams &params,
                      const TfLitePaddingValues &padding) {
  Geometry g = {
      input->data[1],
      input->data[2],
      input->data[3],
      output->data[1],
      output->data[2],
      filter->data[1],
      filter->data[2],
      params.stride_height,
      params.stride_width,
      params.dilation_height_factor,
      params.dilation_width_factor,
      padding.height,
      padding.width,
  };
  if (g.filter_h == 1 && g.filter_w == 1 && g.stride_h == 1 && g.stride_w == 1) {
    // Pixels map one to one, as a single row
    g.in_w *= g.in_h;
    g.out_w *= g.out_h;
    g.in_h = g.out_h = 1;
  }
  // Room for padded input and furthest window
  g.padded_h =
      std::max(g.in_h + g.pad_h, (g.out_h - 1) * g.stride_h + (g.filter_h - 1) * g.dilation_h + 1);
  g.padded_w =
      std::max(g.in_w + g.pad_w, (g.out_w - 1) * g.stride_w + (g.filter_w - 1) * g.dilation_w + 1);
  const int spill = PaddedDepth(g.RunBytes()) - g.RunBytes();
  g.padded        = g.padded_h != g.in_h || g.padded_w != g.in_w || spill != 0;
  g.aligned_runs  = g.in_c % kDepthAlign == 0 && g.dilation_w == 1;
  g.lhs_stride    = g.aligned_runs && g.out_w % 16 == 0 ? 0 : PaddedDepth(g.Depth() + spill);
  return g;
}

// Zero-point padded copy of one image, followed by kDepthAlign bytes Im2col may read
void Pad(const Geometry &g, const int8_t *image, int8_t zero_point, int8_t *padded) {
  Memset(padded, zero_point, g.PaddedBytes());
  for (int y = 0; y < g.in_h; ++y) {
    Memcpy(padded + ((y + g.pad_h) * g.padded_w + g.pad_w) * g.in_c, image + y * g.in_w * g.in_c,
           g.in_w * g.in_c);
  }
}

// Gather lhs rows of output pixels [first, first + rows) of one image from padded copy or image
void Im2col(const Geometry &g, const int8_t *source, int first, int rows, int8_t *lhs) {
  const int run          = g.RunBytes();
  const int runs_per_row = g.filter_w * g.in_c / run;
  const int src_stride   = g.stride_w * g.in_c;
  for (int r = 0; r < rows;) {
    // up to 16 pixels in one output row, so source stride is constant
    const size_t n   = std::min({rows - r, g.out_w - (first + r) % g.out_w, 16});
    const int8_t *in = source + g.Window(first + r);
    int8_t *dst      = lhs + r * g.lhs_stride;
    for (int ky = 0; ky < g.filter_h; ++ky) {
      for (int i = 0; i < runs_per_row; ++i, dst += run) {
        const int8_t *src = in + (ky * g.dilation_h * g.padded_w + i * g.dilation_w) * g.in_c;
        for (int k = 0; k < run; k += kDepthAlign) {
          // segment load/store moves 8 bytes per pixel
          // partial runs spill into bytes written later or past depth, where weights are zero
          __riscv_vssseg8e8_v_i8m1x8(dst + k, g.lhs_stride,
                                     __riscv_vlsseg8e8_v_i8m1x8(src + k, src_stride, n), n);
        }
      }
    }
    r += n;
  }
}

void *Init(TfLiteContext *context, const char *, size_t) {
  return AllocateOpData(context, sizeof(OpData));
}

TfLiteStatus Prepare(TfLiteContext *context, TfLiteNode *node) {
  TF_LITE_ENSURE_OK(context, tflite::ConvPrepare(context, node));
  auto *data                          = static_cast<OpData *>(node->user_data);
  tflite::MicroContext *micro_context = tflite::GetMicroContext(context);
  TfLiteTensor *input  = micro_context->AllocateTempInputTensor(node, tflite::kConvInputTensor);
  TfLiteTensor *filter = micro_context->AllocateTempInputTensor(node, tflite::kConvWeightsTensor);
  TfLiteTensor *bias   = micro_context->AllocateTempInputTensor(node, tflite::kConvBiasTensor);
  TfLiteTensor *output = micro_context->AllocateTempOutputTensor(node, tflite::kConvOutputTensor);

  // Reference prepare already checked input and output types match
  // Use optimized path only for ungrouped convolutions, int8 input, and constant weights and bias
  if (filter->dims->data[3] == input->dims->data[3] &&
      Int8WithConstantWeights(context, node, input, filter, tflite::kConvWeightsTensor, bias,
                              tflite::kConvBiasTensor)) {
    const Geometry g = MakeGeometry(input->dims, filter->dims, output->dims,
                                    *static_cast<const TfLiteConvParams *>(node->builtin_data),
                                    data->reference.padding);
    TF_LITE_ENSURE_STATUS(PrepareWeights(
        context, filter, bias, filter->dims->data[0], g.Depth(), data->reference.input_zero_point,
        data->reference.per_channel_output_multiplier, data->reference.per_channel_output_shift,
        /*per_channel=*/true, &data->weights));
    data->geometry = g;
    data->layout   = BlockLayout(g.out_h * g.out_w, filter->dims->data[0]);
    TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(
        context, LayoutRows(data->layout) * g.lhs_stride + g.PaddedBytes(), &data->scratch_index));
  }

  micro_context->DeallocateTempTfLiteTensor(input);
  micro_context->DeallocateTempTfLiteTensor(filter);
  if (bias != nullptr) {
    micro_context->DeallocateTempTfLiteTensor(bias);
  }
  micro_context->DeallocateTempTfLiteTensor(output);
  return kTfLiteOk;
}

TfLiteStatus Eval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const OpData *>(node->user_data);
  if (data.weights.rhs.rows == nullptr) {  // fallback to reference implementation
    return tflite::Register_CONV_2D().invoke(context, node);
  }

  const TfLiteEvalTensor *input =
      tflite::micro::GetEvalInput(context, node, tflite::kConvInputTensor);
  TfLiteEvalTensor *output = tflite::micro::GetEvalOutput(context, node, tflite::kConvOutputTensor);
  const Geometry &g        = data.geometry;
  const int batches        = input->dims->data[0];
  const int pixels         = g.out_h * g.out_w;
  const int channels       = output->dims->data[3];
  const int depth_steps    = PaddedDepth(g.Depth()) / kDepthAlign;

  auto *lhs_buffer = static_cast<int8_t *>(context->GetScratchBuffer(context, data.scratch_index));
  const int block_size    = LayoutRows(data.layout);
  int8_t *padded_input    = lhs_buffer + block_size * g.lhs_stride;
  const OutputStage stage = MakeOutputStage(data.reference);

  for (int b = 0; b < batches; ++b) {
    const int8_t *image =
        tflite::micro::GetTensorData<int8_t>(input) + b * g.in_h * g.in_w * g.in_c;
    int8_t *out          = tflite::micro::GetTensorData<int8_t>(output) + b * pixels * channels;
    const int8_t *source = image;
    if (g.padded) {
      Pad(g, image, data.reference.input_zero_point, padded_input);
      source = padded_input;
    }
    for (int m0 = 0; m0 < pixels; m0 += block_size) {
      const int block_rows = std::min(block_size, pixels - m0);
      Lhs lhs;
      // Groups of 16 pixels in one output row read their windows in place, one run per filter row
      if (g.ReadsInPlace(m0, block_rows)) {
        const int8_t *window = source + g.Window(m0);
        lhs                  = {{window, window, window, window},
                                g.stride_w * g.in_c,
                                g.filter_w * g.in_c / kDepthAlign,
                                g.filter_h,
                                g.dilation_h * g.padded_w * g.in_c};
        for (int group = 1; 16 * group < block_rows; ++group) {
          lhs.groups[group] = source + g.Window(m0 + 16 * group);
        }
      } else {
        Im2col(g, source, m0, block_rows, lhs_buffer);
        lhs = ContiguousLhs(lhs_buffer, block_rows, g.lhs_stride, depth_steps);
      }
      GemmRows(data.layout, lhs, block_rows, data.weights, channels, stage, out + m0 * channels);
    }
  }
  return kTfLiteOk;
}

}  // namespace

TFLMRegistration Register_CONV_2D() {
  TFLMRegistration registration = tflite::Register_CONV_2D();
  registration.init             = Init;
  registration.prepare          = Prepare;
  registration.invoke           = Eval;
  return registration;
}

}  // namespace coralnpu_v2::opt::vme
