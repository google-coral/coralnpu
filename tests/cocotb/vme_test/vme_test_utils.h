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

#ifndef TESTS_COCOTB_VME_TEST_VME_TEST_UTILS_H_
#define TESTS_COCOTB_VME_TEST_VME_TEST_UTILS_H_

#include <cstdint>

// -----------------------------------------------------------------------------
// VME instruction wrappers
//
// The toolchain does not know about the Zvt mset* opcodes, so each helper emits
// the encoding via GAS' `.insn r` directive. Tagged always_inline so the named
// register-variable bindings (`asm("a0")`, `asm("t0")`) take effect at the call
// site rather than across a real function boundary.
//
// All mset* share: opcode = 0b1010111, funct3 = 0b111. Bit 31 = 1 (the high
// bit of funct7) distinguishes them from vsetvl/vsetvli/vsetivli.
// -----------------------------------------------------------------------------

// msetmtype rs1, rs2  (rd = x0)
//   mtype <- rs1; vtype <- rs2 (vsetvl semantics); vl <- 0.
// Encoding: funct7=0b1000010, funct3=0b111, opcode=0b1010111.
static inline __attribute__((always_inline)) void vme_msetmtype(uint32_t mtype_value,
                                                                uint32_t vtype_value) {
  register uint32_t a0_arg asm("a0") = mtype_value;
  register uint32_t a1_arg asm("a1") = vtype_value;
  asm volatile(".insn r 0b1010111, 0b111, 0b1000010, x0, a0, a1" : : "r"(a0_arg), "r"(a1_arg));
}

// msettn rd, rs1
//   vl <- min(rs1, LMUL*EVE, ETE);  rd <- vl
// Encoding: funct7=0b1000100; sub-funct (rs2 field) = 0 (msettn).
static inline __attribute__((always_inline)) uint32_t vme_msettn(uint32_t avl) {
  register uint32_t a0_arg asm("a0") = avl;
  register uint32_t t0_out asm("t0");
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, t0, a0, x0" : "=r"(t0_out) : "r"(a0_arg));
  return t0_out;
}

// msettn rd, x0  (rd = t0 != x0, rs1 = x0)
//   Zvt §12.1.1.4: msettn is not special-cased when rd and/or rs1 is x0;
//   uses x[x0] = 0 for both mtwiden == 0 and mtwiden != 0 (vl <- 0, rd <- 0).
static inline __attribute__((always_inline)) uint32_t vme_msettn_rd_x0(void) {
  register uint32_t t0_out asm("t0") = 0xFFFFFFFFu;
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, t0, x0, x0" : "+r"(t0_out));
  return t0_out;
}

// msettn x0, x0  (rd = x0, rs1 = x0)
//   Zvt §12.1.1.4: msettn is not special-cased when rd and/or rs1 is x0;
//   uses x[x0] = 0 for both mtwiden == 0 and mtwiden != 0 (vl <- 0).
static inline __attribute__((always_inline)) void vme_msettn_x0_x0(void) {
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, x0, x0, x0" ::: "memory");
}

// msettn x0, rs1  (rd = x0, rs1 = a0 != x0)
//   Updates vl without XRF writeback.
static inline __attribute__((always_inline)) void vme_msettn_x0_rs1(uint32_t avl) {
  register uint32_t a0_arg asm("a0") = avl;
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, x0, a0, x0" : : "r"(a0_arg) : "memory");
}

// msetmtype probe helper to verify msetmtype sets vl=0 and mtype without corrupting XRF.
static inline __attribute__((always_inline)) uint32_t vme_msetmtype_probe_rd(uint32_t mtype_value,
                                                                             uint32_t vtype_value,
                                                                             uint32_t rd_sentinel) {
  register uint32_t a0_arg asm("a0") = mtype_value;
  register uint32_t a1_arg asm("a1") = vtype_value;
  register uint32_t t0_reg asm("t0") = rd_sentinel;
  asm volatile(".insn r 0b1010111, 0b111, 0b1000010, x0, a0, a1"
               : "+r"(t0_reg)
               : "r"(a0_arg), "r"(a1_arg));
  return t0_reg;
}

// msetmtypei probe helper to verify msetmtypei sets vl=0 and mtype without corrupting XRF.
static inline __attribute__((always_inline)) uint32_t
vme_msetmtypei_mtwiden3_sew8_probe_rd(uint32_t rd_sentinel) {
  register uint32_t t0_reg asm("t0") = rd_sentinel;
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, x0, x3, x4" : "+r"(t0_reg)::"memory");
  return t0_reg;
}

// msettm rd, rs1
//   mtype.tm <- min(rs1, LMUL*EVE, ETE);  rd <- tm
// Encoding: funct7=0b1000100; sub-funct (rs2 field) = 1 (msettm).
static inline __attribute__((always_inline)) uint32_t vme_msettm(uint32_t new_tm) {
  register uint32_t a0_arg asm("a0") = new_tm;
  register uint32_t t0_out asm("t0");
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, t0, a0, x1" : "=r"(t0_out) : "r"(a0_arg));
  return t0_out;
}

// msettk rd, rs1
//   mtype.tk <- min(rs1, KMAX);  rd <- tk
// Encoding: funct7=0b1000100; sub-funct (rs2 field) = 2 (msettk).
static inline __attribute__((always_inline)) uint32_t vme_msettk(uint32_t new_tk) {
  register uint32_t a0_arg asm("a0") = new_tk;
  register uint32_t t0_out asm("t0");
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, t0, a0, x2" : "=r"(t0_out) : "r"(a0_arg));
  return t0_out;
}

// msetmtypei mtwiden=3, vsew=0 (SEW8), altfmt=0, rd=x0.
// Encoding: funct7=0b1000100 ({3'b100, altfmt=0, 3'b100}),
//           rs2={vsew=00, 3'b100}=x4, rs1={3'b000, mtwiden=11}=x3.
static inline __attribute__((always_inline)) void vme_msetmtypei_mtwiden3_sew8(void) {
  asm volatile(".insn r 0b1010111, 0b111, 0b1000100, x0, x3, x4" ::: "memory");
}

// msetmtypei mtwiden=3, vsew=0 (SEW8), altfmt=1, rd=x0.
// Encoding: funct7=0b1001100 ({3'b100, altfmt=1, 3'b100}),
//           rs2={vsew=00, 3'b100}=x4, rs1={3'b000, mtwiden=11}=x3.
static inline __attribute__((always_inline)) void vme_msetmtypei_altfmt1_mtwiden3_sew8(void) {
  asm volatile(".insn r 0b1010111, 0b111, 0b1001100, x0, x3, x4" ::: "memory");
}

// mtype CSR (0xC23) read helper. Spec layout: tm[23:10] | tk[7:5] | mtwiden[1:0].
static inline __attribute__((always_inline)) uint32_t vme_read_mtype(void) {
  uint32_t out;
  asm volatile("csrr %0, 0xC23" : "=r"(out));
  return out;
}

// vl CSR read helper.
static inline __attribute__((always_inline)) uint32_t vme_read_vl(void) {
  uint32_t out;
  asm volatile("csrr %0, vl" : "=r"(out));
  return out;
}

// vtype CSR read helper.
static inline __attribute__((always_inline)) uint32_t vme_read_vtype(void) {
  uint32_t out;
  asm volatile("csrr %0, vtype" : "=r"(out));
  return out;
}

// mtype value: tm[23:10] | tk[7:5] | mtwiden[1:0].
static constexpr uint32_t MtypeValue(uint32_t tm, uint32_t tk, uint32_t mtwiden) {
  return ((tm & 0x3FFF) << 10) | ((tk & 0x7) << 5) | (mtwiden & 0x3);
}

// -----------------------------------------------------------------------------
// Zvt instruction opcodes and word builders
// -----------------------------------------------------------------------------

// RISC-V OP-V (0x57 / 7'b1010111): Used by vector ALU, configuration, and tile moves/zero.
static constexpr uint32_t kZvtOpcodeOpV = 0x57u;

// RISC-V OP-VE (0x77 / 7'b1110111): Used by matrix arithmetic instructions (vtmmu, vtmms, vtfmm).
static constexpr uint32_t kZvtOpcodeOpVe = 0x77u;

// Generic helper to format a 32-bit vector-instruction word:
// [31:26 funct6] [25 vm=1] [24:20 vs2] [19:15 vs1/rs1] [14:12 funct3] [11:7 rd] [6:0 opcode]
static constexpr uint32_t ZvtWord(uint32_t funct6, uint32_t vs2, uint32_t rs1, uint32_t funct3,
                                  uint32_t rd, uint32_t opcode) {
  return (funct6 << 26) | (1u << 25) | (vs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) |
         (opcode & 0x7Fu);
}

// Matrix multiply (vtmmu / vtmms): opcode OP-VE (0x77), funct6=111100, funct3=000 (OPIVV).
// vs2=v8 (A operand), vs1=v16 (B operand); rd = (tile << 1) | (signed_a ? 1 : 0).
static constexpr uint32_t ZvtMatmulIntWord(uint32_t tile, bool signed_a) {
  return ZvtWord(0x3C, 8, 16, 0, (tile << 1) | (signed_a ? 1 : 0), kZvtOpcodeOpVe);
}

// Matrix multiply floating-point (vtfmm): opcode OP-VE (0x77), funct6=111100, funct3=001 (OPFVV).
// vs2=v8 (A operand), vs1=v16 (B operand); rd = (tile << 1) | (alt ? 1 : 0), alt = BF16 A.
static constexpr uint32_t ZvtMatmulFpWord(uint32_t tile, bool alt = false) {
  return ZvtWord(0x3C, 8, 16, 1, (tile << 1) | (alt ? 1 : 0), kZvtOpcodeOpVe);
}

// Tile zero (vtzero): opcode OP-V (0x57), funct6=010000, vs2=11110, rs1=x0, funct3=110, rd=tile<<1.
static constexpr uint32_t ZvtVtzeroWord(uint32_t tile) {
  return ZvtWord(0x10, 30, 0, 6, tile << 1, kZvtOpcodeOpV);
}

// Tile moves (vtmv.v.t, vtmv.t.v): opcode OP-V (0x57).
// vtmv.v.t v4, a0: funct6=010000, vs2=11111, rs1=a0(x10), funct3=110, rd=v4.
static constexpr uint32_t kZvtVtmvVTWord = ZvtWord(0x10, 31, 10, 6, 4, kZvtOpcodeOpV);
// vtmv.t.v a0, v4: funct6=010111, vs2=v4, rs1=a0(x10), funct3=110, rd=x0.
static constexpr uint32_t kZvtVtmvTVWord = ZvtWord(0x17, 4, 10, 6, 0, kZvtOpcodeOpV);

// Tile discard (vtdiscard): opcode OP-V (0x57), funct6=010000, vs2=11100, rs1=x0, funct3=110,
// rd=x0.
static constexpr uint32_t kZvtVtdiscardWord = ZvtWord(0x10, 28, 0, 6, 0, kZvtOpcodeOpV);

// mstatus MS field values (bits [30:29])
static constexpr uint32_t kMstatusMsOff     = 0u << 29;
static constexpr uint32_t kMstatusMsInitial = 1u << 29;
static constexpr uint32_t kMstatusMsClean   = 2u << 29;
static constexpr uint32_t kMstatusMsDirty   = 3u << 29;
static constexpr uint32_t kMstatusMsMask    = 3u << 29;
static constexpr uint32_t kMstatusSdMask    = 1u << 31;

// -----------------------------------------------------------------------------
// Subtest auto-registration for dual Cocotb / standalone UVM execution
//
// Subtests defined with VME_SUBTEST(name) export their symbol for Cocotb
// lookup/dispatch via `test_fn` while automatically registering a function
// pointer in the `vme_subtests` linker section so standalone UVM runs can
// iterate `[__start_vme_subtests, __stop_vme_subtests)` without maintaining a
// manual list in main().
// -----------------------------------------------------------------------------
extern "C" {
typedef void (*test_func_t)(void);
extern test_func_t __start_vme_subtests[];
extern test_func_t __stop_vme_subtests[];
}

#define VME_SUBTEST(name)                                                        \
  __attribute__((used, retain)) void name(void);                                 \
  static test_func_t __vme_subtest_##name                                        \
      __attribute__((used, retain, no_reorder, section("vme_subtests"))) = name; \
  __attribute__((used, retain)) void name(void)

#endif  // TESTS_COCOTB_VME_TEST_VME_TEST_UTILS_H_
