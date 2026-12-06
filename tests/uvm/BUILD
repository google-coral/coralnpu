# Copyright 2026 Antmicro

load("@bazel_skylib//rules:common_settings.bzl", "string_flag")
load("@coralnpu_host_cpus//:defs.bzl", "MAKE_JOBS")
load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@rules_cc//cc:find_cc_toolchain.bzl", "find_cc_toolchain")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load("//rules:mpact.bzl", "mpact_binary")
load("//rules:utils.bzl", "filter_files_by_extension")
load("//rules:vcs.bzl", "vcs_model")
load("//rules:verilator.bzl", "verilator_model")
load("//rules:verilog.bzl", "VerilogInfo", "verilog_library")
load("//rules/cc_static_library:cc_static_libarary.bzl", "cc_static_library")

package(default_visibility = ["//visibility:public"])

config_setting(
    name = "use_vcs_uvm",
    define_values = {"uvm_simulator": "vcs"},
)

exports_files(glob(include = [
    "common/**/*",
    "env/**/*",
    "tb/**/*",
    "tests/**/*",
]))

# +incdir arguments like in coralnpu_dv.f
filegroup(
    name = "include_dirs",
    srcs = [
        "common/coralnpu_axi_master",
        "common/coralnpu_axi_slave",
        "common/coralnpu_irq",
        "common/cosim",
        "common/transaction_item",
        "env",
        "tb",
        "tests",
    ],
)

filegroup(
    name = "include_dirs_deps",
    srcs = glob(include = [
        "common/**/*",
        "env/**/*",
        "tb/**/*",
        "tests/**/*",
    ]),
)

# Source files like in coralnpu_dv.f
filegroup(
    name = "source_files",
    srcs = [
        # Backdoor DPI
        ":sram_backdoor_dpi_cc",
        # Interfaces
        "common/coralnpu_axi_master/coralnpu_axi_master_if.sv",
        "common/coralnpu_axi_slave/coralnpu_axi_slave_if.sv",
        "common/coralnpu_irq/coralnpu_irq_if.sv",
        "common/cosim/coralnpu_cosim_dpi_if.sv",
        "common/cosim/coralnpu_spike_cosim_dpi_if.sv",
        # UVM Packages (in dependency order)
        "common/memory_map_pkg.sv",
        "common/transaction_item/transaction_item_pkg.sv",
        "common/coralnpu_axi_master/coralnpu_axi_master_agent_pkg.sv",
        "common/coralnpu_axi_slave/coralnpu_axi_slave_agent_pkg.sv",
        "common/coralnpu_irq/coralnpu_irq_agent_pkg.sv",
        "common/cosim/coralnpu_rvvi_agent_pkg.sv",
        "common/cosim/coralnpu_cosim_checker_pkg.sv",
        "env/coralnpu_env_pkg.sv",
        "tests/coralnpu_test_pkg.sv",
        # Top-Level Testbench
        "tb/coralnpu_tb_top.sv",
    ],
)

filter_files_by_extension(
    name = "sram_backdoor_dpi_cc",
    src = "//hdl/verilog:dpi_files",
    extensions = ["cc"],
)

alias(
    name = "uvm_dpi",
    actual = "@uvm//:uvm_dpi",
)

mpact_binary(
    name = "coralnpu_cosim_lib_clang",
    dep = "@coralnpu_mpact//sim/cosim:coralnpu_cosim_lib",
)

cc_static_library(
    name = "coralnpu_cosim_lib_static",
    deps = [
        ":coralnpu_cosim_lib_clang",
    ],
)

filter_files_by_extension(
    name = "coralnpu_cosim_lib_static_archive",
    src = ":coralnpu_cosim_lib_static",
    extensions = ["a"],
)

# Selects the DUT used by the generated UVM regression targets
# (`collect_coralnpu_elfs`, `collect_coralnpu_riscv_tests`, ISG rules):
#   vme - VmeCoreMiniVerificationAxi (default, RVV + Zvt matrix extension)
#   rvv - RvvCoreMiniVerificationAxi
# Example: bazel test --//tests/uvm:dut=rvv --test_tag_filters=verilator-uvm-regression //...
string_flag(
    name = "dut",
    build_setting_default = "vme",
    values = [
        "rvv",
        "vme",
    ],
)

config_setting(
    name = "dut_rvv",
    flag_values = {":dut": "rvv"},
)

config_setting(
    name = "dut_vme",
    flag_values = {":dut": "vme"},
)

UVM_VERILATOR_CFLAGS = [
    "+define+UVM_NO_DEPRECATED",
    "+define+UVM_NO_REG",
    "+define+UVM_NO_TLM2",
    "+define+TB_SUPPORT",
    "+define+VLEN_128",
    "+define+ZVE32F_ON",
    "-Wno-PINMISSING",
    "-Wno-lint",
    "-Wno-style",
    "-Wno-fatal",
    "--timing",
    "--timescale 1ns/1ps",
]

UVM_VERILATOR_DEPS = [
    ":coralnpu_cosim_lib_clang",
    ":include_dirs_deps",
    ":uvm_dpi",
    "//hdl/verilog:sram_backdoor",
    "//sw/coralnpu_sim:spike_cosim_dpi",
]

UVM_VCS_CFLAGS = [
    "+define+UVM_NO_DEPRECATED",
    "+define+TB_SUPPORT",
    "+define+VLEN_128",
    "+define+ZVE32F_ON",
    "+define+USE_GENERIC",
    "-ntb_opts",
    "uvm-1.2",
    "-timescale=1ns/1ps",
    "-debug_access+all",
]

UVM_VCS_DEPS = [
    ":include_dirs_deps",
    "//hdl/verilog:dpi_files",
    "//sw/coralnpu_sim:spike_cosim_dpi",
]

verilator_model(
    name = "uvm_sim_verilator",
    cflags = UVM_VERILATOR_CFLAGS,
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    tags = ["manual"],
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:rvv_core_mini_verification_axi_cc_library_emit_verilog_single_sv",
        ":source_files",
    ],
    deps = UVM_VERILATOR_DEPS,
)

# ZVT_ON enables the Zvt datapath in the RVV backend RTL, instantiates
# VmeCoreMiniVerificationAxi in coralnpu_tb_top, and selects the M4 (Zvt)
# architecture in the MPACT co-simulator.
# ZVTBF16FMM_ON enables bfloat16 matrix multiplication support.
verilator_model(
    name = "uvm_sim_verilator_vme",
    cflags = UVM_VERILATOR_CFLAGS + [
        "+define+ZVT_ON",
        "+define+ZVTBF16FMM_ON",
        "+define+DUT_MODULE=VmeCoreMiniVerificationAxi",
    ],
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:vme_core_mini_verification_axi_cc_library_emit_verilog_single_sv",
        ":source_files",
    ],
    deps = UVM_VERILATOR_DEPS,
)

# Idea 2 (#9): VME verification core with REQUANT_ON, so co-simulation checks
# vrequant.vv / vrqclamp.vx against Spike and MPACT.
verilator_model(
    name = "uvm_sim_verilator_vme_requant",
    cflags = UVM_VERILATOR_CFLAGS + [
        "+define+ZVT_ON",
        "+define+ZVTBF16FMM_ON",
        "+define+REQUANT_ON",
        "+define+DUT_MODULE=VmeCoreMiniVerificationRequantAxi",
    ],
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    tags = ["manual"],
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:vme_core_mini_verification_requant_axi_cc_library_emit_verilog_single_sv",
        ":source_files",
    ],
    deps = UVM_VERILATOR_DEPS,
)

# Idea 1 (#8): VME verification core with DOT4_ON, so co-simulation checks
# vdot4a* against Spike and MPACT.
verilator_model(
    name = "uvm_sim_verilator_vme_dot4",
    cflags = UVM_VERILATOR_CFLAGS + [
        "+define+ZVT_ON",
        "+define+ZVTBF16FMM_ON",
        "+define+DOT4_ON",
        "+define+DUT_MODULE=VmeCoreMiniVerificationDot4Axi",
    ],
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    tags = ["manual"],
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:vme_core_mini_verification_dot4_axi_cc_library_emit_verilog_single_sv",
        ":source_files",
    ],
    deps = UVM_VERILATOR_DEPS,
)

alias(
    name = "uvm_vme_sim_verilator",
    actual = ":uvm_sim_verilator_vme",
)

alias(
    name = "uvm_sim_verilator_dut",
    actual = select({
        ":dut_rvv": ":uvm_sim_verilator",
        "//conditions:default": ":uvm_sim_verilator_vme",
    }),
)

vcs_model(
    name = "uvm_sim_vcs",
    cflags = UVM_VCS_CFLAGS,
    coralnpu_mpact_lib = ":coralnpu_cosim_lib_static_archive",
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    tags = [
        "manual",
        "vcs",
    ],
    verilog_sources = [
        ":source_files",
        "//hdl/chisel/src/coralnpu:rvv_core_mini_verification_axi_cc_library_emit_verilog_single_sv",
    ],
    deps = UVM_VCS_DEPS,
)

vcs_model(
    name = "uvm_sim_vcs_vme",
    cflags = UVM_VCS_CFLAGS + [
        "+define+ZVT_ON",
        "+define+ZVTBF16FMM_ON",
        "+define+DUT_MODULE=VmeCoreMiniVerificationAxi",
    ],
    coralnpu_mpact_lib = ":coralnpu_cosim_lib_static_archive",
    hdl_toplevel = "coralnpu_tb_top",
    include_dirs = [":include_dirs"],
    tags = [
        "vcs",
    ],
    verilog_sources = [
        ":source_files",
        "//hdl/chisel/src/coralnpu:vme_core_mini_verification_axi_cc_library_emit_verilog_single_sv",
    ],
    deps = UVM_VCS_DEPS,
)

alias(
    name = "uvm_vme_sim_vcs",
    actual = ":uvm_sim_vcs_vme",
    tags = [
        "vcs",
    ],
)

alias(
    name = "uvm_sim_vcs_dut",
    actual = select({
        ":dut_rvv": ":uvm_sim_vcs",
        "//conditions:default": ":uvm_sim_vcs_vme",
    }),
    tags = ["vcs"],
)
