// GemmBlock results from int32 tile rows into vector registers
#ifndef SW_OPT_VME_TILE_ROWS_H_
#define SW_OPT_VME_TILE_ROWS_H_

#include <riscv_vector.h>

#include <cstdint>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/zvt.h"

namespace coralnpu_v2::opt::vme {

// 32 values from the tile rows selected by left and right
// One m8 result, joining two m4 groups would cost copies and spills
inline vint32m8_t ReadWideRow(uint32_t selector_left, uint32_t selector_right) {
  register vint32m8_t v8 asm("v8");
  zvt::Configure(zvt::kMtypeInt32, zvt::kVtypeE32M4);  // compiler vsetvli fails kernel tests
  asm volatile(
      ".insn r 0x57, 6, 0x21, x8, %[left], x31\n"    // vtmv.v.t  v8, %[left]
      ".insn r 0x57, 6, 0x21, x12, %[right], x31\n"  // vtmv.v.t  v12, %[right]
      : "=vr"(v8)
      : [left] "r"(selector_left), [right] "r"(selector_right)
      : "vl", "vtype");  // keeps compiler vsetvli for later RVV code after reads
  return v8;
}

// Selector of block row r at columns [c0, c0 + 16), next rows of its tile follow
inline uint32_t BlockRowSelector(Layout layout, int r, int c0) {
  return zvt::RowSelector(zvt::Tile(r / 16, c0 / 16, LayoutCols(layout) / 16), r % 16);
}

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_TILE_ROWS_H_
