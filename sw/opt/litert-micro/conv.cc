// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#include "sw/opt/litert-micro/conv.h"

#include <riscv_vector.h>

#include <algorithm>
#include <cstdint>
#include <cstdlib>

#include "sw/opt/litert-micro/accumulator_util.h"
#include "sw/opt/litert-micro/conv_pointwise.h"
#include "sw/opt/litert-micro/conv_tile_plan.h"
#include "sw/opt/litert-micro/conv_tiled.h"
#include "sw/opt/litert-micro/memory_util.h"
#if CORALNPU_CONV_ENGINE_SELECT
#include "sw/opt/litert-micro/conv_vme.h"
#endif  // CORALNPU_CONV_ENGINE_SELECT
#include "sw/opt/rvv_opt.h"
#include "tensorflow/lite/kernels/internal/common.h"
#include "tensorflow/lite/kernels/internal/reference/integer_ops/conv.h"
#include "tensorflow/lite/kernels/kernel_util.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"
#ifdef USE_TFLM_COMPRESSION
#error "USE_TFLM_COMPRESSION is not supported"
#endif  // USE_TFLM_COMPRESSION

// Leverage compiler register allocator, but inline assembly MAC

#define CONV_MAC(in_ptr, fil, acc_reg)                                                             \
  asm("vsetvli zero, %[vl], e16, m2, ta, ma;"                                                      \
      "vle8.v v30, %[input_ptr];"                                                                  \
      "vsext.vf2 v18, v30;"                                                                        \
      "vadd.vx v18, v18, %[input_offset];"                                                         \
      "vsext.vf2 v30, %[filter];"                                                                  \
      "vwmacc.vv %[acc], v18, v30;"                                                                \
      : [acc] "+vr"(acc_reg)                                                                       \
      :                                                                                            \
      [vl] "r"(vl), [input_ptr] "A"(*in_ptr), [input_offset] "r"(input_offset), [filter] "vr"(fil) \
      : "v18", "v19", "v30", "v31", "vl", "vtype");

#define CONV_MAC_2X(in_ptr, fil_for_acc1, fil_for_acc2)                           \
  asm("vsetvli zero, %[vl], e16, m2, ta, ma;"                                     \
      "vle8.v v30, %[input_ptr];"                                                 \
      "vsext.vf2 v18, v30;"                                                       \
      "vadd.vx v18, v18, %[input_offset];"                                        \
      "vsext.vf2 v30, %[fil1];"                                                   \
      "vwmacc.vv %[acc1], v18, v30;"                                              \
      "vsext.vf2 v30, %[fil2];"                                                   \
      "vwmacc.vv %[acc2], v18, v30;"                                              \
      : [acc1] "+vr"(mul_acc1), [acc2] "+vr"(mul_acc2)                            \
      : [vl] "r"(vl), [input_ptr] "A"(*in_ptr), [input_offset] "r"(input_offset), \
        [fil1] "vr"(fil_for_acc1), [fil2] "vr"(fil_for_acc2)                      \
      : "v18", "v19", "v30", "v31", "vl", "vtype");

namespace coralnpu_v2::opt::litert_micro {

using tflite::ConvParams;
using tflite::kConvBiasTensor;
using tflite::kConvInputTensor;
using tflite::kConvOutputTensor;
using tflite::kConvWeightsTensor;
using tflite::NumInputs;
using tflite::OpDataConv;
using tflite::RuntimeShape;
using tflite::micro::GetEvalInput;
using tflite::micro::GetEvalOutput;
using tflite::micro::GetOptionalTensorData;
using tflite::micro::GetTensorData;
using tflite::micro::GetTensorShape;

constexpr size_t kInputBufferSize = 64 * 1024;
constexpr int kPadPixel           = 4;

// Helper to pad input. Returns pointer to the start of VALID data (0,0) in the
// buffer.
const int8_t *PadInput(int8_t *dst_buffer, const int8_t *val_ptr, int input_height, int input_width,
                       int input_depth, int32_t input_offset, int pad_h, int pad_w, int stride_h,
                       int stride_w) {
  // Fill with -input_offset (effectively 0)
  memset(dst_buffer, -input_offset, kInputBufferSize);

  int row_bytes     = input_width * input_depth;
  int pad_bytes     = kPadPixel * input_depth;
  int stride_padded = row_bytes + 2 * pad_bytes;

  // Check size
  int required_size = input_height * stride_padded;
  const int kMargin = 1024;
  if (static_cast<size_t>(required_size + kMargin) > kInputBufferSize) {
    return nullptr;
  }

  int8_t *buffer_start = dst_buffer + kMargin;

  // Row-wise copy
  for (int y = 0; y < input_height; ++y) {
    int8_t *dest_row      = buffer_start + y * stride_padded + pad_bytes;
    const int8_t *src_row = val_ptr + y * row_bytes;
    coralnpu_v2::opt::Memcpy(dest_row, src_row, row_bytes);
  }

  // Return pointer to (0,0) of the first row
  return buffer_start + pad_bytes;
}

// Specialized 4x4 Conv2D kernel with LMUL=4 for high channel counts (up to 64).
void Conv2D_4x4(const tflite::ConvParams &params,
                const coralnpu_v2::opt::litert_micro::OpDataConvCustom &data,
                const tflite::RuntimeShape &input_shape, const int8_t *input_data,
                const tflite::RuntimeShape &filter_shape, const int8_t *filter_data,
                const int32_t *bias_data, const tflite::RuntimeShape &output_shape,
                int8_t *output_data, const int8_t *repacked_weights, TfLiteContext *context) {
  const int stride_width           = params.stride_width;
  const int stride_height          = params.stride_height;
  const int dilation_width_factor  = params.dilation_width_factor;
  const int dilation_height_factor = params.dilation_height_factor;
  const int pad_width              = params.padding_values.width;
  const int pad_height             = params.padding_values.height;
  const int32_t input_offset       = params.input_offset;
  const int32_t output_offset      = params.output_offset;

  const int batches      = input_shape.Dims(0);
  const int input_height = input_shape.Dims(1);
  const int input_width  = input_shape.Dims(2);
  const int input_depth  = input_shape.Dims(3);

  const int filter_height = 4;
  const int filter_width  = 4;
  const int filter_depth  = filter_shape.Dims(3);
  const int output_depth  = filter_shape.Dims(0);
  const int stride_filter = filter_height * filter_width * filter_depth;

  const int output_height = output_shape.Dims(1);
  const int output_width  = output_shape.Dims(2);

  int8_t *generic_tiled_buffer = (data.generic_tiled_buffer_index != -1)
                                     ? static_cast<int8_t *>(context->GetScratchBuffer(
                                           context, data.generic_tiled_buffer_index))
                                     : nullptr;

  for (int out_channel_start = 0; out_channel_start < output_depth;) {
    int rem_out_channels = output_depth - out_channel_start;
    size_t vl            = __riscv_vsetvl_e32m4(rem_out_channels);  // LMUL=4!

    // Preload Bias/Quant params
    // These are heavy loads (LMUL=4), but done once per massive block.
    vint32m4_t bias_v = __riscv_vle32_v_i32m4(bias_data + out_channel_start, vl);

    vint32m4_t mult_v =
        __riscv_vle32_v_i32m4(data.per_channel_output_multiplier + out_channel_start, vl);
    vint32m4_t shift_v =
        __riscv_vle32_v_i32m4(data.per_channel_output_shift + out_channel_start, vl);

    // Quantization constants
    vint32m4_t left_shift_v    = __riscv_vmax_vx_i32m4(shift_v, 0, vl);
    vint32m4_t right_shift_v   = __riscv_vmax_vx_i32m4(__riscv_vneg_v_i32m4(shift_v, vl), 0, vl);
    vint32m4_t shift_minus_1_v = __riscv_vsub_vx_i32m4(right_shift_v, 1, vl);
    vbool8_t mask_gt0          = __riscv_vmsgt_vx_i32m4_b8(right_shift_v, 0, vl);
    vint32m4_t nudge_v         = __riscv_vmv_v_x_i32m4(0, vl);
    nudge_v = __riscv_vsll_vv_i32m4_mu(mask_gt0, nudge_v, __riscv_vmv_v_x_i32m4(1, vl),
                                       __riscv_vreinterpret_v_i32m4_u32m4(shift_minus_1_v), vl);

    for (int batch = 0; batch < batches; ++batch) {
      // Input Padding Optimization
      // Pad the entire input image for this batch to a static buffer.
      // This allows us to remove boundary checks in the inner loop.
      const int8_t *batch_base = input_data + batch * input_height * input_width * input_depth;
      const int8_t *padded_input_base = nullptr;
      if (generic_tiled_buffer) {
        padded_input_base = PadInput(generic_tiled_buffer, batch_base, input_height, input_width,
                                     input_depth, params.input_offset, 0, 0, 0, 0);
      }

      for (int out_y = 0; out_y < output_height; ++out_y) {
        const int in_y_origin = (out_y * stride_height) - pad_height;

        int out_x = 0;
        for (; out_x <= output_width - 4; out_x += 4) {
          const int in_x_origin0 = (out_x * stride_width) - pad_width;
          const int in_x_origin1 = ((out_x + 1) * stride_width) - pad_width;
          const int in_x_origin2 = ((out_x + 2) * stride_width) - pad_width;
          const int in_x_origin3 = ((out_x + 3) * stride_width) - pad_width;

          vint32m4_t acc0 = bias_v;
          vint32m4_t acc1 = bias_v;
          vint32m4_t acc2 = bias_v;
          vint32m4_t acc3 = bias_v;

          for (int ky = 0; ky < 4; ++ky) {
            const int in_y = in_y_origin + dilation_height_factor * ky;

            if (in_y < 0 || in_y >= input_height)
              continue;

            for (int kx = 0; kx < 4; ++kx) {
              const int in_x0 = in_x_origin0 + dilation_width_factor * kx;
              const int in_x1 = in_x_origin1 + dilation_width_factor * kx;
              const int in_x2 = in_x_origin2 + dilation_width_factor * kx;
              const int in_x3 = in_x_origin3 + dilation_width_factor * kx;

              // Calculate pointers
              const int offset      = (in_y * input_width * input_depth);
              const int8_t *val_ptr = batch_base + offset;  // Original pointer

              const int pad_bytes     = kPadPixel * input_depth;
              const int stride_padded = (input_width * input_depth) + 2 * pad_bytes;
              // padded_input_base points to (0,0).
              // We need (in_y, 0).
              const int8_t *pad_ptr =
                  padded_input_base ? (padded_input_base + in_y * stride_padded) : nullptr;

              const int8_t *f_ptr = filter_data + (out_channel_start * stride_filter) +
                                    (ky * filter_width * filter_depth) + (kx * filter_depth);

              if (repacked_weights) {
                // Optimized path
                const int8_t *packed_ptr =
                    repacked_weights + (ky * filter_width * input_depth * output_depth) +
                    (kx * input_depth * output_depth) + (0 * output_depth) +  // kc=0 initially
                    out_channel_start;

                for (int kc = 0; kc < input_depth; ++kc) {
                  vint8m1_t w    = __riscv_vle8_v_i8m1(packed_ptr + kc * output_depth, vl);
                  vint16m2_t w16 = __riscv_vwadd_vx_i16m2(w, 0, vl);

                  if (pad_ptr) {
                    // Branchless access using padded buffer!
                    // We can blindly access pad_ptr[in_x * depth + kc] because:
                    // 1. If in_x is out of bounds (negative or large), it hits
                    // the padding/margin.
                    // 2. Padding is initialized to -input_offset.
                    // 3. (val + input_offset) becomes 0.
                    // Note: We need to ensure margin covers max
                    // negative/positive stride.
                    acc0 = __riscv_vwmacc_vx_i32m4(
                        acc0, (int16_t)(pad_ptr[in_x0 * input_depth + kc] + params.input_offset),
                        w16, vl);
                    acc1 = __riscv_vwmacc_vx_i32m4(
                        acc1, (int16_t)(pad_ptr[in_x1 * input_depth + kc] + params.input_offset),
                        w16, vl);
                    acc2 = __riscv_vwmacc_vx_i32m4(
                        acc2, (int16_t)(pad_ptr[in_x2 * input_depth + kc] + params.input_offset),
                        w16, vl);
                    acc3 = __riscv_vwmacc_vx_i32m4(
                        acc3, (int16_t)(pad_ptr[in_x3 * input_depth + kc] + params.input_offset),
                        w16, vl);
                  } else {
                    // Fallback with branches
                    if (in_x0 >= 0 && in_x0 < input_width) {
                      acc0 = __riscv_vwmacc_vx_i32m4(
                          acc0, (int16_t)(val_ptr[in_x0 * input_depth + kc] + params.input_offset),
                          w16, vl);
                    }
                    if (in_x1 >= 0 && in_x1 < input_width) {
                      acc1 = __riscv_vwmacc_vx_i32m4(
                          acc1, (int16_t)(val_ptr[in_x1 * input_depth + kc] + params.input_offset),
                          w16, vl);
                    }
                    if (in_x2 >= 0 && in_x2 < input_width) {
                      acc2 = __riscv_vwmacc_vx_i32m4(
                          acc2, (int16_t)(val_ptr[in_x2 * input_depth + kc] + params.input_offset),
                          w16, vl);
                    }
                    if (in_x3 >= 0 && in_x3 < input_width) {
                      acc3 = __riscv_vwmacc_vx_i32m4(
                          acc3, (int16_t)(val_ptr[in_x3 * input_depth + kc] + params.input_offset),
                          w16, vl);
                    }
                  }
                }
              } else {
                // Original path: strided loads
                for (int kc = 0; kc < input_depth; ++kc) {
                  vint8m1_t w = __riscv_vlse8_v_i8m1(f_ptr + kc, stride_filter, vl);

                  // Widen to int16 (LMUL=2)
                  vint16m2_t w16 = __riscv_vwadd_vx_i16m2(w, 0, vl);

                  if (in_x0 >= 0 && in_x0 < input_width) {
                    int16_t v = (int16_t)(val_ptr[in_x0 * input_depth + kc] + input_offset);
                    acc0      = __riscv_vwmacc_vx_i32m4(acc0, v, w16, vl);
                  }
                  if (in_x1 >= 0 && in_x1 < input_width) {
                    int16_t v = (int16_t)(val_ptr[in_x1 * input_depth + kc] + input_offset);
                    acc1      = __riscv_vwmacc_vx_i32m4(acc1, v, w16, vl);
                  }
                  if (in_x2 >= 0 && in_x2 < input_width) {
                    int16_t v = (int16_t)(val_ptr[in_x2 * input_depth + kc] + input_offset);
                    acc2      = __riscv_vwmacc_vx_i32m4(acc2, v, w16, vl);
                  }
                  if (in_x3 >= 0 && in_x3 < input_width) {
                    int16_t v = (int16_t)(val_ptr[in_x3 * input_depth + kc] + input_offset);
                    acc3      = __riscv_vwmacc_vx_i32m4(acc3, v, w16, vl);
                  }
                }
              }
            }
          }

// Quantize and Store Macro
// Need to handle LMUL=4 types
#define QUANTIZE_AND_STORE_4(ACC_V, OFFSET)                                                        \
  {                                                                                                \
    vint32m4_t a = ACC_V;                                                                          \
    a            = __riscv_vsll_vv_i32m4(a, __riscv_vreinterpret_v_i32m4_u32m4(left_shift_v), vl); \
    a            = __riscv_vsmul_vv_i32m4(a, mult_v, 0, vl);                                       \
    CORALNPU_TIES_BEFORE_NUDGE(a, nudge_v, vl);                                                    \
    a = __riscv_vadd_vv_i32m4(a, nudge_v, vl);                                                     \
    a = __riscv_vsra_vv_i32m4(a, __riscv_vreinterpret_v_i32m4_u32m4(right_shift_v), vl);           \
    a = __riscv_vadd_vx_i32m4(a, output_offset, vl);                                               \
    a = __riscv_vmax_vx_i32m4(a, data.output_activation_min, vl);                                  \
    a = __riscv_vmin_vx_i32m4(a, data.output_activation_max, vl);                                  \
    vint16m2_t a16  = __riscv_vnclip_wx_i16m2(a, 0, 0, vl);                                        \
    vint8m1_t a8    = __riscv_vnclip_wx_i8m1(a16, 0, 0, vl);                                       \
    int8_t *out_ptr = output_data + (batch * output_height * output_width * output_depth) +        \
                      (out_y * output_width * output_depth) + ((out_x + OFFSET) * output_depth) +  \
                      out_channel_start;                                                           \
    __riscv_vse8_v_i8m1(out_ptr, a8, vl);                                                          \
  }

          QUANTIZE_AND_STORE_4(acc0, 0);
          QUANTIZE_AND_STORE_4(acc1, 1);
          QUANTIZE_AND_STORE_4(acc2, 2);
          QUANTIZE_AND_STORE_4(acc3, 3);
#undef QUANTIZE_AND_STORE_4
        }

        // Remainder loop for X
        for (; out_x < output_width; ++out_x) {
          const int in_x_origin = (out_x * stride_width) - pad_width;
          vint32m4_t acc        = bias_v;
          for (int ky = 0; ky < 4; ++ky) {
            const int in_y = in_y_origin + dilation_height_factor * ky;
            if (in_y < 0 || in_y >= input_height)
              continue;
            for (int kx = 0; kx < 4; ++kx) {
              const int in_x = in_x_origin + dilation_width_factor * kx;
              if (in_x < 0 || in_x >= input_width)
                continue;

              const int8_t *val_ptr = input_data +
                                      (batch * input_height * input_width * input_depth) +
                                      (in_y * input_width * input_depth);
              const int8_t *f_ptr = filter_data + (out_channel_start * stride_filter) +
                                    (ky * filter_width * filter_depth) + (kx * filter_depth);
              for (int kc = 0; kc < input_depth; ++kc) {
                vint8m1_t w    = __riscv_vlse8_v_i8m1(f_ptr + kc, stride_filter, vl);
                vint16m2_t w16 = __riscv_vwadd_vx_i16m2(w, 0, vl);
                int16_t v      = (int16_t)(val_ptr[in_x * input_depth + kc] + input_offset);
                acc            = __riscv_vwmacc_vx_i32m4(acc, v, w16, vl);
              }
            }
          }
// Quantize
#define QUANTIZE_AND_STORE_1(ACC_V, OFFSET)                                                        \
  {                                                                                                \
    vint32m4_t a = ACC_V;                                                                          \
    a            = __riscv_vsll_vv_i32m4(a, __riscv_vreinterpret_v_i32m4_u32m4(left_shift_v), vl); \
    a            = __riscv_vsmul_vv_i32m4(a, mult_v, 0, vl);                                       \
    CORALNPU_TIES_BEFORE_NUDGE(a, nudge_v, vl);                                                    \
    a = __riscv_vadd_vv_i32m4(a, nudge_v, vl);                                                     \
    a = __riscv_vsra_vv_i32m4(a, __riscv_vreinterpret_v_i32m4_u32m4(right_shift_v), vl);           \
    a = __riscv_vadd_vx_i32m4(a, output_offset, vl);                                               \
    a = __riscv_vmax_vx_i32m4(a, data.output_activation_min, vl);                                  \
    a = __riscv_vmin_vx_i32m4(a, data.output_activation_max, vl);                                  \
    vint16m2_t a16  = __riscv_vnclip_wx_i16m2(a, 0, 0, vl);                                        \
    vint8m1_t a8    = __riscv_vnclip_wx_i8m1(a16, 0, 0, vl);                                       \
    int8_t *out_ptr = output_data + (batch * output_height * output_width * output_depth) +        \
                      (out_y * output_width * output_depth) + ((out_x + OFFSET) * output_depth) +  \
                      out_channel_start;                                                           \
    __riscv_vse8_v_i8m1(out_ptr, a8, vl);                                                          \
  }
          QUANTIZE_AND_STORE_1(acc, 0);
#undef QUANTIZE_AND_STORE_1
        }
      }
    }
    out_channel_start += vl;
  }
}

void Conv_4_4_16_StrideN(const ConvParams &params, const OpDataConvCustom &data,
                         const int32_t *output_multiplier, const uint8_t *shift_left,
                         const uint8_t *shift_right, TfLiteContext *context,
                         const RuntimeShape &input_shape, const int8_t *input_data,
                         const RuntimeShape &filter_shape, const int8_t *filter_data,
                         const RuntimeShape &bias_shape, const int32_t *bias_data,
                         const RuntimeShape &output_shape, int8_t *output_data) {
  const auto batches                  = MatchingDim(input_shape, 0, output_shape, 0);
  const int16_t input_offset          = params.input_offset;  // r = s(q - Z)
  const auto output_offset            = params.output_offset;
  const int32_t output_activation_min = params.quantized_activation_min;
  const int32_t output_activation_max = params.quantized_activation_max;
  const auto stride_width             = params.stride_width;
  const auto stride_height            = params.stride_height;
  const auto pad_width                = params.padding_values.width;
  const auto pad_height               = params.padding_values.height;
  const auto input_height             = input_shape.Dims(1);
  const auto input_width              = input_shape.Dims(2);
  const auto input_depth              = input_shape.Dims(3);

  const auto filter_height = filter_shape.Dims(1);
  const auto filter_width  = filter_shape.Dims(2);
  TFLITE_DCHECK_EQ(filter_height, 4);
  TFLITE_DCHECK_EQ(filter_width, 4);
  TFLITE_DCHECK_LE(input_depth, 16);

  const auto output_height = output_shape.Dims(1);
  const auto output_width  = output_shape.Dims(2);
  const auto output_depth  = output_shape.Dims(3);
  size_t vl                = __riscv_vsetvl_e8m1(input_depth);
  const int row_stride     = input_width * input_depth;
  const int col_stride     = input_depth;
  const int row_step       = stride_height * row_stride;
  const int col_step       = stride_width * col_stride;

  const int filter_row_stride = filter_shape.Dims(2) * input_depth;
  const int filter_col_stride = input_depth;

  int32_t *accs_buf =
      static_cast<int32_t *>(context->GetScratchBuffer(context, data.accs_buffer_index));
  TFLITE_DCHECK_NE(accs_buf, nullptr);
  // Clear the accumulator buffer
  Memset(accs_buf, 0, batches * output_height * output_width * output_depth * sizeof(int32_t));

  for (int out_channel = 0; out_channel < output_depth; ++out_channel) {
    const int8_t *filter_base_ptr = &filter_data[Offset(filter_shape, out_channel, 0, 0, 0)];
    register vint8m1_t fil00 __asm__("v1");
    register vint8m1_t fil01 __asm__("v2");
    register vint8m1_t fil02 __asm__("v3");
    register vint8m1_t fil03 __asm__("v4");
    register vint8m1_t fil10 __asm__("v5");
    register vint8m1_t fil11 __asm__("v6");
    register vint8m1_t fil12 __asm__("v7");
    register vint8m1_t fil13 __asm__("v8");
    register vint8m1_t fil20 __asm__("v9");
    register vint8m1_t fil21 __asm__("v10");
    register vint8m1_t fil22 __asm__("v11");
    register vint8m1_t fil23 __asm__("v12");
    register vint8m1_t fil30 __asm__("v13");
    register vint8m1_t fil31 __asm__("v14");
    register vint8m1_t fil32 __asm__("v15");
    register vint8m1_t fil33 __asm__("v16");

    fil00 = __riscv_vle8_v_i8m1(filter_base_ptr, vl);
    fil01 = __riscv_vle8_v_i8m1(filter_base_ptr + 1 * filter_col_stride, vl);
    fil02 = __riscv_vle8_v_i8m1(filter_base_ptr + 2 * filter_col_stride, vl);
    fil03 = __riscv_vle8_v_i8m1(filter_base_ptr + 3 * filter_col_stride, vl);
    fil10 = __riscv_vle8_v_i8m1(filter_base_ptr + filter_row_stride, vl);
    fil11 = __riscv_vle8_v_i8m1(filter_base_ptr + filter_row_stride + 1 * filter_col_stride, vl);
    fil12 = __riscv_vle8_v_i8m1(filter_base_ptr + filter_row_stride + 2 * filter_col_stride, vl);
    fil13 = __riscv_vle8_v_i8m1(filter_base_ptr + filter_row_stride + 3 * filter_col_stride, vl);
    fil20 = __riscv_vle8_v_i8m1(filter_base_ptr + 2 * filter_row_stride, vl);
    fil21 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 2 * filter_row_stride + 1 * filter_col_stride, vl);
    fil22 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 2 * filter_row_stride + 2 * filter_col_stride, vl);
    fil23 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 2 * filter_row_stride + 3 * filter_col_stride, vl);
    fil30 = __riscv_vle8_v_i8m1(filter_base_ptr + 3 * filter_row_stride, vl);
    fil31 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 3 * filter_row_stride + 1 * filter_col_stride, vl);
    fil32 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 3 * filter_row_stride + 2 * filter_col_stride, vl);
    fil33 =
        __riscv_vle8_v_i8m1(filter_base_ptr + 3 * filter_row_stride + 3 * filter_col_stride, vl);

    for (int batch = 0; batch < batches; ++batch) {
      const int8_t *batch_base_ptr = &input_data[Offset(input_shape, batch, 0, 0, 0)];
      const int8_t *row_ptr = batch_base_ptr - pad_height * row_stride - pad_width * col_stride;
      for (int out_y = 0; out_y < output_height; ++out_y) {
        const int in_y_origin  = (out_y * stride_height) - pad_height;
        const int8_t *base_ptr = row_ptr;

        for (int out_x = 0; out_x < output_width; ++out_x) {
          const int in_x_origin = (out_x * stride_width) - pad_width;

          vint32m4_t mul_acc1;
          mul_acc1 = __riscv_vmv_v_x_i32m4(0, vl);

          const int8_t *in_ptrs[4][4];
          for (int r = 0; r < 4; ++r) {
            for (int c = 0; c < 4; ++c) {
              in_ptrs[r][c] = base_ptr + r * row_stride + c * col_stride;
            }
          }
          if (in_y_origin >= 0 && in_y_origin + 3 < input_height && in_x_origin >= 0 &&
              in_x_origin + 3 < input_width) {
            // Fast Path: Entirely inside the image
            CONV_MAC(in_ptrs[0][0], fil00, mul_acc1);
            CONV_MAC(in_ptrs[0][1], fil01, mul_acc1);
            CONV_MAC(in_ptrs[0][2], fil02, mul_acc1);
            CONV_MAC(in_ptrs[0][3], fil03, mul_acc1);
            CONV_MAC(in_ptrs[1][0], fil10, mul_acc1);
            CONV_MAC(in_ptrs[1][1], fil11, mul_acc1);
            CONV_MAC(in_ptrs[1][2], fil12, mul_acc1);
            CONV_MAC(in_ptrs[1][3], fil13, mul_acc1);
            CONV_MAC(in_ptrs[2][0], fil20, mul_acc1);
            CONV_MAC(in_ptrs[2][1], fil21, mul_acc1);
            CONV_MAC(in_ptrs[2][2], fil22, mul_acc1);
            CONV_MAC(in_ptrs[2][3], fil23, mul_acc1);
            CONV_MAC(in_ptrs[3][0], fil30, mul_acc1);
            CONV_MAC(in_ptrs[3][1], fil31, mul_acc1);
            CONV_MAC(in_ptrs[3][2], fil32, mul_acc1);
            CONV_MAC(in_ptrs[3][3], fil33, mul_acc1);
          } else {
            // Slow Path: Crosses boundaries, handle with guards
            const bool rv0 = (in_y_origin + 0 >= 0) && (in_y_origin + 0 < input_height);
            const bool rv1 = (in_y_origin + 1 >= 0) && (in_y_origin + 1 < input_height);
            const bool rv2 = (in_y_origin + 2 >= 0) && (in_y_origin + 2 < input_height);
            const bool rv3 = (in_y_origin + 3 >= 0) && (in_y_origin + 3 < input_height);

            const bool cv0 = (in_x_origin + 0 >= 0) && (in_x_origin + 0 < input_width);
            const bool cv1 = (in_x_origin + 1 >= 0) && (in_x_origin + 1 < input_width);
            const bool cv2 = (in_x_origin + 2 >= 0) && (in_x_origin + 2 < input_width);
            const bool cv3 = (in_x_origin + 3 >= 0) && (in_x_origin + 3 < input_width);

            if (rv0) {
              if (cv0) {
                CONV_MAC(in_ptrs[0][0], fil00, mul_acc1);
              }
              if (cv1) {
                CONV_MAC(in_ptrs[0][1], fil01, mul_acc1);
              }
              if (cv2) {
                CONV_MAC(in_ptrs[0][2], fil02, mul_acc1);
              }
              if (cv3) {
                CONV_MAC(in_ptrs[0][3], fil03, mul_acc1);
              }
            }
            if (rv1) {
              if (cv0) {
                CONV_MAC(in_ptrs[1][0], fil10, mul_acc1);
              }
              if (cv1) {
                CONV_MAC(in_ptrs[1][1], fil11, mul_acc1);
              }
              if (cv2) {
                CONV_MAC(in_ptrs[1][2], fil12, mul_acc1);
              }
              if (cv3) {
                CONV_MAC(in_ptrs[1][3], fil13, mul_acc1);
              }
            }
            if (rv2) {
              if (cv0) {
                CONV_MAC(in_ptrs[2][0], fil20, mul_acc1);
              }
              if (cv1) {
                CONV_MAC(in_ptrs[2][1], fil21, mul_acc1);
              }
              if (cv2) {
                CONV_MAC(in_ptrs[2][2], fil22, mul_acc1);
              }
              if (cv3) {
                CONV_MAC(in_ptrs[2][3], fil23, mul_acc1);
              }
            }
            if (rv3) {
              if (cv0) {
                CONV_MAC(in_ptrs[3][0], fil30, mul_acc1);
              }
              if (cv1) {
                CONV_MAC(in_ptrs[3][1], fil31, mul_acc1);
              }
              if (cv2) {
                CONV_MAC(in_ptrs[3][2], fil32, mul_acc1);
              }
              if (cv3) {
                CONV_MAC(in_ptrs[3][3], fil33, mul_acc1);
              }
            }
          }
          int32_t temp_acc = __riscv_vmv_x_s_i32m1_i32(
              __riscv_vredsum_vs_i32m4_i32m1(mul_acc1, __riscv_vmv_v_x_i32m1(0, 1), vl));
          accs_buf[Offset(output_shape, batch, out_y, out_x, out_channel)] = temp_acc;
          base_ptr += col_step;
        }
        row_ptr += row_step;
      }
    }
  }

  // Post process the entire batch of accumulators at once
  PostprocessAcc(accs_buf, bias_data, shift_left, output_multiplier, shift_right, output_offset,
                 output_activation_min, output_activation_max, output_data,
                 batches * output_height * output_width, output_depth);
}

// Kernel for 4x4 filter, 48 input channels, stride 1
// Strategy:
// - Divide 48 input channels into 3 chunks of 16.
// - Outer loops: batch, output_channel.
// - Inner loop: chunk (0..2).
//   - Load 4x4x16 filter path into registers v1-v16.
//   - Loop over spatial dimensions (out_y, out_x).
//     - Compute 2x output pixels (out_x, out_x+1).
//     - Accumulate into accs_buf.
void Conv_4_4_48_Stride1(const ConvParams &params, const OpDataConvCustom &data,
                         const int32_t *output_multiplier, const uint8_t *shift_left,
                         const uint8_t *shift_right, TfLiteContext *context,
                         const RuntimeShape &input_shape, const int8_t *input_data,
                         const RuntimeShape &filter_shape, const int8_t *filter_data,
                         const RuntimeShape &bias_shape, const int32_t *bias_data,
                         const RuntimeShape &output_shape, int8_t *output_data) {
  const int batches                   = MatchingDim(input_shape, 0, output_shape, 0);
  const int input_height              = input_shape.Dims(1);
  const int input_width               = input_shape.Dims(2);
  const int input_depth               = input_shape.Dims(3);
  const int output_height             = output_shape.Dims(1);
  const int output_width              = output_shape.Dims(2);
  const int output_depth              = output_shape.Dims(3);
  const int32_t output_offset         = params.output_offset;
  const int32_t output_activation_min = params.quantized_activation_min;
  const int32_t output_activation_max = params.quantized_activation_max;
  const int filter_row_stride         = filter_shape.Dims(2) * input_depth;
  const int filter_col_stride         = input_depth;
  const int32_t input_offset          = params.input_offset;

  int32_t *accs_buf =
      static_cast<int32_t *>(context->GetScratchBuffer(context, data.accs_buffer_index));
  TFLITE_DCHECK_NE(accs_buf, nullptr);
  // Clear the accumulator buffer
  Memset(accs_buf, 0, batches * output_height * output_width * output_depth * sizeof(int32_t));

  for (int batch = 0; batch < batches; ++batch) {
    for (int out_channel = 0; out_channel < output_depth; ++out_channel) {
      const int8_t *filter_base_ptr = filter_data + Offset(filter_shape, out_channel, 0, 0, 0);

      int rem_channels = input_depth;
      // Divide input depth (48) into 3 chunks of 16 (or more for general depth)
      // Use (input_depth + 15) / 16 to determine number of chunks
      int num_chunks = (input_depth + 15) / 16;
      for (int chunk = 0; chunk < num_chunks; ++chunk) {
        const int8_t *chunk_ptr = filter_base_ptr + chunk * 16;

        // Pin filter patch to registers to match Conv_4_4_16 strategy
        register vint8m1_t fil00 __asm__("v1");
        register vint8m1_t fil01 __asm__("v2");
        register vint8m1_t fil02 __asm__("v3");
        register vint8m1_t fil03 __asm__("v4");
        register vint8m1_t fil10 __asm__("v5");
        register vint8m1_t fil11 __asm__("v6");
        register vint8m1_t fil12 __asm__("v7");
        register vint8m1_t fil13 __asm__("v8");
        register vint8m1_t fil20 __asm__("v9");
        register vint8m1_t fil21 __asm__("v10");
        register vint8m1_t fil22 __asm__("v11");
        register vint8m1_t fil23 __asm__("v12");
        register vint8m1_t fil30 __asm__("v13");
        register vint8m1_t fil31 __asm__("v14");
        register vint8m1_t fil32 __asm__("v15");
        register vint8m1_t fil33 __asm__("v16");

        size_t vl = __riscv_vsetvl_e8m1(rem_channels);
        rem_channels -= 16;

        fil00 = __riscv_vle8_v_i8m1(chunk_ptr, vl);
        fil01 = __riscv_vle8_v_i8m1(chunk_ptr + 1 * filter_col_stride, vl);
        fil02 = __riscv_vle8_v_i8m1(chunk_ptr + 2 * filter_col_stride, vl);
        fil03 = __riscv_vle8_v_i8m1(chunk_ptr + 3 * filter_col_stride, vl);
        fil10 = __riscv_vle8_v_i8m1(chunk_ptr + filter_row_stride, vl);
        fil11 = __riscv_vle8_v_i8m1(chunk_ptr + filter_row_stride + 1 * filter_col_stride, vl);
        fil12 = __riscv_vle8_v_i8m1(chunk_ptr + filter_row_stride + 2 * filter_col_stride, vl);
        fil13 = __riscv_vle8_v_i8m1(chunk_ptr + filter_row_stride + 3 * filter_col_stride, vl);
        fil20 = __riscv_vle8_v_i8m1(chunk_ptr + 2 * filter_row_stride, vl);
        fil21 = __riscv_vle8_v_i8m1(chunk_ptr + 2 * filter_row_stride + 1 * filter_col_stride, vl);
        fil22 = __riscv_vle8_v_i8m1(chunk_ptr + 2 * filter_row_stride + 2 * filter_col_stride, vl);
        fil23 = __riscv_vle8_v_i8m1(chunk_ptr + 2 * filter_row_stride + 3 * filter_col_stride, vl);
        fil30 = __riscv_vle8_v_i8m1(chunk_ptr + 3 * filter_row_stride, vl);
        fil31 = __riscv_vle8_v_i8m1(chunk_ptr + 3 * filter_row_stride + 1 * filter_col_stride, vl);
        fil32 = __riscv_vle8_v_i8m1(chunk_ptr + 3 * filter_row_stride + 2 * filter_col_stride, vl);
        fil33 = __riscv_vle8_v_i8m1(chunk_ptr + 3 * filter_row_stride + 3 * filter_col_stride, vl);

        const int row_stride = input_width * input_depth;
        const int col_stride = input_depth;

        const int pad_width  = params.padding_values.width;
        const int pad_height = params.padding_values.height;

        const int8_t *base_ptr = input_data + Offset(input_shape, batch, 0, 0, chunk * 16);

        // Loop over spatial dimensions
        for (int out_y = 0; out_y < output_height; ++out_y) {
          const int in_y_origin = out_y - pad_height;
          const int8_t *row_ptr = base_ptr + in_y_origin * row_stride;

          for (int out_x = 0; out_x < output_width; out_x += 2) {
            const int in_x_origin1 = out_x - pad_width;
            const int in_x_origin2 = out_x + 1 - pad_width;

            // Pointers to the 16-element chunks
            const int8_t *in_ptrs[4][5];
            // Initialize assuming fast path first
            const int8_t *curr_ptr = row_ptr + in_x_origin1 * col_stride;

            for (int r = 0; r < 4; ++r) {
              for (int c = 0; c < 5; ++c) {
                in_ptrs[r][c] = curr_ptr + r * row_stride + c * col_stride;
              }
            }

            // Accumulators
            register vint32m4_t mul_acc1 __asm__("v20");
            register vint32m4_t mul_acc2 __asm__("v24");
            mul_acc1 = __riscv_vmv_v_x_i32m4(0, 16);
            mul_acc2 = __riscv_vmv_v_x_i32m4(0, 16);

            if (in_y_origin >= 0 && in_y_origin + 3 < input_height && in_x_origin1 >= 0 &&
                in_x_origin2 + 3 < input_width) {
              // Fast Path
              CONV_MAC(in_ptrs[0][0], fil00, mul_acc1);
              CONV_MAC_2X(in_ptrs[0][1], fil01, fil00);
              CONV_MAC_2X(in_ptrs[0][2], fil02, fil01);
              CONV_MAC_2X(in_ptrs[0][3], fil03, fil02);
              CONV_MAC(in_ptrs[0][4], fil03, mul_acc2);

              CONV_MAC(in_ptrs[1][0], fil10, mul_acc1);
              CONV_MAC_2X(in_ptrs[1][1], fil11, fil10);
              CONV_MAC_2X(in_ptrs[1][2], fil12, fil11);
              CONV_MAC_2X(in_ptrs[1][3], fil13, fil12);
              CONV_MAC(in_ptrs[1][4], fil13, mul_acc2);

              CONV_MAC(in_ptrs[2][0], fil20, mul_acc1);
              CONV_MAC_2X(in_ptrs[2][1], fil21, fil20);
              CONV_MAC_2X(in_ptrs[2][2], fil22, fil21);
              CONV_MAC_2X(in_ptrs[2][3], fil23, fil22);
              CONV_MAC(in_ptrs[2][4], fil23, mul_acc2);

              CONV_MAC(in_ptrs[3][0], fil30, mul_acc1);
              CONV_MAC_2X(in_ptrs[3][1], fil31, fil30);
              CONV_MAC_2X(in_ptrs[3][2], fil32, fil31);
              CONV_MAC_2X(in_ptrs[3][3], fil33, fil32);
              CONV_MAC(in_ptrs[3][4], fil33, mul_acc2);
            } else {
              const bool rv[4]  = {(in_y_origin + 0 >= 0) && (in_y_origin + 0 < input_height),
                                   (in_y_origin + 1 >= 0) && (in_y_origin + 1 < input_height),
                                   (in_y_origin + 2 >= 0) && (in_y_origin + 2 < input_height),
                                   (in_y_origin + 3 >= 0) && (in_y_origin + 3 < input_height)};
              const bool cv1[4] = {(in_x_origin1 + 0 >= 0) && (in_x_origin1 + 0 < input_width),
                                   (in_x_origin1 + 1 >= 0) && (in_x_origin1 + 1 < input_width),
                                   (in_x_origin1 + 2 >= 0) && (in_x_origin1 + 2 < input_width),
                                   (in_x_origin1 + 3 >= 0) && (in_x_origin1 + 3 < input_width)};
              // Reconstruct slow path input pointers to handle OOB
              const int8_t *in_ptrs1[4][4];
              const int8_t *in_ptrs2[4][4];
              for (int r = 0; r < 4; ++r) {
                for (int c = 0; c < 4; ++c) {
                  in_ptrs1[r][c] = curr_ptr + r * row_stride + c * col_stride;
                  in_ptrs2[r][c] = in_ptrs1[r][c] + col_stride;
                }
              }

              if (rv[0]) {
                if (cv1[0])
                  CONV_MAC(in_ptrs1[0][0], fil00, mul_acc1);
                if (cv1[1])
                  CONV_MAC(in_ptrs1[0][1], fil01, mul_acc1);
                if (cv1[2])
                  CONV_MAC(in_ptrs1[0][2], fil02, mul_acc1);
                if (cv1[3])
                  CONV_MAC(in_ptrs1[0][3], fil03, mul_acc1);
              }
              if (rv[1]) {
                if (cv1[0])
                  CONV_MAC(in_ptrs1[1][0], fil10, mul_acc1);
                if (cv1[1])
                  CONV_MAC(in_ptrs1[1][1], fil11, mul_acc1);
                if (cv1[2])
                  CONV_MAC(in_ptrs1[1][2], fil12, mul_acc1);
                if (cv1[3])
                  CONV_MAC(in_ptrs1[1][3], fil13, mul_acc1);
              }
              if (rv[2]) {
                if (cv1[0])
                  CONV_MAC(in_ptrs1[2][0], fil20, mul_acc1);
                if (cv1[1])
                  CONV_MAC(in_ptrs1[2][1], fil21, mul_acc1);
                if (cv1[2])
                  CONV_MAC(in_ptrs1[2][2], fil22, mul_acc1);
                if (cv1[3])
                  CONV_MAC(in_ptrs1[2][3], fil23, mul_acc1);
              }
              if (rv[3]) {
                if (cv1[0])
                  CONV_MAC(in_ptrs1[3][0], fil30, mul_acc1);
                if (cv1[1])
                  CONV_MAC(in_ptrs1[3][1], fil31, mul_acc1);
                if (cv1[2])
                  CONV_MAC(in_ptrs1[3][2], fil32, mul_acc1);
                if (cv1[3])
                  CONV_MAC(in_ptrs1[3][3], fil33, mul_acc1);
              }

              const bool cv2[4] = {(in_x_origin2 + 0 >= 0) && (in_x_origin2 + 0 < input_width),
                                   (in_x_origin2 + 1 >= 0) && (in_x_origin2 + 1 < input_width),
                                   (in_x_origin2 + 2 >= 0) && (in_x_origin2 + 2 < input_width),
                                   (in_x_origin2 + 3 >= 0) && (in_x_origin2 + 3 < input_width)};

              if (rv[0]) {
                if (cv2[0])
                  CONV_MAC(in_ptrs2[0][0], fil00, mul_acc2);
                if (cv2[1])
                  CONV_MAC(in_ptrs2[0][1], fil01, mul_acc2);
                if (cv2[2])
                  CONV_MAC(in_ptrs2[0][2], fil02, mul_acc2);
                if (cv2[3])
                  CONV_MAC(in_ptrs2[0][3], fil03, mul_acc2);
              }
              if (rv[1]) {
                if (cv2[0])
                  CONV_MAC(in_ptrs2[1][0], fil10, mul_acc2);
                if (cv2[1])
                  CONV_MAC(in_ptrs2[1][1], fil11, mul_acc2);
                if (cv2[2])
                  CONV_MAC(in_ptrs2[1][2], fil12, mul_acc2);
                if (cv2[3])
                  CONV_MAC(in_ptrs2[1][3], fil13, mul_acc2);
              }
              if (rv[2]) {
                if (cv2[0])
                  CONV_MAC(in_ptrs2[2][0], fil20, mul_acc2);
                if (cv2[1])
                  CONV_MAC(in_ptrs2[2][1], fil21, mul_acc2);
                if (cv2[2])
                  CONV_MAC(in_ptrs2[2][2], fil22, mul_acc2);
                if (cv2[3])
                  CONV_MAC(in_ptrs2[2][3], fil23, mul_acc2);
              }
              if (rv[3]) {
                if (cv2[0])
                  CONV_MAC(in_ptrs2[3][0], fil30, mul_acc2);
                if (cv2[1])
                  CONV_MAC(in_ptrs2[3][1], fil31, mul_acc2);
                if (cv2[2])
                  CONV_MAC(in_ptrs2[3][2], fil32, mul_acc2);
                if (cv2[3])
                  CONV_MAC(in_ptrs2[3][3], fil33, mul_acc2);
              }
            }

            // Reduce and Accumulate to Buffer
            // Reduce mul_acc1
            int32_t acc1_val = __riscv_vmv_x_s_i32m1_i32(
                __riscv_vredsum_vs_i32m4_i32m1(mul_acc1, __riscv_vmv_v_x_i32m1(0, 1), vl));
            // Reduce mul_acc2
            int32_t acc2_val = __riscv_vmv_x_s_i32m1_i32(
                __riscv_vredsum_vs_i32m4_i32m1(mul_acc2, __riscv_vmv_v_x_i32m1(0, 1), vl));

            // Read-Modify-Write to Buffer
            int idx1 = Offset(output_shape, batch, out_y, out_x, out_channel);
            int idx2 = Offset(output_shape, batch, out_y, out_x + 1, out_channel);

            if (chunk == 0) {
              accs_buf[idx1] = acc1_val;
              if (out_x + 1 < output_width)
                accs_buf[idx2] = acc2_val;
            } else {
              accs_buf[idx1] += acc1_val;
              if (out_x + 1 < output_width)
                accs_buf[idx2] += acc2_val;
            }
          }
        }
      }
    }
  }
  // After all batches processed
  PostprocessAcc(accs_buf, bias_data, shift_left, output_multiplier, shift_right, output_offset,
                 output_activation_min, output_activation_max, output_data,
                 batches * output_height * output_width, output_depth);
}

void Conv_4_4_16(const ConvParams &params, const OpDataConvCustom &data,
                 const int32_t *output_multiplier, const uint8_t *shift_left,
                 const uint8_t *shift_right, TfLiteContext *context,
                 const RuntimeShape &input_shape, const int8_t *input_data,
                 const RuntimeShape &filter_shape, const int8_t *filter_data,
                 const RuntimeShape &bias_shape, const int32_t *bias_data,
                 const RuntimeShape &output_shape, int8_t *output_data) {
  // Todo add a Stride specific strategy for Stride == 1 and 2
  Conv_4_4_16_StrideN(params, data, output_multiplier, shift_left, shift_right, context,
                      input_shape, input_data, filter_shape, filter_data, bias_shape, bias_data,
                      output_shape, output_data);
}

#undef CONV_MAC

void RepackWeightsD48(const int8_t *__restrict src, int16_t *__restrict dst,
                      int32_t *__restrict weight_sums, int output_depth, int filter_height,
                      int filter_width, int input_depth) {
  for (int oc = 0; oc < output_depth; ++oc)
    weight_sums[oc] = 0;

  const int oc_block_size = 16;
  for (int oc_block = 0; oc_block < output_depth; oc_block += oc_block_size) {
    for (int ky = 0; ky < filter_height; ++ky) {
      for (int kx = 0; kx < filter_width; ++kx) {
        for (int ic = 0; ic < input_depth; ++ic) {
          for (int oc_inner = 0; oc_inner < oc_block_size; ++oc_inner) {
            int oc = oc_block + oc_inner;
            if (oc < output_depth) {
              int src_idx = oc * (filter_height * filter_width * input_depth) +
                            ky * (filter_width * input_depth) + kx * input_depth + ic;
              int8_t val = src[src_idx];
              *dst++     = static_cast<int16_t>(val);
              weight_sums[oc] += static_cast<int32_t>(val);
            } else {
              *dst++ = 0;
            }
          }
        }
      }
    }
  }
}

const int8_t *TiledPadInput(int8_t *__restrict dst_buffer, const int8_t *__restrict src_batch,
                            int input_height, int input_width, int input_depth,
                            int32_t input_offset) {
  int stride_h_bytes = input_width * input_depth;
  const int margin_h = 4;
  const int margin_w = 4;

  int padded_width = input_width + 2 * margin_w;
  int dst_stride   = padded_width * input_depth;

  std::memset(dst_buffer, static_cast<int8_t>(-input_offset),
              (input_height + 2 * margin_h) * dst_stride);

  int8_t *dst_base = dst_buffer + (margin_h * dst_stride) + (margin_w * input_depth);

  for (int y = 0; y < input_height; ++y) {
    const int8_t *src_row = src_batch + y * stride_h_bytes;
    int8_t *dst_row       = dst_base + y * dst_stride;
    std::memcpy(dst_row, src_row, stride_h_bytes);
  }

  return dst_buffer;
}

void Conv_4x4_OCVectorized(
    const tflite::ConvParams &params, const tflite::OpDataConv &op_data,
    const tflite::RuntimeShape &input_shape, const int8_t *__restrict input_data,
    const tflite::RuntimeShape &filter_shape, const int8_t *__restrict filter_data,
    const int32_t *__restrict bias_data, const tflite::RuntimeShape &output_shape,
    int8_t *__restrict output_data, const int16_t *__restrict repacked_weights,
    const int32_t *__restrict weight_sums, const int8_t *__restrict tiled_input_buffer) {
  const int output_height = output_shape.Dims(1);
  const int output_width  = output_shape.Dims(2);
  const int output_depth  = output_shape.Dims(3);
  const int input_depth   = input_shape.Dims(3);
  const int batches       = input_shape.Dims(0);

  const int stride_width         = params.stride_width;
  const int stride_height        = params.stride_height;
  const int pad_width            = params.padding_values.width;
  const int pad_height           = params.padding_values.height;
  const int32_t output_offset    = params.output_offset;
  const int32_t input_offset_val = params.input_offset;

  int32_t adjusted_bias[256];
  for (int i = 0; i < output_depth; ++i) {
    adjusted_bias[i] = bias_data[i] + input_offset_val * weight_sums[i];
  }

  int padded_width        = input_shape.Dims(2) + 8;
  int stride_padded_bytes = padded_width * input_depth;
  int pad_margin_offset   = 4 * stride_padded_bytes + 4 * input_depth;

  // Pre-calculate strides for performance
  const int row_stride0 = 0;
  const int row_stride1 = stride_padded_bytes;
  const int row_stride2 = stride_padded_bytes * 2;
  const int row_stride3 = stride_padded_bytes * 3;
  const int s_step      = stride_width * input_depth;  // Stride per spatial pixel in bytes

  for (int batch = 0; batch < batches; ++batch) {
    const int8_t *batch_src =
        input_data + batch * input_shape.Dims(1) * input_shape.Dims(2) * input_depth;
    TiledPadInput(const_cast<int8_t *>(tiled_input_buffer), batch_src, input_shape.Dims(1),
                  input_shape.Dims(2), input_depth, input_offset_val);
    const int8_t *input_base = tiled_input_buffer + pad_margin_offset;

    for (int oc_block = 0; oc_block < output_depth;) {
      size_t vl = __riscv_vsetvl_e32m4(output_depth - oc_block);

      // --- Bias & Quantization Parameter Loading ---
      vint32m4_t bias_v = __riscv_vle32_v_i32m4(adjusted_bias + oc_block, vl);
      vint32m4_t mult_v =
          __riscv_vle32_v_i32m4(op_data.per_channel_output_multiplier + oc_block, vl);
      vint32m4_t shift_v = __riscv_vle32_v_i32m4(op_data.per_channel_output_shift + oc_block, vl);

      vint32m4_t left_shift_v    = __riscv_vmax_vx_i32m4(shift_v, 0, vl);
      vint32m4_t right_shift_v   = __riscv_vmax_vx_i32m4(__riscv_vneg_v_i32m4(shift_v, vl), 0, vl);
      vint32m4_t nudge_v         = __riscv_vmv_v_x_i32m4(0, vl);
      vbool8_t mask_gt0          = __riscv_vmsgt_vx_i32m4_b8(right_shift_v, 0, vl);
      vint32m4_t shift_minus_1_v = __riscv_vsub_vx_i32m4(right_shift_v, 1, vl);
      nudge_v = __riscv_vsll_vv_i32m4_mu(mask_gt0, nudge_v, __riscv_vmv_v_x_i32m4(1, vl),
                                         __riscv_vreinterpret_v_i32m4_u32m4(shift_minus_1_v), vl);

      for (int out_y = 0; out_y < output_height; ++out_y) {
        const int in_y_origin      = (out_y * stride_height) - pad_height;
        const int8_t *row_ptr_base = input_base + in_y_origin * stride_padded_bytes;

        // Pointers for 4 rows of the kernel
        const int8_t *r0 = row_ptr_base + row_stride0;
        const int8_t *r1 = row_ptr_base + row_stride1;
        const int8_t *r2 = row_ptr_base + row_stride2;
        const int8_t *r3 = row_ptr_base + row_stride3;

        int out_x = 0;
        // --- 4x Unrolled Spatial Loop ---
        for (; out_x <= output_width - 4; out_x += 4) {
          // Initialize accumulators with bias
          vint32m4_t acc0 = bias_v;
          vint32m4_t acc1 = bias_v;
          vint32m4_t acc2 = bias_v;
          vint32m4_t acc3 = bias_v;

          const int in_x_offset = ((out_x * stride_width) - pad_width) * input_depth;
          const int16_t *w_ptr  = repacked_weights + (oc_block * 4 * 4 * input_depth);

          // Pointers to the 4 horizontal spatial inputs
          const int8_t *p0_base = r0 + in_x_offset;
          const int8_t *p1_base = r1 + in_x_offset;
          const int8_t *p2_base = r2 + in_x_offset;
          const int8_t *p3_base = r3 + in_x_offset;

          // Kernel Height Loop (4)
          for (int ky = 0; ky < 4; ++ky) {
            const int8_t *p0 =
                (ky == 0) ? p0_base : ((ky == 1) ? p1_base : ((ky == 2) ? p2_base : p3_base));
            const int8_t *p_sp0 = p0;
            const int8_t *p_sp1 = p0 + s_step;
            const int8_t *p_sp2 = p0 + s_step * 2;
            const int8_t *p_sp3 = p0 + s_step * 3;

            // Kernel Width Loop (4)
            for (int kx = 0; kx < 4; ++kx) {
              // **OPTIMIZATION CORE**: Unroll IC by 4
              for (int ic = 0; ic < input_depth; ic += 4) {
                // Load weights for next 4 depth steps
                vint16m2_t w_0 = __riscv_vle16_v_i16m2(w_ptr, vl);
                vint16m2_t w_1 = __riscv_vle16_v_i16m2(w_ptr + vl, vl);
                vint16m2_t w_2 = __riscv_vle16_v_i16m2(w_ptr + 2 * vl, vl);
                vint16m2_t w_3 = __riscv_vle16_v_i16m2(w_ptr + 3 * vl, vl);
                w_ptr += 4 * vl;

                // IC Step 0
                acc0 = __riscv_vwmacc_vx_i32m4(acc0, *p_sp0++, w_0, vl);
                acc1 = __riscv_vwmacc_vx_i32m4(acc1, *p_sp1++, w_0, vl);
                acc2 = __riscv_vwmacc_vx_i32m4(acc2, *p_sp2++, w_0, vl);
                acc3 = __riscv_vwmacc_vx_i32m4(acc3, *p_sp3++, w_0, vl);

                // IC Step 1
                acc0 = __riscv_vwmacc_vx_i32m4(acc0, *p_sp0++, w_1, vl);
                acc1 = __riscv_vwmacc_vx_i32m4(acc1, *p_sp1++, w_1, vl);
                acc2 = __riscv_vwmacc_vx_i32m4(acc2, *p_sp2++, w_1, vl);
                acc3 = __riscv_vwmacc_vx_i32m4(acc3, *p_sp3++, w_1, vl);

                // IC Step 2
                acc0 = __riscv_vwmacc_vx_i32m4(acc0, *p_sp0++, w_2, vl);
                acc1 = __riscv_vwmacc_vx_i32m4(acc1, *p_sp1++, w_2, vl);
                acc2 = __riscv_vwmacc_vx_i32m4(acc2, *p_sp2++, w_2, vl);
                acc3 = __riscv_vwmacc_vx_i32m4(acc3, *p_sp3++, w_2, vl);

                // IC Step 3
                acc0 = __riscv_vwmacc_vx_i32m4(acc0, *p_sp0++, w_3, vl);
                acc1 = __riscv_vwmacc_vx_i32m4(acc1, *p_sp1++, w_3, vl);
                acc2 = __riscv_vwmacc_vx_i32m4(acc2, *p_sp2++, w_3, vl);
                acc3 = __riscv_vwmacc_vx_i32m4(acc3, *p_sp3++, w_3, vl);
              }
            }
          }

// Quantize and Store Block (Macroized to save space)
#define QUANTIZE_AND_STORE(acc, idx)                                                         \
  {                                                                                          \
    acc = __riscv_vsll_vv_i32m4(acc, __riscv_vreinterpret_v_i32m4_u32m4(left_shift_v), vl);  \
    acc = __riscv_vsmul_vv_i32m4(acc, mult_v, 0, vl);                                        \
    CORALNPU_TIES_BEFORE_NUDGE(acc, nudge_v, vl);                                            \
    acc = __riscv_vadd_vv_i32m4(acc, nudge_v, vl);                                           \
    acc = __riscv_vsra_vv_i32m4(acc, __riscv_vreinterpret_v_i32m4_u32m4(right_shift_v), vl); \
    acc = __riscv_vadd_vx_i32m4(acc, output_offset, vl);                                     \
    acc = __riscv_vmax_vx_i32m4(acc, op_data.output_activation_min, vl);                     \
    acc = __riscv_vmin_vx_i32m4(acc, op_data.output_activation_max, vl);                     \
    vint16m2_t a16 = __riscv_vnclip_wx_i16m2(acc, 0, 0, vl);                                 \
    vint8m1_t a8   = __riscv_vnclip_wx_i8m1(a16, 0, 0, vl);                                  \
    int8_t *dst    = output_data + (batch * output_height * output_width * output_depth) +   \
                  (out_y * output_width * output_depth) + ((out_x + idx) * output_depth) +   \
                  oc_block;                                                                  \
    __riscv_vse8_v_i8m1(dst, a8, vl);                                                        \
  }

          QUANTIZE_AND_STORE(acc0, 0);
          QUANTIZE_AND_STORE(acc1, 1);
          QUANTIZE_AND_STORE(acc2, 2);
          QUANTIZE_AND_STORE(acc3, 3);
#undef QUANTIZE_AND_STORE
        }

        // --- Handle Remaining Columns (1..3) ---
        // (Simplified scalar loop for boundaries)
        for (; out_x < output_width; ++out_x) {
          vint32m4_t acc        = bias_v;
          const int in_x_offset = ((out_x * stride_width) - pad_width) * input_depth;
          const int16_t *w_ptr  = repacked_weights + (oc_block * 4 * 4 * input_depth);

          // Pointers to the kernel rows
          const int8_t *r_ptrs[] = {r0 + in_x_offset, r1 + in_x_offset, r2 + in_x_offset,
                                    r3 + in_x_offset};

          for (int ky = 0; ky < 4; ++ky) {
            const int8_t *p = r_ptrs[ky];
            for (int kx = 0; kx < 4; ++kx) {
              // Vectorized Inner Loop for boundary (unroll by 4 still helps)
              for (int ic = 0; ic < input_depth; ic += 4) {
                vint16m2_t w_0 = __riscv_vle16_v_i16m2(w_ptr, vl);
                vint16m2_t w_1 = __riscv_vle16_v_i16m2(w_ptr + vl, vl);
                vint16m2_t w_2 = __riscv_vle16_v_i16m2(w_ptr + 2 * vl, vl);
                vint16m2_t w_3 = __riscv_vle16_v_i16m2(w_ptr + 3 * vl, vl);
                w_ptr += 4 * vl;

                acc = __riscv_vwmacc_vx_i32m4(acc, *p++, w_0, vl);
                acc = __riscv_vwmacc_vx_i32m4(acc, *p++, w_1, vl);
                acc = __riscv_vwmacc_vx_i32m4(acc, *p++, w_2, vl);
                acc = __riscv_vwmacc_vx_i32m4(acc, *p++, w_3, vl);
              }
            }
          }
#define QUANTIZE_AND_STORE_1(acc)                                                            \
  {                                                                                          \
    acc = __riscv_vsll_vv_i32m4(acc, __riscv_vreinterpret_v_i32m4_u32m4(left_shift_v), vl);  \
    acc = __riscv_vsmul_vv_i32m4(acc, mult_v, 0, vl);                                        \
    CORALNPU_TIES_BEFORE_NUDGE(acc, nudge_v, vl);                                            \
    acc = __riscv_vadd_vv_i32m4(acc, nudge_v, vl);                                           \
    acc = __riscv_vsra_vv_i32m4(acc, __riscv_vreinterpret_v_i32m4_u32m4(right_shift_v), vl); \
    acc = __riscv_vadd_vx_i32m4(acc, output_offset, vl);                                     \
    acc = __riscv_vmax_vx_i32m4(acc, op_data.output_activation_min, vl);                     \
    acc = __riscv_vmin_vx_i32m4(acc, op_data.output_activation_max, vl);                     \
    vint16m2_t a16 = __riscv_vnclip_wx_i16m2(acc, 0, 0, vl);                                 \
    vint8m1_t a8   = __riscv_vnclip_wx_i8m1(a16, 0, 0, vl);                                  \
    int8_t *dst    = output_data + (batch * output_height * output_width * output_depth) +   \
                  (out_y * output_width * output_depth) + (out_x * output_depth) + oc_block; \
    __riscv_vse8_v_i8m1(dst, a8, vl);                                                        \
  }
          QUANTIZE_AND_STORE_1(acc);
#undef QUANTIZE_AND_STORE_1
        }
      }
      oc_block += vl;
    }
  }
}

#if CORALNPU_RVV_CONV
// Configuration S (#26), behind --//sw/opt/litert-micro:rvv_conv.
//
// Pointwise (1x1, stride 1, no padding) conv as a GEMM over pixels x output
// channels (#26). Weights are transposed to [in_d][out_d] int16 and the input
// offset is folded into the bias (bias + input_offset * sum(w)), so the inner
// loop is one vwmacc.vx per pixel per input channel. Each weight load is
// shared by kPixels pixels. Returns false if scratch allocation fails, so the
// caller can fall back to the reference kernel. noinline: inlined into
// ConvPerChannel, it changes the codegen of the inlined reference fallback
// (+4% instructions on MobileNet's 3x3 first layer).
// Prepare step of the pointwise conv. Transposes `out_d` rows of an OHWI filter ([out_d][in_d]
// int8) to [in_d][out_d] int16 and folds the input offset into the bias, as described above.
// `weights` holds in_d * out_d values and `bias` holds out_d values. Split from Conv1x1PerChannel
// (#11) so that DMA tiling can run it once per chunk of output channels instead of once per tile.
__attribute__((noinline)) void Conv1x1Prepare(const ConvParams &params, int in_d, int out_d,
                                              const int8_t *filter_data, const int32_t *bias_data,
                                              int16_t *weights, int32_t *bias) {
  // Transpose OHWI [out_d][in_d] int8 to [in_d][out_d] int16, summing each
  // filter for the offset fold.
  for (int n = 0; n < out_d; ++n) {
    const int8_t *row = &filter_data[n * in_d];
    vint32m1_t sum    = __riscv_vmv_v_x_i32m1(0, 1);
    for (int c = 0; c < in_d;) {
      const size_t vl    = __riscv_vsetvl_e8m2(in_d - c);
      const vint16m4_t w = __riscv_vsext_vf2_i16m4(__riscv_vle8_v_i8m2(&row[c], vl), vl);
      __riscv_vsse16_v_i16m4(&weights[c * out_d + n], out_d * sizeof(int16_t), w, vl);
      sum = __riscv_vwredsum_vs_i16m4_i32m1(w, sum, vl);
      c += vl;
    }
    const int32_t b = bias_data ? bias_data[n] : 0;
    bias[n]         = b + params.input_offset * __riscv_vmv_x_s_i32m1_i32(sum);
  }
}

// Run step of the pointwise conv: the pixel loop over prepared weights and bias. `accs` holds
// kPixels * out_d int32 values. `output_multiplier`, `shift_left` and `shift_right` are indexed by
// output channel, 0 to out_d - 1.
__attribute__((noinline)) void Conv1x1Run(const ConvParams &params,
                                          const int32_t *output_multiplier,
                                          const uint8_t *shift_left, const uint8_t *shift_right,
                                          int in_d, int out_d, int pixels, const int8_t *input_data,
                                          const int16_t *weights, const int32_t *bias,
                                          int32_t *accs, int8_t *output_data) {
  constexpr int kPixels = 4;
  // The tiled path sizes `accs` with the planner's pixel block; the two must agree.
  static_assert(static_cast<uint32_t>(kPixels) == kPointwiseKernelPixels,
                "accs is sized by kPointwiseKernelPixels");
  for (int p0 = 0; p0 < pixels; p0 += kPixels) {
    const int np     = std::min(kPixels, pixels - p0);
    const int8_t *in = &input_data[p0 * in_d];
    for (int n0 = 0; n0 < out_d;) {
      const size_t vl     = __riscv_vsetvl_e32m4(out_d - n0);
      const int16_t *wcol = &weights[n0];
      if (np == kPixels) {
        vint32m4_t acc0 = __riscv_vmv_v_x_i32m4(0, vl);
        vint32m4_t acc1 = __riscv_vmv_v_x_i32m4(0, vl);
        vint32m4_t acc2 = __riscv_vmv_v_x_i32m4(0, vl);
        vint32m4_t acc3 = __riscv_vmv_v_x_i32m4(0, vl);
        for (int c = 0; c < in_d; ++c) {
          const vint16m2_t w = __riscv_vle16_v_i16m2(&wcol[c * out_d], vl);
          acc0               = __riscv_vwmacc_vx_i32m4(acc0, in[c], w, vl);
          acc1               = __riscv_vwmacc_vx_i32m4(acc1, in[in_d + c], w, vl);
          acc2               = __riscv_vwmacc_vx_i32m4(acc2, in[2 * in_d + c], w, vl);
          acc3               = __riscv_vwmacc_vx_i32m4(acc3, in[3 * in_d + c], w, vl);
        }
        __riscv_vse32_v_i32m4(&accs[n0], acc0, vl);
        __riscv_vse32_v_i32m4(&accs[out_d + n0], acc1, vl);
        __riscv_vse32_v_i32m4(&accs[2 * out_d + n0], acc2, vl);
        __riscv_vse32_v_i32m4(&accs[3 * out_d + n0], acc3, vl);
      } else {
        for (int p = 0; p < np; ++p) {
          vint32m4_t acc = __riscv_vmv_v_x_i32m4(0, vl);
          for (int c = 0; c < in_d; ++c) {
            const vint16m2_t w = __riscv_vle16_v_i16m2(&wcol[c * out_d], vl);
            acc                = __riscv_vwmacc_vx_i32m4(acc, in[p * in_d + c], w, vl);
          }
          __riscv_vse32_v_i32m4(&accs[p * out_d + n0], acc, vl);
        }
      }
      n0 += vl;
    }
    PostprocessAcc(accs, bias, shift_left, output_multiplier, shift_right, params.output_offset,
                   params.quantized_activation_min, params.quantized_activation_max,
                   &output_data[p0 * out_d], np, out_d);
  }
}

#if CORALNPU_DOT4
// Idea 1 (#8), behind --//sw/opt/litert-micro:dot4 (on top of rvv_conv): the pointwise MAC loop
// with vdot4a.vx, which adds four int8 x int8 products into each int32 lane. Weights are packed
// as int8 [in_d / 4][out_d][4], so the 32-bit element for output channel n and channel group g
// holds w[n][4g .. 4g + 3]; one lw of the NHWC input gives the four matching input channels.
// The input offset is folded into the bias as in Conv1x1Prepare, and PostprocessAcc requantizes.
// dot4_golden_test checks this arithmetic against TFLite. Needs in_d % 4 == 0 and 4-byte-aligned
// input and filter rows. The DMA-tiled path (#11) calls the two steps per output-channel chunk.

// Packs `out_d` rows of an OHWI filter ([out_d][in_d] int8) into weights[in_d / 4][out_d] and
// folds the input offset into the bias. Word g of row n is weights 4g .. 4g + 3, so packing is a
// transpose of 32-bit words.
__attribute__((noinline)) void Conv1x1PrepareDot4(const ConvParams &params, int in_d, int out_d,
                                                  const int8_t *filter_data,
                                                  const int32_t *bias_data, uint32_t *weights,
                                                  int32_t *bias) {
  const int groups = in_d / 4;
  for (int n = 0; n < out_d; ++n) {
    const int8_t *row     = &filter_data[n * in_d];
    const uint32_t *words = reinterpret_cast<const uint32_t *>(row);
    for (int g = 0; g < groups;) {
      const size_t vl      = __riscv_vsetvl_e32m8(groups - g);
      const vuint32m8_t w4 = __riscv_vle32_v_u32m8(&words[g], vl);
      __riscv_vsse32_v_u32m8(&weights[g * out_d + n], out_d * sizeof(uint32_t), w4, vl);
      g += vl;
    }
    vint32m1_t sum = __riscv_vmv_v_x_i32m1(0, 1);
    for (int c = 0; c < in_d;) {
      const size_t vl    = __riscv_vsetvl_e8m2(in_d - c);
      const vint16m4_t w = __riscv_vsext_vf2_i16m4(__riscv_vle8_v_i8m2(&row[c], vl), vl);
      sum                = __riscv_vwredsum_vs_i16m4_i32m1(w, sum, vl);
      c += vl;
    }
    const int32_t b = bias_data ? bias_data[n] : 0;
    bias[n]         = b + params.input_offset * __riscv_vmv_x_s_i32m1_i32(sum);
  }
}

// Four pixels x vl output channels over all in_d input channels: per group of four channels, one
// vle32 of packed weights, then one lw and one vdot4a.vx per pixel. Accumulators v8, v12, v16, v20
// (e32, m4), weights v4. The whole loop is one asm block, so the accumulators stay in registers.
static inline void Conv1x1Dot4Block4(const int8_t *in, int in_d, const uint32_t *w, int groups,
                                     int out_d, size_t vl, int32_t *acc) {
  const int8_t *in0 = in, *in1 = in + in_d, *in2 = in + 2 * in_d, *in3 = in + 3 * in_d;
  const int wstride = out_d * static_cast<int>(sizeof(uint32_t));
  int count         = groups;
  asm volatile(
      "vsetvli zero, %[vl], e32, m4, ta, ma\n"
      "vmv.v.i v8, 0\n"
      "vmv.v.i v12, 0\n"
      "vmv.v.i v16, 0\n"
      "vmv.v.i v20, 0\n"
      "1:\n"
      "vle32.v v4, (%[w])\n"
      "lw t0, 0(%[in0])\n"
      ".insn r 0x57, 0x6, 0x59, x8, t0, x4\n"  // vdot4a.vx v8, v4, t0
      "lw t0, 0(%[in1])\n"
      ".insn r 0x57, 0x6, 0x59, x12, t0, x4\n"  // vdot4a.vx v12, v4, t0
      "lw t0, 0(%[in2])\n"
      ".insn r 0x57, 0x6, 0x59, x16, t0, x4\n"  // vdot4a.vx v16, v4, t0
      "lw t0, 0(%[in3])\n"
      ".insn r 0x57, 0x6, 0x59, x20, t0, x4\n"  // vdot4a.vx v20, v4, t0
      "addi %[in0], %[in0], 4\n"
      "addi %[in1], %[in1], 4\n"
      "addi %[in2], %[in2], 4\n"
      "addi %[in3], %[in3], 4\n"
      "add %[w], %[w], %[wstride]\n"
      "addi %[count], %[count], -1\n"
      "bnez %[count], 1b\n"
      "vse32.v v8, (%[acc0])\n"
      "vse32.v v12, (%[acc1])\n"
      "vse32.v v16, (%[acc2])\n"
      "vse32.v v20, (%[acc3])\n"
      : [in0] "+r"(in0), [in1] "+r"(in1), [in2] "+r"(in2), [in3] "+r"(in3), [w] "+r"(w),
        [count] "+r"(count)
      : [vl] "r"(vl), [wstride] "r"(wstride), [acc0] "r"(acc), [acc1] "r"(acc + out_d),
        [acc2] "r"(acc + 2 * out_d), [acc3] "r"(acc + 3 * out_d)
      : "t0", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16",
        "v17", "v18", "v19", "v20", "v21", "v22", "v23", "memory");
}

// One pixel x vl output channels, for the last pixels of a layer.
static inline void Conv1x1Dot4Block1(const int8_t *in, const uint32_t *w, int groups, int out_d,
                                     size_t vl, int32_t *acc) {
  const int wstride = out_d * static_cast<int>(sizeof(uint32_t));
  int count         = groups;
  asm volatile(
      "vsetvli zero, %[vl], e32, m4, ta, ma\n"
      "vmv.v.i v8, 0\n"
      "1:\n"
      "vle32.v v4, (%[w])\n"
      "lw t0, 0(%[in])\n"
      ".insn r 0x57, 0x6, 0x59, x8, t0, x4\n"  // vdot4a.vx v8, v4, t0
      "addi %[in], %[in], 4\n"
      "add %[w], %[w], %[wstride]\n"
      "addi %[count], %[count], -1\n"
      "bnez %[count], 1b\n"
      "vse32.v v8, (%[acc])\n"
      : [in] "+r"(in), [w] "+r"(w), [count] "+r"(count)
      : [vl] "r"(vl), [wstride] "r"(wstride), [acc] "r"(acc)
      : "t0", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "memory");
}

// Run step: Conv1x1Run's pixel loop with the vdot4a blocks.
__attribute__((noinline)) void Conv1x1RunDot4(
    const ConvParams &params, const int32_t *output_multiplier, const uint8_t *shift_left,
    const uint8_t *shift_right, int in_d, int out_d, int pixels, const int8_t *input_data,
    const uint32_t *weights, const int32_t *bias, int32_t *accs, int8_t *output_data) {
  constexpr int kPixels = 4;
  // The tiled path sizes `accs` with the planner's pixel block; the two must agree.
  static_assert(static_cast<uint32_t>(kPixels) == kPointwiseKernelPixels,
                "accs is sized by kPointwiseKernelPixels");
  const int groups      = in_d / 4;
  for (int p0 = 0; p0 < pixels; p0 += kPixels) {
    const int np     = std::min(kPixels, pixels - p0);
    const int8_t *in = &input_data[p0 * in_d];
    for (int n0 = 0; n0 < out_d;) {
      const size_t vl = __riscv_vsetvl_e32m4(out_d - n0);
      if (np == kPixels) {
        Conv1x1Dot4Block4(in, in_d, &weights[n0], groups, out_d, vl, &accs[n0]);
      } else {
        for (int p = 0; p < np; ++p) {
          Conv1x1Dot4Block1(&in[p * in_d], &weights[n0], groups, out_d, vl, &accs[p * out_d + n0]);
        }
      }
      n0 += vl;
    }
    PostprocessAcc(accs, bias, shift_left, output_multiplier, shift_right, params.output_offset,
                   params.quantized_activation_min, params.quantized_activation_max,
                   &output_data[p0 * out_d], np, out_d);
  }
}

// True when the vdot4a path applies: whole groups of four channels, word-aligned rows.
static bool Conv1x1Dot4Applies(int in_d, const int8_t *input_data, const int8_t *filter_data) {
  return in_d % 4 == 0 && reinterpret_cast<uintptr_t>(input_data) % 4 == 0 &&
         reinterpret_cast<uintptr_t>(filter_data) % 4 == 0;
}
#endif  // CORALNPU_DOT4

__attribute__((noinline)) static bool Conv1x1PerChannel(
    const ConvParams &params, const int32_t *output_multiplier, const uint8_t *shift_left,
    const uint8_t *shift_right, const RuntimeShape &input_shape, const int8_t *input_data,
    const RuntimeShape &filter_shape, const int8_t *filter_data, const int32_t *bias_data,
    const RuntimeShape &output_shape, int8_t *output_data) {
  constexpr int kPixels = 4;
  const int in_d        = input_shape.Dims(3);
  const int out_d       = output_shape.Dims(3);
  const int pixels      = output_shape.Dims(0) * output_shape.Dims(1) * output_shape.Dims(2);

#if CORALNPU_DOT4
  if (Conv1x1Dot4Applies(in_d, input_data, filter_data)) {
    auto weights4 = make_aligned_array<uint32_t>(16, in_d / 4 * out_d);
    auto bias4    = make_aligned_array<int32_t>(16, out_d);
    auto accs4    = make_aligned_array<int32_t>(16, kPixels * out_d);
    if (!weights4 || !bias4 || !accs4) {
      return false;
    }
    Conv1x1PrepareDot4(params, in_d, out_d, filter_data, bias_data, weights4.get(), bias4.get());
    Conv1x1RunDot4(params, output_multiplier, shift_left, shift_right, in_d, out_d, pixels,
                   input_data, weights4.get(), bias4.get(), accs4.get(), output_data);
    return true;
  }
#endif  // CORALNPU_DOT4

  auto weights = make_aligned_array<int16_t>(16, in_d * out_d);
  auto bias    = make_aligned_array<int32_t>(16, out_d);
  auto accs    = make_aligned_array<int32_t>(16, kPixels * out_d);
  if (!weights || !bias || !accs) {
    return false;
  }
  Conv1x1Prepare(params, in_d, out_d, filter_data, bias_data, weights.get(), bias.get());
  Conv1x1Run(params, output_multiplier, shift_left, shift_right, in_d, out_d, pixels, input_data,
             weights.get(), bias.get(), accs.get(), output_data);
  return true;
}

// 3x3 conv vectorized over output pixels (#26), for MobileNet's first layer
// (224x224x3, 8 output channels, stride 2), where K = 27 and out_d = 8 are
// too small to vectorize over. Per filter tap, one strided load gathers the
// input for kVl pixels of an output row, and one vwmacc.vx per output channel
// (in blocks of 8) accumulates it. Pixels whose taps reach into the padding
// skip those taps, as the reference does, in a scalar loop. The accumulators
// are requantized with PostprocessAcc. Returns false if scratch allocation
// fails. noinline for the same reason as Conv1x1PerChannel.
//
// Split into a prepare step (the int16 weight layout, once per layer) and a run step (the pixel
// loop), like the pointwise conv, so that the row-tiled path (#11) prepares once per layer into
// its arena and runs per tile with accumulators from the arena.
constexpr int kConv3x3Block = 8;  // output channels per block

int Conv3x3WeightCount(int out_d, int k_size) {
  return (out_d + kConv3x3Block - 1) / kConv3x3Block * k_size * kConv3x3Block;
}

// Weights as int16 [block][k][kBlock], zero-padded past out_d, from an OHWI filter.
__attribute__((noinline)) void Conv3x3Prepare(int out_d, int k_size, const int8_t *filter_data,
                                              int16_t *weights) {
  constexpr int kBlock = kConv3x3Block;
  const int blocks     = (out_d + kBlock - 1) / kBlock;
  for (int b = 0; b < blocks; ++b) {
    for (int k = 0; k < k_size; ++k) {
      for (int j = 0; j < kBlock; ++j) {
        const int n                            = b * kBlock + j;
        weights[(b * k_size + k) * kBlock + j] = n < out_d ? filter_data[n * k_size + k] : 0;
      }
    }
  }
}

// Requantizes after every `acc_pixels` output pixels of a row (at most out_w), so `accs` holds
// acc_pixels * out_d int32 values. The untiled call passes out_w (one requantization per row).
__attribute__((noinline)) void Conv3x3Run(
    const ConvParams &params, const int32_t *output_multiplier, const uint8_t *shift_left,
    const uint8_t *shift_right, const RuntimeShape &input_shape, const int8_t *input_data,
    const RuntimeShape &filter_shape, const int8_t *filter_data, const int16_t *weights,
    const int32_t *bias_data, const RuntimeShape &output_shape, int8_t *output_data, int32_t *accs,
    int acc_pixels) {
  constexpr int kBlock  = kConv3x3Block;
  const int batches     = MatchingDim(input_shape, 0, output_shape, 0);
  const int in_h        = input_shape.Dims(1);
  const int in_w        = input_shape.Dims(2);
  const int in_d        = input_shape.Dims(3);
  const int fh          = filter_shape.Dims(1);
  const int fw          = filter_shape.Dims(2);
  const int out_h       = output_shape.Dims(1);
  const int out_w       = output_shape.Dims(2);
  const int out_d       = output_shape.Dims(3);
  const int sh          = params.stride_height;
  const int sw          = params.stride_width;
  const int pad_h       = params.padding_values.height;
  const int pad_w       = params.padding_values.width;
  const int32_t in_off  = params.input_offset;
  const int k_size      = fh * fw * in_d;
  const int blocks      = (out_d + kBlock - 1) / kBlock;
  const ptrdiff_t lstep = sw * in_d;
  const ptrdiff_t sstep = out_d * sizeof(int32_t);
  const int seg_pixels  = std::max(1, std::min(acc_pixels, out_w));

  // Output pixels whose taps are all inside the input. None exist when the
  // input is smaller than the filter; checked separately because C division
  // rounds a negative (in_w - fw + pad_w) toward zero, not down.
  const int ox_lo = std::min(out_w, (pad_w + sw - 1) / sw);
  const int ox_hi =
      in_w < fw ? ox_lo : std::max(ox_lo, std::min(out_w, (in_w - fw + pad_w) / sw + 1));
  const int oy_lo = std::min(out_h, (pad_h + sh - 1) / sh);
  const int oy_hi =
      in_h < fh ? oy_lo : std::max(oy_lo, std::min(out_h, (in_h - fh + pad_h) / sh + 1));

  for (int batch = 0; batch < batches; ++batch) {
    const int8_t *in = &input_data[batch * in_h * in_w * in_d];
    for (int oy = 0; oy < out_h; ++oy) {
      const bool row_inside = oy >= oy_lo && oy < oy_hi;
      for (int seg = 0; seg < out_w; seg += seg_pixels) {
        const int seg_end = std::min(out_w, seg + seg_pixels);
        const int vec_end = std::min(ox_hi, seg_end);
        for (int ox = seg; ox < seg_end;) {
          if (row_inside && ox >= ox_lo && ox < vec_end) {
            const size_t vl = __riscv_vsetvl_e32m2(vec_end - ox);
            for (int b = 0; b < blocks; ++b) {
              const int16_t *w = &weights[b * k_size * kBlock];
              vint32m2_t acc0  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc1  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc2  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc3  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc4  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc5  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc6  = __riscv_vmv_v_x_i32m2(0, vl);
              vint32m2_t acc7  = __riscv_vmv_v_x_i32m2(0, vl);
              for (int ky = 0; ky < fh; ++ky) {
                const int iy       = oy * sh - pad_h + ky;
                const int8_t *taps = &in[(iy * in_w + ox * sw - pad_w) * in_d];
                const int row_taps = fw * in_d;
                for (int t = 0; t < row_taps; ++t, w += kBlock) {
                  const vint16m1_t x = __riscv_vadd_vx_i16m1(
                      __riscv_vsext_vf2_i16m1(__riscv_vlse8_v_i8mf2(&taps[t], lstep, vl), vl),
                      static_cast<int16_t>(in_off), vl);
                  acc0 = __riscv_vwmacc_vx_i32m2(acc0, w[0], x, vl);
                  acc1 = __riscv_vwmacc_vx_i32m2(acc1, w[1], x, vl);
                  acc2 = __riscv_vwmacc_vx_i32m2(acc2, w[2], x, vl);
                  acc3 = __riscv_vwmacc_vx_i32m2(acc3, w[3], x, vl);
                  acc4 = __riscv_vwmacc_vx_i32m2(acc4, w[4], x, vl);
                  acc5 = __riscv_vwmacc_vx_i32m2(acc5, w[5], x, vl);
                  acc6 = __riscv_vwmacc_vx_i32m2(acc6, w[6], x, vl);
                  acc7 = __riscv_vwmacc_vx_i32m2(acc7, w[7], x, vl);
                }
              }
              // Scatter channel-major accumulators to the [pixel][out_d] row.
              const int nn = std::min(kBlock, out_d - b * kBlock);
              int32_t *dst = &accs[(ox - seg) * out_d + b * kBlock];
              if (nn > 0)
                __riscv_vsse32_v_i32m2(&dst[0], sstep, acc0, vl);
              if (nn > 1)
                __riscv_vsse32_v_i32m2(&dst[1], sstep, acc1, vl);
              if (nn > 2)
                __riscv_vsse32_v_i32m2(&dst[2], sstep, acc2, vl);
              if (nn > 3)
                __riscv_vsse32_v_i32m2(&dst[3], sstep, acc3, vl);
              if (nn > 4)
                __riscv_vsse32_v_i32m2(&dst[4], sstep, acc4, vl);
              if (nn > 5)
                __riscv_vsse32_v_i32m2(&dst[5], sstep, acc5, vl);
              if (nn > 6)
                __riscv_vsse32_v_i32m2(&dst[6], sstep, acc6, vl);
              if (nn > 7)
                __riscv_vsse32_v_i32m2(&dst[7], sstep, acc7, vl);
            }
            ox += vl;
          } else {
            for (int n = 0; n < out_d; ++n) {
              const int8_t *f = &filter_data[n * k_size];
              int32_t acc     = 0;
              for (int ky = 0; ky < fh; ++ky) {
                const int iy = oy * sh - pad_h + ky;
                for (int kx = 0; kx < fw; ++kx) {
                  const int ix = ox * sw - pad_w + kx;
                  if (iy < 0 || iy >= in_h || ix < 0 || ix >= in_w) {
                    continue;
                  }
                  const int8_t *x  = &in[(iy * in_w + ix) * in_d];
                  const int8_t *fk = &f[(ky * fw + kx) * in_d];
                  for (int c = 0; c < in_d; ++c) {
                    acc += fk[c] * (x[c] + in_off);
                  }
                }
              }
              accs[(ox - seg) * out_d + n] = acc;
            }
            ++ox;
          }
        }
        PostprocessAcc(
            accs, bias_data, shift_left, output_multiplier, shift_right, params.output_offset,
            params.quantized_activation_min, params.quantized_activation_max,
            &output_data[((batch * out_h + oy) * out_w + seg) * out_d], seg_end - seg, out_d);
      }
    }
  }
}

__attribute__((noinline)) static bool Conv3x3PerChannel(
    const ConvParams &params, const int32_t *output_multiplier, const uint8_t *shift_left,
    const uint8_t *shift_right, const RuntimeShape &input_shape, const int8_t *input_data,
    const RuntimeShape &filter_shape, const int8_t *filter_data, const int32_t *bias_data,
    const RuntimeShape &output_shape, int8_t *output_data) {
  const int k_size = filter_shape.Dims(1) * filter_shape.Dims(2) * input_shape.Dims(3);
  const int out_w  = output_shape.Dims(2);
  const int out_d  = output_shape.Dims(3);
  auto weights     = make_aligned_array<int16_t>(16, Conv3x3WeightCount(out_d, k_size));
  auto accs        = make_aligned_array<int32_t>(16, out_w * out_d);
  if (!weights || !accs) {
    return false;
  }
  Conv3x3Prepare(out_d, k_size, filter_data, weights.get());
  Conv3x3Run(params, output_multiplier, shift_left, shift_right, input_shape, input_data,
             filter_shape, filter_data, weights.get(), bias_data, output_shape, output_data,
             accs.get(), out_w);
  return true;
}
#endif  // CORALNPU_RVV_CONV

void ConvPerChannel(const ConvParams &params, const OpDataConvCustom &data,
                    const int32_t *output_multiplier, const int32_t *output_shift,
                    TfLiteContext *context, const RuntimeShape &input_shape,
                    const int8_t *input_data, const RuntimeShape &filter_shape,
                    const int8_t *filter_data, const RuntimeShape &bias_shape,
                    const int32_t *bias_data, const RuntimeShape &output_shape,
                    int8_t *output_data) {
  const int32_t output_activation_min = params.quantized_activation_min;
  const int32_t output_activation_max = params.quantized_activation_max;

  // Consistency check.
  TFLITE_DCHECK_LE(output_activation_min, output_activation_max);
  TFLITE_DCHECK_EQ(input_shape.DimensionsCount(), 4);
  TFLITE_DCHECK_EQ(filter_shape.DimensionsCount(), 4);
  TFLITE_DCHECK_EQ(output_shape.DimensionsCount(), 4);
  const int input_depth  = input_shape.Dims(3);
  const int output_depth = MatchingDim(filter_shape, 0, output_shape, 3);

  if (bias_data) {
    TFLITE_DCHECK_EQ(bias_shape.FlatSize(), output_depth);
  }

  // Check dimensions of the tensors.
  const int filter_height      = filter_shape.Dims(1);
  const int filter_width       = filter_shape.Dims(2);
  const int filter_input_depth = filter_shape.Dims(3);

  const int groups = input_depth / filter_input_depth;
  TFLITE_DCHECK_NE(groups, 0);
  TFLITE_DCHECK_EQ(input_depth % filter_input_depth, 0);
  const int filters_per_group = output_depth / groups;
  TFLITE_DCHECK_NE(filters_per_group, 0);

#ifdef CORALNPU_CONV_TILING
  // DMA-tiled path (#11), behind --//sw/opt/litert-micro:conv_tiling. The tilers decide what they
  // handle (PlanConvTiled); the plan comes from ConvPrepare, or is made here for a direct call.
  // Anything not tiled, or a DMA error, continues on the untiled path below.
  if (ConvTiled(data.tile_plan ? *data.tile_plan
                               : PlanConvTiled(params, input_shape, filter_shape, output_shape),
                params, output_multiplier, output_shift, input_shape, input_data, filter_shape,
                filter_data, bias_data, output_shape, output_data)) {
    return;
  }
#endif  // CORALNPU_CONV_TILING

  // Copy filter and bias to dtcm.
  auto filter_data_copy = make_aligned_array<int8_t>(16, filter_shape.FlatSize(), filter_data);
  // TODO(davidgao): if allocation fails, don't copy, use orig
  TFLITE_DCHECK_NE(filter_data_copy, nullptr);

  aligned_array<int32_t> bias_data_copy;
  if (bias_data) {
    bias_data_copy = make_aligned_array<int32_t>(16, output_depth, bias_data);
    // TODO(davidgao): if allocation fails, don't copy, use orig
    TFLITE_DCHECK_NE(bias_data_copy, nullptr);
  }

  // Shifting from quantization params for vectorization
  auto shift_left = make_aligned_array<uint8_t>(16, output_depth);
  TFLITE_DCHECK_NE(shift_left, nullptr);
  auto shift_right = make_aligned_array<uint8_t>(16, output_depth);
  TFLITE_DCHECK_NE(shift_right, nullptr);
  PrepareShiftParams(shift_left.get(), shift_right.get(), output_shift, output_depth);

  if (filter_height == 4 && filter_width == 4 && (input_depth % 4 == 0) &&
      data.repacked_weights != nullptr) {
    int8_t *tiled_buffer =
        static_cast<int8_t *>(context->GetScratchBuffer(context, data.tiled_input_buffer_index));
    Conv_4x4_OCVectorized(params, data, input_shape, input_data, filter_shape,
                          filter_data_copy.get(), bias_data_copy.get(), output_shape, output_data,
                          data.repacked_weights, data.weight_sums, tiled_buffer);
  } else if (filter_height == 4 && filter_width == 4 && data.repacked_weights_generic != nullptr &&
             output_depth >= 32) {
    // Prefer generic optimized kernel for large output depth
    Conv2D_4x4(params, data, input_shape, input_data, filter_shape, filter_data_copy.get(),
               bias_data_copy.get(), output_shape, output_data, data.repacked_weights_generic,
               context);
  } else if (filter_height == 4 && filter_width == 4 && input_depth <= 16) {
    Conv_4_4_16(params, data, output_multiplier, shift_left.get(), shift_right.get(), context,
                input_shape, input_data, filter_shape, filter_data_copy.get(), bias_shape,
                bias_data_copy.get(), output_shape, output_data);
  } else if (filter_height == 4 && filter_width == 4 && input_depth <= 48 &&
             params.stride_width == 1 && params.stride_height == 1) {
    Conv_4_4_48_Stride1(params, data, output_multiplier, shift_left.get(), shift_right.get(),
                        context, input_shape, input_data, filter_shape, filter_data_copy.get(),
                        bias_shape, bias_data_copy.get(), output_shape, output_data);
  } else if (filter_height == 4 && filter_width == 4 && data.repacked_weights_generic != nullptr) {
    Conv2D_4x4(params, data, input_shape, input_data, filter_shape, filter_data_copy.get(),
               bias_data_copy.get(), output_shape, output_data, data.repacked_weights_generic,
               context);
#if CORALNPU_RVV_CONV
  } else if (filter_height == 1 && filter_width == 1 && groups == 1 && params.stride_width == 1 &&
             params.stride_height == 1 && params.padding_values.width == 0 &&
             params.padding_values.height == 0 &&
             Conv1x1PerChannel(params, output_multiplier, shift_left.get(), shift_right.get(),
                               input_shape, input_data, filter_shape, filter_data_copy.get(),
                               bias_data_copy.get(), output_shape, output_data)) {
    // Pointwise conv done by Conv1x1PerChannel.
  } else if (filter_height == 3 && filter_width == 3 && groups == 1 &&
             params.dilation_width_factor == 1 && params.dilation_height_factor == 1 &&
             Conv3x3PerChannel(params, output_multiplier, shift_left.get(), shift_right.get(),
                               input_shape, input_data, filter_shape, filter_data_copy.get(),
                               bias_data_copy.get(), output_shape, output_data)) {
    // 3x3 conv done by Conv3x3PerChannel.
#endif  // CORALNPU_RVV_CONV
  } else {
    MicroPrintf("Fallback kernel: fh=%d fw=%d id=%d od=%d oh=%d ow=%d", filter_height, filter_width,
                input_depth, output_depth, output_shape.Dims(1), output_shape.Dims(2));
    tflite::reference_integer_ops::ConvPerChannel(
        params, output_multiplier, output_shift, input_shape, input_data, filter_shape, filter_data,
        bias_shape, bias_data, output_shape, output_data);
  }
}

#if CORALNPU_CONV_ENGINE_SELECT
// Idea 5 (#12), behind --//sw/opt/litert-micro:conv_engine_select: per-layer
// choice between the vector unit and the matrix engine. On MobileNet's conv
// layers (RTL cycles, #12) the matrix engine is slower only on the two layers
// with 3 and 8 input channels, where K is too short to fill its tiles, and
// faster from 16 input channels on (1.2x at 16, up to 11.5x at 256).
static int matrix_engine_min_input_depth = 16;

#if CORALNPU_DOT4
// With vdot4a (idea 1, #8) the vector unit's pointwise kernel is about 2.5x faster, so it beats the
// matrix engine on the small pointwise layers too. On the RTL per-layer bench (#8, step 7; vector
// with dot4 against the matrix engine), it wins on layer 5 (16 -> 32 channels: 619,438 against
// 900,159 cycles) and layer 7 (32 -> 32: 776,719 against 984,047), and the matrix engine wins once
// either side reaches 64 channels: layer 10 (32 -> 64: 378,122 against 330,602), layers 12 to 30
// and the classifier (256 -> 5). So a pointwise layer that vdot4a can run (in_d % 4 == 0) stays on
// the vector unit while both in_d and out_d are below this.
constexpr int kDot4VectorMaxDepth = 64;

static bool Dot4VectorIsFaster(const TfLiteConvParams &params, const TfLiteTensor *input,
                               const TfLiteTensor *filter) {
  const int in_d  = input->dims->data[3];
  const int out_d = filter->dims->data[0];
  return filter->dims->data[1] == 1 && filter->dims->data[2] == 1 &&
         filter->dims->data[3] == in_d && params.stride_width == 1 && params.stride_height == 1 &&
         in_d % 4 == 0 && in_d < kDot4VectorMaxDepth && out_d < kDot4VectorMaxDepth;
}
#endif  // CORALNPU_DOT4

// Packs the weights for the matrix engine when the layer should run there.
// Leaves data->vme_weights null otherwise, so ConvEval keeps the vector path.
static TfLiteStatus PrepareMatrixEngine(TfLiteContext *context, TfLiteNode *node,
                                        const TfLiteTensor *input, const TfLiteTensor *filter,
                                        OpDataConvCustom *data) {
  data->vme_weights = nullptr;
  if (input->type != kTfLiteInt8 || filter->type != kTfLiteInt8 ||
      input->dims->data[3] < matrix_engine_min_input_depth || filter->data.int8 == nullptr ||
      data->filter_zero_point != 0) {
    return kTfLiteOk;
  }
#if CORALNPU_DOT4
  // A threshold of 0 (every layer on the matrix engine, for tests) overrides the dot4 rule.
  if (matrix_engine_min_input_depth > 0 &&
      Dot4VectorIsFaster(*static_cast<const TfLiteConvParams *>(node->builtin_data), input,
                         filter)) {
    return kTfLiteOk;
  }
#endif  // CORALNPU_DOT4
  const tflite::RuntimeShape filter_shape = tflite::GetTensorShape(filter);
  // Persistent buffers are 16-byte aligned, as ConvVmePrepare requires.
  auto *weights = static_cast<vme::ConvVmeWeights *>(
      context->AllocatePersistentBuffer(context, sizeof(vme::ConvVmeWeights)));
  void *packed =
      context->AllocatePersistentBuffer(context, vme::ConvVmePersistentBytes(filter_shape));
  TF_LITE_ENSURE(context, weights != nullptr && packed != nullptr);
  TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(
      context, vme::ConvVmeScratchBytes(filter_shape), &data->vme_scratch_index));

  tflite::MicroContext *micro_context = tflite::GetMicroContext(context);
  TfLiteTensor *bias = micro_context->AllocateTempInputTensor(node, kConvBiasTensor);
  // ConvVmePrepare reads only input_offset, to fold it into the bias.
  tflite::ConvParams params;
  params.input_offset = -data->input_zero_point;
  *weights            = vme::ConvVmePrepare(params, data->per_channel_output_shift, filter_shape,
                                            filter->data.int8, bias ? bias->data.i32 : nullptr, packed);
  if (bias != nullptr) {
    micro_context->DeallocateTempTfLiteTensor(bias);
  }
  data->vme_weights = weights;
  return kTfLiteOk;
}
#endif  // CORALNPU_CONV_ENGINE_SELECT

void SetMatrixEngineMinInputDepth(int depth) {
#if CORALNPU_CONV_ENGINE_SELECT
  matrix_engine_min_input_depth = depth;
#else
  (void)depth;
#endif  // CORALNPU_CONV_ENGINE_SELECT
}

TfLiteStatus ConvEval(TfLiteContext *context, TfLiteNode *node) {
  TFLITE_DCHECK(node->user_data != nullptr);
  TFLITE_DCHECK(node->builtin_data != nullptr);

  const auto &params = *(reinterpret_cast<TfLiteConvParams *>(node->builtin_data));
  const auto &data   = *(static_cast<const OpDataConvCustom *>(node->user_data));

  TfLiteEvalTensor *output       = GetEvalOutput(context, node, kConvOutputTensor);
  const TfLiteEvalTensor *input  = GetEvalInput(context, node, kConvInputTensor);
  const TfLiteEvalTensor *filter = GetEvalInput(context, node, kConvWeightsTensor);
  const TfLiteEvalTensor *bias =
      (NumInputs(node) == 3) ? GetEvalInput(context, node, kConvBiasTensor) : nullptr;

  switch (input->type) {  // Already know in/out types are same.
    case kTfLiteInt8: {
      switch (filter->type) {
        case kTfLiteInt8: {
#if CORALNPU_CONV_ENGINE_SELECT
          if (data.vme_weights != nullptr) {
            vme::ConvPerChannelVme(tflite::ConvParamsQuantized(params, data), *data.vme_weights,
                                   data.per_channel_output_multiplier, GetTensorShape(input),
                                   GetTensorData<int8_t>(input), GetTensorShape(output),
                                   GetTensorData<int8_t>(output),
                                   context->GetScratchBuffer(context, data.vme_scratch_index));
            break;
          }
#endif  // CORALNPU_CONV_ENGINE_SELECT
          ConvPerChannel(tflite::ConvParamsQuantized(params, data), data,
                         data.per_channel_output_multiplier, data.per_channel_output_shift, context,
                         GetTensorShape(input), GetTensorData<int8_t>(input),
                         GetTensorShape(filter), GetTensorData<int8_t>(filter),
                         GetTensorShape(bias), GetOptionalTensorData<int32_t>(bias),
                         GetTensorShape(output), GetTensorData<int8_t>(output));
          break;
        }
        default:
          return tflite::Register_CONV_2D().invoke(context, node);
      }
      break;
    }
    default:
      return tflite::Register_CONV_2D().invoke(context, node);
  }
  return kTfLiteOk;
}

void *ConvInit(TfLiteContext *context, const char *buffer, size_t length) {
  // Default tflite::ConvInit as a custom structure (OpDataConvCustom) is used
  // to store the scratch buffer index for our full-tensor accumulator buffering
  // strategy, so we cannot use the default tflite::ConvInit.
  TFLITE_DCHECK(context->AllocatePersistentBuffer != nullptr);
  void *ptr = context->AllocatePersistentBuffer(context, sizeof(OpDataConvCustom));
  if (ptr) {
    OpDataConvCustom *data = static_cast<OpDataConvCustom *>(ptr);
    memset(data, 0, sizeof(OpDataConvCustom));
    data->accs_buffer_index          = -1;
    data->tiled_input_buffer_index   = -1;
    data->generic_tiled_buffer_index = -1;
    data->vme_scratch_index          = -1;
  }
  return ptr;
}

#ifdef CORALNPU_CONV_TILING
// A tensor's shape at Prepare time, for the tile planner.
static RuntimeShape PrepareShape(const TfLiteTensor *t) {
  RuntimeShape s(t->dims->size);
  for (int i = 0; i < t->dims->size; ++i)
    s.SetDim(i, t->dims->data[i]);
  return s;
}
#endif  // CORALNPU_CONV_TILING

TfLiteStatus ConvPrepare(TfLiteContext *context, TfLiteNode *node) {
  TF_LITE_ENSURE_OK(context, tflite::ConvPrepare(context, node));

  // A custom Prepare to allocate the full-tensor accumulator buffer used for
  // vectorized post-processing, saving the index in our custom data.
  OpDataConvCustom *data              = static_cast<OpDataConvCustom *>(node->user_data);
  tflite::MicroContext *micro_context = tflite::GetMicroContext(context);
  TfLiteTensor *output = micro_context->AllocateTempOutputTensor(node, kConvOutputTensor);
  TF_LITE_ENSURE(context, output != nullptr);

  const int batches       = output->dims->data[0];
  const int output_height = output->dims->data[1];
  const int output_width  = output->dims->data[2];
  const int output_depth  = output->dims->data[3];

  size_t required_bytes = batches * output_height * output_width * output_depth * sizeof(int32_t);

  TF_LITE_ENSURE_STATUS(
      context->RequestScratchBufferInArena(context, required_bytes, &data->accs_buffer_index));

  TfLiteTensor *input  = micro_context->AllocateTempInputTensor(node, kConvInputTensor);
  TfLiteTensor *filter = micro_context->AllocateTempInputTensor(node, kConvWeightsTensor);
  TF_LITE_ENSURE(context, input != nullptr);
  TF_LITE_ENSURE(context, filter != nullptr);

  const int input_depth   = input->dims->data[3];
  const int input_width   = input->dims->data[2];
  const int filter_height = filter->dims->data[1];
  const int filter_width  = filter->dims->data[2];

  if (filter_height == 4 && filter_width == 4) {
    // Check for 4x4 optimization opportunity (Generic)
    size_t repacked_size = output_depth * filter_height * filter_width * input_depth;
    data->repacked_weights_generic =
        static_cast<int8_t *>(context->AllocatePersistentBuffer(context, repacked_size));
    if (data->repacked_weights_generic) {
      const int8_t *original_weights = filter->data.int8;
      int8_t *dst                    = data->repacked_weights_generic;
      for (int ky = 0; ky < filter_height; ++ky) {
        for (int kx = 0; kx < filter_width; ++kx) {
          for (int ic = 0; ic < input_depth; ++ic) {
            for (int oc = 0; oc < output_depth; ++oc) {
              int src_idx = oc * (filter_height * filter_width * input_depth) +
                            ky * (filter_width * input_depth) + kx * input_depth + ic;
              *dst++ = original_weights[src_idx];
            }
          }
        }
      }
    }
    TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(context, kInputBufferSize,
                                                               &data->generic_tiled_buffer_index));
  }

  if (filter_height == 4 && filter_width == 4 && (input_depth % 4 == 0) && output_depth <= 256) {
    size_t repacked_weights_size =
        output_depth * filter_height * filter_width * input_depth * sizeof(int16_t);
    data->repacked_weights =
        static_cast<int16_t *>(context->AllocatePersistentBuffer(context, repacked_weights_size));
    TF_LITE_ENSURE(context, data->repacked_weights != nullptr);

    size_t weight_sums_size = output_depth * sizeof(int32_t);
    data->weight_sums =
        static_cast<int32_t *>(context->AllocatePersistentBuffer(context, weight_sums_size));
    TF_LITE_ENSURE(context, data->weight_sums != nullptr);

    RepackWeightsD48(filter->data.int8, data->repacked_weights, data->weight_sums, output_depth,
                     filter_height, filter_width, input_depth);

    int padded_width         = input_width + 8;  // margin_w * 2
    int stride_padded_bytes  = padded_width * input_depth;
    int input_height_val     = input->dims->data[1];
    size_t tiled_buffer_size = (input_height_val + 8) * stride_padded_bytes;
    TF_LITE_ENSURE_STATUS(context->RequestScratchBufferInArena(context, tiled_buffer_size,
                                                               &data->tiled_input_buffer_index));
  } else {
    data->repacked_weights = nullptr;
    data->weight_sums      = nullptr;
  }

#if CORALNPU_CONV_ENGINE_SELECT
  TF_LITE_ENSURE_STATUS(PrepareMatrixEngine(context, node, input, filter, data));
#endif  // CORALNPU_CONV_ENGINE_SELECT

  data->tile_plan = nullptr;
#ifdef CORALNPU_CONV_TILING
  // The DMA tile plan (#11) depends only on the shapes and parameters: plan once here, not on
  // every inference.
  {
    auto *plan = static_cast<LayerTilePlan *>(
        context->AllocatePersistentBuffer(context, sizeof(LayerTilePlan)));
    TF_LITE_ENSURE(context, plan != nullptr);
    const auto &builtin = *reinterpret_cast<TfLiteConvParams *>(node->builtin_data);
    *plan = PlanConvTiled(tflite::ConvParamsQuantized(builtin, *data), PrepareShape(input),
                          PrepareShape(filter), PrepareShape(output));
    data->tile_plan = plan;
  }
#endif  // CORALNPU_CONV_TILING

  micro_context->DeallocateTempTfLiteTensor(input);
  micro_context->DeallocateTempTfLiteTensor(filter);
  micro_context->DeallocateTempTfLiteTensor(output);

  return kTfLiteOk;
}

TFLMRegistration Register_CONV_2D() {
  auto registration    = tflite::Register_CONV_2D();
  registration.init    = ConvInit;
  registration.prepare = ConvPrepare;
  registration.invoke  = ConvEval;
  return registration;
}

}  // namespace coralnpu_v2::opt::litert_micro
