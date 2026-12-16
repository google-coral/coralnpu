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

// Directed test for RVV 1.0 §3.8 vcsr (0x00F) combined vector control and
// status CSR:
//   - csrrw / csrrs / csrrc / csrrwi / csrrsi / csrrci on vcsr (0x00F)
//   - Upper-bit WARL masking (bits [31:3] read as 0)
//   - Exact cross-aliasing with vxrm (0x00A, bits [2:1]) and vxsat (0x009, [0])
//   - Rounding-mode effect on vaadd.vv across all four vxrm encodings
//   - Saturation flag visibility in vcsr[0] after vsadd.vv
//   - mstatus.VS dirtying on vcsr writes and preservation on read-only accesses

#include <stdint.h>

extern "C" {

struct VcsrAccessResults {
  uint32_t trap_count;
  uint32_t trap_mcause;
  uint32_t vcsr_after_write6;
  uint32_t vxrm_after_write6;
  uint32_t vxsat_after_write6;
  uint32_t vcsr_after_all_ones;
  uint32_t vcsr_after_csrrs_1;
  uint32_t vcsr_after_csrrc_2;
  uint32_t vcsr_from_split_writes;
  uint32_t vcsr_after_sat_add;
  uint32_t vxsat_after_sat_add;
  uint32_t vaadd_lane0[4];
  uint32_t vaadd_lane1[4];
  uint32_t mstatus_after_readonly_csrrs;
  uint32_t mstatus_after_csrw_vcsr;
  uint32_t mstatus_after_readonly_csrci;
  uint32_t mstatus_after_csrsi_vcsr;
  uint32_t mstatus_after_csrrs_zero_reg;
};

volatile VcsrAccessResults vcsr_results __attribute__((section(".data"))) = {};

int8_t vec_a[16] __attribute__((section(".data"), aligned(16))) = {
    1, 0, 100, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
};
int8_t vec_b[16] __attribute__((section(".data"), aligned(16))) = {
    2, 1, 100, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
};
int8_t vec_out[16] __attribute__((section(".data"), aligned(16))) = {};

}  // extern "C"

asm(R"(
  .pushsection .text
  .p2align 2
  .global vcsr_access_trap_handler
vcsr_access_trap_handler:
  addi sp, sp, -16
  sw   t0, 0(sp)
  sw   t1, 4(sp)

  la   t0, vcsr_results
  lw   t1, 0(t0)
  addi t1, t1, 1
  sw   t1, 0(t0)

  csrr t1, mcause
  sw   t1, 4(t0)

  csrr t1, mepc
  addi t1, t1, 4
  csrw mepc, t1

  lw   t0, 0(sp)
  lw   t1, 4(sp)
  addi sp, sp, 16
  mret
  .popsection
)");

extern "C" void vcsr_access_trap_handler(void);

namespace {

constexpr uint32_t kMstatusClean = 0x00005c00U;  // FS=2, MPP=3, VS=2, SD=0

inline uint32_t ReadVcsr() {
  uint32_t val = 0;
  asm volatile("csrr %0, 0x00f" : "=r"(val));
  return val;
}

inline uint32_t ReadVxrm() {
  uint32_t val = 0;
  asm volatile("csrr %0, vxrm" : "=r"(val));
  return val;
}

inline uint32_t ReadVxsat() {
  uint32_t val = 0;
  asm volatile("csrr %0, vxsat" : "=r"(val));
  return val;
}

inline uint32_t ReadMstatus() {
  uint32_t val = 0;
  asm volatile("csrr %0, mstatus" : "=r"(val));
  return val;
}

inline void WriteMstatus(uint32_t val) { asm volatile("csrw mstatus, %0" : : "r"(val)); }

}  // namespace

int main() {
  uintptr_t handler = reinterpret_cast<uintptr_t>(&vcsr_access_trap_handler);
  asm volatile("csrw mtvec, %0" : : "r"(handler));

  // 1. Write 6 (vxrm=3, vxsat=0) via csrrw and verify aliasing with vxrm/vxsat.
  uint32_t val6 = 6;
  asm volatile("csrrw zero, 0x00f, %0" : : "r"(val6));
  vcsr_results.vcsr_after_write6  = ReadVcsr();
  vcsr_results.vxrm_after_write6  = ReadVxrm();
  vcsr_results.vxsat_after_write6 = ReadVxsat();

  // 2. Write all-ones and verify upper bits [31:3] read back zero (0x7).
  uint32_t all_ones = 0xffffffffU;
  asm volatile("csrrw zero, 0x00f, %0" : : "r"(all_ones));
  vcsr_results.vcsr_after_all_ones = ReadVcsr();

  // 3. Bit-set and bit-clear on vcsr: csrrwi 6, csrrs 1 -> 7, csrrc 2 -> 5.
  asm volatile("csrrwi zero, 0x00f, 6");
  uint32_t set_mask = 1;
  asm volatile("csrrs zero, 0x00f, %0" : : "r"(set_mask));
  vcsr_results.vcsr_after_csrrs_1 = ReadVcsr();

  uint32_t clr_mask = 2;
  asm volatile("csrrc zero, 0x00f, %0" : : "r"(clr_mask));
  vcsr_results.vcsr_after_csrrc_2 = ReadVcsr();

  // 4. Write vxrm=1 and vxsat=1 independently; verify vcsr reads 0b011 (3).
  asm volatile("csrrwi zero, vxrm, 1");
  asm volatile("csrrwi zero, vxsat, 1");
  vcsr_results.vcsr_from_split_writes = ReadVcsr();

  // 5. Verify vaadd.vv honors all 4 vxrm modes written through vcsr, placing
  //    vaadd.vv immediately after csrrw 0x00f to exercise 1-cycle forwarding.
  //    Lane 0: (1 + 2) >> 1 = 1.5 -> rnu=2, rne=2, rdn=1, rod=1
  //    Lane 1: (0 + 1) >> 1 = 0.5 -> rnu=1, rne=0, rdn=0, rod=1
  for (uint32_t rm = 0; rm < 4; ++rm) {
    uint32_t vcsr_val = rm << 1;
    asm volatile(
        "li t0, 4\n\t"
        "vsetvli zero, t0, e8, m1, ta, ma\n\t"
        "vle8.v v1, (%[a])\n\t"
        "vle8.v v2, (%[b])\n\t"
        "csrrw zero, 0x00f, %[vcsr_val]\n\t"
        "vaadd.vv v3, v1, v2\n\t"
        "vse8.v v3, (%[out])\n\t"
        :
        : [vcsr_val] "r"(vcsr_val), [a] "r"(vec_a), [b] "r"(vec_b), [out] "r"(vec_out)
        : "t0", "memory");
    vcsr_results.vaadd_lane0[rm] = static_cast<uint32_t>(static_cast<uint8_t>(vec_out[0]));
    vcsr_results.vaadd_lane1[rm] = static_cast<uint32_t>(static_cast<uint8_t>(vec_out[1]));
  }

  // 6. Clear vcsr to 0x4 (vxrm=2, vxsat=0), run saturating vsadd.vv (100+100),
  //    and verify vcsr[0] (vxsat) becomes 1 while vxrm=2 is preserved (0x5).
  asm volatile(
      "csrrwi zero, 0x00f, 4\n\t"
      "li t0, 4\n\t"
      "vsetvli zero, t0, e8, m1, ta, ma\n\t"
      "vle8.v v1, (%[a])\n\t"
      "vle8.v v2, (%[b])\n\t"
      "vsadd.vv v3, v1, v2\n\t"
      :
      : [a] "r"(vec_a), [b] "r"(vec_b)
      : "t0", "memory");
  vcsr_results.vcsr_after_sat_add  = ReadVcsr();
  vcsr_results.vxsat_after_sat_add = ReadVxsat();

  // 7. mstatus.VS dirtying semantics on vcsr read vs write.
  WriteMstatus(kMstatusClean);
  (void)ReadVcsr();
  vcsr_results.mstatus_after_readonly_csrrs = ReadMstatus();

  asm volatile("csrrw zero, 0x00f, zero");
  vcsr_results.mstatus_after_csrw_vcsr = ReadMstatus();

  WriteMstatus(kMstatusClean);
  asm volatile("csrrci zero, 0x00f, 0");
  vcsr_results.mstatus_after_readonly_csrci = ReadMstatus();

  asm volatile("csrrsi zero, 0x00f, 1");
  vcsr_results.mstatus_after_csrsi_vcsr = ReadMstatus();

  // Per Zicsr §7.1, csrrs with rs1 != x0 writes even when the source value is 0.
  WriteMstatus(kMstatusClean);
  asm volatile(
      "mv t0, zero\n\t"
      "csrrs zero, 0x00f, t0\n\t"
      :
      :
      : "t0");
  vcsr_results.mstatus_after_csrrs_zero_reg = ReadMstatus();

  return 0;
}
