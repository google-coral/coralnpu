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

"""Test targets for CoralFlow framework."""

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:utils.bzl", "template_rule")

package(default_visibility = ["//visibility:public"])

template_rule(
    coralflow_test,
    {
        "test_rvv_add": {
            "data": ["//tests/cocotb/rvv/arithmetics:rvv_add_int8_m1_highmem.elf"],
            "hdl_toplevel": "RvvCoreMiniAxi",
        },
        "test_rvv_add_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "large",
    srcs = ["test_rvv_add.py"],
    elf = "//tests/cocotb/rvv/arithmetics:rvv_add_int8_m1.elf",
)

template_rule(
    coralflow_test,
    {
        "test_matmul": {
            "data": ["//tests/cocotb/rvv/ml_ops:rvv_matmul_highmem.elf"],
            "hdl_toplevel": "RvvCoreMiniAxi",
        },
        "test_matmul_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "large",
    srcs = ["test_matmul.py"],
    elf = "//tests/cocotb/rvv/ml_ops:rvv_matmul.elf",
)

template_rule(
    coralflow_test,
    {
        "test_rvv_ml_ops": {
            "exclude_testcases": {
                "uvm": ["rvv_bf16_matmul_c_test"],
            },
            "hdl_toplevel": "RvvCoreMiniAxi",
            "targets": [
                "verilator",
                "vcs",
                "uvm",
                "nexus_fpga",
            ],
        },
        "test_rvv_ml_ops_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "enormous",
    srcs = ["test_rvv_ml_ops.py"],
    elf = "//tests/cocotb/rvv/ml_ops:rvv_mlop_tests",
    shard_count = 5,
    deps = [
        requirement("ml_dtypes"),
    ],
)

py_test(
    name = "runner_test",
    srcs = ["runner_test.py"],
    deps = [
        "//coralnpu_test_utils/coralflow",
    ],
)
