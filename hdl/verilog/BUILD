# Copyright 2023 Google LLC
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

load("@rules_cc//cc:defs.bzl", "cc_library", "cc_test")
load("//rules:verilator.bzl", "verilator_cc_library")
load("//rules:verilog.bzl", "verilog_library")

exports_files(
    srcs = [
        "ClockGate.sv",
        "RstSync.sv",
        "Sram.v",
        "TlulAdapterSram.sv",
        "Uart.sv",
        "sram_backdoor.core",
    ],
    visibility = ["//visibility:public"],
)

verilog_library(
    name = "clock_gate",
    srcs = ["ClockGate.sv"],
    visibility = ["//visibility:public"],
)

verilog_library(
    name = "RstSync",
    srcs = ["RstSync.sv"],
    visibility = ["//visibility:public"],
    deps = [
        ":clock_gate",
    ],
)

verilog_library(
    name = "Sram",
    srcs = ["Sram.v"],
    visibility = ["//visibility:public"],
)

filegroup(
    name = "dpi_files",
    srcs = [
        "sram_backdoor.cc",
        "sram_backdoor.h",
    ],
    visibility = ["//visibility:public"],
)

cc_library(
    name = "sram_backdoor",
    srcs = ["sram_backdoor.cc"],
    hdrs = ["sram_backdoor.h"],
    visibility = ["//visibility:public"],
    deps = ["@verilator//:svdpi"],
)

verilog_library(
    name = "sram_test_harness",
    testonly = True,
    srcs = ["SramTestHarness.sv"],
    deps = [
        ":Sram",
        ":clock_gate",
    ],
)

verilator_cc_library(
    name = "sram_test_harness_verilator",
    testonly = True,
    module = ":sram_test_harness",
    module_top = "SramTestHarness",
    systemc = False,
    trace = False,
    vopts = [
        "-Wall",
        "-Wno-UNUSEDPARAM",
    ],
)

cc_test(
    name = "sram_test",
    size = "small",
    srcs = ["sram_test.cc"],
    deps = [
        ":sram_backdoor",
        ":sram_test_harness_verilator",
        "@com_google_googletest//:gtest",
    ],
)
