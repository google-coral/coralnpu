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

load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:utils.bzl", "template_rule")

CSR_TEST_TESTCASES = [
    "csr_read_write_test",
    "csr_mcountinhibit_test",
    "csr_readonly_shadow_test",
]

template_rule(
    coralflow_test,
    {
        "csr_test": {
            "hdl_toplevel": "CoreMiniAxi",
            "targets": [
                "verilator",
                "vcs",
                "uvm",
            ],
        },
        "csr_test_vme_icache": {
            "hdl_toplevel": "VmeCoreMiniICacheAxi",
            "targets": [
                "verilator",
                "vcs",
            ],
        },
    },
    size = "medium",
    srcs = ["csr_test_bench.py"],
    data = [
        ":csr_mcountinhibit_program.elf",
        ":csr_readonly_shadow_program.elf",
    ],
    elf = ":csr_test_program.elf",
    exclude_testcases = {
        "uvm": [
            "csr_mcountinhibit_test",
            "csr_readonly_shadow_test",
        ],
    },
    testcases = CSR_TEST_TESTCASES,
    deps = [
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralnpu_v2_binary(
    name = "csr_test_program",
    srcs = ["csr_test_program.cc"],
    visibility = ["//visibility:public"],
)

coralnpu_v2_binary(
    name = "csr_mcountinhibit_program",
    srcs = ["csr_mcountinhibit_program.cc"],
)

coralnpu_v2_binary(
    name = "csr_readonly_shadow_program",
    srcs = ["csr_readonly_shadow_program.cc"],
)
