#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/tile_rows.h"

namespace coralnpu_v2::opt::vme {

namespace {

// out = row * scale * row_scale + bias, vl values
inline void DequantizeRow(vint32m4_t row, vfloat32m4_t scale, float row_scale, vfloat32m4_t bias,
                          size_t vl, float *out) {
  const vfloat32m4_t row_float = __riscv_vfcvt_f_x_v_f32m4(row, vl);
  __riscv_vse32_v_f32m4(
      out,
      __riscv_vfmadd_vv_f32m4(row_float, __riscv_vfmul_vf_f32m4(scale, row_scale, vl), bias, vl),
      vl);
}

}  // namespace

void Dequantize(Layout layout, int rows, int cols, const float *row_scales,
                const FloatChannelParams &params, int first_channel, float *out, int out_stride) {
  const RowPairs pairs = PairsOf(layout);
  for (int c0 = 0; c0 < cols; c0 += 16) {
    const int c              = first_channel + c0;
    const size_t vl          = __riscv_vsetvl_e32m4(std::min(16, cols - c0));
    const vfloat32m4_t scale = __riscv_vle32_v_f32m4(params.scale + c, vl);
    const vfloat32m4_t bias  = params.bias != nullptr ? __riscv_vle32_v_f32m4(params.bias + c, vl)
                                                      : __riscv_vfmv_v_f_f32m4(0, vl);
    for (int base = 0; base < rows; base += 32) {
      for (int a = base; a < std::min(rows, base + 16); a += pairs.step) {
        const int b         = a + pairs.distance;
        const bool stored_b = b < rows;
        vint32m4_t row_a, row_b;
        ReadBlockRows(layout, c0, a, b, row_a, row_b);
        DequantizeRow(row_a, scale, row_scales[a], bias, vl, out + a * out_stride + c0);
        // row_scales ends at rows
        DequantizeRow(row_b, scale, stored_b ? row_scales[b] : 0.0f, bias, stored_b ? vl : 0,
                      out + b * out_stride + c0);
      }
    }
  }
}

}  // namespace coralnpu_v2::opt::vme
