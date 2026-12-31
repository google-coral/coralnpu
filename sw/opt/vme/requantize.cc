#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/tile_rows.h"

namespace coralnpu_v2::opt::vme {

namespace {

// All but kAny need all shifts negative and the full int8 output range
enum class Path {
  kAny,
  kRightShift,
  // Output zero point -128, negative values saturate and their rounding does not matter
  kRightShiftNonNegative,
};

// TFLM's MultiplyByQuantizedMultiplier, add offset, clamp
// Vectors hold 32 columns of one row, or up to 16 columns of two rows if there are no more, as
// half-filled vectors would wait for their own results
template <Path kPath>
void RequantizeBlock(Layout layout, int rows, int cols, const ChannelParams &params,
                     int first_channel, const OutputStage &stage, int8_t *out, int out_stride) {
  const int32_t offset         = stage.offset;
  const int32_t activation_min = stage.activation_min;
  const int32_t activation_max = stage.activation_max;
  const size_t vl              = 32;
  for (int c0 = 0; c0 < cols; c0 += 32) {
    const int left      = std::min(32, cols - c0);
    const bool two_rows = left <= 16;
    const auto load     = [&](const int32_t *values) {
      const vint32m8_t row = __riscv_vle32_v_i32m8(values + first_channel + c0, left);
      return two_rows ? __riscv_vset(row, 1, __riscv_vget_i32m4(row, 0)) : row;
    };
    const auto load_scale = [&](const int32_t *values) {
      return params.per_channel ? load(values) : __riscv_vmv_v_x_i32m8(*values, vl);
    };
    const vint32m8_t shift  = load_scale(params.shift);
    const vuint16m4_t right = __riscv_vreinterpret_u16m4(
        __riscv_vncvt_x(__riscv_vmax(__riscv_vneg(shift, vl), 0, vl), vl));
    const vint32m8_t multiplier = load_scale(params.multiplier);
    const vint32m8_t bias       = load(params.bias);
    const vint32m8_t minus_bias = __riscv_vneg(bias, vl);
    // Left shifts as factors, (row + bias) << left = row * factor + (bias << left)
    const vuint32m8_t left_shift  = __riscv_vreinterpret_u32m8(__riscv_vmax(shift, 0, vl));
    const vint32m8_t factor       = __riscv_vsll(__riscv_vmv_v_x_i32m8(1, vl), left_shift, vl);
    const vint32m8_t shifted_bias = __riscv_vsll(bias, left_shift, vl);
    const vbool4_t rounds         = __riscv_vmslt(shift, 0, vl);  // only right shifts round
    for (int r = 0; r < rows; r += two_rows ? 2 : 1) {
      const int next = std::min(r + 1, rows - 1);  // stores an odd last row twice
      const uint32_t half =
          two_rows ? BlockRowSelector(layout, next, c0) : BlockRowSelector(layout, r, c0 + 16);
      vint32m8_t row = ReadWideRow(BlockRowSelector(layout, r, c0), half);
      // vnclip rounds ties up, TFLM's RoundingDivideByPOT away from zero, so -1 for negative values
      // vsmul keeps the sign, values it rounds to 0 stay 0
      vbool4_t negative;
      if constexpr (kPath == Path::kAny) {
        row      = __riscv_vmadd(row, factor, shifted_bias, vl);
        negative = __riscv_vmand(__riscv_vmslt(row, 0, vl), rounds, vl);
      } else {
        negative = __riscv_vmslt(row, minus_bias, vl);  // does not wait for the sum
        row      = __riscv_vsub(row, minus_bias, vl);
      }
      row = __riscv_vsmul(row, multiplier, __RISCV_VXRM_RNU, vl);
      if constexpr (kPath != Path::kRightShiftNonNegative) {
        row = __riscv_vsbc(row, 0, negative, vl);
      }
      vint16m4_t row16 = __riscv_vnclip(row, right, __RISCV_VXRM_RNU, vl);
      row16            = __riscv_vsadd(row16, offset, vl);
      vint8m2_t row8   = __riscv_vnclip(row16, 0, __RISCV_VXRM_RNU, vl);
      if constexpr (kPath == Path::kAny) {
        row8 = __riscv_vmin(__riscv_vmax(row8, activation_min, vl), activation_max, vl);
      }
      if (two_rows) {
        __riscv_vse8(out + r * out_stride + c0, __riscv_vget_i8m1(row8, 0), left);
        __riscv_vse8(out + next * out_stride + c0, __riscv_vget_i8m1(row8, 1), left);
      } else {
        __riscv_vse8(out + r * out_stride + c0, row8, left);
      }
    }
  }
}

}  // namespace

void Requantize(Layout layout, int rows, int cols, const ChannelParams &params, int first_channel,
                const OutputStage &stage, int8_t *out, int out_stride) {
  auto requantize = RequantizeBlock<Path::kAny>;
  if (params.right_shifts && stage.activation_min == INT8_MIN && stage.activation_max == INT8_MAX) {
    requantize = stage.offset == INT8_MIN ? RequantizeBlock<Path::kRightShiftNonNegative>
                                          : RequantizeBlock<Path::kRightShift>;
  }
  requantize(layout, rows, cols, params, first_channel, stage, out, out_stride);
}

}  // namespace coralnpu_v2::opt::vme
