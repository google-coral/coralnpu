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

#include <riscv_vector.h>
#include <stdint.h>

#include "tests/cocotb/rvv/load_store/rvv_lsu_test_utils.h"

size_t vl __attribute__((section(".data")))          = 16;
size_t vtype __attribute__((section(".data")))       = 0;
size_t load_filler __attribute__((section(".data"))) = 0x5a5a5a5au;
RvvSeededMask<16> mask_data __attribute__((section(".data")));
RvvSeededInput<uint8_t, 128> load_data __attribute__((section(".data")));
// Allow load_addr to be overwritten to exercise AXI memory
uint8_t *load_addr __attribute__((section(".data"))) = load_data.data;
uint8_t store_data[128] __attribute__((section(".data")));
uint8_t axi_load_data[256] __attribute__((section(".extbss"), aligned(16), used, retain));

extern "C" {
extern rvv_test_func_t impl;

RVV_SUBTEST(test_unit_load8_ff) {
  asm("vsetvl zero, %[vl], %[vtype];"
      "vlm.v v0, %[mask_data];"
      "vmv.v.x v8, %[load_filler];"
      "vle8ff.v v8, %[load_addr], v0.t;"
      "vse8.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(vl), [vtype] "r"(vtype), [load_filler] "r"(load_filler),
        [mask_data] "A"(mask_data.data),
        [load_addr] "A"(*reinterpret_cast<const uint8_t(*)[128]>(load_addr))
      : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}

RVV_SUBTEST(test_unit_load16_ff) {
  size_t eff_vl    = (impl != nullptr) ? vl : 8;
  size_t eff_vtype = (impl != nullptr) ? vtype : (1u << 3);
  asm("vsetvl zero, %[vl], %[vtype];"
      "vlm.v v0, %[mask_data];"
      "vmv.v.x v8, %[load_filler];"
      "vle16ff.v v8, %[load_addr], v0.t;"
      "vse16.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(eff_vl), [vtype] "r"(eff_vtype), [load_filler] "r"(load_filler),
        [mask_data] "A"(mask_data.data),
        [load_addr] "A"(*reinterpret_cast<const uint16_t(*)[64]>(load_addr))
      : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}

RVV_SUBTEST(test_unit_load32_ff) {
  size_t eff_vl    = (impl != nullptr) ? vl : 4;
  size_t eff_vtype = (impl != nullptr) ? vtype : (2u << 3);
  asm("vsetvl zero, %[vl], %[vtype];"
      "vlm.v v0, %[mask_data];"
      "vmv.v.x v8, %[load_filler];"
      "vle32ff.v v8, %[load_addr], v0.t;"
      "vse32.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(eff_vl), [vtype] "r"(eff_vtype), [load_filler] "r"(load_filler),
        [mask_data] "A"(mask_data.data),
        [load_addr] "A"(*reinterpret_cast<const uint32_t(*)[32]>(load_addr))
      : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}

RVV_SUBTEST(test_unit_load8_ff_unmasked) {
  asm("vsetvl zero, %[vl], %[vtype];"
      "vmv.v.x v8, %[load_filler];"
      "vle8ff.v v8, %[load_addr];"
      "vse8.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(vl), [vtype] "r"(vtype), [load_filler] "r"(load_filler),
        [load_addr] "A"(*reinterpret_cast<const uint8_t(*)[128]>(load_addr))
      : "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}

RVV_SUBTEST(test_unit_load16_ff_unmasked) {
  size_t eff_vl    = (impl != nullptr) ? vl : 8;
  size_t eff_vtype = (impl != nullptr) ? vtype : (1u << 3);
  asm("vsetvl zero, %[vl], %[vtype];"
      "vmv.v.x v8, %[load_filler];"
      "vle16ff.v v8, %[load_addr];"
      "vse16.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(eff_vl), [vtype] "r"(eff_vtype), [load_filler] "r"(load_filler),
        [load_addr] "A"(*reinterpret_cast<const uint16_t(*)[64]>(load_addr))
      : "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}

RVV_SUBTEST(test_unit_load32_ff_unmasked) {
  size_t eff_vl    = (impl != nullptr) ? vl : 4;
  size_t eff_vtype = (impl != nullptr) ? vtype : (2u << 3);
  asm("vsetvl zero, %[vl], %[vtype];"
      "vmv.v.x v8, %[load_filler];"
      "vle32ff.v v8, %[load_addr];"
      "vse32.v v8, %[store_data];"
      : [store_data] "=A"(store_data)
      : [vl] "r"(eff_vl), [vtype] "r"(eff_vtype), [load_filler] "r"(load_filler),
        [load_addr] "A"(*reinterpret_cast<const uint32_t(*)[32]>(load_addr))
      : "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype");
}
}

rvv_test_func_t impl __attribute__((section(".data"))) = nullptr;

int main(int argc, char **argv) {
  rvv_run_subtests(impl, store_data);

  return 0;
}
