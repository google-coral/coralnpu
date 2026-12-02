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

// Scalar reference model for the INT8 dot-product instructions (idea 1, issue
// #8): the draft RISC-V Zvdot4a8i extension (formerly Zvqdotq), chosen in #7.
// It is the golden model for the ISS patches and the RTL, so it is written
// from the bit-level definition and builds for both the host and CoralNPU.
//
// SEW must be 32. Each 32-bit element of the sources holds four 8-bit values,
// byte 0 in bits [7:0]. One element computes
//
//   vd[i] = vd[i] + sum_{k=0..3} a[i].byte[k] * b[i].byte[k]   (mod 2^32)
//
// where a is vs2, b is vs1 (.vv) or x[rs1] (.vx), and each byte is read as
// signed or unsigned depending on the instruction:
//
//   instruction   funct6   vs2 (a)    vs1 / rs1 (b)   forms
//   vdot4au       101000   unsigned   unsigned        .vv .vx
//   vdot4asu      101010   signed     unsigned        .vv .vx
//   vdot4a        101100   signed     signed          .vv .vx
//   vdot4aus      101110   unsigned   signed          .vx only
//
// The four-product sum always fits in 19 bits, so the only rounding or
// saturation is the wrapping 32-bit add into vd; vxsat and vxrm are not used.
// This matches riscv/insns/vdot4a*.h in the pinned Spike.

#ifndef SW_OPT_LITERT_MICRO_DOT4_REF_H_
#define SW_OPT_LITERT_MICRO_DOT4_REF_H_

#include <cstdint>

namespace coralnpu_v2::opt::litert_micro {

// Byte k (0 to 3) of a 32-bit element, as signed or unsigned.
inline int32_t Dot4Byte(uint32_t element, int k, bool is_signed) {
  const uint32_t byte = (element >> (8 * k)) & 0xff;
  return is_signed ? static_cast<int32_t>(static_cast<int8_t>(byte)) : static_cast<int32_t>(byte);
}

// One element of any vdot4a* instruction. The sum of four products lies in
// [-130560, 260100], so it is computed exactly in int32; the add into vd is
// done in uint32 so that it wraps instead of overflowing.
inline int32_t Dot4Ref(int32_t vd, uint32_t a, bool a_signed, uint32_t b, bool b_signed) {
  int32_t sum = 0;
  for (int k = 0; k < 4; ++k) {
    sum += Dot4Byte(a, k, a_signed) * Dot4Byte(b, k, b_signed);
  }
  return static_cast<int32_t>(static_cast<uint32_t>(vd) + static_cast<uint32_t>(sum));
}

// The four instructions, per element. `vs2` is the vs2 element; `b` is the vs1
// element (.vv) or x[rs1] (.vx).
inline int32_t Vdot4aRef(int32_t vd, uint32_t vs2, uint32_t b) {
  return Dot4Ref(vd, vs2, true, b, true);
}
inline int32_t Vdot4auRef(int32_t vd, uint32_t vs2, uint32_t b) {
  return Dot4Ref(vd, vs2, false, b, false);
}
inline int32_t Vdot4asuRef(int32_t vd, uint32_t vs2, uint32_t b) {
  return Dot4Ref(vd, vs2, true, b, false);
}
inline int32_t Vdot4ausRef(int32_t vd, uint32_t vs2, uint32_t rs1) {
  return Dot4Ref(vd, vs2, false, rs1, true);
}

// Packs four int8 values into one 32-bit element, v0 in the low byte. This is
// how a kernel lays out four consecutive input channels (a little-endian lw of
// NHWC data) or four weights.
inline uint32_t Dot4Pack(int8_t v0, int8_t v1, int8_t v2, int8_t v3) {
  return static_cast<uint32_t>(static_cast<uint8_t>(v0)) |
         static_cast<uint32_t>(static_cast<uint8_t>(v1)) << 8 |
         static_cast<uint32_t>(static_cast<uint8_t>(v2)) << 16 |
         static_cast<uint32_t>(static_cast<uint8_t>(v3)) << 24;
}

}  // namespace coralnpu_v2::opt::litert_micro

#endif  // SW_OPT_LITERT_MICRO_DOT4_REF_H_
