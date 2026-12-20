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

load("@bazel_tools//tools/build_defs/cc:action_names.bzl", "ACTION_NAMES")
load(
    "@bazel_tools//tools/cpp:cc_toolchain_config_lib.bzl",
    "feature",
    "feature_set",
    "flag_group",
    "flag_set",
    "tool_path",
)

all_link_actions = [
    ACTION_NAMES.cpp_link_executable,
    ACTION_NAMES.cpp_link_dynamic_library,
    ACTION_NAMES.cpp_link_nodeps_dynamic_library,
]

cpp_compile_actions = [
    ACTION_NAMES.cpp_compile,
    ACTION_NAMES.cpp_header_parsing,
    ACTION_NAMES.cpp_module_compile,
    ACTION_NAMES.cpp_module_codegen,
]

other_compile_actions = [
    ACTION_NAMES.c_compile,
    ACTION_NAMES.assemble,
    ACTION_NAMES.preprocess_assemble,
    ACTION_NAMES.linkstamp_compile,
    ACTION_NAMES.lto_backend,
    ACTION_NAMES.clif_match,
]

all_compile_actions = cpp_compile_actions + other_compile_actions

def _impl(ctx):
    tool_paths = [
        tool_path(
            name = "clang",
            path = "wrappers/clang",
        ),
        tool_path(
            name = "gcc",
            path = "wrappers/gcc",
        ),
        tool_path(
            name = "ld",
            path = "wrappers/ld",
        ),
        tool_path(
            name = "ar",
            path = "wrappers/ar",
        ),
        tool_path(
            name = "cpp",
            path = "wrappers/cpp",
        ),
        tool_path(
            name = "gcov",
            path = "/bin/false",
        ),
        tool_path(
            name = "nm",
            path = "/bin/false",
        ),
        tool_path(
            name = "objdump",
            path = "wrappers/objdump",
        ),
        tool_path(
            name = "objcopy",
            path = "wrappers/objcopy",
        ),
        tool_path(
            name = "strip",
            path = "/bin/false",
        ),
    ]

    # This is huge. Won't fit in 8K itcm,
    # but should fit in the highmem variant.
    printf_float_feature = feature(
        name = "printf_float",
        enabled = False,
        flag_sets = [
            flag_set(
                actions = all_link_actions,
                flag_groups = [
                    flag_group(
                        flags = [
                            "-u",
                            "_printf_float",
                        ],
                    ),
                ],
            ),
        ],
    )

    warnings_feature = feature(
        name = "warnings",
        enabled = True,
        flag_sets = [
            flag_set(
                actions = all_compile_actions,
                flag_groups = [
                    flag_group(
                        flags = [
                            "-Wall",
                            "-Werror",
                        ],
                    ),
                ],
            ),
        ],
    )

    tc_root = ctx.file._toolchain_root.dirname
    prefix = ctx.attr.toolchain_prefix
    ver = ctx.attr.gcc_version
    clang_ver = ctx.attr.clang_version
    includes_feature = feature(
        name = "includes",
        enabled = True,
        flag_sets = [
            flag_set(
                actions = all_compile_actions,
                flag_groups = [
                    flag_group(
                        flags = [
                            "-nostdinc",
                            "-isystem",
                            tc_root + "/" + prefix + "/include/c++/" + ver,
                            "-isystem",
                            tc_root + "/" + prefix + "/include/c++/" + ver + "/backward",
                            "-isystem",
                            tc_root + "/" + prefix + "/include/c++/" + ver + "/" + prefix,
                            "-isystem",
                            tc_root + "/lib/gcc/" + prefix + "/" + ver + "/include",
                            "-isystem",
                            tc_root + "/lib/clang/" + clang_ver + "/include",
                            "-isystem",
                            tc_root + "/" + prefix + "/include",
                        ],
                    ),
                ],
            ),
        ],
    )

    # use zvl128b once GCC PR126803 fixed, zvl64b rejects overloaded intrinsics on e8m8 & vbool1
    arch = "rv64imf_zve32f_zvl64b_zicsr_zifencei_zbb_zfbfmin_zvfbfmin_zvfbfwma" if ctx.attr.is_rv64 else "rv32imf_zve32f_zvl64b_zicsr_zifencei_zbb_zfbfmin_zvfbfmin_zvfbfwma"
    abi = "lp64" if ctx.attr.is_rv64 else "ilp32"
    architecture_flag_set = flag_set(
        actions = all_compile_actions + all_link_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-march=" + arch,
                    "-mabi=" + abi,
                    "-mcmodel=medany",
                    "-nostdlib",
                ],
            ),
        ],
    )

    nano_spec_flag_set = flag_set(
        actions = all_link_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "--specs=nano.specs",
                    "-Wl,--start-group",
                    "-lstdc++",
                    "-lm",
                    "-lc",
                    "-lgcc",
                    "-Wl,--end-group",
                    "-nostartfiles",
                ],
            ),
        ],
    )

    semihosting_spec_flag_set = flag_set(
        actions = all_link_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "--specs=htif_nano.specs",
                    "-lsemihost",
                    "-Wl,--start-group",
                    "-lstdc++",
                    "-lm",
                    "-lc",
                    "-lgcc",
                    "-Wl,--end-group",
                ],
            ),
        ],
    )

    spec_flag_set = semihosting_spec_flag_set if ctx.attr.semihosting else nano_spec_flag_set

    sys_feature = feature(
        name = "sys_spec",
        enabled = True,
        flag_sets = [
            architecture_flag_set,
            spec_flag_set,
        ],
    )

    gc_sections = flag_set(
        actions = all_link_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-Wl,--gc-sections",
                ],
            ),
        ],
    )

    no_rtti = flag_set(
        actions = cpp_compile_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-fno-rtti",
                ],
            ),
        ],
    )

    no_exceptions = flag_set(
        actions = cpp_compile_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-fno-exceptions",
                ],
            ),
        ],
    )

    baseline_compilation_flags_feature = feature(
        name = "baseline_compilation_flags",
        enabled = True,
        flag_sets = [
            no_rtti,
            no_exceptions,
            # Section GC is always on for code size.
            gc_sections,
        ],
    )

    define_ndebug_feature = feature(
        name = "define_ndebug",
        enabled = False,
        flag_sets = [
            flag_set(
                actions = all_compile_actions,
                flag_groups = [
                    flag_group(
                        flags = [
                            "-DNDEBUG",
                        ],
                    ),
                ],
            ),
        ],
    )

    opt_compile_flag_set = flag_set(
        actions = all_compile_actions,
        flag_groups = [
            flag_group(
                flags = [
                    # No debug symbols here
                    # Ideally we want -Os here, but our current gcc is very stupid at -Os.
                    "-O3",
                    "-ffunction-sections",
                    "-fdata-sections",
                ],
            ),
        ],
    )

    opt_feature = feature(
        name = "opt",
        enabled = False,
        flag_sets = [
            opt_compile_flag_set,
        ],
        provides = ["compilation_mode"],
        implies = ["define_ndebug"],
    )

    dbg_flag_set = flag_set(
        actions = all_compile_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-g3",
                    "-Og",
                ],
            ),
        ],
    )

    dbg_feature = feature(
        name = "dbg",
        enabled = False,
        flag_sets = [
            dbg_flag_set,
        ],
        provides = ["compilation_mode"],
    )

    fastbuild_flag_set = flag_set(
        actions = all_compile_actions,
        flag_groups = [
            flag_group(
                flags = [
                    "-g3",
                    "-O1",
                ],
            ),
        ],
    )

    fastbuild_feature = feature(
        name = "fastbuild",
        enabled = False,
        flag_sets = [
            fastbuild_flag_set,
        ],
        provides = ["compilation_mode"],
        implies = ["define_ndebug"],
    )

    strip_debug_symbols_feature = feature(
        name = "strip_debug_symbols",
        flag_sets = [
            flag_set(
                actions = all_link_actions,
                flag_groups = [
                    flag_group(
                        flags = ["-g"],
                        expand_if_available = "strip_debug_symbols",
                    ),
                ],
            ),
        ],
    )

    generate_linker_map_feature = feature(
        name = "generate_linker_map",
        enabled = True,
        flag_sets = [
            flag_set(
                actions = all_link_actions,
                flag_groups = [
                    flag_group(
                        flags = ["-Wl,-Map,%{output_execpath}.map"],
                    ),
                ],
            ),
        ],
    )

    target_cpu = "riscv64" if ctx.attr.is_rv64 else "riscv32"
    abi = "lp64" if ctx.attr.is_rv64 else "ilp32"
    return cc_common.create_cc_toolchain_config_info(
        ctx = ctx,
        toolchain_identifier = "coralnpu_v2_toolchain",
        host_system_name = "local",
        target_system_name = "coralnpu_v2",
        target_cpu = target_cpu,
        target_libc = "newlib",
        compiler = "clang",
        abi_version = abi,
        abi_libc_version = abi,
        features = [
            includes_feature,
            printf_float_feature,
            sys_feature,
            warnings_feature,
            baseline_compilation_flags_feature,
            define_ndebug_feature,
            dbg_feature,
            fastbuild_feature,
            opt_feature,
            strip_debug_symbols_feature,
            generate_linker_map_feature,
        ],
        tool_paths = tool_paths,
    )

coralnpu_v2_cc_toolchain_config = rule(
    implementation = _impl,
    attrs = {
        "semihosting": attr.bool(),
        "toolchain_prefix": attr.string(default = "riscv64-unknown-elf"),
        "gcc_version": attr.string(default = "16.1.0"),
        "clang_version": attr.string(default = "20"),
        "is_rv64": attr.bool(default = False),
        "_toolchain_root": attr.label(
            default = "@toolchain_coralnpu_v2//:BUILD.bazel",
            allow_single_file = True,
        ),
    },
    provides = [CcToolchainConfigInfo],
)
