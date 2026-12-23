// GemmBlock results from int32 tile rows into vector registers
#ifndef SW_OPT_VME_TILE_ROWS_H_
#define SW_OPT_VME_TILE_ROWS_H_

#include <riscv_vector.h>

#include <cstdint>

#include "sw/opt/vme/gemm.h"
#include "sw/opt/vme/zvt.h"

namespace coralnpu_v2::opt::vme {

// Move tile rows selected by RowSelector to v8, v12
inline void ReadRows(uint32_t selector_a, uint32_t selector_b, vint32m4_t &a, vint32m4_t &b) {
  register vint32m4_t v8 asm("v8");
  register vint32m4_t v12 asm("v12");
  zvt::Configure(zvt::kMtypeInt32, zvt::kVtypeE32M4);  // compiler vsetvli fails kernel tests
  asm volatile(
      ".insn r 0x57, 6, 0x21, x8, %[a], x31\n"   // vtmv.v.t  v8, %[a]
      ".insn r 0x57, 6, 0x21, x12, %[b], x31\n"  // vtmv.v.t  v12, %[b]
      : "=vr"(v8), "=vr"(v12)
      : [a] "r"(selector_a), [b] "r"(selector_b)
      : "vl", "vtype");  // keeps compiler vsetvli for later RVV code after reads
  a = v8;
  b = v12;
}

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

// Rows a and a + distance read together
// Wide blocks have no rows 16 apart, so neighbouring rows pair
struct RowPairs {
  int distance;
  int step;
};
constexpr RowPairs PairsOf(Layout layout) {
  return layout == Layout::kWide ? RowPairs{1, 2} : RowPairs{16, 1};
}

// Selector of block row r at columns [c0, c0 + 16), next rows of its tile follow
inline uint32_t BlockRowSelector(Layout layout, int r, int c0) {
  return zvt::RowSelector(zvt::Tile(r / 16, c0 / 16, LayoutCols(layout) / 16), r % 16);
}

// Block rows a and b at columns [c0, c0 + 16)
inline void ReadBlockRows(Layout layout, int c0, int a, int b, vint32m4_t &row_a,
                          vint32m4_t &row_b) {
  ReadRows(BlockRowSelector(layout, a, c0), BlockRowSelector(layout, b, c0), row_a, row_b);
}

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_TILE_ROWS_H_
