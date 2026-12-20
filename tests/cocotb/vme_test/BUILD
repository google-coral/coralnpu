# Copyright 2026 Google LLC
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

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("//rules:coco_tb.bzl", "cocotb_test_suite")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:utils.bzl", "template_rule")
load(
    "//tests/cocotb:build_defs.bzl",
    "VCS_BUILD_ARGS",
    "VCS_DEFINES",
    "VCS_TEST_ARGS",
)

package(default_visibility = ["//visibility:public"])

exports_files([
    "vme_power_bench.py",
])

VME_TEST_TESTCASES = [
    "vme_mset_csr_test",
    "vme_matmul_int8_test",
    "vme_matmul_int16_test",
    "vme_matmul_bf16_test",
    "vme_matmul_fp32_test",
    "vme_decode_test",
    "vme_mtwiden_test",
    "vme_load_store_test",
    "vme_transpose_test",
    "vme_msettk_clamp_test",
    "vme_msettm_clamp_test",
    "vme_msettm_matmul_test",
    "vme_altfmt_test",
    "vme_vset_mtype_reset_test",
    "vme_mset_retire_test",
    "vme_mset_vtmmu_sequence_test",
    "vme_mstatus_ms_test",
    "vme_msettn_msettype_test",
    "vme_misaligned_load_store_test",
    "vme_tile_punning_test",
]

template_rule(
    coralflow_test,
    {
        "vme_test": {
            "hdl_toplevel": "VmeCoreMiniAxi",
            "targets": [
                "verilator",
                "vcs",
                "uvm",
            ],
            "uvm_batch": True,
        },
        "vme_test_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_fflags_clear_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_misaligned_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_tile_punning_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    shard_count = 4,
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

template_rule(
    coralflow_test,
    {
        "vme_rvvi_retire_test": {
            "hdl_toplevel": "VmeCoreMiniAxi",
            "targets": [
                "verilator",
                "vcs",
                "uvm",
            ],
        },
        "vme_rvvi_retire_test_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "medium",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
    ],
    testcases = [
        "vme_rvvi_mtype_retire_test",
        "vme_rvvi_v0_writeback_test",
    ],
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

_VME_POWER_BENCH_ELFS = [
    ":vme_gemm_fp32_32x64x32_2x2_tile_power_bench.elf",
    ":vme_gemm_int8_32x256x32_2x2_tile_power_bench.elf",
]

cocotb_test_suite(
    name = "vme_gemm_int8_32x256x32_power_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = ["int8_32x256x32"],
    tests_kwargs = {
        "waves": False,
        "hdl_toplevel": "VmeCoreMiniAxi",
        "seed": "42",
        "tags": ["manual"],
        "test_module": ["vme_power_bench.py"],
        "deps": [
            "//coralnpu_test_utils:core_mini_axi_sim_interface",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            requirement("tqdm"),
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": _VME_POWER_BENCH_ELFS,
        "size": "medium",
    },
    vcs_add_ci_tags = False,
    vcs_build_args = VCS_BUILD_ARGS,
    vcs_data = _VME_POWER_BENCH_ELFS + [
        "//tests/cocotb:coverage_exclude.cfg",
        "//hdl/verilog:dpi_files",
    ],
    vcs_defines = dict(
        VCS_DEFINES,
        ZVTBF16FMM_ON = "",
        ZVTI16I32MM_ON = "",
        ZVT_ON = "",
    ),
    vcs_test_args = VCS_TEST_ARGS,
    vcs_verilog_sources = [
        "//hdl/chisel/src/coralnpu/prod:vme_core_mini_axi_prod_cc_library_verilog",
    ],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_model",
)

cocotb_test_suite(
    name = "vme_gemm_fp32_32x64x32_power_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = ["fp32_32x64x32"],
    tests_kwargs = {
        "waves": False,
        "hdl_toplevel": "VmeCoreMiniAxi",
        "seed": "42",
        "tags": ["manual"],
        "test_module": ["vme_power_bench.py"],
        "deps": [
            "//coralnpu_test_utils:core_mini_axi_sim_interface",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            requirement("tqdm"),
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": _VME_POWER_BENCH_ELFS,
        "size": "medium",
    },
    vcs_add_ci_tags = False,
    vcs_build_args = VCS_BUILD_ARGS,
    vcs_data = _VME_POWER_BENCH_ELFS + [
        "//tests/cocotb:coverage_exclude.cfg",
        "//hdl/verilog:dpi_files",
    ],
    vcs_defines = dict(
        VCS_DEFINES,
        ZVTBF16FMM_ON = "",
        ZVTI16I32MM_ON = "",
        ZVT_ON = "",
    ),
    vcs_test_args = VCS_TEST_ARGS,
    vcs_verilog_sources = [
        "//hdl/chisel/src/coralnpu/prod:vme_core_mini_axi_prod_cc_library_verilog",
    ],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_model",
)

# Split-flow VCS RTL FSDB waveform targets for PrimeTime RTL power estimation.
# Emits buildable VcsSimulationInfo targets:
#   //tests/cocotb/vme_test:vcs_vme_gemm_power_500mhz_fsdb_int8_32x256x32_run
#   //tests/cocotb/vme_test:vcs_vme_gemm_power_500mhz_fsdb_fp32_32x64x32_run
cocotb_test_suite(
    name = "vme_gemm_power_500mhz_fsdb",
    add_ci_tags = False,
    name_fsdb_after_test = True,
    simulators = ["vcs"],
    split_build_test = True,
    testcases = [
        "int8_32x256x32",
        "fp32_32x64x32",
    ],
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniAxi",
        "tags": ["manual"],
        "waves": True,
        "seed": "42",
        "test_module": ["vme_power_bench.py"],
        "deps": [
            "//coralnpu_test_utils:core_mini_axi_sim_interface",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            requirement("tqdm"),
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": _VME_POWER_BENCH_ELFS,
        "size": "large",
        "extra_env": [
            "CORALFLOW_TARGET=vcs",
            "CORALFLOW_HIGHMEM=0",
        ],
    },
    vcs_build_args = VCS_BUILD_ARGS + ["+vcs+fsdbon"],
    vcs_data = _VME_POWER_BENCH_ELFS + [
        "//hdl/verilog:dpi_files",
        "//tests/cocotb:coverage_exclude.cfg",
        "//tests/cocotb:xprop.cfg",
    ],
    vcs_defines = dict(
        VCS_DEFINES,
        ZVTBF16FMM_ON = "",
        ZVTI16I32MM_ON = "",
        ZVT_ON = "",
    ),
    vcs_test_args = VCS_TEST_ARGS + [
        "+vcs+fsdbon",
        "+fsdb+mda",
        "+fsdb+struct",
        "+CLOCK_NS=2.0",
    ],
    vcs_verilog_sources = ["//hdl/chisel/src/coralnpu/prod:vme_core_mini_axi_prod_cc_library_verilog"],
)

coralnpu_v2_binary(
    name = "vme_rvvi_mtype_retire_test",
    srcs = ["vme_rvvi_mtype_retire_test.S"],
)

coralnpu_v2_binary(
    name = "vme_rvvi_v0_writeback_test",
    srcs = ["vme_rvvi_v0_writeback_test.S"],
)

coralnpu_v2_binary(
    name = "vme_altfmt_test",
    srcs = ["vme_altfmt_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mset_test",
    srcs = ["vme_mset_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_matmul_test",
    srcs = ["vme_matmul_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_decode_test",
    srcs = ["vme_decode_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_fflags_clear_test",
    srcs = ["vme_fflags_clear_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mtwiden_test",
    srcs = ["vme_mtwiden_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_load_store_test",
    srcs = ["vme_load_store_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_tile_punning_test",
    srcs = ["vme_tile_punning_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_transpose_test",
    srcs = ["vme_transpose_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_vset_mtype_reset_test",
    srcs = ["vme_vset_mtype_reset_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mset_vtmmu_sequence_test",
    srcs = ["vme_mset_vtmmu_sequence_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mstatus_ms_test",
    srcs = ["vme_mstatus_ms_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_scalar_tile_stall_test",
    srcs = ["vme_scalar_tile_stall_test.S"],
    crt = False,
)

coralnpu_v2_binary(
    name = "vme_misaligned_test",
    srcs = ["vme_misaligned_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_gemm_int8_32x256x32_2x2_tile_power_bench",
    srcs = ["vme_gemm_int8_power_bench.cc"],
    hdrs = [
        "vme_gemm_int8_kernel.h",
        "vme_test_utils.h",
    ],
    copts = [
        "-std=c++20",
        "-O3",
    ],
)

coralnpu_v2_binary(
    name = "vme_gemm_fp32_32x64x32_2x2_tile_power_bench",
    srcs = ["vme_gemm_fp32_power_bench.cc"],
    hdrs = [
        "vme_gemm_fp32_kernel.h",
        "vme_test_utils.h",
    ],
    copts = [
        "-std=c++20",
        "-O3",
    ],
)
