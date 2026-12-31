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

// Rows a and a + distance read together
// Wide blocks have no rows 16 apart, so neighbouring rows pair
struct RowPairs {
  int distance;
  int step;
};
constexpr RowPairs PairsOf(Layout layout) {
  return layout == Layout::kWide ? RowPairs{1, 2} : RowPairs{16, 1};
}

// Block rows a and b at columns [c0, c0 + 16)
inline void ReadBlockRows(Layout layout, int c0, int a, int b, vint32m4_t &row_a,
                          vint32m4_t &row_b) {
  const int col_groups    = LayoutCols(layout) / 16;
  const auto row_selector = [&](int r) {
    return zvt::RowSelector(zvt::Tile(r / 16, c0 / 16, col_groups), r % 16);
  };
  ReadRows(row_selector(a), row_selector(b), row_a, row_b);
}

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_TILE_ROWS_H_
