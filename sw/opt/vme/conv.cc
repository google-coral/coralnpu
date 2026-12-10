#include "sw/opt/vme/conv.h"

#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/litert-micro/depthwise_conv.h"
#include "sw/opt/litert-micro/memory_util.h"
#include "sw/opt/rvv_opt.h"
#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/kernel_util.h"
#include "tensorflow/lite/micro/kernels/conv.h"
#include "tensorflow/lite/micro/kernels/depthwise_conv.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"

namespace coralnpu_v2::opt::vme {

namespace {

// Output rows per band of padded input, bands copy filter_h - stride_h input rows twice
constexpr int kBandRows = 8;

// Output pixels as GEMM rows
struct Geometry {
  int in_h, in_w, in_c;
  int out_h, out_w;
  int filter_h, filter_w;
  int stride_h, stride_w;
  int dilation_h, dilation_w;
  int pad_h, pad_w;  // top and left
  int padded_w;      // in_w unless padded
  // Windows reach outside image and are read from zero-point padded copies of bands of its rows
  // Reads need no bounds checks
  bool padded;
  int band_rows;     // output rows per band
  int image_pixels;  // first pixels that read the image itself, Im2col reads past it for later ones
  int copy_bytes;    // band, or end of image for pixels past image_pixels
  // Filter rows are whole kDepthAlign steps, GemmBlock can read windows in place
  bool aligned_runs;
  int lhs_rows;    // most rows Im2col fills per block, 0 if all windows are read in place
  int lhs_stride;  // with room for last gather spilling past depth

  int Depth() const { return filter_h * filter_w * in_c; }
  // Contiguous input bytes per filter row, one pixel with dilation
  int RunBytes() const { return dilation_w == 1 ? filter_w * in_c : in_c; }
  // Input rows under the windows of some output rows
  int InputRows(int out_rows) const {
    return (out_rows - 1) * stride_h + (filter_h - 1) * dilation_h + 1;
  }
  // Offset of output pixel p's window in (padded) input
  int Window(int p) const {
    return (p / out_w * stride_h * padded_w + p % out_w * stride_w) * in_c;
  }
};

// weights.rhs.rows is null when VME path does not apply
struct Conv {
  Weights weights;
  Geometry geometry;
  Layout layout;
  int scratch_index;  // lhs_rows, then copied input
};

struct OpData {
  // First member so tflite::ConvPrepare and reference kernel cast user_data to OpDataConv
  tflite::OpDataConv reference;
  Conv conv;
};

struct DepthwiseOpData {
  // First member so sw/opt depthwise kernel casts user_data to it, and TFLM to its OpDataConv base
  litert_micro::OpDataConvCustom fallback;
  Conv conv;
};

// Params is TfLiteConvParams or TfLiteDepthwiseConvParams, filters are [*][filter_h][filter_w][*]
template <typename Params>
Geometry MakeGeometry(const TfLiteIntArray *input, const TfLiteIntArray *filter,
                      const TfLiteIntArray *output, const Params &params,
                      const TfLitePaddingValues &padding, int block_size) {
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
  g.padded_w =
      std::max(g.in_w + g.pad_w, (g.out_w - 1) * g.stride_w + (g.filter_w - 1) * g.dilation_w + 1);
  g.padded        = g.pad_h > 0 || g.InputRows(g.out_h) > g.in_h || g.padded_w != g.in_w;
  const int spill = PaddedDepth(g.RunBytes()) - g.RunBytes();
  g.aligned_runs  = g.in_c % kDepthAlign == 0 && g.dilation_w == 1;
  // See EvalConv, the last block of a single output row can be partial
  const bool in_place =
      g.aligned_runs && (g.out_w % 16 == 0 || (g.out_h == 1 && g.out_w % block_size <= 16));
  g.lhs_rows   = in_place ? 0 : std::min(block_size, PaddedRows(g.out_h * g.out_w));
  g.lhs_stride = PaddedDepth(g.Depth() + spill);
  if (g.padded) {
    // A block can start at the end of an output row
    g.band_rows  = std::min(g.out_h, std::max(kBandRows, block_size / g.out_w + 2));
    g.copy_bytes = g.InputRows(g.band_rows) * g.padded_w * g.in_c + kDepthAlign;
    return g;
  }
  const int pixels      = g.out_h * g.out_w;
  const int image_bytes = g.in_h * g.in_w * g.in_c;
  // From a window's first byte to the last one Im2col reads
  const int reach =
      ((g.InputRows(1) - 1) * g.in_w + (g.filter_w - 1) * g.dilation_w + 1) * g.in_c + spill;
  g.band_rows    = g.out_h;
  g.image_pixels = pixels;
  while (g.image_pixels > 0 && g.Window(g.image_pixels - 1) + reach > image_bytes) {
    --g.image_pixels;
  }
  if (g.image_pixels < pixels) {
    const int first_block = g.image_pixels / block_size * block_size;
    g.copy_bytes          = image_bytes - g.Window(first_block) + kDepthAlign;
  }
  return g;
}

// Input for pixels from `first` on: band starting with its output row, whose left and right padding
// is in place, or end of image. Im2col may read kDepthAlign bytes behind it
void CopyInput(const Geometry &g, const int8_t *image, int first, int8_t zero_point, int8_t *copy) {
  if (!g.padded) {
    const int begin = g.Window(first);
    Memcpy(copy, image + begin, g.in_h * g.in_w * g.in_c - begin);
    return;
  }
  const int out_y  = first / g.out_w;
  const int rows   = g.InputRows(std::min(g.band_rows, g.out_h - out_y));
  const int stride = g.padded_w * g.in_c;
  const int row    = g.in_w * g.in_c;
  const int in_y   = out_y * g.stride_h - g.pad_h;  // image row of the first one, negative above it
  const int top    = std::max(0, -in_y);
  const int bottom = std::min(rows, g.in_h - in_y);
  Memset(copy, zero_point, top * stride);
  for (int r = top; r < bottom; ++r) {
    Memcpy(copy + r * stride + g.pad_w * g.in_c, image + (in_y + r) * row, row);
  }
  Memset(copy + bottom * stride, zero_point, (rows - bottom) * stride);
}

// Gather lhs rows of output pixels [first, first + rows) of one image from padded copy or image
void Im2col(const Geometry &g, const int8_t *source, int first, int rows, int8_t *lhs) {
  const int run          = g.RunBytes();
  const int runs_per_row = g.filter_w * g.in_c / run;
  const int src_stride   = g.stride_w * g.in_c;
  for (int r = 0; r < rows;) {
    // Up to 16 pixels in one output row, so source stride is constant
    const size_t n   = std::min({rows - r, g.out_w - (first + r) % g.out_w, 16});
    const int8_t *in = source + g.Window(first + r);
    int8_t *dst      = lhs + r * g.lhs_stride;
    for (int ky = 0; ky < g.filter_h; ++ky) {
      for (int i = 0; i < runs_per_row; ++i, dst += run) {
        const int8_t *src = in + (ky * g.dilation_h * g.padded_w + i * g.dilation_w) * g.in_c;
        for (int k = 0; k < run; k += kDepthAlign) {
          // Segment load/store moves 8 bytes per pixel
          // Partial runs spill into bytes written later or past depth, where weights are zero
          __riscv_vssseg8e8_v_i8m1x8(dst + k, g.lhs_stride,
                                     __riscv_vlsseg8e8_v_i8m1x8(src + k, src_stride, n), n);
        }
      }
    }
    r += n;
  }
}

// weights[channels][filter_h * filter_w * in_c] must outlive the op
template <typename Params>
TfLiteStatus PrepareConv(TfLiteContext *context, const PrepareTensors &tensors,
                         const Params &params, const tflite::OpDataConv &reference,
                         const int8_t *weights, Conv *conv) {
  const TfLiteTensor *bias = tensors.bias;
  const int *out_dims      = tensors.output->dims->data;
  conv->layout             = BlockLayout(out_dims[1] * out_dims[2], out_dims[3]);
  const Geometry g = MakeGeometry(tensors.input->dims, tensors.filter->dims, tensors.output->dims,
                                  params, reference.padding, LayoutRows(conv->layout));
  TF_LITE_ENSURE_STATUS(
      PrepareWeights(context, weights, bias != nullptr ? bias->data.i32 : nullptr, out_dims[3],
                     g.Depth(), reference.input_zero_point, reference.per_channel_output_multiplier,
                     reference.per_channel_output_shift, /*per_channel=*/true, &conv->weights));
  conv->geometry = g;
  return context->RequestScratchBufferInArena(context, g.lhs_rows * g.lhs_stride + g.copy_bytes,
                                              &conv->scratch_index);
}

// Input and output are tensors 0 of both CONV_2D and DEPTHWISE_CONV_2D
void EvalConv(TfLiteContext *context, TfLiteNode *node, const Conv &conv,
              const tflite::OpDataConv &reference) {
  const TfLiteEvalTensor *input = tflite::micro::GetEvalInput(context, node, 0);
  TfLiteEvalTensor *output      = tflite::micro::GetEvalOutput(context, node, 0);
  const Geometry &g             = conv.geometry;
  const int batches             = input->dims->data[0];
  const int pixels              = g.out_h * g.out_w;
  const int channels            = output->dims->data[3];
  const int depth_steps         = PaddedDepth(g.Depth()) / kDepthAlign;

  auto *lhs_buffer = static_cast<int8_t *>(context->GetScratchBuffer(context, conv.scratch_index));
  const int block_size    = LayoutRows(conv.layout);
  int8_t *copy            = lhs_buffer + g.lhs_rows * g.lhs_stride;
  const OutputStage stage = MakeOutputStage(reference);

  if (g.padded) {
    Memset(copy, reference.input_zero_point, g.copy_bytes);
  }
  for (int b = 0; b < batches; ++b) {
    const int8_t *image =
        tflite::micro::GetTensorData<int8_t>(input) + b * g.in_h * g.in_w * g.in_c;
    int8_t *out          = tflite::micro::GetTensorData<int8_t>(output) + b * pixels * channels;
    const int8_t *source = image;
    int source_end       = g.image_pixels;  // pixels from here on need another copy
    for (int m0 = 0; m0 < pixels; m0 += block_size) {
      const int block_rows = std::min(block_size, pixels - m0);
      if (m0 + block_rows > source_end) {
        const int first = g.padded ? m0 / g.out_w * g.out_w : m0;
        CopyInput(g, image, first, reference.input_zero_point, copy);
        source     = copy - g.Window(first);
        source_end = first + g.band_rows * g.out_w;
      }
      // Groups of 16 pixels in one output row read their windows in place, one run per filter row
      Lhs lhs       = {{},
                       g.stride_w * g.in_c,
                       g.filter_w * g.in_c / kDepthAlign,
                       g.filter_h,
                       g.dilation_h * g.padded_w * g.in_c};
      bool in_place = g.aligned_runs && block_rows == PaddedRows(block_rows);
      for (int r = 0; in_place && r < block_rows; r += 16) {
        in_place           = (m0 + r) % g.out_w + std::min(block_rows, 16) <= g.out_w;
        lhs.groups[r / 16] = source + g.Window(m0 + r);
      }
      if (!in_place) {
        Im2col(g, source, m0, block_rows, lhs_buffer);
        lhs = ContiguousLhs(lhs_buffer, block_rows, g.lhs_stride, depth_steps);
      }
      GemmRows(conv.layout, lhs, block_rows, conv.weights, channels, stage, out + m0 * channels);
    }
  }
}

void *Init(TfLiteContext *context, const char *, size_t) {
  return AllocateOpData(context, sizeof(OpData));
}

TfLiteStatus Prepare(TfLiteContext *context, TfLiteNode *node) {
  TF_LITE_ENSURE_OK(context, tflite::ConvPrepare(context, node));
  auto *data = static_cast<OpData *>(node->user_data);
  const PrepareTensors tensors(context, node);

  // Reference prepare already checked input and output types match
  // Use optimized path only for ungrouped convolutions, int8 input, and constant weights and bias
  if (tensors.filter->dims->data[3] == tensors.input->dims->data[3] &&
      tensors.Int8WithConstantWeights()) {
    return PrepareConv(context, tensors, *static_cast<const TfLiteConvParams *>(node->builtin_data),
                       data->reference, tensors.filter->data.int8, &data->conv);
  }
  return kTfLiteOk;
}

TfLiteStatus Eval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const OpData *>(node->user_data);
  if (data.conv.weights.rhs.rows == nullptr) {  // fallback to reference implementation
    return tflite::Register_CONV_2D().invoke(context, node);
  }

  EvalConv(context, node, data.conv, data.reference);
  return kTfLiteOk;
}

void *DepthwiseInit(TfLiteContext *context, const char *, size_t) {
  return AllocateOpData(context, sizeof(DepthwiseOpData));
}

TfLiteStatus DepthwisePrepare(TfLiteContext *context, TfLiteNode *node) {
  auto *data = static_cast<DepthwiseOpData *>(node->user_data);
  {
    const PrepareTensors tensors(context, node);
    TF_LITE_ENSURE(context, tensors.input != nullptr && tensors.filter != nullptr);

    // Use optimized path only for one input channel, int8 input, and constant weights and bias
    if (tensors.input->dims->data[3] == 1 && tensors.Int8WithConstantWeights()) {
      const TfLiteTensor *filter = tensors.filter;
      const int channels         = filter->dims->data[3];
      const int depth            = filter->dims->data[1] * filter->dims->data[2];
      auto *weights =
          static_cast<int8_t *>(context->AllocatePersistentBuffer(context, channels * depth));
      TF_LITE_ENSURE(context, weights != nullptr);
      TF_LITE_ENSURE_STATUS(tflite::DepthwiseConvPrepare(context, node));
      // One input channel, so filter[1][h][w][channels] transposes to CONV_2D's [channels][h][w][1]
      for (int c = 0; c < channels; ++c) {
        for (int k = 0; k < depth;) {
          const size_t vl = __riscv_vsetvl_e8m8(depth - k);
          __riscv_vse8_v_i8m8(
              weights + c * depth + k,
              __riscv_vlse8_v_i8m8(filter->data.int8 + k * channels + c, channels, vl), vl);
          k += vl;
        }
      }
      return PrepareConv(context, tensors,
                         *static_cast<const TfLiteDepthwiseConvParams *>(node->builtin_data),
                         data->fallback, weights, &data->conv);
    }
  }
  return litert_micro::Register_DEPTHWISE_CONV_2D().prepare(context, node);
}

TfLiteStatus DepthwiseEval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const DepthwiseOpData *>(node->user_data);
  if (data.conv.weights.rhs.rows == nullptr) {  // fallback to sw/opt kernel
    return litert_micro::Register_DEPTHWISE_CONV_2D().invoke(context, node);
  }

  EvalConv(context, node, data.conv, data.fallback);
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

TFLMRegistration Register_DEPTHWISE_CONV_2D() {
  TFLMRegistration registration = litert_micro::Register_DEPTHWISE_CONV_2D();
  registration.init             = DepthwiseInit;
  registration.prepare          = DepthwisePrepare;
  registration.invoke           = DepthwiseEval;
  return registration;
}

}  // namespace coralnpu_v2::opt::vme
