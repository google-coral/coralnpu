# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:utils.bzl", "template_rule")

package(default_visibility = ["//visibility:public"])

template_rule(
    coralnpu_v2_binary,
    {
        "rvv_add": {
            "srcs": ["rvv_add.S"],
        },
        "rvv_load": {
            "srcs": ["rvv_load.S"],
        },
        "vcsr_test": {
            "srcs": ["vcsr_test.cc"],
        },
        "vcompress_test": {
            "srcs": ["vcompress_test.cc"],
        },
        "vcpop_exception_test": {
            "srcs": ["vcpop_exception_test.cc"],
        },
        "vcpop_test": {
            "srcs": ["vcpop_test.cc"],
        },
        "vfirst_test": {
            "srcs": ["vfirst_test.cc"],
        },
        "vgather": {
            "srcs": ["vgather.cc"],
        },
        "vrgather_test": {
            "srcs": ["vrgather_test.cc"],
        },
        "vill_test": {
            "srcs": ["vill_test.cc"],
        },
        "vill_whole_reg_test": {
            "srcs": ["vill_whole_reg_test.cc"],
        },
        "viota_test": {
            "srcs": ["viota_test.cc"],
        },
        "vmsbf_test": {
            "srcs": ["vmsbf_test.cc"],
        },
        "vmsif_test": {
            "srcs": ["vmsif_test.cc"],
        },
        "vmsof_test": {
            "srcs": ["vmsof_test.cc"],
        },
        "vsetvl_test": {
            "srcs": ["vsetvl_test.cc"],
        },
        "vslide": {
            "srcs": ["vslide.cc"],
        },
        "vslide_boundary_test": {
            "srcs": ["vslide_boundary_test.cc"],
        },
        "vslide_unsigned_offset_test": {
            "srcs": ["vslide_unsigned_offset_test.S"],
        },
        "vstart_store": {
            "srcs": ["vstart_store.S"],
        },
        "vstart_test": {
            "srcs": ["vstart_test.cc"],
        },
        "rvv_small_loop_test": {
            "srcs": ["rvv_small_loop_test.S"],
        },
        "rvv_flush_race_test": {
            "srcs": ["rvv_flush_race_test.S"],
        },
        "rvv_vill_loop_trap_test": {
            "srcs": ["rvv_vill_loop_trap_test.S"],
        },
        "rvv_vstart_rob_test": {
            "srcs": ["rvv_vstart_rob_test.S"],
        },
        "rvv_vstart_trap_flush_test": {
            "srcs": ["rvv_vstart_trap_flush_test.S"],
        },
        "rvv_vstart_vmv_scalar_test": {
            "srcs": ["rvv_vstart_vmv_scalar_test.S"],
        },
        "rvv_vstart_vset_test": {
            "srcs": ["rvv_vstart_vset_test.S"],
        },
        "rvv_vfrdiv_test": {
            "srcs": ["rvv_vfrdiv_test.S"],
        },
        "rvv_vl0_v0_corruption_test": {
            "srcs": ["rvv_vl0_v0_corruption_test.S"],
        },
        "rvv_vleff_test": {
            "srcs": ["rvv_vleff_test.S"],
        },
        "rvv_lsu_indexed_short_vl_test": {
            "srcs": ["rvv_lsu_indexed_short_vl_test.S"],
        },
        "rvv_vstart_pipeline_test": {
            "srcs": ["rvv_vstart_pipeline_test.S"],
        },
        "rvv_vstart_dual_dispatch_lsu_test": {
            "srcs": ["rvv_vstart_dual_dispatch_lsu_test.cc"],
        },
        "rvv_vstart_forwarding_debug_test": {
            "srcs": ["rvv_vstart_forwarding_debug_test.cc"],
        },
        "rvv_vstart_forwarding_squash_test": {
            "srcs": ["rvv_vstart_forwarding_squash_test.cc"],
        },
        "rvv_vill_trap_squashed_load_test": {
            "srcs": ["rvv_vill_trap_squashed_load_test.cc"],
        },
        "rvv_reserved_inst_test": {
            "srcs": ["rvv_reserved_inst_test.cc"],
        },
        "vwredsumu_test": {
            "srcs": ["vwredsumu_test.cc"],
        },
        "rvv_mask_tail_test": {
            "srcs": ["rvv_mask_tail_test.S"],
        },
        "rvv_vstart_special_test": {
            "srcs": ["rvv_vstart_special_test.cc"],
        },
        "rvv_vcsr_access_test": {
            "srcs": ["rvv_vcsr_access_test.cc"],
        },
    },
)

filegroup(
    name = "rvv_assem_tests",
    srcs = [
        "rvv_add.elf",
        "rvv_flush_race_test.elf",
        "rvv_load.elf",
        "rvv_lsu_indexed_short_vl_test.elf",
        "rvv_mask_tail_test.elf",
        "rvv_reserved_inst_test.elf",
        "rvv_small_loop_test.elf",
        "rvv_vcsr_access_test.elf",
        "rvv_vfrdiv_test.elf",
        "rvv_vill_loop_trap_test.elf",
        "rvv_vill_trap_squashed_load_test.elf",
        "rvv_vl0_v0_corruption_test.elf",
        "rvv_vleff_test.elf",
        "rvv_vstart_dual_dispatch_lsu_test.elf",
        "rvv_vstart_forwarding_debug_test.elf",
        "rvv_vstart_forwarding_squash_test.elf",
        "rvv_vstart_pipeline_test.elf",
        "rvv_vstart_rob_test.elf",
        "rvv_vstart_special_test.elf",
        "rvv_vstart_trap_flush_test.elf",
        "rvv_vstart_vmv_scalar_test.elf",
        "rvv_vstart_vset_test.elf",
        "vcompress_test.elf",
        "vcpop_exception_test.elf",
        "vcpop_test.elf",
        "vcsr_test.elf",
        "vfirst_test.elf",
        "vgather.elf",
        "vill_test.elf",
        "vill_whole_reg_test.elf",
        "viota_test.elf",
        "vmsbf_test.elf",
        "vmsif_test.elf",
        "vmsof_test.elf",
        "vrgather_test.elf",
        "vsetvl_test.elf",
        "vslide.elf",
        "vslide_boundary_test.elf",
        "vslide_unsigned_offset_test.elf",
        "vstart_store.elf",
        "vstart_test.elf",
        "vwredsumu_test.elf",
    ],
)
