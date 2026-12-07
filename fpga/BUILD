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

load("@bazel_skylib//rules:common_settings.bzl", "string_list_flag")
load("@coralnpu_host_cpus//:defs.bzl", "MAKE_JOBS", "VERILATOR_THREADS")
load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@internal_check//:status.bzl", internal_exists = "FOLDER_EXISTS")
load("@lowrisc_opentitan_gh//rules:fusesoc.bzl", "fusesoc_build")
load("@rules_python//python:defs.bzl", "py_binary", "py_library", "py_test")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load("//rules:coralnpu_v2_sim_test.bzl", "coralnpu_v2_sim_test")
load("//rules:utils.bzl", "cc_embed_data", "template_rule")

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
    ] + VERILATOR_OPTIONS_COMMON,
)

string_list_flag(
    name = "verilator_options_matrix_highmem",
    build_setting_default = [
        "-CFLAGS \"-DCHISEL_SUBSYSTEM_HIGHMEM\"",
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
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

# `make -j` for Verilator's C++ compile. Detected from `nproc` at
# workspace-fetch time; override with `--//fpga:make_options=-jN`.
string_list_flag(
    name = "make_options",
    build_setting_default = [
        "-j{}".format(MAKE_JOBS),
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

DDR_CORES = [
    "//internal/fpga/ip/ddr4:ddr4.core",
    "//internal/fpga/ip/ddr4_phy:ddr4_phy.core",
] if internal_exists else [
    "//fpga/ip/ddr4_stub:ddr4_stub.core",
]

DDR_SRCS = [
    "//internal/fpga/ip/ddr4:elf_files",
    "//internal/fpga/ip/ddr4:rtl_files",
    "//internal/fpga/ip/ddr4_phy:rtl_files",
] if internal_exists else [
    "//fpga/ip/ddr4_stub:rtl_files",
]

VIVADO_HOOKS = [
    "vivado_setup_hooks.tcl",
    "vivado_hook_write_bitstream_post.tcl",
    "check_pin_assignments.tcl",
    "vivado_pre_opt_hooks.tcl",
    "vivado_post_place_hooks.tcl",
    "vivado_post_route_hooks.tcl",
    "pblock_u_isp.tcl",
    "pblock_u_ddr.tcl",
    "pblock_vme.tcl",
]

NEXUS_COMMON_SRCS = CORALNPU_SOC_SRCS_COMMON + [
    "pins_nexus.xdc",
] + VIVADO_HOOKS + DDR_SRCS

NEXUS_COMMON_CORES = [
    ":chip_nexus.core",
    "//fpga/ip/i2c_master:i2c_master.core",
    "//fpga/ip/ispyocto:ispyocto_core",
] + DDR_CORES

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
    output_groups = {
        "all": ["com.google.coralnpu_fpga_chip_nexus_0.1/"],
    },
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

# AWS F2 (VU47P) targets for the pinless chip_f2 top (#13). Same two configurations as Nexus
# (highmem, vector at 50 MHz and matrix at 30 MHz). synth_only runs out-of-context synthesis on
# xcvu47p-fsvh2892-2-e; place and route the resulting checkpoint with fpga/ooc/ooc_impl.tcl. There is
# no bitstream target: on F2 the AWS HDK flow builds the image from the CL wrapper (#14).
F2_COMMON_SRCS = CORALNPU_SOC_SRCS_COMMON + [
    "clocks_f2.xdc",
    "vivado_setup_hooks_f2.tcl",
]

F2_COMMON_CORES = [
    ":chip_f2.core",
    "//fpga/ip/i2c_master:i2c_master.core",
    "//fpga/ip/ispyocto:ispyocto_core",
]

# Every F2 configuration runs at the project's 50 MHz target clock (#6),
# including matrix, which upstream runs at 30 MHz on Nexus.
_F2_CLOCK_FREQUENCY_MHZ = "50"

_F2_NAME_MAP = {
    "build_chip_f2_" + build_type + c["suffix"]: {
        "cores": CORALNPU_SOC_CORES_COMMON + F2_COMMON_CORES + [c["chisel_core"]],
        "srcs": F2_COMMON_SRCS + [c["chisel_rtl"]],
        "flags": [
            "--ClockFrequencyMhz=" + _F2_CLOCK_FREQUENCY_MHZ,
            "--IspClockFrequencyMhz=" + _ISP_CLOCK_FREQUENCY_MHZ,
            "--SpimClockFrequencyMhz=" + _SPIM_CLOCK_FREQUENCY_MHZ,
            "--ItcmSizeKBytes=" + c["itcm"],
            "--DtcmSizeKBytes=" + c["dtcm"],
            "--pnr=none",
        ] + c["zvt_flags"],
        "target": "elab" if build_type == "elab_only" else "synth",
    }
    for c in _NEXUS_CONFIGS
    for build_type in [
        "synth_only",
        "elab_only",
    ]
}

template_rule(
    fusesoc_build,
    _F2_NAME_MAP,
    output_groups = {
        "all": ["com.google.coralnpu_fpga_chip_f2_0.1/"],
    },
    systems = ["com.google.coralnpu:fpga:chip_f2:0.1"],
    tags = ["manual"],
)

# AWS F2 custom logic (#14): cl_coralnpu_core is chip_f2 plus the host registers on OCL (SPI
# loader, UART console, reset, status), the 256-to-512-bit DDR converter and the DDR control
# stub. The HDK top that adds the shell ports and sh_ddr is fpga/f2/design/cl_coralnpu.sv and is
# built with the AWS HDK (fpga/f2/README.md).
#   //fpga:build_cl_coralnpu_synth_only_{vector,matrix}: out-of-context synthesis on VU47P.
#   //fpga:build_cl_coralnpu_elab_only_{vector,matrix}: FuseSoC project and Vivado elaboration.
#   //fpga:cl_coralnpu_hdk_{vector,matrix}: the CL packaged for the AWS HDK (a tarball).
#   //fpga:build_cl_coralnpu_tb_{vector,matrix}: local Verilator testbench (fpga/f2/tb).
#   //fpga:cl_coralnpu_tb_{vector,matrix}_test: runs the testbench on f2_smoke_test.
CL_CORALNPU_SRCS = F2_COMMON_SRCS + [
    "f2/build/constraints/cl_coralnpu_timing.xdc",
    "f2/verif/tests/f2_host_tasks.svh",
]

CL_CORALNPU_CORES = [
    ":cl_coralnpu.core",
    "//fpga/ip/i2c_master:i2c_master.core",
    "//fpga/ip/ispyocto:ispyocto_core",
]

# The upstream Verilator options without --no-timing (the testbench uses delays) and without
# USE_DPI_MEMORY (the testbench has no C++ memory backdoor).
string_list_flag(
    name = "verilator_options_cl_coralnpu_tb",
    build_setting_default = [
        o
        for o in VERILATOR_OPTIONS_COMMON
        if o not in ("--no-timing", "-DUSE_DPI_MEMORY")
    ],
)

# Hardware configurations for #17: each base configuration (vector, matrix) with the RVV backend's
# idea switches, as FuseSoC flags for cl_coralnpu.core. Idea 1 is DOT4_ON (#8), idea 2 REQUANT_ON
# (#9). The suffix "" keeps the baseline targets' names (cl_coralnpu_hdk_vector, _matrix).
#
# Every F2 configuration uses the highmem subsystem with the memory stall counters (#59), so one
# AFI gives both cycles and stalls (read with --//sw/utils:read_perf_counters). The counters do not
# change cycles; they add about 150 LUTs and 510 registers.
_F2_PERF_SUBSYSTEM = {
    "vector": "//fpga/ip/coralnpu_chisel_subsystem_highmem_perf",
    "matrix": "//fpga/ip/coralnpu_chisel_subsystem_matrix_highmem_perf",
}

# TB_SUPPORT (the RVV backend's RVVI trace for co-simulation) only for vector. In the matrix
# configuration it also keeps a flip-flop copy of the matrix tiles (zvt_mt_fpga shadow_mt, 32k
# registers) and a 16k-bit read mux, and Vivado's elaboration of the CL grows from 11.8 GB to
# 31.7 GB: the AWS build instance (32 GB) runs out of memory. The trace drives no logic the
# core runs, so cycles do not change.
_F2_TB_FLAGS = {
    "vector": ["--TB_SUPPORT=true"],
    "matrix": [],
}

_F2_IDEAS = [
    ("", []),
    (
        "_dot4",
        ["--DOT4_ON=true"],
    ),
    (
        "_requant",
        ["--REQUANT_ON=true"],
    ),
    (
        "_dot4_requant",
        [
            "--DOT4_ON=true",
            "--REQUANT_ON=true",
        ],
    ),
]

_F2_CL_CONFIGS = [
    dict(
        c,
        chisel_core = _F2_PERF_SUBSYSTEM[c["name"]] + ":" +
                      _F2_PERF_SUBSYSTEM[c["name"]].split("/")[-1] + ".core",
        chisel_rtl = _F2_PERF_SUBSYSTEM[c["name"]] + ":rtl_files",
        idea_flags = flags,
        suffix = c["suffix"] + idea,
        tb_flags = _F2_TB_FLAGS[c["name"]],
    )
    for c in _NEXUS_CONFIGS
    for idea, flags in _F2_IDEAS
]

_CL_CORALNPU_NAME_MAP = {
    "build_cl_coralnpu_" + build_type + c["suffix"]: {
        "cores": CORALNPU_SOC_CORES_COMMON + CL_CORALNPU_CORES + [c["chisel_core"]] + (
            ["//hdl/verilog:sram_backdoor.core"] if build_type == "tb" else []
        ),
        "srcs": CL_CORALNPU_SRCS + [c["chisel_rtl"]] + (
            [
                "//hdl/verilog:dpi_files",
                "f2/tb/f2_host_socket.cc",
            ] if build_type == "tb" else []
        ),
        "flags": [
            "--ClockFrequencyMhz=" + _F2_CLOCK_FREQUENCY_MHZ,
            "--ItcmSizeKBytes=" + c["itcm"],
            "--DtcmSizeKBytes=" + c["dtcm"],
        ] + ([] if build_type == "tb" else ["--pnr=none"] + c["tb_flags"]) + c["zvt_flags"] + c["idea_flags"],
        "target": {
            "synth_only": "synth",
            "elab_only": "elab",
            "tb": "sim",
        }[build_type],
        "output_groups": {
            "all": ["com.google.coralnpu_fpga_cl_coralnpu_0.1/"],
        } if build_type != "tb" else {
            "binary": ["com.google.coralnpu_fpga_cl_coralnpu_0.1/sim-verilator/Vcl_coralnpu_core_tb"],
        },
        "verilator_options": ":verilator_options_cl_coralnpu_tb" if build_type == "tb" else None,
        "make_options": ":make_options" if build_type == "tb" else None,
    }
    for c in _F2_CL_CONFIGS
    for build_type in [
        "synth_only",
        "elab_only",
        "tb",
    ]
}

template_rule(
    fusesoc_build,
    _CL_CORALNPU_NAME_MAP,
    systems = ["com.google.coralnpu:fpga:cl_coralnpu:0.1"],
    tags = ["manual"],
)

py_binary(
    name = "export_cl_coralnpu",
    srcs = ["f2/python/export_cl_coralnpu.py"],
    main = "f2/python/export_cl_coralnpu.py",
)

_CL_HDK_DESIGN = [
    "f2/design/cl_coralnpu.sv",
    "f2/design/cl_id_defines.vh",
]

_CL_HDK_TESTS = [
    "f2/verif/tests/f2_host_tasks.svh",
    "f2/verif/tests/test_coralnpu_regs.sv",
    "f2/verif/tests/test_coralnpu_smoke.sv",
]

_CL_HDK_VERIF_SCRIPTS = [
    "f2/verif/scripts/Makefile",
    "f2/verif/scripts/Makefile.tests",
    "f2/verif/scripts/waves.tcl",
]

[
    genrule(
        name = "cl_coralnpu_hdk" + c["suffix"],
        srcs = [
            ":build_cl_coralnpu_elab_only" + c["suffix"],
            "f2/build/constraints/cl_coralnpu_timing.xdc",
            "f2/build/scripts/encrypt.tcl",
            "f2/build/scripts/synth_cl_coralnpu.tcl",
        ] + _CL_HDK_DESIGN + _CL_HDK_TESTS + _CL_HDK_VERIF_SCRIPTS,
        outs = ["cl_coralnpu" + c["suffix"] + ".tar.gz"],
        cmd = " ".join([
            "$(location :export_cl_coralnpu)",
            "--project_tcl $(location :build_cl_coralnpu_elab_only" + c["suffix"] + ")" +
            "/synth-vivado/com.google.coralnpu_fpga_cl_coralnpu_0.1.tcl",
            "--out $@",
            "--design " + " ".join(["$(location %s)" % f for f in _CL_HDK_DESIGN]),
            "--scripts $(location f2/build/scripts/synth_cl_coralnpu.tcl) $(location f2/build/scripts/encrypt.tcl)",
            "--timing_xdc $(location f2/build/constraints/cl_coralnpu_timing.xdc)",
            "--tests " + " ".join(["$(location %s)" % f for f in _CL_HDK_TESTS]),
            "--verif_scripts " + " ".join(["$(location %s)" % f for f in _CL_HDK_VERIF_SCRIPTS]),
        ]),
        tags = ["manual"],
        tools = [":export_cl_coralnpu"],
    )
    for c in _F2_CL_CONFIGS
]

coralnpu_v2_binary(
    name = "f2_smoke_test",
    srcs = ["sw/f2_smoke_test.c"],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
    deps = [":uart"],
)

py_binary(
    name = "elf_to_f2_image",
    srcs = ["f2/python/elf_to_f2_image.py"],
    main = "f2/python/elf_to_f2_image.py",
    deps = [requirement("pyelftools")],
)

genrule(
    name = "f2_smoke_test_image",
    srcs = [":f2_smoke_test.elf"],
    outs = ["f2_smoke_test.f2img"],
    cmd = "$(location :elf_to_f2_image) $< $@ --symbol f2_result",
    tools = [":elf_to_f2_image"],
)

# Full MobileNet on F2 (#16): timed with the optimized kernels, then every conv and depthwise layer
# checked against TFLite's reference kernel, in one run. Results in f2_mnet (f2/python/f2_mobilenet.py).
coralnpu_v2_binary(
    name = "f2_mobilenet",
    srcs = ["sw/f2_mobilenet.cc"],
    dtcm_size_kbytes = 1024,
    itcm_size_kbytes = 1024,
    deps = [
        ":uart",
        "//sw/opt/litert-micro:conv",
        "//sw/opt/litert-micro:depthwise_conv",
        "//sw/utils",
        "//sw/utils:perf_counters",
        "//tests/cocotb/tutorial/tfmicro:mobilenet_v1_025_224_int8_dummy_lib",
        "@tflite_micro//tensorflow/lite/micro:micro_framework",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    ],
)

py_library(
    name = "f2_mobilenet_results",
    srcs = ["f2/python/f2_mobilenet.py"],
    imports = ["f2/python"],
)

py_binary(
    name = "f2_mobilenet_report",
    srcs = ["f2/python/f2_mobilenet.py"],
    main = "f2/python/f2_mobilenet.py",
)

# On F2: sudo bazel-bin/fpga/run_f2_mobilenet --slot=0 --out_dir=<dir> (f2/README.md).
py_binary(
    name = "run_f2_mobilenet",
    srcs = ["f2/python/run_f2_mobilenet.py"],
    data = [
        ":f2_mobilenet.elf",
        "//sw/utils/f2_loader",
    ],
    main = "f2/python/run_f2_mobilenet.py",
    deps = [
        ":f2_mobilenet_results",
        "@bazel_tools//tools/python/runfiles",
        requirement("pyelftools"),
    ],
)

coralflow_test(
    name = "f2_mobilenet_test",
    srcs = ["f2/python/f2_mobilenet_test.py"],
    elf = ":f2_mobilenet.elf",
    highmem = True,
    main = "f2/python/f2_mobilenet_test.py",
    tags = ["manual"],
    targets = ["npusim"],
    deps = [
        ":f2_mobilenet_results",
        "@bazel_tools//tools/python/runfiles",
        requirement("numpy"),
    ],
)

[
    py_test(
        name = "cl_coralnpu_tb" + c["suffix"] + "_test",
        size = "large",
        srcs = ["f2/python/run_cl_coralnpu_tb.py"],
        args = [
            "$(location :build_cl_coralnpu_tb" + c["suffix"] + ")",
            "$(location :f2_smoke_test_image)",
        ],
        data = [
            ":build_cl_coralnpu_tb" + c["suffix"],
            ":f2_smoke_test_image",
        ],
        main = "f2/python/run_cl_coralnpu_tb.py",
        tags = ["manual"],
    )
    for c in _F2_CL_CONFIGS
]

# The F2 host loader (#15) against the same testbench: the testbench serves
# f2_loader's OCL accesses over a socket (+host_socket).
[
    py_test(
        name = "cl_coralnpu_tb" + c["suffix"] + "_loader_test",
        size = "large",
        srcs = ["f2/python/run_f2_loader_tb.py"],
        args = [
            "$(location :build_cl_coralnpu_tb" + c["suffix"] + ")",
            "$(location //sw/utils/f2_loader)",
            "$(location :f2_smoke_test.elf)",
        ],
        data = [
            ":build_cl_coralnpu_tb" + c["suffix"],
            ":f2_smoke_test.elf",
            "//sw/utils/f2_loader",
        ],
        main = "f2/python/run_f2_loader_tb.py",
        tags = ["manual"],
        deps = [requirement("pyelftools")],
    )
    for c in _F2_CL_CONFIGS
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
    # The simulator opens a pty for each UART, which the Linux sandbox does
    # not provide on some machines (#63).
    tags = [
        "exclusive",
        "no-sandbox",
    ],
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
    # The simulator opens a pty for each UART, which the Linux sandbox does
    # not provide on some machines (#63).
    tags = [
        "exclusive",
        "no-sandbox",
    ],
    deps = [
        "//utils/coralnpu_soc_loader:spi_driver",
        "@bazel_tools//tools/python/runfiles",
    ],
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
    name = "unpack_ispyocto",
    srcs = ["@ispyocto//:ispyocto_rtl_files"],
    outs = ["ispyocto_unpacked.done"],
    cmd = "mkdir -p ispyocto_unpacked && cp -r $(locations @ispyocto//:ispyocto_rtl_files) ispyocto_unpacked/ && touch $@",
)
