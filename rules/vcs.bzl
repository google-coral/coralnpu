# Copyright 2024 Google LLC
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

"""Bazel functions for VCS."""

load("@bazel_skylib//rules:common_settings.bzl", "BuildSettingInfo")
load("@coralnpu_host_cpus//:defs.bzl", "MAKE_JOBS")
load("@coralnpu_hw//rules:coverage.bzl", "vcs_coverage_cm_arg")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load("//rules:verilog.bzl", "VerilogInfo", "collect_verilog_files")

def _vcs_resource_estimator(os, input_size):
    return {"cpu": min(MAKE_JOBS, 2), "memory": 8192}

def _vcs_testbench_test_impl(ctx):
    all_files = collect_verilog_files(ctx.attr.deps).to_list()

    vcs_binary_output = ctx.actions.declare_file(ctx.attr.module)
    vcs_daidir_output = ctx.actions.declare_directory(
        ctx.attr.module + ".daidir",
    )

    verilog_files = []
    for file in all_files:
        if file.extension in ["dat", "mem"]:
            continue
        verilog_files.append(file)

    command = [
        "vcs",
        "-full64",
        "-sverilog",
    ]
    verilog_dirs = dict()
    for file in verilog_files:
        verilog_dirs[file.dirname] = None
    for verilog_file in verilog_files:
        command.append(verilog_file.path)
    command.append("-o")
    command.append(vcs_binary_output.path)

    ctx.actions.run_shell(
        outputs = [vcs_binary_output, vcs_daidir_output],
        inputs = verilog_files,
        command = " ".join(command),
        mnemonic = "VcsCompile",
        resource_set = _vcs_resource_estimator,
        use_default_shell_env = True,
        execution_requirements = {"no-sandbox": "1"},
    )

    return [DefaultInfo(
        runfiles = ctx.runfiles(files = [vcs_daidir_output]),
        executable = vcs_binary_output,
    )]

_vcs_testbench_test = rule(
    _vcs_testbench_test_impl,
    attrs = {
        "srcs": attr.label_list(allow_files = True),
        "deps": attr.label(
            doc = "The verilog target to create a test bench for.",
            providers = [VerilogInfo],
            mandatory = True,
        ),
        "module": attr.string(
            doc = "The name of the verilog module to verilate.",
            mandatory = True,
        ),
    },
    test = True,
)

def vcs_testbench_test(name, tags = [], **kwargs):
    _vcs_testbench_test(name = name, tags = ["vcs"] + tags, **kwargs)

def _vcs_binary_impl(ctx):
    verilog_files = collect_verilog_files(ctx.attr.verilog_deps, ctx.files.verilog_srcs).to_list()

    libs = []
    objects = []
    cflags = []
    headers_depsets = []

    for dep in ctx.attr.deps:
        # 1. Gather include paths and headers depset
        compilation_context = dep[CcInfo].compilation_context
        headers_depsets.append(compilation_context.headers)
        for include in compilation_context.quote_includes.to_list():
            cflags += ["-cflags", "-I" + include]
        for include in compilation_context.system_includes.to_list():
            cflags += ["-cflags", "-I" + include]

        # 2. Gather static libraries and object files
        transitive_linker_inputs = depset([], transitive = [dep[CcInfo].linking_context.linker_inputs])
        for link in transitive_linker_inputs.to_list():
            for library in link.libraries:
                if library.pic_static_library:
                    libs.append(library.pic_static_library)
                elif library.static_library:
                    libs.append(library.static_library)
                if library.pic_objects:
                    for obj in library.pic_objects:
                        objects.append(obj)
                elif library.objects:
                    for obj in library.objects:
                        objects.append(obj)

    vcs_binary_output = ctx.actions.declare_file(ctx.attr.name)
    vcs_simv_output = ctx.actions.declare_file(ctx.attr.name + "_simv")
    vcs_daidir_output = ctx.actions.declare_directory(ctx.attr.name + "_simv.daidir")

    script = ctx.actions.declare_file(ctx.attr.name + "_vcs_link.sh")

    stripped_dir = vcs_simv_output.path + ".stripped_libs"
    script_content = [
        "#!/bin/bash",
        "set -e",
        "mkdir -p %s" % stripped_dir,
    ]

    stripped_libs = []
    for lib in libs:
        stripped_path = stripped_dir + "/" + lib.basename
        script_content.append("cp -f %s %s" % (lib.path, stripped_path))
        script_content.append("chmod +w %s" % stripped_path)
        script_content.append("objcopy --remove-section=.sframe %s" % stripped_path)
        stripped_libs.append(stripped_path)

    stripped_objects = []
    for obj in objects:
        stripped_path = stripped_dir + "/" + obj.basename
        script_content.append("cp -f %s %s" % (obj.path, stripped_path))
        script_content.append("chmod +w %s" % stripped_path)
        script_content.append("objcopy --remove-section=.sframe %s" % stripped_path)
        stripped_objects.append(stripped_path)

    vcs_command = [
        "vcs",
        "-full64",
        "-sverilog",
        "-q",
        "+define+VCS",
        "-debug_access+all",
        "+notimingcheck",
        "-timescale=1ns/1ps",
        "-Mdir=" + vcs_simv_output.path + ".csrc",
        "-cpp",
        "clang++",
        "-cflags",
        "-std=c++17",
        "-cflags",
        "-I.",
        "-cflags",
        "-I..",
        "-LDFLAGS",
        "\"-lstdc++ -lm -lpthread -latomic -ldl\"",
        "-o",
        vcs_simv_output.path,
    ] + cflags + ctx.attr.build_args

    package_files = []
    other_files = []
    for file in verilog_files:
        if file.basename.endswith("pkg.sv") or file.basename.endswith("Pkg.sv") or file.basename.startswith("defs_"):
            package_files.append(file)
        else:
            other_files.append(file)
    sorted_verilog_files = package_files + other_files

    for file in sorted_verilog_files:
        vcs_command.append(file.path)

    for file in ctx.files.srcs:
        if file.extension in ["c", "cc", "cpp", "cxx"]:
            vcs_command.append(file.path)

    for lib_path in stripped_libs:
        vcs_command.append(lib_path)

    for obj_path in stripped_objects:
        vcs_command.append(obj_path)

    script_content.append(" ".join(vcs_command))

    ctx.actions.write(script, "\n".join(script_content), is_executable = True)

    # Generate user-facing runner script!
    runner_content = [
        "#!/bin/bash",
        'SIMV_ARGS=("-q" "-suppress=ASLR_DETECTED_INFO" "-no_save")',
        'for arg in "$@"; do',
        '  if [[ "$arg" == --binary=* ]]; then',
        '    val="${arg#*=}"',
        '    SIMV_ARGS+=("+binary=$val")',
        '  elif [[ "$arg" == --cycles=* ]]; then',
        '    val="${arg#*=}"',
        '    SIMV_ARGS+=("+cycles=$val")',
        '  elif [[ "$arg" == --trace ]]; then',
        '    SIMV_ARGS+=("+trace")',
        "  else",
        '    SIMV_ARGS+=("$arg")',
        "  fi",
        "done",
        'RUNNER_DIR=$(dirname "$0")',
        "# Filter out Synopsys noise!",
        '"$RUNNER_DIR/%s_simv" "${SIMV_ARGS[@]}" 2>&1 | grep -v -E \\' % ctx.attr.name,
        '  -e "^Chronologic VCS simulator" \\',
        '  -e "^Contains Synopsys proprietary" \\',
        '  -e "^Compiler version" \\',
        '  -e "^Notice: timing checks" \\',
        '  -e "^\\*Verdi\\*" \\',
        '  -e "^FSDB Dumper for VCS" \\',
        '  -e "^\\(C\\) 1996" \\',
        '  -e "^Time: 0 ps" \\',
        '  -e "^CPU Time:" \\',
        '  -e "^[A-Za-z]{3} [A-Za-z]{3} [ 0-9]{2}" \\',
        '  -e "^           V C S   S i m u l a t i o n" || true',
    ]
    ctx.actions.write(vcs_binary_output, "\n".join(runner_content), is_executable = True)

    headers_depset = depset([], transitive = headers_depsets)
    ctx.actions.run(
        inputs = depset(verilog_files + ctx.files.srcs + libs + objects, transitive = [headers_depset]),
        outputs = [vcs_simv_output, vcs_daidir_output],
        executable = script,
        mnemonic = "VcsCompile",
        resource_set = _vcs_resource_estimator,
        use_default_shell_env = True,
        execution_requirements = {"no-sandbox": "1"},
        progress_message = "[VCS Link] Linking %s" % ctx.label,
    )

    return [DefaultInfo(
        files = depset([vcs_binary_output]),
        runfiles = ctx.runfiles(files = [vcs_simv_output, vcs_daidir_output]),
        executable = vcs_binary_output,
    )]

_vcs_binary = rule(
    _vcs_binary_impl,
    attrs = {
        "verilog_srcs": attr.label_list(allow_files = True),
        "srcs": attr.label_list(allow_files = True),
        "verilog_deps": attr.label_list(
            doc = "Verilog library dependencies",
            providers = [VerilogInfo],
        ),
        "deps": attr.label_list(
            doc = "C++ static library dependencies",
            providers = [CcInfo],
        ),
        "build_args": attr.string_list(allow_empty = True),
        "_cc_toolchain": attr.label(
            doc = "CC compiler.",
            default = Label("@bazel_tools//tools/cpp:current_cc_toolchain"),
        ),
    },
    toolchains = [
        "@bazel_tools//tools/cpp:toolchain_type",
    ],
    executable = True,
)

def vcs_binary(name, tags = [], **kwargs):
    _vcs_binary(name = name, tags = ["vcs"] + tags, **kwargs)

def _execroot_path(path):
    if path.startswith("/"):
        return path
    if path == ".":
        return "$EXECROOT"
    return "$EXECROOT/" + path

def _vcs_model_impl(ctx):
    all_sources = []
    for src in ctx.attr.verilog_sources:
        if VerilogInfo in src:
            all_sources.extend(collect_verilog_files([src]).to_list())
        else:
            all_sources.extend(src[DefaultInfo].files.to_list())

    sv_files = []
    c_files = []
    extra_libs = []

    for f in all_sources:
        if f.extension in ["sv", "v"]:
            sv_files.append(f)
        elif f.extension in ["c", "cc", "cpp", "cxx"]:
            c_files.append(f)
        elif f.extension in ["a", "o"]:
            extra_libs.append(f)

    # Separate SV files: interfaces first, then packages/defs, then rest
    if_files = []
    pkg_files = []
    other_sv = []
    for f in sv_files:
        if f.basename.endswith("_if.sv"):
            if_files.append(f)
        elif f.basename.endswith("pkg.sv") or f.basename.endswith("Pkg.sv") or f.basename.startswith("defs_"):
            pkg_files.append(f)
        else:
            other_sv.append(f)
    sorted_sv_files = if_files + pkg_files + other_sv

    libs = list(extra_libs)
    objects = []
    cflags = []
    headers_depsets = []

    for f in ctx.files.coralnpu_mpact_lib:
        if f.extension == "a":
            libs.append(f)
        elif f.extension == "o":
            objects.append(f)

    for dep in ctx.attr.deps:
        if CcInfo in dep:
            compilation_context = dep[CcInfo].compilation_context
            headers_depsets.append(compilation_context.headers)
            for inc in compilation_context.includes.to_list():
                # Exclude Verilator's svdpi/vpi headers so VCS uses $VCS_HOME/include.
                if "verilator" not in inc:
                    cflags += ["-cflags", '"-I%s"' % _execroot_path(inc)]
            for inc in compilation_context.quote_includes.to_list():
                if "verilator" not in inc:
                    cflags += ["-cflags", '"-I%s"' % _execroot_path(inc)]
            for inc in compilation_context.system_includes.to_list():
                if "verilator" not in inc:
                    cflags += ["-cflags", '"-I%s"' % _execroot_path(inc)]

            transitive_linker_inputs = depset([], transitive = [dep[CcInfo].linking_context.linker_inputs])
            for link in transitive_linker_inputs.to_list():
                for library in link.libraries:
                    if library.pic_static_library:
                        libs.append(library.pic_static_library)
                    elif library.static_library:
                        libs.append(library.static_library)
                    if library.pic_objects:
                        for obj in library.pic_objects:
                            objects.append(obj)
                    elif library.objects:
                        for obj in library.objects:
                            objects.append(obj)

    unique_libs = []
    seen_libs = {}
    for lib in libs:
        if lib.path not in seen_libs:
            seen_libs[lib.path] = True
            unique_libs.append(lib)

    unique_objects = []
    seen_objs = {}
    for obj in objects:
        if obj.path not in seen_objs:
            seen_objs[obj.path] = True
            unique_objects.append(obj)

    vcs_binary_output = ctx.actions.declare_file(ctx.attr.name)
    vcs_simv_output = ctx.actions.declare_file(ctx.attr.name + "_simv")
    vcs_daidir_output = ctx.actions.declare_directory(ctx.attr.name + "_simv.daidir")
    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    cm_arg = vcs_coverage_cm_arg(cov_mode)
    vcs_vdb_output = (
        ctx.actions.declare_directory(ctx.attr.name + "_simv.vdb") if cm_arg else None
    )

    script = ctx.actions.declare_file(ctx.attr.name + "_vcs_compile.sh")

    simv_base = vcs_simv_output.basename
    stripped_dir = "$TMPDIR_PATH/stripped_libs"
    tmp_simv = "$TMPDIR_PATH/" + simv_base
    tmp_daidir = tmp_simv + ".daidir"
    tmp_vdb = tmp_simv + ".vdb"
    script_content = [
        "#!/bin/bash",
        "set -e",
        "EXECROOT=$PWD",
        'TMPDIR_PATH="$(mktemp -d "$EXECROOT/%s_tmp.XXXXXX")"' % ctx.attr.name,
        """trap 'rm -rf "$TMPDIR_PATH"' EXIT""",
        'mkdir -p "%s"' % stripped_dir,
    ]

    stripped_libs = []
    for i, lib in enumerate(unique_libs):
        stripped_path = "%s/%d_%s" % (stripped_dir, i, lib.basename)
        script_content.append('cp -f "%s" "%s"' % (_execroot_path(lib.path), stripped_path))
        script_content.append('chmod +w "%s"' % stripped_path)
        script_content.append('objcopy --remove-section=.sframe "%s" 2>/dev/null || true' % stripped_path)
        stripped_libs.append('"%s"' % stripped_path)

    stripped_objects = []
    for i, obj in enumerate(unique_objects):
        stripped_path = "%s/%d_%s" % (stripped_dir, i, obj.basename)
        script_content.append('cp -f "%s" "%s"' % (_execroot_path(obj.path), stripped_path))
        script_content.append('chmod +w "%s"' % stripped_path)
        script_content.append('objcopy --remove-section=.sframe "%s" 2>/dev/null || true' % stripped_path)
        stripped_objects.append('"%s"' % stripped_path)

    script_content.append('cd "$TMPDIR_PATH"')

    vcs_command = [
        "vcs",
        "-full64",
        "-sverilog",
        "-q",
        "+define+VCS",
        "-debug_access+all",
        "+notimingcheck",
        "-timescale=1ns/1ps",
        '-Mdir="$TMPDIR_PATH/csrc"',
        "-cpp",
        "clang++",
        "-cflags",
        "-std=c++17",
        "-cflags",
        "-I.",
        "-cflags",
        '"-I$EXECROOT"',
        "-cflags",
        '"-I$EXECROOT/.."',
        "-LDFLAGS",
        '"-lstdc++ -lm -lpthread -latomic -ldl"',
        "-o",
        '"%s"' % tmp_simv,
    ]

    if ctx.attr.hdl_toplevel:
        vcs_command.extend(["-top", ctx.attr.hdl_toplevel])

    for inc_file in ctx.files.include_dirs:
        vcs_command.append('"+incdir+%s"' % _execroot_path(inc_file.path))
    vcs_command.append('"+incdir+$EXECROOT"')
    vcs_command.append('"+incdir+$EXECROOT/tests/uvm"')
    vcs_command.append('"+incdir+$EXECROOT/tests/uvm/common"')

    vcs_command += cflags
    vcs_command += ctx.attr.cflags
    if cm_arg:
        vcs_command.extend([
            "-cm",
            cm_arg,
            "-cm_report",
            "noinitial",
            "-cm_seqnoconst",
            "-cm_dir",
            '"%s"' % tmp_vdb,
            "-cm_hier",
            '"%s"' % _execroot_path(ctx.file._vcs_coverage_hier.path),
            "-suppress=VCM-HFUFR",
        ])

    for f in sorted_sv_files:
        vcs_command.append('"%s"' % _execroot_path(f.path))

    for f in c_files:
        vcs_command.append('"%s"' % _execroot_path(f.path))

    for lib_path in stripped_libs:
        vcs_command.append(lib_path)

    for obj_path in stripped_objects:
        vcs_command.append(obj_path)

    script_content.append(" ".join(vcs_command))
    script_content.append('cp "%s" "$EXECROOT/%s"' % (tmp_simv, vcs_simv_output.path))
    script_content.append('mkdir -p "$EXECROOT/%s"' % vcs_daidir_output.path)
    script_content.append('cp -r "%s/." "$EXECROOT/%s/"' % (tmp_daidir, vcs_daidir_output.path))
    if vcs_vdb_output:
        script_content.append('mkdir -p "$EXECROOT/%s"' % vcs_vdb_output.path)
        script_content.append('if [ -d "%s" ]; then cp -r "%s/." "$EXECROOT/%s/"; fi' % (
            tmp_vdb,
            tmp_vdb,
            vcs_vdb_output.path,
        ))
    ctx.actions.write(script, "\n".join(script_content), is_executable = True)

    runner_content = [
        "#!/bin/bash",
        'SIMV_ARGS=("-q" "-suppress=ASLR_DETECTED_INFO" "-no_save")',
        'for arg in "$@"; do',
        '  if [[ "$arg" == --binary=* ]]; then',
        '    val="${arg#*=}"',
        '    SIMV_ARGS+=("+binary=$val")',
        '  elif [[ "$arg" == --cycles=* ]]; then',
        '    val="${arg#*=}"',
        '    SIMV_ARGS+=("+cycles=$val")',
        '  elif [[ "$arg" == --trace ]]; then',
        '    SIMV_ARGS+=("+trace")',
        "  else",
        '    SIMV_ARGS+=("$arg")',
        "  fi",
        "done",
        'RUNNER_DIR=$(dirname "$0")',
        'exec "$RUNNER_DIR/%s_simv" "${SIMV_ARGS[@]}"' % ctx.attr.name,
    ]
    ctx.actions.write(vcs_binary_output, "\n".join(runner_content), is_executable = True)

    headers_depset = depset([], transitive = headers_depsets)
    extra_cov_inputs = [ctx.file._vcs_coverage_hier] if cm_arg else []
    action_inputs = depset(
        all_sources + unique_libs + unique_objects + ctx.files.coralnpu_mpact_lib + ctx.files.deps + extra_cov_inputs,
        transitive = [headers_depset],
    )
    compile_outputs = [vcs_simv_output, vcs_daidir_output] + ([vcs_vdb_output] if vcs_vdb_output else [])

    ctx.actions.run(
        inputs = action_inputs,
        outputs = compile_outputs,
        executable = script,
        mnemonic = "VcsCompile",
        resource_set = _vcs_resource_estimator,
        use_default_shell_env = True,
        execution_requirements = {"no-sandbox": "1"},
        progress_message = "[VCS Compile] Compiling VCS model %s" % ctx.label,
    )

    cov_runfiles = all_sources if cm_arg else []
    return [
        DefaultInfo(
            files = depset([vcs_binary_output]),
            runfiles = ctx.runfiles(files = compile_outputs + cov_runfiles),
            executable = vcs_binary_output,
        ),
        OutputGroupInfo(
            all_files = depset([vcs_binary_output] + compile_outputs),
        ),
    ]

_vcs_model = rule(
    _vcs_model_impl,
    attrs = {
        "verilog_sources": attr.label_list(allow_files = True),
        "include_dirs": attr.label_list(allow_files = True),
        "hdl_toplevel": attr.string(mandatory = True),
        "cflags": attr.string_list(default = []),
        "coralnpu_mpact_lib": attr.label(allow_files = True),
        "deps": attr.label_list(
            doc = "Dependencies (CcInfo, VerilogInfo, DefaultInfo)",
            providers = [[CcInfo], [VerilogInfo], [DefaultInfo]],
        ),
        "_cc_toolchain": attr.label(
            doc = "CC compiler.",
            default = Label("@bazel_tools//tools/cpp:current_cc_toolchain"),
        ),
        "_rtl_coverage": attr.label(
            default = Label("@coralnpu_hw//rules:rtl_coverage"),
        ),
        "_vcs_coverage_hier": attr.label(
            default = Label("@coralnpu_hw//rules:vcs_coverage_hier.cfg"),
            allow_single_file = True,
        ),
    },
    toolchains = [
        "@bazel_tools//tools/cpp:toolchain_type",
    ],
    executable = True,
)

def vcs_model(name, tags = [], **kwargs):
    _vcs_model(name = name, tags = ["vcs"] + tags, **kwargs)
