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
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")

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
]

coralflow_test(
    name = "vme_test",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_misaligned_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    targets = [
        "verilator",
        "vcs",
        "uvm",
    ],
    uvm_batch = True,
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralflow_test(
    name = "vme_rvvi_retire_test",
    size = "medium",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = [
        "verilator",
        "vcs",
        "uvm",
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
