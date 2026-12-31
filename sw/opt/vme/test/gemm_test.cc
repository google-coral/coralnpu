#include "sw/opt/vme/gemm.h"

#include <algorithm>
#include <cmath>
#include <cstdint>

#include "sw/opt/test/test_util.h"
#include "sw/opt/vme/zvt.h"
#include "tensorflow/lite/kernels/internal/common.h"

namespace vme = coralnpu_v2::opt::vme;
namespace zvt = coralnpu_v2::opt::vme::zvt;

namespace {

constexpr int kMaxDepth = 1024;
constexpr int kMaxCols  = 96;
constexpr int kMaxRows  = 64;
// Every layout's block holds 1024 values
constexpr int kBlockSize = vme::kBlockRows * vme::kBlockCols;

constexpr vme::Layout kLayouts[] = {vme::Layout::kGrid, vme::Layout::kWide, vme::Layout::kTall};

alignas(16) int8_t lhs[kMaxRows * (kMaxDepth + 64)];
alignas(16) int8_t rhs[kMaxCols * kMaxDepth];
alignas(16) int8_t rhs_copy[kMaxCols * kMaxDepth];
alignas(16) int32_t acc[kBlockSize];

// acc[LayoutRows][LayoutCols] into the tiles, one int32 tile row load (vtle32, funct3 7 under
// opcode 0x07) per 16 values
void LoadBlock(vme::Layout layout, const int32_t *acc) {
  zvt::Configure(zvt::MtypeInt8(16), zvt::kVtypeE8Altfmt);
  const int col_groups = vme::LayoutCols(layout) / 16;
  for (int r = 0; r < vme::LayoutRows(layout); ++r) {
    for (int g = 0; g < col_groups; ++g) {
      asm volatile(".insn r 0x07, 7, 0x29, x0, %0, %1"
                   :
                   : "r"(acc + r * vme::LayoutCols(layout) + 16 * g),
                     "r"(zvt::RowSelector(zvt::Tile(r / 16, g, col_groups), r % 16))
                   : "memory");
    }
  }
}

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

// rhs[cols][depth] into zero-padded groups, see vme::PackedRhs
vme::Rhs PackRhs(int cols, int depth) {
  const int padded_depth = vme::PaddedDepth(depth);
  std::fill_n(rhs_copy, (cols + 15) / 16 * 16 * padded_depth, 0);
  for (int c = 0; c < cols; ++c) {
    for (int k = 0; k < depth; ++k) {
      rhs_copy[c / 16 * 16 * padded_depth + 16 * k + c % 16] = rhs[c * depth + k];
    }
  }
  return vme::PackedRhs(rhs_copy, cols, padded_depth);
}

// Both weight layouts on lhs rows lhs_stride apart, with depth split into `runs` runs of depth /
// runs bytes, 8 garbage bytes apart
int TestGemm(Rng &rng, vme::Layout layout, int depth, int lhs_stride, int cols, int rows,
             bool extremes = false, int runs = 1) {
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
  block.runs                   = runs;
  block.pitch                  = pitch;
  int failures                 = 0;
  constexpr int32_t kUntouched = 0x5a5a5a5a;
  for (const bool packed : {false, true}) {
    const vme::Rhs weights =
        packed ? PackRhs(cols, depth) : vme::PrepareRhs(rhs, cols, depth, rhs_copy);
    for (int n0 = 0; n0 < cols; n0 += block_cols) {
      const int stored_cols = std::min(block_cols, cols - n0);
      std::fill_n(acc, kBlockSize, kUntouched);
      vme::GemmBlock(layout, block, rows, weights, n0, stored_cols);
      vme::StoreBlock(layout, rows, stored_cols, acc, block_cols);
      const auto expected = [&](int r, int c) {
        int32_t sum = 0;
        for (int i = 0; i < runs; ++i) {
          const int8_t *a = lhs + r * lhs_stride + i * pitch;
          const int8_t *b = rhs + (n0 + c) * depth + i * run;
          for (int k = 0; k < run; ++k) {
            sum += a[k] * b[k];
          }
        }
        return sum;
      };
      const auto log_mismatch = [&](int r, int c, int32_t actual, int32_t want) {
        Log("gemm packed %d layout %d depth %d stride %d cols %d rows %d runs %d: [%d][%d] = %ld, "
            "expected %ld\n",
            packed, static_cast<int>(layout), depth, lhs_stride, cols, rows, runs, r, n0 + c,
            static_cast<long>(actual), static_cast<long>(want));
      };
      failures += CheckBlock(layout, rows, stored_cols, acc, kUntouched, expected, log_mismatch);
    }
  }
  return failures != 0;
}

alignas(16) int32_t multipliers[kMaxCols];
alignas(16) int32_t shifts[kMaxCols];
alignas(16) int32_t biases[kMaxCols];
alignas(16) int8_t out[kBlockSize];

// Requantizes acc and compares against TFLM. Output past rows and cols must stay untouched
int CheckRequantize(vme::Layout layout, int rows, int cols, const vme::OutputStage &stage,
                    bool per_channel = true) {
  const int block_cols    = vme::LayoutCols(layout);
  const int scales        = per_channel ? cols : 1;
  const bool right_shifts = std::all_of(shifts, shifts + scales, [](int s) { return s < 0; });
  const vme::ChannelParams params = {biases, multipliers, shifts, right_shifts, per_channel};
  constexpr int8_t kUntouched     = 0x5a;
  std::fill_n(out, kBlockSize, kUntouched);
  LoadBlock(layout, acc);
  vme::Requantize(layout, rows, cols, params, 0, stage, out, block_cols);
  const auto expected = [&](int r, int c) {
    const int32_t scaled = tflite::MultiplyByQuantizedMultiplier(
        acc[r * block_cols + c] + biases[c], multipliers[c % scales], shifts[c % scales]);
    return static_cast<int8_t>(
        std::clamp(scaled + stage.offset, stage.activation_min, stage.activation_max));
  };
  const auto log_mismatch = [&](int r, int c, int8_t actual, int8_t want) {
    Log("requantize acc %ld bias %ld multiplier %ld shift %ld: %d, expected %d\n",
        static_cast<long>(acc[r * block_cols + c]), static_cast<long>(biases[c]),
        static_cast<long>(multipliers[c % scales]), static_cast<long>(shifts[c % scales]), actual,
        want);
  };
  return CheckBlock(layout, rows, cols, out, kUntouched, expected, log_mismatch);
}

// Random multipliers and shifts, plus a multiplier of exactly 0.5 and small values to hit the
// rounding ties of both rounding steps
int TestRequantize(Rng &rng, vme::Layout layout, int rows, int cols, int max_shift,
                   const vme::OutputStage &stage, bool per_channel) {
  for (int c = 0; c < cols; ++c) {
    switch (rng.Uniform(0, 3)) {
      case 0:
        multipliers[c] = 1 << 30;
        break;
      case 1:
        multipliers[c] = 0;
        break;
      default:
        multipliers[c] = (1 << 30) + static_cast<int32_t>(rng.Next() >> 2);
        break;
    }
    shifts[c] = rng.Uniform(-31, max_shift);
    biases[c] = static_cast<int32_t>(rng.Next()) >> rng.Uniform(0, 31);
  }
  for (int i = 0; i < kBlockSize; ++i) {
    acc[i] = static_cast<int32_t>(rng.Next()) >> rng.Uniform(0, 31);
  }
  return CheckRequantize(layout, rows, cols, stage, per_channel);
}

// Right shift inputs that are exact multiples, ties and ties +- 1, of both signs. Multiplier 0.5
// halves the even accumulators exactly, so the right shift sees q * 2^s + remainder. A shift 0
// channel must not round down
int TestRoundingTies(vme::Layout layout, bool with_zero_shift, const vme::OutputStage &stage) {
  constexpr int kShifts[] = {1, 2, 3, 8, 16, 28};
  const int rows          = vme::LayoutRows(layout);
  const int cols          = vme::LayoutCols(layout);
  for (int c = 0; c < cols; ++c) {
    multipliers[c] = 1 << 30;
    shifts[c]      = -kShifts[c % std::size(kShifts)];
    biases[c]      = 0;
  }
  if (with_zero_shift) {
    shifts[0] = 0;
  }
  for (int r = 0; r < rows; ++r) {
    for (int c = 0; c < cols; ++c) {
      const int s               = -shifts[c];
      const int32_t half        = s > 0 ? 1 << (s - 1) : 0;
      const int32_t remainder[] = {0, half - 1, half, half + 1};
      const int32_t q           = r % 16 / 4 - 2;
      acc[r * cols + c]         = 2 * (q * (1 << s) + remainder[r % 4]);
    }
  }
  return CheckRequantize(layout, rows, cols, stage);
}

alignas(16) float row_scales[kMaxRows];
alignas(16) float channel_scales[kMaxCols];
alignas(16) float float_biases[kMaxCols];
alignas(16) float float_out[kBlockSize];

// Dequantizes acc with channels from first_channel on
int CheckDequantize(vme::Layout layout, int rows, int cols, int first_channel, bool with_bias) {
  const int block_cols                 = vme::LayoutCols(layout);
  const vme::FloatChannelParams params = {channel_scales, with_bias ? float_biases : nullptr};
  constexpr float kUntouched           = 1234.5f;
  std::fill_n(float_out, kBlockSize, kUntouched);
  LoadBlock(layout, acc);
  vme::Dequantize(layout, rows, cols, row_scales, params, first_channel, float_out, block_cols);
  const auto expected = [&](int r, int c) {
    const int channel = first_channel + c;
    return std::fma(static_cast<float>(acc[r * block_cols + c]),
                    channel_scales[channel] * row_scales[r],
                    with_bias ? float_biases[channel] : 0.0f);
  };
  const auto log_mismatch = [&](int r, int c, float actual, float want) {
    Log("dequantize acc %ld row %d channel %d: %e, expected %e\n",
        static_cast<long>(acc[r * block_cols + c]), r, first_channel + c,
        static_cast<double>(actual), static_cast<double>(want));
  };
  return CheckBlock(layout, rows, cols, float_out, kUntouched, expected, log_mismatch);
}

// Accumulators of every magnitude, those past 2^24 round in the conversion
// Row scales include 0
int TestDequantize(Rng &rng, vme::Layout layout, int rows, int cols, bool with_bias) {
  const int first_channel = rng.Uniform(0, kMaxCols - cols);
  for (int c = 0; c < kMaxCols; ++c) {
    channel_scales[c] = static_cast<float>(rng.Uniform(1, 1 << 20)) * 1e-9f;
    float_biases[c]   = static_cast<float>(rng.Uniform(-1000, 1000)) * 1e-3f;
  }
  for (int r = 0; r < kMaxRows; ++r) {
    row_scales[r] = static_cast<float>(rng.Uniform(0, 1 << 20)) * 1e-7f;
  }
  for (int i = 0; i < kBlockSize; ++i) {
    acc[i] = static_cast<int32_t>(rng.Next()) >> rng.Uniform(0, 31);
  }
  return CheckDequantize(layout, rows, cols, first_channel, with_bias);
}

}  // namespace

int main() {
  Rng rng(1);
  int failures = 0;
  for (const vme::Layout layout : kLayouts) {
    const int rows = vme::LayoutRows(layout);
    for (const int depth : {1, 7, 8, 9, 27, 144}) {
      for (const int cols : {1, 33, 96}) {
        failures += TestGemm(rng, layout, depth, vme::PaddedDepth(depth), cols, rows);
      }
    }
    failures += TestGemm(rng, layout, 576, 576 + 8, 64, rows);
    failures += TestGemm(rng, layout, 1024, 1024, 32, rows, true);
    failures += TestGemm(rng, layout, 1024, 1024, 96, 1, true);
    for (const int cols : {7, 16, 17, 48, 60}) {
      for (const int partial_rows : {1, 2, 3, 7, 16, 17, 40, 64}) {
        if (partial_rows <= rows) {
          failures += TestGemm(rng, layout, 64, 64, cols, partial_rows);
        }
      }
      failures += TestGemm(rng, layout, 144, 3 * (48 + 8), cols, rows, false, 3);
      failures += TestGemm(rng, layout, 144, 3 * (48 + 8), cols, 16, false, 3);
    }
    // Shifts to both sides or only to the right, with the output ranges of no activation, ReLU,
    // ReLU with an output zero point above -128, and anything else
    for (int i = 0; i < 200; ++i) {
      const vme::OutputStage stages[] = {
          {rng.Uniform(-127, 127), -128, 127},
          {-128, -128, 127},
          {0, 0, 127},
          {rng.Uniform(-128, 127), rng.Uniform(-128, 0), rng.Uniform(0, 127)},
      };
      const int test_rows = i < 16 ? 1 : rng.Uniform(1, rows);
      failures +=
          TestRequantize(rng, layout, test_rows, rng.Uniform(1, vme::LayoutCols(layout)),
                         i % 2 == 0 ? 7 : -1, stages[i / 2 % 4], /*per_channel=*/i / 8 % 2 == 0);
    }
    for (const bool with_zero_shift : {false, true}) {
      failures += TestRoundingTies(layout, with_zero_shift, {0, -128, 127});
      failures += TestRoundingTies(layout, with_zero_shift, {-128, -128, 127});
      failures += TestRoundingTies(layout, with_zero_shift, {0, -1, 1});
    }
    for (int i = 0; i < 50; ++i) {
      failures += TestDequantize(rng, layout, i < 10 ? 1 : rng.Uniform(1, rows),
                                 rng.Uniform(1, vme::LayoutCols(layout)), i % 2 == 0);
    }
  }
  Log("gemm_test: %d failing cases\n", failures);
  return failures;
}
