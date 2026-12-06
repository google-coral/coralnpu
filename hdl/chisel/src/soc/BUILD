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

load("@coralnpu_hw//rules:chisel.bzl", "chisel_binary", "chisel_cc_library", "chisel_library")
load("@coralnpu_hw//rules:coco_tb.bzl", "verilator_cocotb_model")
load("//hdl/chisel/src/coralnpu:flags.bzl", "RVV_CORE_MINI_AXI_VOPTS", "VME_CORE_MINI_AXI_VOPTS")
load(
    "//tests/cocotb:build_defs.bzl",
    "VERILATOR_BUILD_ARGS",
)

package(default_visibility = ["//visibility:public"])

chisel_library(
    name = "crossbar_config_lib",
    srcs = [
        "CrossbarConfig.scala",
        "RawTlulSram.scala",
        "SoCChiselConfig.scala",
        "SoCRecords.scala",
        "TlulSram.scala",
    ],
    deps = [
        "//hdl/chisel/src/bus",
        "//hdl/chisel/src/coralnpu:coralnpu_params",
        "//hdl/chisel/src/coralnpu:coralnpu_scalar",
        "//hdl/chisel/src/coralnpu:srams",
    ],
)

chisel_binary(
    name = "validate_crossbar_config",
    main_class = "coralnpu.soc.CrossbarConfigValidator",
    deps = [":crossbar_config_lib"],
)

chisel_library(
    name = "coralnpu_xbar_lib",
    srcs = ["CoralNPUXbar.scala"],
    deps = [
        ":crossbar_config_lib",
        "//hdl/chisel/src/bus",
        "//hdl/chisel/src/common:sv_generation_utils",
        "//hdl/chisel/src/coralnpu",
        "//hdl/chisel/src/coralnpu:coralnpu_params",
    ],
)

chisel_cc_library(
    name = "coralnpu_xbar_cc_library",
    chisel_lib = ":coralnpu_xbar_lib",
    emit_class = "coralnpu.soc.CoralNPUXbarEmitter",
    module_name = "CoralNPUXbar",
)

chisel_cc_library(
    name = "coralnpu_xbar_testharness_cc_library",
    chisel_lib = ":coralnpu_xbar_lib",
    emit_class = "coralnpu.soc.CoralNPUXbarEmitter",
    gen_flags = ["--enableTestHarness"],
    module_name = "CoralNPUXbarTestHarness",
)

verilator_cocotb_model(
    name = "coralnpu_xbar_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUXbarTestHarness",
    trace = True,
    verilog_source = ":coralnpu_xbar_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

chisel_library(
    name = "coralnpu_chisel_subsystem_lib",
    srcs = ["CoralNPUChiselSubsystem.scala"],
    deps = [
        ":coralnpu_xbar_lib",
        ":crossbar_config_lib",
        "//hdl/chisel/src/bus",
        "//hdl/chisel/src/common:library",
        "//hdl/chisel/src/common:sv_generation_utils",
        "//hdl/chisel/src/coralnpu",
        "//hdl/chisel/src/coralnpu:coralnpu_params",
    ],
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    module_name = "CoralNPUChiselSubsystem",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

# #59: the subsystem with the memory stall counters, for VU47P area and timing.
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_perf_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enablePerfCounters",
        "--moduleName",
        "CoralNPUChiselSubsystemPerf",
    ],
    module_name = "CoralNPUChiselSubsystemPerf",
    tags = ["manual"],
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_64_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--xlen",
        "64",
        "--moduleName",
        "CoralNPUChiselSubsystem64",
    ],
    module_name = "CoralNPUChiselSubsystem64",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystem",
    trace = True,
    verilog_source = "//hdl/chisel/src/soc:CoralNPUChiselSubsystem.sv",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = ["--enableTestHarness"],
    module_name = "CoralNPUChiselSubsystemTestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystemTestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

# Default-size subsystem with the F2 HBM-like external memory latency (see issue #11), for the
# latency calibration test. Same module name scheme as the 64-bit variant.
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_hbm_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enableTestHarness",
        "--extMemReadLatency",
        "68",
        "--extMemWriteLatency",
        "41",
        "--moduleName",
        "CoralNPUChiselSubsystemHbm",
    ],
    module_name = "CoralNPUChiselSubsystemHbmTestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_hbm_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystemHbmTestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_hbm_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

# Highmem testharness with the F2 HBM-like external memory latency, for the tile benchmark (#11).
# The zero-latency counterpart is coralnpu_chisel_subsystem_highmem_testharness_model below.
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_hbm_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enableTestHarness",
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--extMemReadLatency",
        "68",
        "--extMemWriteLatency",
        "41",
        "--moduleName",
        "CoralNPUChiselSubsystemHighmemHbm",
    ],
    module_name = "CoralNPUChiselSubsystemHighmemHbmTestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_highmem_hbm_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystemHighmemHbmTestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_highmem_hbm_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_64_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enableTestHarness",
        "--xlen",
        "64",
        "--moduleName",
        "CoralNPUChiselSubsystem64",
    ],
    module_name = "CoralNPUChiselSubsystem64TestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_64_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystem64TestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_64_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

# Highmem defined to be 1024kB itcm and 1024kB dtcm at this time.
# CSR base address set to 0x200000 for highmem or any non default itcm size
# (default itcm size is itcm 8 / dtcm 32)
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
    ],
    module_name = "CoralNPUChiselSubsystemHighmem",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

# Highmem subsystem whose external SRAM (0x20000000) answers after a fixed delay, modelling the
# AWS F2 HBM path at 250 MHz (about 70 cycles per read, 43 per write; see issue #11). The
# default and highmem subsystems above are unchanged (zero delay). The flags give extra response
# cycles on top of the SRAM's own response time.
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_hbm_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--extMemReadLatency",
        "68",
        "--extMemWriteLatency",
        "41",
        "--moduleName",
        "CoralNPUChiselSubsystemHighmemHbm",
    ],
    module_name = "CoralNPUChiselSubsystemHighmemHbm",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_matrix_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemMatrixEmitter",
    module_name = "CoralNPUChiselSubsystemMatrix",
    vopts = VME_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_matrix_highmem_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemMatrixEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
    ],
    module_name = "CoralNPUChiselSubsystemMatrixHighmem",
    vopts = VME_CORE_MINI_AXI_VOPTS,
)

# The F2 subsystems with the memory stall counters (#59, #17): highmem, vector and matrix. Every F2
# configuration is built from these, so the same AFI reports cycles and stalls; the counters add
# about 150 LUTs and 510 registers and do not change cycles (#59).
chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_perf_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--enablePerfCounters",
        "--moduleName",
        "CoralNPUChiselSubsystemHighmemPerf",
    ],
    module_name = "CoralNPUChiselSubsystemHighmemPerf",
    tags = ["manual"],
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_matrix_highmem_perf_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemMatrixEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--enablePerfCounters",
        "--moduleName",
        "CoralNPUChiselSubsystemMatrixHighmemPerf",
    ],
    module_name = "CoralNPUChiselSubsystemMatrixHighmemPerf",
    tags = ["manual"],
    vopts = VME_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_itcm512kb_dtcm512kb_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "512",
        "--dtcmSizeKBytes",
        "512",
    ],
    module_name = "CoralNPUChiselSubsystem_ITCM512KB_DTCM512KB",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enableTestHarness",
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
    ],
    module_name = "CoralNPUChiselSubsystemHighmemTestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_highmem_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystemHighmemTestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_highmem_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_64_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--xlen",
        "64",
        "--moduleName",
        "CoralNPUChiselSubsystemHighmem64",
    ],
    module_name = "CoralNPUChiselSubsystemHighmem64",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

chisel_cc_library(
    name = "coralnpu_chisel_subsystem_highmem_64_testharness_cc_library",
    chisel_lib = ":coralnpu_chisel_subsystem_lib",
    emit_class = "coralnpu.soc.CoralNPUChiselSubsystemEmitter",
    gen_flags = [
        "--enableTestHarness",
        "--itcmSizeKBytes",
        "1024",
        "--dtcmSizeKBytes",
        "1024",
        "--xlen",
        "64",
        "--moduleName",
        "CoralNPUChiselSubsystemHighmem64",
    ],
    module_name = "CoralNPUChiselSubsystemHighmem64TestHarness",
    vopts = RVV_CORE_MINI_AXI_VOPTS,
)

verilator_cocotb_model(
    name = "coralnpu_chisel_subsystem_highmem_64_testharness_model",
    cflags = VERILATOR_BUILD_ARGS,
    hdl_toplevel = "CoralNPUChiselSubsystemHighmem64TestHarness",
    trace = True,
    verilog_source = ":coralnpu_chisel_subsystem_highmem_64_testharness_cc_library_emit_verilog",
    deps = [
        "//hdl/verilog:sram_backdoor",
    ],
)
