#include "sw/opt/vme/gemm.h"

#include <algorithm>
#include <cstdint>

#include "sw/opt/vme/test/test_util.h"

namespace vme = coralnpu_v2::opt::vme;

namespace {

constexpr int kMaxDepth = 1024;
constexpr int kMaxCols  = 96;
constexpr int kMaxRows  = 64;
// Every layout's block holds 1024 values
constexpr int kBlockSize = vme::kBlockRows * vme::kBlockCols;

constexpr vme::Layout kLayouts[] = {vme::Layout::kGrid, vme::Layout::kWide, vme::Layout::kTall};

alignas(16) int8_t lhs[kMaxRows * (kMaxDepth + 64)];
alignas(16) int8_t rhs[kMaxCols * kMaxDepth];
alignas(16) int8_t rhs_copy[vme::PaddedCols(kMaxCols) * vme::PaddedDepth(kMaxDepth)];
alignas(16) int32_t acc[kBlockSize];

// out[LayoutRows][LayoutCols] is expected(r, c) for r < rows and c < cols, untouched elsewhere
// First mismatches go to log_mismatch(r, c, actual, expected)
template <typename T, typename Expected, typename LogMismatch>
int CheckBlock(vme::Layout layout, int rows, int cols, const T *out, T untouched, Expected expected,
               LogMismatch log_mismatch) {
  const int block_cols = vme::LayoutCols(layout);
  int failures         = 0;
  for (int r = 0; r < vme::LayoutRows(layout); ++r) {
    for (int c = 0; c < block_cols; ++c) {
      const T want   = r < rows && c < cols ? expected(r, c) : untouched;
      const T actual = out[r * block_cols + c];
      if (actual != want && failures++ < 4) {
        log_mismatch(r, c, actual, want);
      }
    }
  }
  return failures != 0;
}

// Values from {-128, 127} with extremes, otherwise uniform
int8_t Value(Rng &rng, bool extremes) {
  return extremes ? (rng.Next() & 1 ? 127 : -128) : rng.Int8();
}

// rhs[cols][depth] into packed groups, see PackedRhs
vme::Rhs PackRhs(int cols, int depth) {
  std::fill_n(rhs_copy, vme::PaddedCols(cols) * depth, 0);
  for (int c = 0; c < cols; ++c) {
    for (int k = 0; k < depth; ++k) {
      rhs_copy[c / 16 * 16 * depth + 16 * k + c % 16] = rhs[c * depth + k];
    }
  }
  return vme::PackedRhs(rhs_copy, cols, depth);
}

// lhs rows lhs_stride apart with depth split into `runs` runs of depth / runs bytes, 8 garbage
// bytes apart
int TestGemm(Rng &rng, vme::Layout layout, int depth, int lhs_stride, int cols, int rows,
             bool extremes = false, int runs = 1, bool packed = false) {
  for (int i = 0; i < kMaxRows * lhs_stride; ++i) {
    lhs[i] = Value(rng, extremes);
  }
  for (int i = 0; i < cols * depth; ++i) {
    rhs[i] = Value(rng, extremes);
  }
  const int run        = depth / runs;
  const int pitch      = runs > 1 ? run + 8 : 0;
  const int block_cols = vme::LayoutCols(layout);
  vme::Lhs block =
      vme::ContiguousLhs(lhs, rows, lhs_stride, vme::PaddedDepth(run) / vme::kDepthAlign);
  block.runs  = runs;
  block.pitch = pitch;
  const vme::Rhs weights =
      packed ? PackRhs(cols, depth) : vme::PrepareRhs(rhs, cols, depth, rhs_copy);
  int failures                 = 0;
  constexpr int32_t kUntouched = 0x5a5a5a5a;
  for (int n0 = 0; n0 < cols; n0 += block_cols) {
    const int stored_cols = std::min(block_cols, cols - n0);
    std::fill_n(acc, kBlockSize, kUntouched);
    vme::GemmBlock(layout, block, rows, weights, n0, stored_cols);
    vme::StoreBlock(layout, rows, stored_cols, acc, block_cols);
    const auto expected = [&](int r, int c) {
      int32_t sum = 0;
      for (int k = 0; k < depth; ++k) {
        sum += lhs[r * lhs_stride + k / run * pitch + k % run] * rhs[(n0 + c) * depth + k];
      }
      return sum;
    };
    const auto log_mismatch = [&](int r, int c, int32_t actual, int32_t want) {
      Log("gemm layout %d depth %d stride %d cols %d rows %d runs %d packed %d: [%d][%d] = %ld, "
          "expected %ld\n",
          static_cast<int>(layout), depth, lhs_stride, cols, rows, runs, packed, r, n0 + c,
          static_cast<long>(actual), static_cast<long>(want));
    };
    failures += CheckBlock(layout, rows, stored_cols, acc, kUntouched, expected, log_mismatch);
  }
  return failures != 0;
}

}  // namespace

int main() {
  Rng rng(1);
  int failures = 0;
  for (const vme::Layout layout : kLayouts) {
    const int rows = vme::LayoutRows(layout);
    for (const int depth : {1, 7, 8, 9, 27, 64, 144, 1000}) {
      for (const int cols : {1, 16, 32, 33, 96}) {
        failures += TestGemm(rng, layout, depth, vme::PaddedDepth(depth), cols, rows);
      }
    }
    failures += TestGemm(rng, layout, 576, 576 + 8, 64, rows);
    failures += TestGemm(rng, layout, 1024, 1024, 32, rows, true);
    failures += TestGemm(rng, layout, 1024, 1024, 96, 1, true);
    for (const int cols : {7, 16, 17, 48, 60}) {
      for (const int partial_rows : {1, 2, 3, 7, 16, 17, 40}) {
        if (partial_rows <= rows) {
          failures += TestGemm(rng, layout, 64, 64, cols, partial_rows);
        }
      }
      failures += TestGemm(rng, layout, 144, 3 * (48 + 8), cols, rows, false, 3);
      failures += TestGemm(rng, layout, 144, 3 * (48 + 8), cols, 16, false, 3);
    }
    // Packed weights, every group count and a partial last group
    for (const int cols : {1, 16, 17, 48, 60, 96}) {
      for (const int partial_rows : {1, 16, 17, 40, 64}) {
        if (partial_rows <= rows) {
          failures += TestGemm(rng, layout, 64, 64, cols, partial_rows, false, 1, true);
        }
      }
      failures += TestGemm(rng, layout, 144, 3 * (48 + 8), cols, rows, false, 3, true);
    }
    failures += TestGemm(rng, layout, 8, 8, 96, rows, false, 1, true);
    failures += TestGemm(rng, layout, 1024, 1024, 96, rows, true, 1, true);
  }
  Log("gemm_test: %d failing cases\n", failures);
  return failures;
}
