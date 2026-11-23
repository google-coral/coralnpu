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
load("//rules:coco_tb.bzl", "cocotb_test_suite", "vcs_cocotb_model", "verilator_cocotb_model")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:utils.bzl", "template_rule")
load(
    "//tests/cocotb:build_defs.bzl",
    "VCS_BUILD_ARGS",
    "VCS_DEFINES",
    "VCS_TEST_ARGS",
    "VERILATOR_BUILD_ARGS",
)

package(default_visibility = ["//visibility:public"])

VCS_VERILOG = "//hdl/chisel/src/coralnpu:vme_core_mini_verification_axi_cc_library_verilog"

VCS_MODEL = ":vme_core_mini_verification_axi_vcs_model"

PRODUCT_MODEL = "//tests/cocotb:vme_core_mini_axi_model"

PRODUCT_VCS_MODEL = "//tests/cocotb:vme_core_mini_axi_vcs_model"

PRODUCT_VERILOG = "//hdl/chisel/src/coralnpu:vme_core_mini_axi_cc_library_verilog"

vcs_cocotb_model(
    name = "vme_core_mini_verification_axi_vcs_model",
    build_args = VCS_BUILD_ARGS + [
        "-debug_access+r+w+wn+f+fn+cbk",
    ],
    data = [
        "//tests/cocotb:xprop.cfg",
        "@coralnpu_hw//hdl/verilog:dpi_files",
    ],
    defines = dict(
        VCS_DEFINES,
        ZVTBF16FMM_ON = "",
        ZVTI16I32MM_ON = "",
        ZVT_ON = "",
    ),
    hdl_toplevel = "VmeCoreMiniVerificationAxi",
    tags = [
        "manual",
        "rtl",
        "vcs",
    ],
    verilog_sources = [VCS_VERILOG],
)

template_rule(
    verilator_cocotb_model,
    {
        "vme_core_mini_verification_axi_model": {
            "cflags": VERILATOR_BUILD_ARGS + [
                "-DZVT_ON",
                "-DZVTBF16FMM_ON",
                "-DZVTI16I32MM_ON",
            ],
            "hdl_toplevel": "VmeCoreMiniVerificationAxi",
            "verilog_source": "//hdl/chisel/src/coralnpu:VmeCoreMiniVerificationAxi.sv",
        },
    },
    trace = False,
    vlt_tpl = "rvvi.vlt.tpl",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

py_library(
    name = "tb",
    srcs = glob(["tb/*.py"]),
    imports = ["."],
    deps = [
        "//coralnpu_test_utils:core_mini_axi_sim_interface",
        "//coralnpu_test_utils:dispatch_verifier",
        requirement("numpy"),
    ],
)

py_test(
    name = "tb_unit_test",
    srcs = ["tb_unit_test.py"],
    deps = [
        ":tb",
        "//coralnpu_test_utils:dispatch_verifier",
        requirement("numpy"),
    ],
)

coralnpu_v2_binary(
    name = "vwmul",
    srcs = ["programs/vwmul.cc"],
)

coralnpu_v2_binary(
    name = "irq_smoke",
    srcs = ["programs/irq_smoke.cc"],
)

coralnpu_v2_binary(
    name = "ext_mem",
    srcs = ["programs/ext_mem.cc"],
)

# BEGIN_TESTCASES_FOR_smoke_test
SMOKE_TESTCASES = [
    "smoke_vwmul",
]
# END_TESTCASES_FOR_smoke_test

# Every suite except cosim_test runs on both simulators. The Verilator
# targets are <suite>_<testcase> and run by default; the VCS targets are
# vcs_<suite>_<testcase>, tagged "vcs", and only run with --config=vcs.

cocotb_test_suite(
    name = "smoke_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = SMOKE_TESTCASES,
    testcases_vname = "SMOKE_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniVerificationAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["smoke_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "//coralnpu_test_utils:dispatch_verifier",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [":vwmul.elf"],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = VCS_MODEL,
    vcs_verilog_sources = [VCS_VERILOG],
    verilator_model = ":vme_core_mini_verification_axi_model",
)

cocotb_test_suite(
    name = "smoke_product_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = SMOKE_TESTCASES,
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["smoke_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "//coralnpu_test_utils:dispatch_verifier",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [":vwmul.elf"],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = PRODUCT_VCS_MODEL,
    vcs_verilog_sources = [PRODUCT_VERILOG],
    verilator_model = PRODUCT_MODEL,
)

# BEGIN_TESTCASES_FOR_axi_agent_test
AXI_AGENT_TESTCASES = [
    "axi_write_read_back",
    "axi_slave_rw_random",
    "axi_master_ext_mem",
    "axi_slave_csr",
]
# END_TESTCASES_FOR_axi_agent_test

cocotb_test_suite(
    name = "axi_agent_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = AXI_AGENT_TESTCASES,
    testcases_vname = "AXI_AGENT_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniVerificationAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["axi_agent_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "//coralnpu_test_utils:dispatch_verifier",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [
            ":ext_mem.elf",
            ":vwmul.elf",
        ],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = VCS_MODEL,
    vcs_verilog_sources = [VCS_VERILOG],
    verilator_model = ":vme_core_mini_verification_axi_model",
)

cocotb_test_suite(
    name = "axi_agent_product_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = AXI_AGENT_TESTCASES,
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["axi_agent_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "//coralnpu_test_utils:dispatch_verifier",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [
            ":ext_mem.elf",
            ":vwmul.elf",
        ],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = PRODUCT_VCS_MODEL,
    vcs_verilog_sources = [PRODUCT_VERILOG],
    verilator_model = PRODUCT_MODEL,
)

# BEGIN_TESTCASES_FOR_cosim_test
COSIM_TESTCASES = [
    "rvvi_trace",
    "vwmul_cosim",
]
# END_TESTCASES_FOR_cosim_test

cocotb_test_suite(
    name = "cosim_test",
    simulators = [
        "verilator",
    ],
    testcases = COSIM_TESTCASES,
    testcases_vname = "COSIM_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniVerificationAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["cosim_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "//sw/coralnpu_sim:coralnpu_v2_sim_utils_lib",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [":vwmul.elf"],
        "size": "medium",
    },
    verilator_model = ":vme_core_mini_verification_axi_model",
)

# BEGIN_TESTCASES_FOR_irq_test
IRQ_TESTCASES = [
    "irq_external",
    "irq_software",
    "irq_timer",
]
# END_TESTCASES_FOR_irq_test

cocotb_test_suite(
    name = "irq_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = IRQ_TESTCASES,
    testcases_vname = "IRQ_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniVerificationAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["irq_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [":irq_smoke.elf"],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = VCS_MODEL,
    vcs_verilog_sources = [VCS_VERILOG],
    verilator_model = ":vme_core_mini_verification_axi_model",
)

cocotb_test_suite(
    name = "irq_product_test",
    simulators = [
        "verilator",
        "vcs",
    ],
    testcases = IRQ_TESTCASES,
    tests_kwargs = {
        "hdl_toplevel": "VmeCoreMiniAxi",
        "waves": False,
        "seed": "42",
        "test_module": ["irq_test.py"],
        "deps": [
            ":tb",
            "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
            "@bazel_tools//tools/python/runfiles",
        ],
        "data": [":irq_smoke.elf"],
        "size": "medium",
        "vcs_size": "large",
        "vcs_tags": [
            "rtl",
            "vcs",
        ],
        "vcs_test_args": VCS_TEST_ARGS,
    },
    vcs_model = PRODUCT_VCS_MODEL,
    vcs_verilog_sources = [PRODUCT_VERILOG],
    verilator_model = PRODUCT_MODEL,
)
