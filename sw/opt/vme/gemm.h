// VME int8->int32 GEMM, requantized or dequantized on RVV
#ifndef SW_OPT_VME_GEMM_H_
#define SW_OPT_VME_GEMM_H_

#include <cstddef>
#include <cstdint>

namespace coralnpu_v2::opt::vme {

constexpr int kBlockRows  = 32;
constexpr int kBlockCols  = 32;
constexpr int kDepthAlign = 8;

// Arrangement of the 16x16 mt[0-3] tiles
// 16x16 avoided as it requires tile scheduling
enum class Layout {
  kGrid,  // 32x32
  kWide,  // 16x64
  kTall,  // 64x16
};

constexpr int RowGroups(Layout layout) {
  switch (layout) {
    case Layout::kWide:
      return 1;
    case Layout::kTall:
      return 4;
    default:
      return 2;
  }
}
constexpr int LayoutRows(Layout layout) { return 16 * RowGroups(layout); }
constexpr int LayoutCols(Layout layout) { return 64 / RowGroups(layout); }

// lhs rows GemmBlock reads, whole groups of 16 unless there is only one
constexpr int PaddedRows(int rows) { return rows <= 16 ? rows : (rows + 15) / 16 * 16; }
constexpr int PaddedDepth(int depth) {
  return (depth + kDepthAlign - 1) / kDepthAlign * kDepthAlign;
}
constexpr int PaddedCols(int cols) { return (cols + 15) / 16 * 16; }

// Weights rhs[cols][depth] for GemmBlock, kBlockCols rows (output channels) per block.
struct Rhs {
  const int8_t *rows;
  const int8_t *tail;  // block at full_cols
  int stride;
  int full_cols;
  bool packed = false;  // see PackedRhs

  // Rows from n0 on, a multiple of 16
  const int8_t *Block(int n0) const {
    return n0 < full_cols ? rows + n0 * stride : tail + (n0 - full_cols) * stride;
  }
};

// Bytes needed for PrepareRhs to copy
size_t RhsCopyBytes(int cols, int depth);
// Copies all rows with zero padding when depth is not a multiple of kDepthAlign
// Rows read in place when depth is a multiple, last partial block copied with room for 16 rows
Rhs PrepareRhs(const int8_t *weights, int cols, int depth, int8_t *copy);

// Weights packed as groups[ceil(cols / 16)][depth][16], missing rows of the last group are zero
// Half the bus transfers of row-major weights, whose 8-byte row pieces only fill half of each
// depth must be a multiple of kDepthAlign and groups 16-byte aligned
inline Rhs PackedRhs(const int8_t *groups, int cols, int depth) {
  return {groups, nullptr, depth, cols, true};
}

// Activation rows (output positions) for GemmBlock: rows [16 * g, 16 * g + 16)
struct Lhs {
  const int8_t *groups[4];
  int stride;
  int run_steps;
  int runs  = 1;
  int pitch = 0;
};

// `count` rows `stride` bytes apart, each of run_steps * kDepthAlign contiguous bytes
inline Lhs ContiguousLhs(const int8_t *rows, int count, int stride, int run_steps) {
  Lhs lhs = {{rows, rows, rows, rows}, stride, run_steps};
  for (int g = 1; 16 * g < count; ++g) {
    lhs.groups[g] = rows + 16 * g * stride;
  }
  return lhs;
}

// lhs rows x rhs columns [n0, n0 + cols)^T into int32 matrix tiles
// Reads PaddedRows(rows) rows of lhs
void GemmBlock(Layout layout, const Lhs &lhs, int rows, const Rhs &rhs, int n0, int cols);

// out[r][c] = block[r][c] for the block GemmBlock left in the tiles, r < rows and c < cols
void StoreBlock(Layout layout, int rows, int cols, int32_t *out, int out_stride);

// Per output channel requantization. multiplier and shift per TFLM's per-channel arrays, shift >
// 0 shifts left
struct ChannelParams {
  const int32_t *bias;
  const int32_t *multiplier;
  const int32_t *shift;
  bool right_shifts;        // all shifts are negative, which Requantize has a faster path for
  bool per_channel = true;  // else multiplier and shift hold one value for all channels
};

struct OutputStage {
  int32_t offset;
  int32_t activation_min;
  int32_t activation_max;
};

void Requantize(Layout layout, int rows, int cols, const ChannelParams &params, int first_channel,
                const OutputStage &stage, int8_t *out, int out_stride);

// Per output channel dequantization to float
struct FloatChannelParams {
  const float *scale;
  const float *bias;  // may be null
};

// out[r][c] = block[r][c] * row_scales[r] * scale[c] + bias[c], for symmetric int8 operands
void Dequantize(Layout layout, int rows, int cols, const float *row_scales,
                const FloatChannelParams &params, int first_channel, float *out, int out_stride);

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_GEMM_H_
