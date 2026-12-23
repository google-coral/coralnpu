#include "sw/opt/vme/gemm.h"

#include <riscv_vector.h>

#include <algorithm>
#include <cstring>

#include "sw/opt/vme/tile_rows.h"
#include "sw/opt/vme/zvt.h"

namespace coralnpu_v2::opt::vme {

namespace {

#define CLOBBER_ALL_VREGS                                                                        \
  "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13", "v14", \
      "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26", "v27", \
      "v28", "v29", "v30", "v31"

// Rows [first, last) of weights into blocks of kBlockCols rows, padded with zero rows and depth
void CopyRows(const int8_t *weights, int first, int last, int depth, int padded_depth,
              int8_t *dst) {
  for (int n = first; n < first + PaddedCols(last - first); ++n, dst += padded_depth) {
    memset(dst, 0, padded_depth);  // some duplicate zeroing, needs benchmarking
    if (n < last) {
      memcpy(dst, weights + n * depth, depth);
    }
  }
}

// GEMM - Strided segment load vlsseg8e8.v puts byte k of each 8-byte row segment in register v + k
// Operand group v holds even k, v + 1 odd k
// Missing 16-row groups are neither loaded nor multiplied

// Packed rhs groups are already split by k, so 8 whole registers load the same operand
// .if picks the load when assembling, packed is a constant asm operand
// clang-format off
#define LOAD_OPERAND(v, rows, stride, packed)            \
  ".if %[" packed "]\n"                                  \
  "vl8re8.v " v ", (%[" rows "])\n"                      \
  ".else\n"                                              \
  "vlsseg8e8.v " v ", (%[" rows "]), %[" stride "]\n"    \
  ".endif\n"
// clang-format on

// Bytes from one step of a 16-row rhs group to the next
template <bool kPacked>
constexpr int kRhsStep = kPacked ? 16 * kDepthAlign : kDepthAlign;

// Blocks of more than 16 rows, GemmBlock runs the rest as kWide. lhs by value, the asm memory
// clobbers would otherwise reload its fields every step
template <bool kPacked>
void GemmGrid(Lhs lhs, const int8_t *rhs, int rhs_stride, int cols) {
  using zvt::Tile;
  using zvt::Vtmms;
  // tm stays 16, a partial last row group is not narrowed
  zvt::Configure(zvt::MtypeInt8(16), zvt::kVtypeE8Altfmt);
  zvt::ZeroTiles();
  const int8_t *rhs_hi = rhs + 16 * rhs_stride;
  for (int run = 0; run < lhs.runs; ++run) {
    const int8_t *lo = lhs.groups[0] + run * lhs.pitch;
    const int8_t *hi = lhs.groups[1] + run * lhs.pitch;
    // rhs is contiguous from PrepareRhs so just increment
    for (int step = 0; step < lhs.run_steps; ++step) {
      asm volatile(
          // Each load just before its first matmul, so loads overlap the matmuls
          "vlsseg8e8.v v0, (%[a0]), %[as]\n"   // lhs rows 0-15 in v0-v7
          LOAD_OPERAND("v16", "b0", "bs", "packed")  // rhs cols 0-15 in v16-v23
          ".word %[e00]\n"
          "vlsseg8e8.v v8, (%[a1]), %[as]\n"  // lhs rows 16-31 in v8-v15
          ".word %[e10]\n"
          "beqz %[load_b1], .Lno_b1_%=\n"  // rhs cols 16-31 in v24-v31 if present
          LOAD_OPERAND("v24", "b1", "bs", "packed")
          ".word %[e01]\n .word %[e11]\n"
          ".Lno_b1_%=:\n"
          ".word %[o00]\n .word %[o10]\n"
          "beqz %[load_b1], .Lend_%=\n"
          ".word %[o01]\n .word %[o11]\n"
          ".Lend_%=:\n"
          :
          : [a0] "r"(lo), [a1] "r"(hi), [b0] "r"(rhs), [b1] "r"(rhs_hi), [as] "r"(lhs.stride),
            [bs] "r"(rhs_stride), [load_b1] "r"(cols > 16), [packed] "i"(int{kPacked}),
            // even (e) and odd (o) k into tile row, col
            [e00] "i"(Vtmms(Tile(0, 0), 0, 16)), [e01] "i"(Vtmms(Tile(0, 1), 0, 24)),
            [e10] "i"(Vtmms(Tile(1, 0), 8, 16)), [e11] "i"(Vtmms(Tile(1, 1), 8, 24)),
            [o00] "i"(Vtmms(Tile(0, 0), 1, 17)), [o01] "i"(Vtmms(Tile(0, 1), 1, 25)),
            [o10] "i"(Vtmms(Tile(1, 0), 9, 17)), [o11] "i"(Vtmms(Tile(1, 1), 9, 25))
          : CLOBBER_ALL_VREGS, "memory");
      lo += kDepthAlign;
      hi += kDepthAlign;
      rhs += kRhsStep<kPacked>;
      rhs_hi += kRhsStep<kPacked>;
    }
  }
}

// Multiply one shared operand (kWide lhs, kTall rhs) with four streamed 16-row operands
// streamed i accumulates into tile 4 * i
template <Layout kLayout, bool kPacked>
void GemmStrip(const int8_t *shared, int shared_stride, int shared_skip, int shared_rows,
               const int8_t *const (&streamed)[4], int streamed_stride, int streamed_skip,
               int num_streamed, int run_steps, int runs) {
  static_assert(kLayout != Layout::kGrid);
  constexpr auto mm = [](int i, uint32_t streamed_reg, uint32_t shared_reg) {
    // kTall streams lhs (A operand) past shared rhs (B operand)
    return kLayout == Layout::kTall ? zvt::Vtmms(4 * i, streamed_reg, shared_reg)
                                    : zvt::Vtmms(4 * i, shared_reg, streamed_reg);
  };
  // Only rhs can be packed
  constexpr bool kPackedShared   = kPacked && kLayout == Layout::kTall;
  constexpr bool kPackedStreamed = kPacked && kLayout == Layout::kWide;

  const int8_t *st0 = streamed[0];
  const int8_t *st1 = streamed[1];
  const int8_t *st2 = streamed[2];
  const int8_t *st3 = streamed[3];
  // tm = lhs rows for kWide, a fixed 16 costs a single row 4 cycles per matmul instead of 1
  // kTall passes 16, its lhs comes in 16-row groups
  zvt::Configure(zvt::MtypeInt8(shared_rows), zvt::kVtypeE8Altfmt);
  zvt::ZeroTiles();
  for (int run = 0; run < runs; ++run) {
    for (int step = 0; step < run_steps; ++step) {
      // msettn sets vl to load only shared_rows, vsetvl would clear mtype
      asm volatile(
          ".insn r 0x57, 7, 0x44, x0, %[sr], x0\n"   // msettn x0, %[sr]
          LOAD_OPERAND("v0", "s", "ss", "packed_s")  // shared operand in v0-v7
          ".insn r 0x57, 7, 0x44, x0, %[tn], x0\n"   // msettn x0, %[tn]
          // Load streamed operand just before matmul
          LOAD_OPERAND("v8", "st0", "sts", "packed_st")  // streamed 0 in v8-v15
          ".word %[e0]\n"
          "beqz %[load_st1], .Lhalf_%=\n"                 // early exit to next half
          LOAD_OPERAND("v16", "st1", "sts", "packed_st")  // streamed 1 in v16-v23
          ".word %[e1]\n"
          "beqz %[load_st2], .Lhalf_%=\n"  // no streamed 2 or 3
          LOAD_OPERAND("v24", "st2", "sts", "packed_st")  // streamed 2 in v24-v31
          ".word %[e2]\n"
          ".Lhalf_%=:\n"  // odd k half, present groups still need their odd k matmuls
          ".word %[o0]\n"
          "beqz %[load_st3], .Lno_st3_%=\n"  // streamed 3 reuses v8-v15, e0 and o0 issued
          LOAD_OPERAND("v8", "st3", "sts", "packed_st")
          ".word %[e3]\n"
          ".Lno_st3_%=:\n"
          "beqz %[load_st1], .Lend_%=\n"
          ".word %[o1]\n"
          "beqz %[load_st2], .Lend_%=\n"
          ".word %[o2]\n"
          "beqz %[load_st3], .Lend_%=\n"
          ".word %[o3]\n"
          ".Lend_%=:\n"
          :
          : [s] "r"(shared), [st0] "r"(st0), [st1] "r"(st1), [st2] "r"(st2), [st3] "r"(st3),
            [sr] "r"(shared_rows), [tn] "r"(16), [ss] "r"(shared_stride),
            [sts] "r"(streamed_stride), [load_st1] "r"(num_streamed > 1),
            [load_st2] "r"(num_streamed > 2), [load_st3] "r"(num_streamed > 3),
            [packed_s] "i"(int{kPackedShared}), [packed_st] "i"(int{kPackedStreamed}),
            // even (e) and odd (o) k of streamed i
            [e0] "i"(mm(0, 8, 0)), [o0] "i"(mm(0, 9, 1)), [e1] "i"(mm(1, 16, 0)),
            [o1] "i"(mm(1, 17, 1)), [e2] "i"(mm(2, 24, 0)), [o2] "i"(mm(2, 25, 1)),
            [e3] "i"(mm(3, 8, 0)), [o3] "i"(mm(3, 9, 1))
          : CLOBBER_ALL_VREGS, "memory");
      shared += kRhsStep<kPackedShared>;
      st0 += kRhsStep<kPackedStreamed>;
      st1 += kRhsStep<kPackedStreamed>;
      st2 += kRhsStep<kPackedStreamed>;
      st3 += kRhsStep<kPackedStreamed>;
    }
    shared += shared_skip;
    st0 += streamed_skip;
    st1 += streamed_skip;
    st2 += streamed_skip;
    st3 += streamed_skip;
  }
}

template <bool kPacked>
void RunBlock(Layout layout, const Lhs &lhs, int rows, const Rhs &rhs, int n0, int cols) {
  const int run_skip = lhs.pitch - lhs.run_steps * kDepthAlign;
  switch (layout) {
    case Layout::kGrid:
      GemmGrid<kPacked>(lhs, rhs.Block(n0), rhs.stride, cols);
      return;
    case Layout::kWide: {
      // 64 columns span two blocks, which may lie in different buffers
      const int8_t *block0 = rhs.Block(n0);
      const int8_t *block1 = cols > kBlockCols ? rhs.Block(n0 + kBlockCols) : block0;
      GemmStrip<Layout::kWide, kPacked>(
          lhs.groups[0], lhs.stride, run_skip, rows,
          {block0, block0 + 16 * rhs.stride, block1, block1 + 16 * rhs.stride}, rhs.stride, 0,
          (cols + 15) / 16, lhs.run_steps, lhs.runs);
      return;
    }
    case Layout::kTall:
      GemmStrip<Layout::kTall, kPacked>(rhs.Block(n0), rhs.stride, 0, 16, lhs.groups, lhs.stride,
                                        run_skip, (rows + 15) / 16, lhs.run_steps, lhs.runs);
      return;
  }
}

}  // namespace

size_t RhsCopyBytes(int cols, int depth) {
  const int copied = depth != PaddedDepth(depth) ? cols : cols % kBlockCols;
  return static_cast<size_t>(PaddedCols(copied)) * PaddedDepth(depth);
}

Rhs PrepareRhs(const int8_t *weights, int cols, int depth, int8_t *copy) {
  const int padded_depth = PaddedDepth(depth);
  const int full_cols    = cols / kBlockCols * kBlockCols;
  if (depth != padded_depth) {
    // copying full matrix per Rhs contract, could optimize by copying tail only
    CopyRows(weights, 0, cols, depth, padded_depth, copy);
    return {copy, copy + full_cols * padded_depth, padded_depth, full_cols};
  }
  CopyRows(weights, full_cols, cols, depth, depth, copy);
  return {weights, copy, depth, full_cols};
}

void GemmBlock(Layout layout, const Lhs &lhs, int rows, const Rhs &rhs, int n0, int cols) {
  if (layout == Layout::kGrid && rows <= 16) {
    layout = Layout::kWide;  // same tiles 0 and 4, so Requantize is unchanged
  }
  if (rhs.packed) {
    RunBlock<true>(layout, lhs, rows, rhs, n0, cols);
  } else {
    RunBlock<false>(layout, lhs, rows, rhs, n0, cols);
  }
}

void StoreBlock(Layout layout, int rows, int cols, int32_t *out, int out_stride) {
  const RowPairs pairs = PairsOf(layout);
  for (int c0 = 0; c0 < cols; c0 += 16) {
    const size_t vl = __riscv_vsetvl_e32m4(std::min(16, cols - c0));
    for (int base = 0; base < rows; base += 32) {
      for (int a = base; a < std::min(rows, base + 16); a += pairs.step) {
        const int b = a + pairs.distance;
        vint32m4_t row_a, row_b;
        ReadBlockRows(layout, c0, a, b, row_a, row_b);
        __riscv_vse32_v_i32m4(out + a * out_stride + c0, row_a, vl);
        __riscv_vse32_v_i32m4(out + b * out_stride + c0, row_b, b < rows ? vl : 0);
      }
    }
  }
}

}  // namespace coralnpu_v2::opt::vme
