// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// ISS check for the INT8 dot-product instructions (idea 1, #8, step 3). Runs
// unchanged on npusim (MPACT) and Spike: generates its own inputs, checks all
// seven vdot4a* encodings and masking against the reference model, and counts
// instructions for a pointwise MAC block done with vwmacc.vx versus vdot4a.vx.
//
// Encodings (funct7 = funct6 << 1 | vm): vdot4au 0x51, vdot4asu 0x55,
// vdot4a 0x59, vdot4aus 0x5d (.vx only); funct3 0x2 is .vv, 0x6 is .vx.

#include <cstddef>
#include <cstdint>

#include "sw/opt/litert-micro/dot4_ref.h"
#include "sw/utils/utils.h"

namespace dr = coralnpu_v2::opt::litert_micro;

namespace {

constexpr int kElems = 256;  // instruction check

// MAC block: kPixels pixels x kOutD output channels x kInD input channels,
// the shape of one Conv1x1Run inner-loop block (e32, m4: 16 lanes).
constexpr int kPixels = 4;
constexpr int kOutD   = 16;
constexpr int kInD    = 64;

uint32_t lcg_state = 8;
uint32_t Rand() {
  lcg_state = lcg_state * 1664525u + 1013904223u;
  return lcg_state;
}

// Byte patterns that reach the extreme sums: all 0x80 (-128 or 128), all 0x7f,
// all 0xff (-1 or 255), alternating, and zero.
constexpr uint32_t kEdge[] = {0x80808080u, 0x7f7f7f7fu, 0xffffffffu, 0x807f807fu, 0x00000000u};

}  // namespace

extern "C" {
int32_t vd_in[kElems] __attribute__((aligned(16)));
uint32_t va[kElems] __attribute__((aligned(16)));  // vs2
uint32_t vb[kElems] __attribute__((aligned(16)));  // vs1
int32_t got[kElems] __attribute__((aligned(16)));
uint8_t mask_bits[kElems / 8] __attribute__((aligned(16)));

int8_t input[kPixels * kInD] __attribute__((aligned(16)));   // NHWC
int8_t filter[kOutD * kInD] __attribute__((aligned(16)));    // OHWI
int16_t w16[kInD * kOutD] __attribute__((aligned(16)));      // [in_d][out_d], Conv1x1Prepare
uint32_t w4[kInD / 4 * kOutD] __attribute__((aligned(16)));  // [in_d/4][out_d], packed
int32_t acc_vwmacc[kPixels * kOutD] __attribute__((aligned(16)));
int32_t acc_dot4[kPixels * kOutD] __attribute__((aligned(16)));

// Results read by the test drivers.
volatile int32_t insn_mismatches __attribute__((used))   = -1;
volatile int32_t lmul1_mismatches __attribute__((used))  = -1;
volatile int32_t masked_mismatches __attribute__((used)) = -1;
volatile int32_t mac_mismatches __attribute__((used))    = -1;
volatile int32_t checks __attribute__((used))            = 0;
// First few instruction-check mismatches: {encoding, i, vd, a, b, got, want}.
constexpr int kMaxBad = 8;
int32_t first_bad[kMaxBad][7] __attribute__((used));
volatile int32_t first_bad_count __attribute__((used)) = 0;
volatile uint32_t vwmacc_instret __attribute__((used)) = 0;
volatile uint32_t dot4_instret __attribute__((used))   = 0;
volatile int32_t done __attribute__((used))            = 0;
}

// One .vv instruction over n elements at e32, m8: v8 = vd, v16 = vs2, v24 = vs1.
// The encoding is a template argument so .insn sees a constant.
template <int kFunct7>
static void RunVv(const int32_t *vd, const uint32_t *a, const uint32_t *b, int32_t *out, int n) {
  while (n > 0) {
    size_t vl;
    asm volatile(
        "vsetvli %[vl], %[n], e32, m8, ta, ma\n"
        "vle32.v v8, (%[vd])\n"
        "vle32.v v16, (%[a])\n"
        "vle32.v v24, (%[b])\n"
        ".insn r 0x57, 0x2, %[f7], x8, x24, x16\n"
        "vse32.v v8, (%[out])\n"
        : [vl] "=&r"(vl)
        : [n] "r"(n), [vd] "r"(vd), [a] "r"(a), [b] "r"(b), [out] "r"(out), [f7] "i"(kFunct7)
        : "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", "v20",
          "v21", "v22", "v23", "v24", "v25", "v26", "v27", "v28", "v29", "v30", "v31", "memory");
    vd += vl;
    a += vl;
    b += vl;
    out += vl;
    n -= vl;
  }
}

// One .vx instruction over n elements at e32, m8, with the same rs1 for all.
template <int kFunct7>
static void RunVx(const int32_t *vd, const uint32_t *a, uint32_t rs1, int32_t *out, int n) {
  while (n > 0) {
    size_t vl;
    asm volatile(
        "vsetvli %[vl], %[n], e32, m8, ta, ma\n"
        "vle32.v v8, (%[vd])\n"
        "vle32.v v16, (%[a])\n"
        ".insn r 0x57, 0x6, %[f7], x8, %[rs1], x16\n"
        "vse32.v v8, (%[out])\n"
        : [vl] "=&r"(vl)
        : [n] "r"(n), [vd] "r"(vd), [a] "r"(a), [rs1] "r"(rs1), [out] "r"(out), [f7] "i"(kFunct7)
        : "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", "v20",
          "v21", "v22", "v23", "memory");
    vd += vl;
    a += vl;
    out += vl;
    n -= vl;
  }
}

// vdot4a.vv at LMUL 1 (v1 = vd, v2 = vs2, v3 = vs1), to cover a single register.
static void RunVdot4aVvM1(const int32_t *vd, const uint32_t *a, const uint32_t *b, int32_t *out,
                          int n) {
  while (n > 0) {
    size_t vl;
    asm volatile(
        "vsetvli %[vl], %[n], e32, m1, ta, ma\n"
        "vle32.v v1, (%[vd])\n"
        "vle32.v v2, (%[a])\n"
        "vle32.v v3, (%[b])\n"
        ".insn r 0x57, 0x2, 0x59, x1, x3, x2\n"  // vdot4a.vv v1, v2, v3
        "vse32.v v1, (%[out])\n"
        : [vl] "=&r"(vl)
        : [n] "r"(n), [vd] "r"(vd), [a] "r"(a), [b] "r"(b), [out] "r"(out)
        : "v1", "v2", "v3", "memory");
    vd += vl;
    a += vl;
    b += vl;
    out += vl;
    n -= vl;
  }
}

// Masked vdot4a.vv (funct7 0x58) with mask-undisturbed policy: inactive
// elements must keep vd.
static void RunVdot4aVvMasked(const int32_t *vd, const uint32_t *a, const uint32_t *b,
                              const uint8_t *mask, int32_t *out, int n) {
  while (n > 0) {
    size_t vl;
    asm volatile(
        "vsetvli %[vl], %[n], e32, m8, ta, mu\n"
        "vlm.v v0, (%[mask])\n"
        "vle32.v v8, (%[vd])\n"
        "vle32.v v16, (%[a])\n"
        "vle32.v v24, (%[b])\n"
        ".insn r 0x57, 0x2, 0x58, x8, x24, x16\n"  // vdot4a.vv v8, v16, v24, v0.t
        "vse32.v v8, (%[out])\n"
        : [vl] "=&r"(vl)
        : [n] "r"(n), [vd] "r"(vd), [a] "r"(a), [b] "r"(b), [mask] "r"(mask), [out] "r"(out)
        : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19",
          "v20", "v21", "v22", "v23", "v24", "v25", "v26", "v27", "v28", "v29", "v30", "v31",
          "memory");
    vd += vl;
    a += vl;
    b += vl;
    mask += vl / 8;
    out += vl;
    n -= vl;
  }
}

// The MAC block as Conv1x1Run does it: per input channel, one vle16 of 16
// int16 weights, then one vwmacc.vx per pixel. Accumulators v8, v12, v16, v20.
static void MacVwmacc(const int8_t *in, const int16_t *w, int32_t *acc) {
  const int8_t *in0 = in, *in1 = in + kInD, *in2 = in + 2 * kInD, *in3 = in + 3 * kInD;
  int count = kInD;
  asm volatile(
      "vsetvli zero, %[vl], e32, m4, ta, ma\n"
      "vmv.v.i v8, 0\n"
      "vmv.v.i v12, 0\n"
      "vmv.v.i v16, 0\n"
      "vmv.v.i v20, 0\n"
      "vsetvli zero, %[vl], e16, m2, ta, ma\n"
      "1:\n"
      "vle16.v v4, (%[w])\n"
      "lb t0, 0(%[in0])\n"
      "vwmacc.vx v8, t0, v4\n"
      "lb t0, 0(%[in1])\n"
      "vwmacc.vx v12, t0, v4\n"
      "lb t0, 0(%[in2])\n"
      "vwmacc.vx v16, t0, v4\n"
      "lb t0, 0(%[in3])\n"
      "vwmacc.vx v20, t0, v4\n"
      "addi %[in0], %[in0], 1\n"
      "addi %[in1], %[in1], 1\n"
      "addi %[in2], %[in2], 1\n"
      "addi %[in3], %[in3], 1\n"
      "addi %[w], %[w], %[wstride]\n"
      "addi %[count], %[count], -1\n"
      "bnez %[count], 1b\n"
      "vsetvli zero, %[vl], e32, m4, ta, ma\n"
      "vse32.v v8, (%[acc0])\n"
      "vse32.v v12, (%[acc1])\n"
      "vse32.v v16, (%[acc2])\n"
      "vse32.v v20, (%[acc3])\n"
      : [in0] "+r"(in0), [in1] "+r"(in1), [in2] "+r"(in2), [in3] "+r"(in3), [w] "+r"(w),
        [count] "+r"(count)
      : [vl] "r"(kOutD), [wstride] "i"(kOutD * 2), [acc0] "r"(acc), [acc1] "r"(acc + kOutD),
        [acc2] "r"(acc + 2 * kOutD), [acc3] "r"(acc + 3 * kOutD)
      : "t0", "v4", "v5", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18",
        "v19", "v20", "v21", "v22", "v23", "memory");
}

// The same block with vdot4a.vx: per four input channels, one vle32 of 16
// packed weights, then one lw and one vdot4a.vx per pixel.
static void MacDot4(const int8_t *in, const uint32_t *w, int32_t *acc) {
  const int8_t *in0 = in, *in1 = in + kInD, *in2 = in + 2 * kInD, *in3 = in + 3 * kInD;
  int count = kInD / 4;
  asm volatile(
      "vsetvli zero, %[vl], e32, m4, ta, ma\n"
      "vmv.v.i v8, 0\n"
      "vmv.v.i v12, 0\n"
      "vmv.v.i v16, 0\n"
      "vmv.v.i v20, 0\n"
      "1:\n"
      "vle32.v v4, (%[w])\n"
      "lw t0, 0(%[in0])\n"
      ".insn r 0x57, 0x6, 0x59, x8, t0, x4\n"  // vdot4a.vx v8, v4, t0
      "lw t0, 0(%[in1])\n"
      ".insn r 0x57, 0x6, 0x59, x12, t0, x4\n"
      "lw t0, 0(%[in2])\n"
      ".insn r 0x57, 0x6, 0x59, x16, t0, x4\n"
      "lw t0, 0(%[in3])\n"
      ".insn r 0x57, 0x6, 0x59, x20, t0, x4\n"
      "addi %[in0], %[in0], 4\n"
      "addi %[in1], %[in1], 4\n"
      "addi %[in2], %[in2], 4\n"
      "addi %[in3], %[in3], 4\n"
      "addi %[w], %[w], %[wstride]\n"
      "addi %[count], %[count], -1\n"
      "bnez %[count], 1b\n"
      "vse32.v v8, (%[acc0])\n"
      "vse32.v v12, (%[acc1])\n"
      "vse32.v v16, (%[acc2])\n"
      "vse32.v v20, (%[acc3])\n"
      : [in0] "+r"(in0), [in1] "+r"(in1), [in2] "+r"(in2), [in3] "+r"(in3), [w] "+r"(w),
        [count] "+r"(count)
      : [vl] "r"(kOutD), [wstride] "i"(kOutD * 4), [acc0] "r"(acc), [acc1] "r"(acc + kOutD),
        [acc2] "r"(acc + 2 * kOutD), [acc3] "r"(acc + 3 * kOutD)
      : "t0", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16",
        "v17", "v18", "v19", "v20", "v21", "v22", "v23", "memory");
}

static void Record(int enc, int i, int32_t vd, uint32_t a, uint32_t b, int32_t g, int32_t w) {
  if (first_bad_count >= kMaxBad)
    return;
  int32_t *rec    = first_bad[first_bad_count];
  rec[0]          = enc;
  rec[1]          = i;
  rec[2]          = vd;
  rec[3]          = static_cast<int32_t>(a);
  rec[4]          = static_cast<int32_t>(b);
  rec[5]          = g;
  rec[6]          = w;
  first_bad_count = first_bad_count + 1;
}

using RefFn = int32_t (*)(int32_t, uint32_t, uint32_t);

// Compares got[] with ref(vd_in, va, b) where b is vb[i] (.vv) or rs1 (.vx).
static int32_t Check(int enc, RefFn ref, bool vx, uint32_t rs1) {
  int32_t bad = 0;
  for (int i = 0; i < kElems; ++i) {
    const uint32_t b   = vx ? rs1 : vb[i];
    const int32_t want = ref(vd_in[i], va[i], b);
    if (got[i] != want) {
      Record(enc, i, vd_in[i], va[i], b, got[i], want);
      ++bad;
    }
    checks = checks + 1;
  }
  return bad;
}

int main(void) {
  // 1. Operands: edge byte patterns paired every way, then random; vd near the
  // int32 limits for a quarter of the elements so the add wraps.
  for (int i = 0; i < kElems; ++i) {
    constexpr int kE = sizeof(kEdge) / sizeof(kEdge[0]);
    if (i < kE * kE) {
      va[i] = kEdge[i / kE];
      vb[i] = kEdge[i % kE];
    } else {
      va[i] = Rand();
      vb[i] = Rand();
    }
    const uint32_t r = Rand();
    vd_in[i]         = (i % 4 == 3) ? ((r & 1) ? INT32_MAX - static_cast<int32_t>(r % 70000)
                                               : INT32_MIN + static_cast<int32_t>(r % 70000))
                                    : static_cast<int32_t>(Rand()) >> (r % 16);
  }
  const uint32_t rs1_values[] = {kEdge[0], kEdge[1], kEdge[2], Rand(), Rand()};

  int32_t bad = 0;
  RunVv<0x59>(vd_in, va, vb, got, kElems);
  bad += Check(0, dr::Vdot4aRef, false, 0);
  RunVv<0x51>(vd_in, va, vb, got, kElems);
  bad += Check(1, dr::Vdot4auRef, false, 0);
  RunVv<0x55>(vd_in, va, vb, got, kElems);
  bad += Check(2, dr::Vdot4asuRef, false, 0);
  for (uint32_t rs1 : rs1_values) {
    RunVx<0x59>(vd_in, va, rs1, got, kElems);
    bad += Check(3, dr::Vdot4aRef, true, rs1);
    RunVx<0x51>(vd_in, va, rs1, got, kElems);
    bad += Check(4, dr::Vdot4auRef, true, rs1);
    RunVx<0x55>(vd_in, va, rs1, got, kElems);
    bad += Check(5, dr::Vdot4asuRef, true, rs1);
    RunVx<0x5d>(vd_in, va, rs1, got, kElems);
    bad += Check(6, dr::Vdot4ausRef, true, rs1);
  }
  insn_mismatches = bad;

  RunVdot4aVvM1(vd_in, va, vb, got, kElems);
  lmul1_mismatches = Check(7, dr::Vdot4aRef, false, 0);

  // 2. Masking: inactive elements keep vd.
  for (int i = 0; i < kElems / 8; ++i)
    mask_bits[i] = static_cast<uint8_t>(Rand());
  RunVdot4aVvMasked(vd_in, va, vb, mask_bits, got, kElems);
  bad = 0;
  for (int i = 0; i < kElems; ++i) {
    const bool active  = (mask_bits[i / 8] >> (i % 8)) & 1;
    const int32_t want = active ? dr::Vdot4aRef(vd_in[i], va[i], vb[i]) : vd_in[i];
    bad += got[i] != want;
  }
  masked_mismatches = bad;

  // 3. MAC block: vwmacc.vx (today) versus vdot4a.vx, against a scalar sum.
  for (int i = 0; i < kPixels * kInD; ++i)
    input[i] = static_cast<int8_t>(Rand());
  for (int i = 0; i < kOutD * kInD; ++i)
    filter[i] = static_cast<int8_t>(Rand());
  for (int c = 0; c < kInD; ++c) {
    for (int n = 0; n < kOutD; ++n)
      w16[c * kOutD + n] = filter[n * kInD + c];
  }
  for (int g = 0; g < kInD / 4; ++g) {
    for (int n = 0; n < kOutD; ++n) {
      const int8_t *f   = &filter[n * kInD + 4 * g];
      w4[g * kOutD + n] = dr::Dot4Pack(f[0], f[1], f[2], f[3]);
    }
  }
  uint32_t i0 = static_cast<uint32_t>(minstret_read());
  MacVwmacc(input, w16, acc_vwmacc);
  vwmacc_instret = static_cast<uint32_t>(minstret_read()) - i0;
  i0             = static_cast<uint32_t>(minstret_read());
  MacDot4(input, w4, acc_dot4);
  dot4_instret = static_cast<uint32_t>(minstret_read()) - i0;
  bad          = 0;
  for (int p = 0; p < kPixels; ++p) {
    for (int n = 0; n < kOutD; ++n) {
      int32_t want = 0;
      for (int c = 0; c < kInD; ++c)
        want += input[p * kInD + c] * filter[n * kInD + c];
      bad += acc_vwmacc[p * kOutD + n] != want;
      bad += acc_dot4[p * kOutD + n] != want;
    }
  }
  mac_mismatches = bad;
  done           = 1;
  return 0;
}
