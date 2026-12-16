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

load("@bazel_skylib//rules:common_settings.bzl", "bool_flag", "string_flag", "string_list_flag")
load("@coralnpu_host_cpus//:defs.bzl", "ACTION_JOBS", "VERILATOR_THREADS")
load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@internal_check//:status.bzl", internal_exists = "FOLDER_EXISTS")
load("@lowrisc_opentitan_gh//rules:fusesoc.bzl", "fusesoc_build")
load("@rules_cc//cc:defs.bzl", "cc_test")
load("@rules_python//python:defs.bzl", "py_binary", "py_library", "py_test")
load("//fpga:vivado_build_config.bzl", "vivado_build_config")
load("//fpga/eco:ooc_config.bzl", "vivado_ooc_config")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:coralnpu_v2_sim_test.bzl", "coralnpu_v2_sim_test")
load("//rules:utils.bzl", "cc_embed_data", "template_rule")
load("//rules:verilator.bzl", "verilator_cc_library")
load("//rules:verilog.bzl", "verilog_library")

package(default_visibility = ["//visibility:public"])

_MATRIX_CLOCK_FREQUENCY_MHZ = "30"

_VECTOR_CLOCK_FREQUENCY_MHZ = "50"

_CLOCK_FREQUENCY_MHZ = _MATRIX_CLOCK_FREQUENCY_MHZ

_ISP_CLOCK_FREQUENCY_MHZ = "10"

_SPIM_CLOCK_FREQUENCY_MHZ = "100"

filegroup(
    name = "rtl_files_common",
    srcs = glob(["**/*.sv"]) + glob(["**/*.core"]) + [
        "//fpga/ip/coralnpu_tlul:rtl_files",
        "//fpga/ip/display_dpi:rtl_files",
        "//fpga/ip/gpio_dpi:rtl_files",
        "//fpga/ip/i2c_master:rtl_files",
        "//fpga/ip/ispyocto:rtl_files",
        "//fpga/ip/s25fl512s_dpi:rtl_files",
        "//fpga/ip/spi_dpi_master:rtl_files",
        "//fpga/rtl:rtl_files",
    ],
)

filegroup(
    name = "rtl_files",
    srcs = [
        ":rtl_files_common",
        "//fpga/ip/coralnpu_chisel_subsystem_default:rtl_files",
        "//fpga/ip/coralnpu_chisel_subsystem_highmem:rtl_files",
    ],
)

VERILATOR_OPTIONS_COMMON = [
    "-Wno-ALWCOMBORDER",
    "-Wno-WIDTHEXPAND",
    "-Wno-WIDTHTRUNC",
    "-Wno-UNUSEDSIGNAL",
    "-Wno-UNUSEDPARAM",
    "-Wno-VARHIDDEN",
    # TODO: The MULTIDRIVEN warnings are caused by the `prim_arbiter_fixed`
    # module and the `tlul_fifo_sync` module. We should investigate these
    # modules and fix the underlying issues.
    # "-Wno-MULTIDRIVEN",
    "-Wno-UNOPTTHREADS",
    "-Wno-GENUNNAMED",
    "-Wno-DECLFILENAME",
    "-Wno-ASCRANGE",
    "-DRVFI",
    "-DUSE_GENERIC",
    "-DUSE_DPI_MEMORY",
    "-DTB_SUPPORT",
    # RVV
    "-DVLEN_128",
    "-DZVE32F_ON",
    "-Wno-BLKANDNBLK",
    "-Wno-CASEX",
    # allows verilator to ignore timing code in rtl
    # eg: "out <= #1 RESET_STATE;"
    "--no-timing",
    # Runtime Verilator sim thread count. Populated at workspace-fetch time
    # from `nproc` (capped at 8, since past that Verilator typically hits
    # scheduling overhead). Override at build time with
    # `--//fpga:verilator_options_default=...` or your own string_list_flag.
    "--threads {}".format(VERILATOR_THREADS),
]

string_list_flag(
    name = "verilator_options_vector_normal",
    build_setting_default = VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_vector_highmem",
    build_setting_default = [
        "-CFLAGS \"-DCHISEL_SUBSYSTEM_HIGHMEM\"",
    ] + VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_matrix_normal",
    build_setting_default = [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
    ] + VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_matrix_highmem",
    build_setting_default = [
        "-CFLAGS \"-DCHISEL_SUBSYSTEM_HIGHMEM\"",
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
    ] + VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_default",
    build_setting_default = VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_highmem",
    build_setting_default = [
        "-CFLAGS \"-DCHISEL_SUBSYSTEM_HIGHMEM\"",
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
    ] + VERILATOR_OPTIONS_COMMON,
)

# `make -j` for Verilator's C++ compile. Uses `ACTION_JOBS` so each FuseSoC
# build action matches its Bazel scheduler CPU reservation; override with
# `--//fpga:make_options=-jN`.
string_list_flag(
    name = "make_options",
    build_setting_default = [
        "-j{}".format(ACTION_JOBS),
    ],
)

cc_embed_data(
    name = "add_uint32_m1_bin_header",
    srcs = [":add_uint32_m1_bin"],
    var_name = "add_uint32_m1_bin",
)

cc_library(
    name = "clk",
    srcs = ["sw/clk.c"],
    hdrs = ["sw/clk.h"],
)

cc_library(
    name = "uart",
    srcs = ["sw/uart.c"],
    hdrs = ["sw/uart.h"],
    deps = [":clk"],
)

cc_library(
    name = "gpio",
    srcs = ["sw/gpio.c"],
    hdrs = ["sw/gpio.h"],
)

cc_library(
    name = "spi",
    srcs = ["sw/spi.c"],
    hdrs = ["sw/spi.h"],
    deps = [":clk"],
)

cc_library(
    name = "i2c",
    srcs = ["sw/i2c.c"],
    hdrs = ["sw/i2c.h"],
    deps = [":clk"],
)

cc_library(
    name = "dma",
    srcs = ["sw/dma.c"],
    hdrs = ["sw/dma.h"],
)

coralnpu_v2_binary(
    name = "clk_test",
    srcs = ["sw/clk_test.c"],
    deps = [
        ":clk",
        ":uart",
    ],
)

cc_library(
    name = "display_hal",
    srcs = ["sw/display_hal.c"],
    deps = [
        ":gpio",
        ":spi",
        "//third_party/waveshare_display",
    ],
    alwayslink = 1,
)

cc_library(
    name = "display_renderer",
    srcs = ["sw/display_renderer.cc"],
    hdrs = ["sw/display_renderer.h"],
    deps = [
        ":display_hal",
        ":dma",
        ":gpio",
        ":spi",
        "//third_party/waveshare_display",
    ],
)

cc_library(
    name = "spi_flash",
    srcs = ["sw/spi_flash.c"],
    hdrs = ["sw/spi_flash.h"],
    deps = [
        ":clk",
        ":dma",
        ":gpio",
        ":spi",
    ],
)

coralnpu_v2_binary(
    name = "display_test",
    srcs = ["sw/display_test.cc"],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
    deps = [
        ":display_hal",
        ":gpio",
        ":spi",
        "//third_party/waveshare_display",
    ],
)

coralnpu_v2_binary(
    name = "add_uint32_m1",
    srcs = ["sw/add_uint32_m1.cc"],
    deps = [":uart"],
)

coralnpu_v2_binary(
    name = "spi_test",
    srcs = ["sw/spi_test.cc"],
    deps = [
        ":spi",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "gpio_test",
    srcs = ["sw/gpio_test.cc"],
    deps = [
        ":gpio",
        ":uart",
    ],
)

coralnpu_v2_sim_test(
    name = "trivial_pass_sim_test",
    srcs = ["sw/trivial_pass_test.cc"],
    # Pinned to the SPI loader path so we keep regression coverage of the
    # spi2tlul ELF-load bridge. Every other coralnpu_v2_sim_test uses the
    # default backdoor loader.
    loader = "spi",
    deps = [":uart"],
)

coralnpu_v2_sim_test(
    name = "clk_sim_test",
    srcs = ["sw/clk_test.c"],
    deps = [
        ":clk",
        ":uart",
    ],
)

coralnpu_v2_sim_test(
    name = "trivial_pass_highmem_sim_test",
    srcs = ["sw/trivial_pass_test.cc"],
    highmem = True,
    deps = [":uart"],
)

coralnpu_v2_sim_test(
    name = "dma_sim_test",
    srcs = ["sw/dma_test.cc"],
    sim_timeout = 120,
    deps = [
        ":dma",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "flash_tool",
    srcs = [
        "sw/flash_tool.c",
        "sw/flash_tool_status.h",
    ],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
    deps = [
        ":spi",
        ":spi_flash",
        ":uart",
    ],
)

py_binary(
    name = "flash_tool_sim_test",
    srcs = ["sw/flash_tool_sim_test.py"],
    args = [
        "$(location :flash_tool.elf)",
        "--sim_timeout",
        "600",
    ],
    data = [
        ":copy_chip_verilator_highmem_binary",
        ":flash_tool.elf",
    ],
    main = "sw/flash_tool_sim_test.py",
    deps = [
        ":flash_tool_lib",
        "//utils/coralnpu_soc_loader:spi_driver",
        requirement("pyelftools"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

py_library(
    name = "flash_tool_lib",
    srcs = ["sw/flash_tool_lib.py"],
    visibility = ["//visibility:public"],
)

py_test(
    name = "flash_tool_test",
    srcs = ["sw/flash_tool_test.py"],
    deps = [
        ":flash_tool_lib",
    ],
)

py_binary(
    name = "flash_tool_ftdi",
    srcs = ["sw/flash_tool_ftdi.py"],
    data = [
        ":flash_tool.elf",
    ],
    main = "sw/flash_tool_ftdi.py",
    deps = [
        ":flash_tool_lib",
        "//coralnpu_test_utils:ftdi_spi_master_lib",
        "//coralnpu_test_utils:run_binary",
        "@bazel_tools//tools/python/runfiles",
        requirement("pyelftools"),
    ],
)

coralnpu_v2_sim_test(
    name = "spi_flash_sim_test",
    srcs = ["sw/spi_flash_test.cc"],
    sim_timeout = 600,
    deps = [
        ":gpio",
        ":spi",
        ":spi_flash",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "i2c_camera_test",
    srcs = ["sw/i2c_camera_test.cc"],
    deps = [
        ":i2c",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "i2c_camera_test_highmem",
    srcs = ["sw/i2c_camera_test.cc"],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
    deps = [
        ":i2c",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "timer",
    srcs = ["sw/timer.cc"],
    deps = [":uart"],
)

coralnpu_v2_binary(
    name = "isp_cam_test",
    srcs = [
        "sw/isp_cam_test.c",
        "sw/yocto_isp_register_address.h",
    ],
    deps = [":uart"],
)

filegroup(
    name = "add_uint32_m1_bin",
    srcs = [":add_uint32_m1"],
    output_group = "bin_file",
)

filegroup(
    name = "rom_test_vmem",
    srcs = [":rom_test"],
    output_group = "vmem_file",
)

filegroup(
    name = "rom_test_highmem_vmem",
    srcs = [":rom_test_highmem"],
    output_group = "vmem_file",
)

# Configurations for all 4 variants:
# 1. Vector Normal: 50 MHz, ITCM 8KB, DTCM 32KB, Vector only
# 2. Vector Highmem: 50 MHz, ITCM 1024KB, DTCM 1024KB, Vector only
# 3. Matrix Normal: 30 MHz, ITCM 8KB, DTCM 32KB, Matrix (VME enabled)
# 4. Matrix Highmem: 30 MHz, ITCM 1024KB, DTCM 1024KB, Matrix (VME enabled)
_ALL_CONFIGS = [
    {
        "name": "vector_normal",
        "suffix": "_vector_normal",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_default:coralnpu_chisel_subsystem_default.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_default:rtl_files",
        "verilator_options": ":verilator_options_vector_normal",
        "clock_frequency_mhz": _VECTOR_CLOCK_FREQUENCY_MHZ,
        "itcm": "8",
        "dtcm": "32",
        "rom_vmem": ":rom_test_vmem",
        "rom_vmem_file": "$(location :rom_test_vmem)",
        "zvt_flags": [],
    },
    {
        "name": "vector_highmem",
        "suffix": "_vector_highmem",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_highmem:coralnpu_chisel_subsystem_highmem.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_highmem:rtl_files",
        "verilator_options": ":verilator_options_vector_highmem",
        "clock_frequency_mhz": _VECTOR_CLOCK_FREQUENCY_MHZ,
        "itcm": "1024",
        "dtcm": "1024",
        "rom_vmem": ":rom_test_highmem_vmem",
        "rom_vmem_file": "$(location :rom_test_highmem_vmem)",
        "zvt_flags": [],
    },
    {
        "name": "matrix_normal",
        "suffix": "_matrix_normal",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_matrix:coralnpu_chisel_subsystem_matrix.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_matrix:rtl_files",
        "verilator_options": ":verilator_options_matrix_normal",
        "clock_frequency_mhz": _MATRIX_CLOCK_FREQUENCY_MHZ,
        "itcm": "8",
        "dtcm": "32",
        "rom_vmem": ":rom_test_vmem",
        "rom_vmem_file": "$(location :rom_test_vmem)",
        "zvt_flags": [
            "--ZVT_ON=true",
            "--ZVTBF16FMM_ON=true",
        ],
    },
    {
        "name": "matrix_highmem",
        "suffix": "_matrix_highmem",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_matrix_highmem:coralnpu_chisel_subsystem_matrix_highmem.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_matrix_highmem:rtl_files",
        "verilator_options": ":verilator_options_matrix_highmem",
        "clock_frequency_mhz": _MATRIX_CLOCK_FREQUENCY_MHZ,
        "itcm": "1024",
        "dtcm": "1024",
        "rom_vmem": ":rom_test_highmem_vmem",
        "rom_vmem_file": "$(location :rom_test_highmem_vmem)",
        "zvt_flags": [
            "--ZVT_ON=true",
            "--ZVTBF16FMM_ON=true",
        ],
    },
]

_MEM_CONFIGS = _ALL_CONFIGS

_NEXUS_CONFIGS = [
    {
        "name": "vector",
        "suffix": "_vector",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_highmem:coralnpu_chisel_subsystem_highmem.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_highmem:rtl_files",
        "clock_frequency_mhz": _VECTOR_CLOCK_FREQUENCY_MHZ,
        "itcm": "1024",
        "dtcm": "1024",
        "rom_vmem": ":rom_test_highmem_vmem",
        "rom_vmem_file": "$(location :rom_test_highmem_vmem)",
        "zvt_flags": [],
    },
    {
        "name": "matrix",
        "suffix": "_matrix",
        "chisel_core": "//fpga/ip/coralnpu_chisel_subsystem_matrix_highmem:coralnpu_chisel_subsystem_matrix_highmem.core",
        "chisel_rtl": "//fpga/ip/coralnpu_chisel_subsystem_matrix_highmem:rtl_files",
        "clock_frequency_mhz": _MATRIX_CLOCK_FREQUENCY_MHZ,
        "itcm": "1024",
        "dtcm": "1024",
        "rom_vmem": ":rom_test_highmem_vmem",
        "rom_vmem_file": "$(location :rom_test_highmem_vmem)",
        "zvt_flags": [
            "--ZVT_ON=true",
            "--ZVTBF16FMM_ON=true",
            "--ZVTI16I32MM_ON=true",
        ],
    },
]

# Boot modes to generate for each memory variant
_BOOT_MODES = [
    {
        "name": "itcm",
        "suffix": "",
        "is_rom": False,
    },
    {
        "name": "rom",
        "suffix": "_rom",
        "is_rom": True,
    },
]

CORALNPU_SOC_SRCS_COMMON = [
    ":rtl_files_common",
    "@lowrisc_opentitan_gh//hw/dv/sv:dv_macros",
    "@lowrisc_opentitan_gh//hw/dv:verilator_files",
    "@lowrisc_opentitan_gh//hw:check_tool_requirements.py",
    "@lowrisc_opentitan_gh//hw:lint/tools/verilator/common.vlt",
    "@lowrisc_opentitan_gh//hw:lint/tools/verilator/comportable.vlt",
    "@lowrisc_opentitan_gh//hw:rtl_files",
    "@lowrisc_opentitan_gh//hw:tool_requirements.py",
    "@lowrisc_opentitan_gh//hw:vendor/lint/pulp_riscv_dbg.vlt",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/debug_rom/debug_rom.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/debug_rom/debug_rom_one_scratch.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dm_csrs.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dm_mem.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dm_pkg.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dm_sba.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dm_top.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dmi_cdc.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dmi_jtag.sv",
    "@lowrisc_opentitan_gh//hw:vendor/pulp_riscv_dbg/src/dmi_jtag_tap.sv",
    "@lowrisc_opentitan_gh//hw:verilator_files",
    "main.cc",
]

CORALNPU_SOC_CORES_COMMON = [
    ":coralnpu_soc.core",
    ":coralnpu_soc_pkg.core",
    ":racl_pkg.core",
    "@lowrisc_opentitan_gh//hw:check_tool_requirements.core",
]

VERILATOR_COMMON_SRCS = CORALNPU_SOC_SRCS_COMMON + [
    "//fpga/ip/spi_dpi_master:dpi_files",
    "//fpga/ip/display_dpi:dpi_files",
    "//fpga/ip/gpio_dpi:dpi_files",
    "//fpga/ip/s25fl512s_dpi:dpi_files",
    "//hdl/verilog:dpi_files",
    "@lowrisc_opentitan_gh//hw:dpi_files",
]

VERILATOR_COMMON_CORES = [
    ":chip_verilator.core",
    "//hdl/verilog:sram_backdoor.core",
    "//fpga/ip/i2c_master:i2c_master.core",
    "//fpga/ip/spi_dpi_master:spi_dpi_master.core",
    "//fpga/ip/display_dpi:display_dpi.core",
    "//fpga/ip/gpio_dpi:gpio_dpi.core",
    "//fpga/ip/s25fl512s_dpi:s25fl512s_dpi.core",
    "@lowrisc_opentitan_gh//hw/dv:dpi/uartdpi/uartdpi.core",
    "@lowrisc_opentitan_gh//hw/dv:dpi/uartdpi/uartdpi_sv.core",
    "@lowrisc_opentitan_gh//hw/dv:dpi/jtagdpi/jtagdpi.core",
    "@lowrisc_opentitan_gh//hw/dv:dpi/jtagdpi/jtagdpi_sv.core",
    "//fpga/ip/ispyocto:ispyocto_core",
]

# Generate Verilator build targets
_VERILATOR_NAME_MAP = {
    "build_chip_verilator" + m["suffix"] + b["suffix"]: {
        "cores": CORALNPU_SOC_CORES_COMMON + VERILATOR_COMMON_CORES + [m["chisel_core"]],
        "srcs": VERILATOR_COMMON_SRCS + [m["chisel_rtl"]] + ([m["rom_vmem"]] if b["is_rom"] else []),
        "verilator_options": m["verilator_options"],
        "flags": [
            "--ClockFrequencyMhz=" + m["clock_frequency_mhz"],
            "--IspClockFrequencyMhz=" + _ISP_CLOCK_FREQUENCY_MHZ,
            "--SpimClockFrequencyMhz=" + m["clock_frequency_mhz"],
            "--ItcmSizeKBytes=" + m["itcm"],
            "--DtcmSizeKBytes=" + m["dtcm"],
        ] + ([
            "--EnableAutoboot=1",
            "--BootAddr=268435456",
        ] if b["is_rom"] else []),
    }
    for m in _MEM_CONFIGS
    for b in _BOOT_MODES
}

template_rule(
    fusesoc_build,
    _VERILATOR_NAME_MAP,
    make_options = ":make_options",
    output_groups = {
        "binary": ["com.google.coralnpu_fpga_chip_verilator_0.1/sim-verilator/Vchip_verilator"],
    },
    systems = ["com.google.coralnpu:fpga:chip_verilator:0.1"],
    target = "sim",
)

# Verilator target aliases:
# - Default targets (no suffix), `_matrix`, and `_highmem` alias to the matrix_highmem target.
# - `_vector` aliases point to the vector_normal target.
[
    alias(
        name = alias_name,
        actual = target_name,
    )
    for alias_name, target_name in [
        ("build_chip_verilator", ":build_chip_verilator_matrix_highmem"),
        ("build_chip_verilator_default", ":build_chip_verilator_matrix_highmem"),
        ("build_chip_verilator_matrix", ":build_chip_verilator_matrix_highmem"),
        ("build_chip_verilator_highmem", ":build_chip_verilator_matrix_highmem"),
        ("build_chip_verilator_vector", ":build_chip_verilator_vector_normal"),
        ("build_chip_verilator_rom", ":build_chip_verilator_matrix_highmem_rom"),
        ("build_chip_verilator_default_rom", ":build_chip_verilator_matrix_highmem_rom"),
        ("build_chip_verilator_matrix_rom", ":build_chip_verilator_matrix_highmem_rom"),
        ("build_chip_verilator_highmem_rom", ":build_chip_verilator_matrix_highmem_rom"),
        ("build_chip_verilator_vector_rom", ":build_chip_verilator_vector_normal_rom"),
    ]
]

# Optional flag to force the lightweight DDR4 stub even when internal/ is
# checked out (useful for fast stub-only elaboration or CI-equivalent builds).
bool_flag(
    name = "ddr4_stub",
    build_setting_default = False,
)

config_setting(
    name = "use_ddr4_stub",
    flag_values = {":ddr4_stub": "true"},
)

DDR_CORES = select({
    ":use_ddr4_stub": ["//fpga/ip/ddr4_stub:ddr4_stub.core"],
    "//conditions:default": ["//internal/fpga/ip/ddr4:ddr4.core"],
}) if internal_exists else [
    "//fpga/ip/ddr4_stub:ddr4_stub.core",
]

DDR_SRCS = select({
    ":use_ddr4_stub": ["//fpga/ip/ddr4_stub:rtl_files"],
    "//conditions:default": ["//internal/fpga/ip/ddr4:rtl_files"],
}) if internal_exists else [
    "//fpga/ip/ddr4_stub:rtl_files",
]

# Build profile flag: "fast" for ~1-3h developer builds with hardware-safe
# WHS >= 0 closure; "signoff" (default) for canonical high-effort directives.
string_flag(
    name = "build_profile",
    build_setting_default = "signoff",
    values = [
        "fast",
        "signoff",
    ],
)

# Optional absolute path to a routed .dcp checkpoint for Vivado native
# incremental P&R (paired with --strategy=FuseSoC=local or sandbox mount).
string_flag(
    name = "incremental_dcp",
    build_setting_default = "",
)

# Optional list of pblock names to unplace in STEPS.PLACE_DESIGN.TCL.PRE
# during incremental P&R so updated floorplan ranges are enforced.
string_list_flag(
    name = "unplace_pblocks",
    build_setting_default = [],
)

vivado_build_config(
    name = "vivado_build_cfg",
    build_profile = ":build_profile",
    incremental_dcp = ":incremental_dcp",
    out_core = "build_config/vivado_build_config.core",
    out_tcl = "build_config/vivado_build_config.tcl",
    unplace_pblocks = ":unplace_pblocks",
    use_ddr4_stub = select({
        ":use_ddr4_stub": True,
        "//conditions:default": False,
    }) if internal_exists else True,
)

# Optional list of Verilog module names (for example, LsuV3 or SCore) to mark
# dont_touch during synthesis and implementation so post-route checkpoints
# preserve exact RTL module port boundaries for fast OOC swapping. Defaults to
# empty so canonical builds optimize across all boundaries.
string_list_flag(
    name = "ooc_modules",
    build_setting_default = [],
)

vivado_ooc_config(
    name = "vivado_ooc_modules_cfg",
    modules = ":ooc_modules",
    out_core = "ooc_config/vivado_ooc_modules.core",
    out_tcl = "ooc_config/vivado_ooc_modules.tcl",
)

VIVADO_HOOKS = [
    "vivado_setup_hooks.tcl",
    "vivado_hook_write_bitstream_post.tcl",
    "check_pin_assignments.tcl",
    "vivado_pre_opt_hooks.tcl",
    "vivado_pre_place_hooks.tcl",
    "vivado_post_place_hooks.tcl",
    "vivado_post_route_hooks.tcl",
    "vivado_report_telemetry.tcl",
    "pblock_u_isp.tcl",
    "pblock_u_ddr.tcl",
    "pblock_vme.tcl",
    ":build_config/vivado_build_config.tcl",
    ":ooc_config/vivado_ooc_modules.tcl",
]

NEXUS_COMMON_SRCS = CORALNPU_SOC_SRCS_COMMON + [
    "pins_nexus.xdc",
] + VIVADO_HOOKS + DDR_SRCS

NEXUS_COMMON_CORES = [
    ":chip_nexus.core",
    ":build_config/vivado_build_config.core",
    ":ooc_config/vivado_ooc_modules.core",
    "//fpga/ip/i2c_master:i2c_master.core",
    "//fpga/ip/ispyocto:ispyocto_core",
] + DDR_CORES

_NEXUS_DEFAULT_OUTPUT_GROUPS = {
    "all": ["com.google.coralnpu_fpga_chip_nexus_0.1/"],
}

_NEXUS_BITSTREAM_OUTPUT_GROUPS = {
    "all": ["com.google.coralnpu_fpga_chip_nexus_0.1/"],
    "bitstream": [
        "exported/chip_nexus.bin",
        "exported/chip_nexus.bit",
    ],
    "checkpoint": [
        "exported/chip_nexus_postroute.dcp",
        "exported/memories.mmi",
    ],
    "reports": [
        "exported/build_telemetry.json",
        "exported/chip_nexus_placed_utilization.rpt",
        "exported/chip_nexus_routed_congestion.rpt",
        "exported/chip_nexus_routed_status.rpt",
        "exported/chip_nexus_timing_summary.rpt",
    ],
}

# Generate Nexus build targets (bitstream, synth_only, and elab_only)
_NEXUS_NAME_MAP = {
    "build_chip_nexus_" + build_type + c["suffix"] + b["suffix"]: {
        "cores": CORALNPU_SOC_CORES_COMMON + NEXUS_COMMON_CORES + [c["chisel_core"]],
        "srcs": NEXUS_COMMON_SRCS + [c["chisel_rtl"]] + ([c["rom_vmem"]] if b["is_rom"] else []),
        "flags": [
            "--ClockFrequencyMhz=" + c["clock_frequency_mhz"],
            "--IspClockFrequencyMhz=" + _ISP_CLOCK_FREQUENCY_MHZ,
            "--SpimClockFrequencyMhz=" + _SPIM_CLOCK_FREQUENCY_MHZ,
            "--ItcmSizeKBytes=" + c["itcm"],
            "--DtcmSizeKBytes=" + c["dtcm"],
        ] + c["zvt_flags"] + ([
            "--EnableAutoboot=1",
            "--MemInitFile=" + c["rom_vmem_file"],
            "--BootAddr=268435456",
        ] if b["is_rom"] else []) + (["--pnr=none"] if build_type in ("synth_only", "elab_only") else []),
        "output_groups": (
            _NEXUS_BITSTREAM_OUTPUT_GROUPS if build_type == "bitstream" else _NEXUS_DEFAULT_OUTPUT_GROUPS
        ),
        "target": "elab" if build_type == "elab_only" else "synth",
    }
    for c in _NEXUS_CONFIGS
    for b in _BOOT_MODES
    for build_type in [
        "bitstream",
        "synth_only",
        "elab_only",
    ]
}

template_rule(
    fusesoc_build,
    _NEXUS_NAME_MAP,
    systems = ["com.google.coralnpu:fpga:chip_nexus:0.1"],
    tags = ["manual"],
)

# Nexus target aliases:
# - Nexus targets are always highmem (1024KB ITCM / 1024KB DTCM).
# - Default targets (no suffix), `_matrix_highmem`, and `_highmem` alias to `_matrix` (30 MHz).
# - `_vector_highmem` and `_default` alias to `_vector` (50 MHz).
[
    alias(
        name = "build_chip_nexus_" + build_type + alias_suffix,
        actual = ":build_chip_nexus_" + build_type + target_suffix,
        tags = ["manual"],
    )
    for build_type in [
        "bitstream",
        "synth_only",
        "elab_only",
    ]
    for alias_suffix, target_suffix in [
        ("", "_matrix"),
        ("_matrix_highmem", "_matrix"),
        ("_highmem", "_matrix"),
        ("_vector_highmem", "_vector"),
        ("_default", "_vector"),
        ("_rom", "_matrix_rom"),
        ("_matrix_highmem_rom", "_matrix_rom"),
        ("_highmem_rom", "_matrix_rom"),
        ("_vector_highmem_rom", "_vector_rom"),
        ("_default_rom", "_vector_rom"),
    ]
]

filegroup(
    name = "chip_verilator_binary",
    srcs = [":build_chip_verilator_vector_normal"],
    output_group = "binary",
)

genrule(
    name = "copy_chip_verilator_binary",
    srcs = [":chip_verilator_binary"],
    outs = ["Vchip_verilator"],
    cmd = "cp $< $@",
)

filegroup(
    name = "chip_verilator_highmem_binary",
    srcs = [":build_chip_verilator_highmem"],
    output_group = "binary",
)

genrule(
    name = "copy_chip_verilator_highmem_binary",
    srcs = [":chip_verilator_highmem_binary"],
    outs = ["Vchip_verilator_highmem"],
    cmd = "cp $< $@",
)

filegroup(
    name = "chip_verilator_rom_binary",
    srcs = [":build_chip_verilator_vector_normal_rom"],
    output_group = "binary",
)

genrule(
    name = "copy_chip_verilator_rom_binary",
    srcs = [":chip_verilator_rom_binary"],
    outs = ["Vchip_verilator_rom"],
    cmd = "cp $< $@",
)

filegroup(
    name = "chip_verilator_highmem_rom_binary",
    srcs = [":build_chip_verilator_highmem_rom"],
    output_group = "binary",
)

genrule(
    name = "copy_chip_verilator_highmem_rom_binary",
    srcs = [":chip_verilator_highmem_rom_binary"],
    outs = ["Vchip_verilator_highmem_rom"],
    cmd = "cp $< $@",
)

genrule(
    name = "gen_flash_boot_bin",
    srcs = [":trivial_pass_sim_test_binary.elf"],
    outs = ["flash_boot.bin"],
    cmd = "$(location sw/rom_boot/make_flash_image.py) $< $@",
    tools = ["sw/rom_boot/make_flash_image.py"],
)

py_test(
    name = "rom_boot_sim_test",
    timeout = "long",
    srcs = [
        "sw/rom_boot/make_flash_image.py",
        "sw/rom_boot/rom_boot_sim_test.py",
    ],
    args = [
        "--sim_binary",
        "coralnpu_hw/fpga/Vchip_verilator_rom",
        "--rom_vmem",
        "coralnpu_hw/fpga/rom_test.vmem",
        "--flash_image",
        "coralnpu_hw/fpga/flash_boot.bin",
        "--sim_timeout",
        "600",
    ],
    data = [
        ":copy_chip_verilator_rom_binary",
        ":flash_boot.bin",
        ":rom_test.elf",
        ":rom_test_vmem",
    ],
    main = "sw/rom_boot/rom_boot_sim_test.py",
    tags = ["cpu:{}".format(VERILATOR_THREADS)],
    deps = [
        "//utils/coralnpu_soc_loader:spi_driver",
        "@bazel_tools//tools/python/runfiles",
    ],
)

genrule(
    name = "gen_flash_boot_highmem_bin",
    srcs = [":trivial_pass_highmem_sim_test_binary.elf"],
    outs = ["flash_boot_highmem.bin"],
    cmd = "$(location sw/rom_boot/make_flash_image.py) $< $@",
    tools = ["sw/rom_boot/make_flash_image.py"],
)

py_test(
    name = "rom_boot_highmem_sim_test",
    timeout = "long",
    srcs = [
        "sw/rom_boot/make_flash_image.py",
        "sw/rom_boot/rom_boot_sim_test.py",
    ],
    args = [
        "--sim_binary",
        "coralnpu_hw/fpga/Vchip_verilator_highmem_rom",
        "--rom_vmem",
        "coralnpu_hw/fpga/rom_test_highmem.vmem",
        "--flash_image",
        "coralnpu_hw/fpga/flash_boot_highmem.bin",
        "--sim_timeout",
        "600",
    ],
    data = [
        ":copy_chip_verilator_highmem_rom_binary",
        ":flash_boot_highmem.bin",
        ":rom_test_highmem.elf",
        ":rom_test_highmem_vmem",
    ],
    main = "sw/rom_boot/rom_boot_sim_test.py",
    tags = ["cpu:{}".format(VERILATOR_THREADS)],
    deps = [
        "//utils/coralnpu_soc_loader:spi_driver",
        "@bazel_tools//tools/python/runfiles",
    ],
)

py_library(
    name = "check_pins_lib",
    srcs = ["check_pins.py"],
)

py_test(
    name = "check_pins_unit_test",
    srcs = ["check_pins_unit_test.py"],
    deps = [":check_pins_lib"],
)

# Ensure bazel clean is run if internal dir is added or removed from tree
py_test(
    name = "check_pins_test",
    srcs = ["check_pins.py"],
    args = [
        "--xdc",
        "$(location pins_nexus.xdc)",
    ] + ([
        "--xdc",
        "$(location //internal/fpga/ip/ddr4:pins_ddr.xdc)",
    ] if internal_exists else []) + [
        "--sv",
        "$(location //fpga/rtl:chip_nexus.sv)",
    ],
    data = [
        "pins_nexus.xdc",
        "//fpga/rtl:chip_nexus.sv",
    ] + (["//internal/fpga/ip/ddr4:pins_ddr.xdc"] if internal_exists else []),
    main = "check_pins.py",
)

# Rules to available ispyocto and axi2sramcrs in the sandbox
cc_library(
    name = "rom_boot_crt0",
    srcs = ["sw/rom_boot/crt0.S"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
)

coralnpu_v2_binary(
    name = "rom_test",
    srcs = ["sw/rom_boot/main.c"],
    crt = ":rom_boot_crt0",
    linker_script = "sw/rom_boot/rom.ld",
    deps = [
        ":dma",
        ":spi_flash",
        ":uart",
    ],
)

coralnpu_v2_binary(
    name = "rom_test_highmem",
    srcs = ["sw/rom_boot/main.c"],
    crt = ":rom_boot_crt0",
    linker_script = "sw/rom_boot/rom_highmem.ld",
    deps = [
        ":dma",
        ":spi_flash",
        ":uart",
    ],
)

genrule(
    name = "extract_ot_tlul_pkgs",
    srcs = [
        "@lowrisc_opentitan_gh//hw/ip/prim:rtl_files",
        "@lowrisc_opentitan_gh//hw/ip/tlul:rtl_files",
    ],
    outs = [
        "ot_pkgs/prim_mubi_pkg.sv",
        "ot_pkgs/prim_secded_pkg.sv",
        "ot_pkgs/tlul_pkg.sv",
    ],
    cmd = """
        mkdir -p $(RULEDIR)/ot_pkgs
        for f in $(locations @lowrisc_opentitan_gh//hw/ip/prim:rtl_files); do
            case "$$f" in
                */prim_mubi_pkg.sv) grep -vE 'prim_assert|ASSERT_STATIC_IN_PACKAGE' "$$f" > $(location ot_pkgs/prim_mubi_pkg.sv) ;;
                */prim_secded_pkg.sv) cp "$$f" $(location ot_pkgs/prim_secded_pkg.sv) ;;
            esac
        done
        for f in $(locations @lowrisc_opentitan_gh//hw/ip/tlul:rtl_files); do
            case "$$f" in */tlul_pkg.sv) cp "$$f" $(location ot_pkgs/tlul_pkg.sv) ;; esac
        done
    """,
)

verilog_library(
    name = "ddr4_ecc_scrubber_tb_verilog",
    testonly = True,
    # Package definitions must precede modules that import them for Verilator.
    srcs = [
        # do not sort
        "//fpga/rtl:top_pkg.sv",
        ":extract_ot_tlul_pkgs",
        "//fpga/ip/coralnpu_tlul:coralnpu_tlul_pkg_32.sv",
        "//fpga/rtl:clk_table.sv",
        "//fpga/rtl:ddr4_ecc_scrubber.sv",
        "//fpga/rtl:ddr4_ready_gate.sv",
        "ddr4_ecc_scrubber_tb.sv",
    ],
)

verilator_cc_library(
    name = "ddr4_ecc_scrubber_tb_verilator",
    testonly = True,
    module = ":ddr4_ecc_scrubber_tb_verilog",
    module_top = "ddr4_ecc_scrubber_tb",
    systemc = False,
    trace = False,
    vopts = [
        "-Wall",
        "-Wno-UNUSEDPARAM",
        "-Wno-UNUSEDSIGNAL",
        "-Wno-DECLFILENAME",
        "-Wno-PINCONNECTEMPTY",
    ],
)

cc_test(
    name = "ddr4_ecc_scrubber_test",
    size = "small",
    srcs = ["ddr4_ecc_scrubber_test.cc"],
    deps = [
        ":ddr4_ecc_scrubber_tb_verilator",
        "@com_google_googletest//:gtest",
    ],
)

verilog_library(
    name = "ddr4_ctrl_axi_id_bridge_verilog",
    testonly = True,
    srcs = [
        "//fpga/rtl:ddr4_ctrl_axi_id_bridge.sv",
    ],
)

verilator_cc_library(
    name = "ddr4_ctrl_axi_id_bridge_verilator",
    testonly = True,
    module = ":ddr4_ctrl_axi_id_bridge_verilog",
    module_top = "ddr4_ctrl_axi_id_bridge",
    systemc = False,
    trace = False,
    vopts = [
        "-Wall",
        "-Wno-UNUSEDPARAM",
        "-Wno-UNUSEDSIGNAL",
        "-Wno-DECLFILENAME",
    ],
)

cc_test(
    name = "ddr4_ctrl_axi_id_bridge_test",
    size = "small",
    srcs = ["ddr4_ctrl_axi_id_bridge_test.cc"],
    deps = [
        ":ddr4_ctrl_axi_id_bridge_verilator",
        "@com_google_googletest//:gtest",
    ],
)

genrule(
    name = "unpack_ispyocto",
    srcs = ["@ispyocto//:ispyocto_rtl_files"],
    outs = ["ispyocto_unpacked.done"],
    cmd = "mkdir -p ispyocto_unpacked && cp -r $(locations @ispyocto//:ispyocto_rtl_files) ispyocto_unpacked/ && touch $@",
)
