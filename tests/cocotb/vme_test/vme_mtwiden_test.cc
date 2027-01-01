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

#include <cstdint>

#include "vme_test_utils.h"

extern "C" {

uint32_t trap_count                 = 0;
uint32_t last_mcause                = 0;
uint32_t last_mtval                 = 0;
uint32_t unconfigured_rd_after_trap = 0;
uint32_t unconfigured_younger_count = 0;

extern volatile test_func_t test_fn;

__attribute__((interrupt)) void isr_handler(void) {
  uint32_t mcause;
  uint32_t mtval;
  asm volatile("csrr %0, mcause" : "=r"(mcause));
  asm volatile("csrr %0, mtval" : "=r"(mtval));
  last_mcause = mcause;
  last_mtval  = mtval;
  if (mcause == 2) {
    trap_count++;
  }
  uint32_t mepc_val;
  asm volatile("csrr %0, mepc" : "=r"(mepc_val));
  mepc_val += 4;
  asm volatile("csrw mepc, %0" : : "r"(mepc_val));
}

// Test sequence: configure mtype/vtype, tn, tm, tk, then execute vtzero,
// followed by standard RVV widening MACs (vwmaccu.vv / vwmaccu.vx, which share
// funct6=0b111100 with OP-VE matmul) under mtwiden=0.
// Frontend configuration instructions must not be dispatched to backend, and
// standard RVV widening MACs must not trap when mtwiden=0.
VME_SUBTEST(mset_dimension_config) {
  asm volatile(
      "li x6, 0x4042 \n"
      "li x9, 0x008 \n"
      ".word 0x84937057 \n"  // msetmtype x6, x9
      "li x10, 4 \n"
      ".word 0x880575D7 \n"  // msettn x11, x10
      "li x14, 4 \n"
      ".word 0x881776D7 \n"  // msettm x13, x14
      "li x16, 2 \n"
      ".word 0x882877D7 \n"                   // msettk x15, x16
      ".word 0x43E06057 \n"                   // vtzero mt0
      "vsetvli x11, x10, e16, m2, ta, ma \n"  // clears mtype (mtwiden=0)
      "vmv.v.i v4, 0 \n"                      // initialize v4..v5
      "vsetvli x11, x10, e8, m1, ta, ma \n"   // mtwiden=0, SEW=8, LMUL=1
      "vmv.v.i v2, 2 \n"
      "vmv.v.i v8, 3 \n"
      ".word 0xF2812257 \n"  // vwmaccu.vv v4, v2, v8 (OP-V 0x57, funct6=111100, funct3=010)
      ".word 0xF2856257 \n"  // vwmaccu.vx v4, x10, v8 (OP-V 0x57, funct6=111100, funct3=110)
      :
      :
      : "x6", "x9", "x10", "x11", "x13", "x14", "x15", "x16", "v2", "v4", "v5", "v8", "vl",
        "vtype");
}

// msettm when mtwiden=0 (unconfigured, vill=0) raises illegal instruction trap
// without modifying rd or executing younger scalar instructions in the same packet.
VME_SUBTEST(msettm_unconfigured) {
  uint32_t rd_probe      = 0x13579BDFu;
  uint32_t younger_probe = 0;
  asm volatile(
      ".balign 16 \n"
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      "li x14, 4 \n"
      ".insn r 0b1010111, 0b111, 0b1000100, %[rd_probe], x14, x1 \n"
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [rd_probe] "+r"(rd_probe), [younger_probe] "+r"(younger_probe)
      :
      : "x10", "x14", "vl", "vtype");
  unconfigured_rd_after_trap = rd_probe;
  unconfigured_younger_count = younger_probe;
}

// msettk when mtwiden=0 (unconfigured, vill=0) raises illegal instruction trap
// without modifying rd or executing younger scalar instructions in the same packet.
VME_SUBTEST(msettk_unconfigured) {
  uint32_t rd_probe      = 0x2468ACE0u;
  uint32_t younger_probe = 0;
  asm volatile(
      ".balign 16 \n"
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      "li x16, 1 \n"
      ".insn r 0b1010111, 0b111, 0b1000100, %[rd_probe], x16, x2 \n"
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [rd_probe] "+r"(rd_probe), [younger_probe] "+r"(younger_probe)
      :
      : "x10", "x16", "vl", "vtype");
  unconfigured_rd_after_trap = rd_probe;
  unconfigured_younger_count = younger_probe;
}

// msettm when vill=1 and mtwiden=0 (after msetmtype with TEW > ELEN and msettn)
// raises illegal instruction trap without modifying rd or executing younger instructions.
VME_SUBTEST(vill1_msettm_unconfigured) {
  uint32_t rd_probe      = 4;
  uint32_t younger_probe = 0;
  asm volatile(
      "li x6, 0x4002 \n"
      "li x9, 0x010 \n"
      ".word 0x84937057 \n"  // msetmtype x6, x9 (TEW=64 > ELEN=32 -> vill=1, mtype=0)
      "li x10, 4 \n"
      ".balign 16 \n"
      ".word 0x880575D7 \n"  // msettn x11, x10 (vill=1 -> x11=0, vl=0)
      "li x14, 4 \n"
      ".insn r 0b1010111, 0b111, 0b1000100, %[rd_probe], x14, x1 \n"
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [rd_probe] "+r"(rd_probe), [younger_probe] "+r"(younger_probe)
      :
      : "x6", "x9", "x10", "x11", "x14", "vl", "vtype");
  unconfigured_rd_after_trap = rd_probe;
  unconfigured_younger_count = younger_probe;
}

// msettk when vill=1 and mtwiden=0 (after msetmtype with TEW > ELEN and msettn)
// raises illegal instruction trap without modifying rd or executing younger instructions.
VME_SUBTEST(vill1_msettk_unconfigured) {
  uint32_t rd_probe      = 7;
  uint32_t younger_probe = 0;
  asm volatile(
      "li x6, 0x4002 \n"
      "li x9, 0x010 \n"
      ".word 0x84937057 \n"  // msetmtype x6, x9 (TEW=64 > ELEN=32 -> vill=1, mtype=0)
      "li x10, 4 \n"
      ".balign 16 \n"
      ".word 0x880575D7 \n"  // msettn x11, x10 (vill=1 -> x11=0, vl=0)
      "li x16, 1 \n"
      ".insn r 0b1010111, 0b111, 0b1000100, %[rd_probe], x16, x2 \n"
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [rd_probe] "+r"(rd_probe), [younger_probe] "+r"(younger_probe)
      :
      : "x6", "x9", "x10", "x11", "x16", "vl", "vtype");
  unconfigured_rd_after_trap = rd_probe;
  unconfigured_younger_count = younger_probe;
}

// vtzero when mtwiden=0 (unconfigured) raises illegal instruction trap
VME_SUBTEST(vtzero_unconfigured) {
  uint32_t younger_probe = 0;
  asm volatile(
      ".balign 16 \n"
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".word 0x43E06057 \n"                   // vtzero mt0
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [younger_probe] "+r"(younger_probe)
      :
      : "x10", "vl", "vtype");
  unconfigured_younger_count = younger_probe;
}

// vtmmu.tvv when mtwiden=0 (unconfigured) raises illegal instruction trap with OP-VE (0x77) mtval
VME_SUBTEST(vtmmu_unconfigured) {
  uint32_t younger_probe = 0;
  asm volatile(
      ".balign 16 \n"
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".word 0xF2880077 \n"                   // vtmmu.tvv mt0, v8, v16 (opcode 0x77)
      "addi %[younger_probe], %[younger_probe], 1 \n"
      : [younger_probe] "+r"(younger_probe)
      :
      : "x10", "vl", "vtype");
  unconfigured_younger_count = younger_probe;
}

// vtle8 when mtwiden=0 (unconfigured) raises illegal instruction trap
VME_SUBTEST(vtle_unconfigured) {
  uint32_t addr = 0x1000;
  uint32_t tss  = 0;
  asm volatile(
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".insn r 0b0000111, 0b111, 0b0001001, zero, %[addr], %[tss] \n"
      :
      : [addr] "r"(addr), [tss] "r"(tss)
      : "x10", "vl", "vtype");
}

// vtse8 when mtwiden=0 (unconfigured) raises illegal instruction trap
VME_SUBTEST(vtse_unconfigured) {
  uint32_t addr = 0x1000;
  uint32_t tss  = 0;
  asm volatile(
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".insn r 0b0100111, 0b111, 0b0001001, zero, %[addr], %[tss] \n"
      :
      : [addr] "r"(addr), [tss] "r"(tss)
      : "x10", "vl", "vtype");
}

// vtmv.v.t when mtwiden=0 (unconfigured) raises illegal instruction trap
VME_SUBTEST(vtmv_v_t_unconfigured) {
  uint32_t tss = 0;
  asm volatile(
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".insn r 0b1010111, 0b110, 0b0100001, x8, %[tss], x31 \n"
      :
      : [tss] "r"(tss)
      : "x10", "vl", "vtype");
}

// vtmv.t.v when mtwiden=0 (unconfigured) raises illegal instruction trap
VME_SUBTEST(vtmv_t_v_unconfigured) {
  uint32_t tss = 0;
  asm volatile(
      "vsetvli x10, zero, e8, m1, ta, ma \n"  // clears mtype (mtwiden=0)
      ".insn r 0b1010111, 0b110, 0b0101111, x0, %[tss], x8 \n"
      :
      : [tss] "r"(tss)
      : "x10", "vl", "vtype");
}

// Configure mtype/vtype and vl, then align an illegal Zvt instruction at Slot 0
// followed by a scalar ALU op in Slot 1 of the same 16-byte fetch packet to
// verify Decode faults precisely without allowing Slot 1 to execute ahead of
// the trap. Marked volatile because unmarked CSRs (mtvec, mtype, mcause, mtval,
// mepc, mstatus) govern and are updated by the synchronous trap into
// isr_handler.
extern "C++" {
template <uint32_t kMtype, uint32_t kVtype, uint32_t kInsn>
static inline __attribute__((always_inline)) uint32_t RunOpVePacketTrapProbe() {
  uint32_t younger_probe   = 0;
  const uint32_t mtype_val = kMtype;
  const uint32_t vtype_val = kVtype;
  const uint32_t avl_val   = 4u;
  asm volatile(
      ".insn r 0b1010111, 0b111, 0b1000010, x0, %[mtype], %[vtype]\n"  // msetmtype x0, mtype, vtype
      ".insn r 0b1010111, 0b111, 0b1000100, x0, %[avl], x0\n"          // msettn x0, avl
      ".balign 16\n"
      ".word %[insn]\n"
      "addi %[younger_probe], %[younger_probe], 1\n"
      : [younger_probe] "+r"(younger_probe), "+m"(trap_count), "=m"(last_mcause), "=m"(last_mtval)
      : [mtype] "r"(mtype_val), [vtype] "r"(vtype_val), [avl] "r"(avl_val), [insn] "i"(kInsn)
      : "vl", "vtype");
  return younger_probe;
}
}  // extern "C++"

// SEW=8 (mtwiden=3, KMAX=4) vtmmu.tvv with vs2=v2 in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtmmu_sew8_vs2_v2_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4083u, /*kVtype=*/0x000u,
                             ZvtWord(0x3C, /*vs2=*/2, /*rs1=*/16, 0, 0, kZvtOpcodeOpVe)>();
}

// SEW=16 (mtwiden=2, LMUL=2) vtmmu.tvv with odd vs2=v3 in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtmmu_sew16_odd_vs2_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4042u, /*kVtype=*/0x008u,
                             ZvtWord(0x3C, /*vs2=*/3, /*rs1=*/16, 0, 0, kZvtOpcodeOpVe)>();
}

// SEW=16 with mtwiden=1 (valid mtype for vtzero) vtmmu.tvv in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtmmu_sew16_mtwiden1_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4041u, /*kVtype=*/0x008u,
                             ZvtWord(0x3C, /*vs2=*/2, /*rs1=*/18, 0, 0, kZvtOpcodeOpVe)>();
}

// SEW=16, mtwiden=2 with altfmt=0 (invalid for BF16 vtfmm.alt) in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtfmm_bf16_altfmt0_packet_trap) {
  unconfigured_younger_count = RunOpVePacketTrapProbe</*kMtype=*/0x4042u, /*kVtype=*/0x008u,
                                                      ZvtMatmulFpWord(/*tile=*/0, /*alt=*/true)>();
}

// TEW=32 (SEW=8, mtwiden=3) vtzero of mt1 in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtzero_misaligned_tile_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4083u, /*kVtype=*/0x000u, ZvtVtzeroWord(/*tile=*/1)>();
}

// SEW=16 (mtwiden=2, LMUL=2) vtmv.v.t to v5 in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtmv_v_t_odd_vd_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4042u, /*kVtype=*/0x008u,
                             ZvtWord(0x10, 31, /*rs1=*/10, 6, /*rd=*/5, kZvtOpcodeOpV)>();
}

// SEW=16 (mtwiden=2, LMUL=2) vtmv.t.v from v5 in Slot 0 + scalar ALU in Slot 1.
VME_SUBTEST(vtmv_t_v_odd_vs2_packet_trap) {
  unconfigured_younger_count =
      RunOpVePacketTrapProbe</*kMtype=*/0x4042u, /*kVtype=*/0x008u,
                             ZvtWord(0x17, /*vs2=*/5, /*rs1=*/10, 6, 0, kZvtOpcodeOpV)>();
}

// vtzero with vstart != 0 raises synchronous illegal-instruction trap
// without modifying tile contents or allowing younger scalar instructions in
// the same packet to execute ahead.
VME_SUBTEST(vtzero_nonzero_vstart_packet_trap) {
  uint32_t younger_probe = 0;
  uint32_t tile_after    = 0;
  asm volatile(
      "li x6, 0x4001 \n"
      "li x9, 0x010 \n"
      ".word 0x84937057 \n"  // msetmtype x6, x9 (SEW32, mtwiden=1, tm=16)
      "li x10, 16 \n"
      ".word 0x880575D7 \n"  // msettn x11, x10 (vl=16)
      "li x13, 0x12345678 \n"
      "vmv.v.x v4, x13 \n"
      "li x14, 0 \n"
      ".insn r 0b1010111, 0b110, 0b0101111, x0, x14, x4 \n"  // vtmv.t.v mt0 row 0 <- 0x12345678
      "li x12, 1 \n"
      "csrw vstart, x12 \n"
      ".balign 16 \n"
      ".word 0x43E06057 \n"  // vtzero mt0 (must trap with vstart == 1; mt0 must stay intact)
      "addi %[younger_probe], %[younger_probe], 1 \n"
      "csrw vstart, x0 \n"
      "vmv.v.i v8, 0 \n"
      ".insn r 0b1010111, 0b110, 0b0100001, x8, x14, x31 \n"  // vtmv.v.t v8 <- mt0 row 0
      "vmv.x.s %[tile_after], v8 \n"
      : [younger_probe] "+r"(younger_probe), [tile_after] "=r"(tile_after)
      :
      : "x6", "x9", "x10", "x11", "x12", "x13", "x14", "v4", "v5", "v6", "v7", "v8", "v9", "v10",
        "v11", "vl", "vtype");
  unconfigured_younger_count = younger_probe;
  unconfigured_rd_after_trap = tile_after;
}

// vtdiscard with vstart != 0 raises synchronous illegal-instruction trap
// without clearing mstatus.MS or allowing younger scalar instructions in the
// same packet to execute ahead.
VME_SUBTEST(vtdiscard_nonzero_vstart_packet_trap) {
  uint32_t younger_probe = 0;
  uint32_t mstatus_after = 0;
  asm volatile(
      "li x6, 0x4083 \n"
      "li x9, 0x000 \n"
      ".word 0x84937057 \n"  // msetmtype x6, x9 (SEW8, mtwiden=3)
      "li x10, 4 \n"
      ".word 0x880575D7 \n"  // msettn x11, x10
      ".word 0x43E06057 \n"  // vtzero mt0 (dirties mstatus.MS -> Dirty=3)
      "li x12, 1 \n"
      "csrw vstart, x12 \n"
      ".balign 16 \n"
      ".word 0x43C06057 \n"  // vtdiscard (must trap with vstart == 1; MS must stay Dirty=3)
      "addi %[younger_probe], %[younger_probe], 1 \n"
      "csrw vstart, x0 \n"
      "csrr %[mstatus_after], mstatus \n"
      : [younger_probe] "+r"(younger_probe), [mstatus_after] "=r"(mstatus_after)
      :
      : "x6", "x9", "x10", "x11", "x12", "vl", "vtype");
  unconfigured_younger_count = younger_probe;
  unconfigured_rd_after_trap = (mstatus_after >> 29) & 0x3u;
}

volatile test_func_t test_fn __attribute__((section(".data"))) = nullptr;

int main(int argc, char **argv) {
  asm volatile("csrw mtvec, %[isr]" ::[isr] "r"((uint32_t)(&isr_handler)));

  trap_count  = 0;
  last_mcause = 0;

  if (test_fn != nullptr) {
    test_fn();
  } else {
    for (const test_func_t *fn = __start_vme_subtests; fn < __stop_vme_subtests; ++fn) {
      (*fn)();
    }
  }

  return 0;
}

}  // extern "C"
