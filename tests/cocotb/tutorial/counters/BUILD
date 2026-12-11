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

load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:utils.bzl", "template_rule")

package(default_visibility = ["//visibility:public"])

coralnpu_v2_binary(
    name = "inst_cycle_counter_example",
    srcs = ["inst_cycle_counter_example.cc"],
    hdrs = ["//sw/utils:utils.h"],
)

coralnpu_v2_binary(
    name = "inst_cycle_counter_example_highmem",
    srcs = ["inst_cycle_counter_example.cc"],
    hdrs = ["//sw/utils:utils.h"],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
)

TEST_CASES = [
    "inst_cycle_counter_test",
]

template_rule(
    coralflow_test,
    {
        "cocotb_counter_test": {
            "data": [":inst_cycle_counter_example_highmem.elf"],
            "hdl_toplevel": "RvvCoreMiniAxi",
            "targets": [
                "verilator",
                "vcs",
                "uvm",
                "nexus_fpga",
            ],
        },
        "cocotb_counter_test_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "medium",
    srcs = ["cocotb_counter_test.py"],
    elf = ":inst_cycle_counter_example.elf",
    testcases = TEST_CASES,
    deps = [
        "@rules_python//python/runfiles",
    ],
)
