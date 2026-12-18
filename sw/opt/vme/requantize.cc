#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/tile_rows.h"

namespace coralnpu_v2::opt::vme {

namespace {

// RVV implementation of MultiplyByQuantizedMultiplier
// left and right are the per-channel shifts split by sign, round_down = -1 if shifting right
// Only max_shift > 0 needs left, only max_shift >= 0 needs round_down
// lo/hi are interleaved rows processed together
inline void RequantizeRowsToInt16(vint32m4_t lo, vint32m4_t hi, vint32m4_t bias,
                                  vint32m4_t multiplier, vuint32m4_t left, vuint16m2_t right,
                                  vint32m4_t round_down, int32_t max_shift, size_t vl,
                                  vint16m2_t &lo16, vint16m2_t &hi16) {
  lo = __riscv_vadd_vv_i32m4(lo, bias, vl);
  hi = __riscv_vadd_vv_i32m4(hi, bias, vl);
  if (max_shift > 0) {  // branch is faster than always shifting
    lo = __riscv_vsll_vv_i32m4(lo, left, vl);
    hi = __riscv_vsll_vv_i32m4(hi, left, vl);
  }
  lo = __riscv_vsmul_vv_i32m4(lo, multiplier, __RISCV_VXRM_RNU, vl);
  hi = __riscv_vsmul_vv_i32m4(hi, multiplier, __RISCV_VXRM_RNU, vl);

  // vnclip rounds up, TFLM RoundingDivideByPOT rounds away from zero, so -1 for negative values
  // No overflow: vsmul never returns INT32_MIN for a non-negative multiplier
  // Can be removed for performance if exact behavior is not required
  vint32m4_t lo_sign = __riscv_vsra_vx_i32m4(lo, 31, vl);
  vint32m4_t hi_sign = __riscv_vsra_vx_i32m4(hi, 31, vl);
  if (max_shift >= 0) {  // do not round_down non-right shifted values
    lo_sign = __riscv_vand_vv_i32m4(lo_sign, round_down, vl);
    hi_sign = __riscv_vand_vv_i32m4(hi_sign, round_down, vl);
  }
  lo = __riscv_vadd_vv_i32m4(lo, lo_sign, vl);
  hi = __riscv_vadd_vv_i32m4(hi, hi_sign, vl);

  lo16 = __riscv_vnclip_wv_i16m2(lo, right, __RISCV_VXRM_RNU, vl);
  hi16 = __riscv_vnclip_wv_i16m2(hi, right, __RISCV_VXRM_RNU, vl);
}

// Saturated add offset, clamp, narrow to int8, and store (for hi, only hi_vl values)
inline void StoreRowsAsInt8(vint16m2_t lo, vint16m2_t hi, int16_t offset, int16_t activation_min,
                            int16_t activation_max, size_t vl, int8_t *out_lo, int8_t *out_hi,
                            size_t hi_vl) {
  lo = __riscv_vsadd_vx_i16m2(lo, offset, vl);
  hi = __riscv_vsadd_vx_i16m2(hi, offset, vl);
  lo = __riscv_vmax_vx_i16m2(lo, activation_min, vl);
  hi = __riscv_vmax_vx_i16m2(hi, activation_min, vl);
  lo = __riscv_vmin_vx_i16m2(lo, activation_max, vl);
  hi = __riscv_vmin_vx_i16m2(hi, activation_max, vl);
  __riscv_vse8_v_i8m1(out_lo, __riscv_vncvt_x_x_w_i8m1(lo, vl), vl);
  __riscv_vse8_v_i8m1(out_hi, __riscv_vncvt_x_x_w_i8m1(hi, vl), hi_vl);
}

}  // namespace

void Requantize(Layout layout, int rows, int cols, const ChannelParams &params, int first_channel,
                const OutputStage &stage, int8_t *out, int out_stride) {
  const RowPairs pairs         = PairsOf(layout);
  const int16_t offset         = stage.offset;
  const int16_t activation_min = stage.activation_min;
  const int16_t activation_max = stage.activation_max;
  for (int c0 = 0; c0 < cols; c0 += 16) {
    const int c = first_channel + c0;
    // clamp AVL at 16 <= VLMAX for exact vl
    const size_t vl             = __riscv_vsetvl_e32m4(std::min(16, cols - c0));
    const vint32m4_t bias       = __riscv_vle32_v_i32m4(params.bias + c, vl);
    const vint32m4_t multiplier = __riscv_vle32_v_i32m4(params.multiplier + c, vl);
    const vint32m4_t shift      = __riscv_vle32_v_i32m4(params.shift + c, vl);
    const vuint32m4_t left =
        __riscv_vreinterpret_v_i32m4_u32m4(__riscv_vmax_vx_i32m4(shift, 0, vl));
    const vuint16m2_t right     = __riscv_vreinterpret_v_i16m2_u16m2(__riscv_vncvt_x_x_w_i16m2(
        __riscv_vmax_vx_i32m4(__riscv_vneg_v_i32m4(shift, vl), 0, vl), vl));
    const vint32m4_t round_down = __riscv_vsra_vx_i32m4(shift, 31, vl);
    const int32_t max_shift     = __riscv_vmv_x_s_i32m1_i32(
        __riscv_vredmax_vs_i32m4_i32m1(shift, __riscv_vlmul_trunc_v_i32m4_i32m1(shift), vl));
    for (int base = 0; base < rows; base += 32) {
      for (int a = base; a < std::min(rows, base + 16); a += pairs.step) {
        const int b = a + pairs.distance;
        vint32m4_t lo, hi;
        vint16m2_t lo16, hi16;
        ReadBlockRows(layout, c0, a, b, lo, hi);
        RequantizeRowsToInt16(lo, hi, bias, multiplier, left, right, round_down, max_shift, vl,
                              lo16, hi16);
        // hi is masked automatically
        StoreRowsAsInt8(lo16, hi16, offset, activation_min, activation_max, vl,
                        out + a * out_stride + c0, out + b * out_stride + c0, b < rows ? vl : 0);
      }
    }
  }
}

}  // namespace coralnpu_v2::opt::vme
