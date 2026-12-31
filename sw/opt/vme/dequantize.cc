#include <riscv_vector.h>

#include <algorithm>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/tile_rows.h"

namespace coralnpu_v2::opt::vme {

// out = row * scale * row_scale + bias, 32 columns at a time
void Dequantize(Layout layout, int rows, int cols, const float *row_scales,
                const FloatChannelParams &params, int first_channel, float *out, int out_stride) {
  for (int c0 = 0; c0 < cols; c0 += 32) {
    const size_t vl          = __riscv_vsetvl_e32m8(std::min(32, cols - c0));
    const int channel        = first_channel + c0;
    const vfloat32m8_t scale = __riscv_vle32_v_f32m8(params.scale + channel, vl);
    const vfloat32m8_t bias  = params.bias != nullptr
                                   ? __riscv_vle32_v_f32m8(params.bias + channel, vl)
                                   : __riscv_vfmv_v_f_f32m8(0, vl);
    // Without columns past 16, right is not used but must come from an existing tile
    const int right_c0 = vl > 16 ? c0 + 16 : c0;
    float row_scale    = row_scales[0];
    for (int r = 0; r < rows; ++r) {
      const vfloat32m8_t row = __riscv_vfcvt_f(
          ReadWideRow(BlockRowSelector(layout, r, c0), BlockRowSelector(layout, r, right_c0)), vl);
      const vfloat32m8_t scales = __riscv_vfmul(scale, row_scale, vl);
      // Scalar loads wait for the vector stores before them, so the next one before this store
      if (r + 1 < rows)
        row_scale = row_scales[r + 1];
      __riscv_vse32(out + r * out_stride + c0, __riscv_vfmadd(row, scales, bias, vl), vl);
    }
  }
}

}  // namespace coralnpu_v2::opt::vme
