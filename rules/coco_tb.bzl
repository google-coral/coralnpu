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

"""Convenience wrapper for Verilator driven cocotb."""

load("@bazel_skylib//rules:common_settings.bzl", "BuildSettingInfo")
load("@coralnpu_host_cpus//:defs.bzl", "ACTION_JOBS", "NUM_CPUS")
load("@coralnpu_hw//rules:coverage.bzl", "clean_bazel_label", "vcs_coverage_cm_arg", "verilator_coverage_flags")
load("@coralnpu_hw//rules:verilog.bzl", "VerilogInfo", "collect_verilog_files")
load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@rules_cc//cc:find_cc_toolchain.bzl", "find_cc_toolchain")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load("@rules_python//python:defs.bzl", "PyInfo", "py_binary", "py_library")

# Per-action CPU budget and `make -j` thread count for Verilator builds.
# Matches `verilator_resource_estimator` 1:1 so Bazel's local scheduler
# bounds total concurrent compiler processes to `--jobs` / `--local_resources`.
verilator_make_parallelism = ACTION_JOBS

VcsSimulationInfo = provider(
    doc = "Contains outputs of a VCS simulation run",
    fields = {
        "log_file": "File: The simulation log file",
        "status_file": "File: The simulation status file",
        "fsdb_file": "File: The FSDB waveform file (optional)",
    },
)

def verilator_resource_estimator(os, input_size):
    return {"cpu": verilator_make_parallelism, "memory": 4096}

def verilator_cocotb_resource_estimator(os, input_size):
    # Verilate runs `make -j ACTION_JOBS OPT_FAST=-O3` inside a single action;
    # reserve ~1.5 GB per concurrent C++ compile (6 GB at ACTION_JOBS = 4).
    return {"cpu": verilator_make_parallelism, "memory": max(4096, verilator_make_parallelism * 1536)}

def vcs_resource_estimator(os, input_size):
    # VCS elaboration with -kdb and +acc+3 on full CoralNPU SoC/RVV/VME
    # designs peaks at 6-10 GB RAM per action. Reserve 8 GB and 2 CPUs so
    # Bazel's local scheduler bounds concurrent VCS compilations instead of
    # assuming the 250 MB / 1 CPU default and OOM-killing CI containers.
    return {"cpu": min(verilator_make_parallelism, 2), "memory": 8192}

def _verilator_cocotb_model_impl(ctx):
    hdl_toplevel = ctx.attr.hdl_toplevel
    outdir_name = ctx.attr.name + "_build"

    cc_toolchain = find_cc_toolchain(ctx)
    compiler_executable = cc_toolchain.compiler_executable
    ar_executable = cc_toolchain.ar_executable
    ld_executable = cc_toolchain.ld_executable

    # Collect DPI/C++ dependencies
    dpi_srcs_dict = {}
    dpi_includes = []
    dpi_files_dict = {}
    verilog_srcs = []

    def add_dpi_src(f):
        if type(f) == "File" and f.extension in ["cc", "cpp", "cxx", "c", "a", "o"]:
            dpi_srcs_dict[f.path] = "$PWD/" + f.path
            dpi_files_dict[f.path] = f

    def add_dpi_file(f):
        if type(f) == "File":
            dpi_files_dict[f.path] = f

    # We need to collect CC sources transitively
    all_deps = list(ctx.attr.deps)
    if ctx.attr._sram_backdoor:
        has_sram_backdoor = False
        for d in all_deps:
            if d.label == ctx.attr._sram_backdoor.label:
                has_sram_backdoor = True
                break
        if not has_sram_backdoor:
            all_deps.append(ctx.attr._sram_backdoor)

    for dep in all_deps:
        if CcInfo in dep:
            cc_info = dep[CcInfo]

            # Transitive includes
            for inc in cc_info.compilation_context.includes.to_list():
                dpi_includes.append("-I" + inc)
            for inc in cc_info.compilation_context.quote_includes.to_list():
                dpi_includes.append("-I" + inc)
            for inc in cc_info.compilation_context.system_includes.to_list():
                dpi_includes.append("-I" + inc)

            # Transitive headers
            for f in cc_info.compilation_context.headers.to_list():
                add_dpi_file(f)

            # Transitive sources
            # Bazel rules often put sources in DefaultInfo
            for f in dep[DefaultInfo].files.to_list():
                add_dpi_src(f)
                if f.extension in ["h", "hh", "hpp"]:
                    add_dpi_file(f)

            # Check transitive linker inputs for sources that might be hidden
            # This is necessary for targets that don't have sources in DefaultInfo
            for li in cc_info.linking_context.linker_inputs.to_list():
                for lib in li.libraries:
                    if lib.static_library:
                        add_dpi_file(lib.static_library)
                    if lib.pic_static_library:
                        add_dpi_file(lib.pic_static_library)
                    if lib.objects:
                        for obj in lib.objects:
                            add_dpi_file(obj)

        if VerilogInfo in dep:
            verilog_srcs.append(dep[VerilogInfo].dag)

    # Collect all input files for the action and their paths
    all_inputs_dict = {}
    verilog_paths = []

    def add_input(f):
        if type(f) == "File":
            all_inputs_dict[f.path] = f
            return True
        return False

    for f in dpi_files_dict.values():
        add_input(f)

    # Process verilog sources collected from deps and direct attributes
    for f in verilog_srcs:
        if type(f) == "File":
            if add_input(f):
                verilog_paths.append(f.path)
        elif hasattr(f, "to_list"):  # It's a depset from VerilogInfo.dag
            for node in f.to_list():
                for s in node.srcs:
                    if add_input(s):
                        verilog_paths.append(s.path)

    if ctx.attr.verilog_source:
        f = ctx.file.verilog_source
        add_input(f)
        verilog_paths.append(f.path)

    for f in ctx.files.verilog_sources:
        add_input(f)
        verilog_paths.append(f.path)

    vlt_file = ctx.actions.declare_file(ctx.attr.name + ".vlt")
    ctx.actions.expand_template(
        output = vlt_file,
        template = ctx.file.vlt_tpl,
        substitutions = {"{HDL_TOPLEVEL}": hdl_toplevel},
    )
    add_input(vlt_file)

    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    cov_flags_str = ""
    if cov_mode != "off":
        add_input(ctx.file._coverage_waivers)
        cov_flags_str = " ".join(verilator_coverage_flags(cov_mode)) + " $PWD/" + ctx.file._coverage_waivers.path

    output_file = ctx.actions.declare_file(outdir_name + "/" + hdl_toplevel)
    make_log = ctx.actions.declare_file(outdir_name + "/make.log")
    outdir = output_file.dirname

    # The @verilator runfiles live at <bin>.runfiles/<canonical>,
    # where <canonical> is the verilator repo's canonical name.
    # Resolve via the verilator target's owner rather than hardcoding it.
    verilator_canonical = ctx.executable._verilator_bin.owner.workspace_name
    verilator_root = "$PWD/{}.runfiles/{}".format(
        ctx.executable._verilator_bin.path,
        verilator_canonical,
    )
    cocotb_lib_path = "$PWD/{}".format(ctx.files._cocotb_verilator_lib[0].dirname)

    # Prepend $PWD to paths for verilator to find them in the sandbox
    verilog_sources_str = " ".join(["$PWD/" + p if not p.startswith("/") else p for p in verilog_paths])

    verilator_cmd = " ".join("""
        VERILATOR_ROOT={verilator_root} {verilator} \
            -cc \
            --exe \
            -Mdir {outdir} \
            --top-module {hdl_toplevel} \
            --vpi \
            --prefix Vtop \
            -o {hdl_toplevel} \
            -LDFLAGS "-rdynamic -Wl,-rpath {cocotb_lib_path} -L{cocotb_lib_path} -lcocotbvpi_verilator -ldl" \
            {trace} \
            {coverage} \
            {cflags} \
            -I. -Ihdl/verilog {dpi_includes} \
            $PWD/{verilator_cpp} \
            $PWD/{vlt_file} \
            {dpi_srcs} \
            {verilog_sources}
    """.strip().split("\n")).format(
        verilator = ctx.executable._verilator_bin.path,
        verilator_root = verilator_root,
        outdir = outdir,
        hdl_toplevel = hdl_toplevel,
        cocotb_lib_path = cocotb_lib_path,
        cflags = " ".join(ctx.attr.cflags),
        dpi_includes = " ".join({inc: None for inc in dpi_includes}.keys()),  # Unique includes
        verilator_cpp = ctx.files._cocotb_verilator_cpp[0].path,
        vlt_file = vlt_file.path,
        dpi_srcs = " ".join(dpi_srcs_dict.values()),
        verilog_sources = verilog_sources_str,
        trace = "--trace" if ctx.attr.trace else "",
        coverage = cov_flags_str,
    )

    def _abs(p):
        return p if p.startswith("/") else "$PWD/" + p

    make_cmd = "{{ PATH=`dirname {ld}`:$PATH make -j {parallelism} -C {outdir} -f Vtop.mk OPT_FAST=-O3 {trace} {coverage} CXX={cxx} AR={ar} LINK={cxx} > {make_log} 2>&1 || {{ cat {make_log} >&2; exit 1; }}; }}".format(
        outdir = outdir,
        cocotb_lib_path = cocotb_lib_path,
        make_log = make_log.path,
        trace = "VM_TRACE=1" if ctx.attr.trace else "",
        coverage = "VM_COVERAGE=1" if cov_mode != "off" else "",
        ar = _abs(ar_executable),
        ld = _abs(ld_executable),
        cxx = _abs(compiler_executable),
        parallelism = verilator_make_parallelism,
    )

    script = " && ".join([verilator_cmd.strip(), make_cmd])

    ctx.actions.run_shell(
        outputs = [output_file, make_log],
        tools = ctx.files._verilator_bin,
        inputs = depset(
            [f for f in all_inputs_dict.values()],
            transitive = [
                depset(ctx.files._verilator),
                depset(ctx.files._cocotb_verilator_lib),
                depset(ctx.files._cocotb_verilator_cpp),
                cc_toolchain.all_files,
            ],
        ),
        command = script,
        mnemonic = "Verilate",
        resource_set = verilator_cocotb_resource_estimator,
    )

    return [
        DefaultInfo(
            files = depset([output_file, make_log]),
            runfiles = ctx.runfiles(files = [output_file, make_log]),
            executable = output_file,
        ),
        OutputGroupInfo(
            all_files = depset([output_file, make_log]),
        ),
    ]

def _vcs_cocotb_model_impl(ctx):
    hdl_toplevel = ctx.attr.hdl_toplevel
    outdir_name = ctx.attr.name + "_vcs_build"

    verilog_files = collect_verilog_files(ctx.attr.verilog_sources).to_list()

    output_simv = ctx.actions.declare_file(outdir_name + "/simv")
    output_daidir = ctx.actions.declare_directory(outdir_name + "/simv.daidir")
    output_vdb = ctx.actions.declare_directory(outdir_name + "/simv.vdb")

    vcs_lib = None
    for f in ctx.files._vcs_libs:
        if f.basename == "libcocotbvpi_vcs.so":
            vcs_lib = f
            break
    if not vcs_lib:
        fail("Could not find libcocotbvpi_vcs.so in _vcs_libs")

    # Expand location in build_args
    expanded_build_args = [ctx.expand_location(arg, ctx.attr.data) for arg in ctx.attr.build_args]
    if "-I../hdl/verilog" not in expanded_build_args:
        expanded_build_args.extend(["-CFLAGS", "-I../hdl/verilog"])
    if "../hdl/verilog/sram_backdoor.cc" not in expanded_build_args:
        expanded_build_args.append("../hdl/verilog/sram_backdoor.cc")
    if not any([arg.startswith("-debug_access") for arg in expanded_build_args]):
        # Cocotb VPI requires read/write/force/value-change-callback access;
        # +vpi+1 without -debug_access+...+cbk disables VPI callbacks and hangs
        # signal edge triggers (RisingEdge/FallingEdge) in VCS.
        expanded_build_args.append("-debug_access+r+w+wn+f+fn+cbk")

    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    cm_arg = vcs_coverage_cm_arg(cov_mode)
    extra_cov_inputs = []
    if cm_arg and "-cm" not in expanded_build_args:
        expanded_build_args.extend([
            "-cm",
            cm_arg,
            "-cm_report",
            "noinitial",
            "-cm_seqnoconst",
            "-cm_hier",
            "$EXECROOT/" + ctx.file._vcs_coverage_hier.path,
        ])
        extra_cov_inputs.append(ctx.file._vcs_coverage_hier)

    # We need absolute paths for files we pass explicitly (sources, includes, libs)
    # because we will CD into a subdirectory.
    includes_args = ["+incdir+$EXECROOT/" + inc for inc in ctx.attr.includes]
    defines_args = ["+define+{}={}".format(name, value) for name, value in ctx.attr.defines.items()]
    parameters_args = ["-pvalue+{}.{}={}".format(hdl_toplevel, name, value) for name, value in ctx.attr.parameters.items()]
    sources_args = ["$EXECROOT/" + f.path for f in verilog_files]

    vcs_opts = [
        "-full64",
        "+acc+3",
        "-sverilog",
        "-LDFLAGS",
        "-Wl,--no-as-needed",
        "-q",
        "-suppress=VPI-CT-NS,SV-LCM-PPWI,VCM-HFUFR",
    ]

    load_arg = "-load ./{}:vlog_startup_routines_bootstrap".format(vcs_lib.basename)

    wrapper = ctx.actions.declare_file(ctx.attr.name + "_vcs_compile.sh")

    ctx.actions.expand_template(
        template = ctx.file._template,
        output = wrapper,
        substitutions = {
            "%{OUTDIR_NAME}%": outdir_name,
            "%{VCS_OPTS}%": " ".join(vcs_opts),
            "%{LOAD_ARG}%": load_arg,
            "%{BUILD_ARGS}%": " ".join(expanded_build_args),
            "%{INCLUDES}%": " ".join(includes_args),
            "%{DEFINES}%": " ".join(defines_args),
            "%{PARAMETERS}%": " ".join(parameters_args),
            "%{HDL_TOPLEVEL}%": hdl_toplevel,
            "%{SOURCES}%": " ".join(sources_args),
            "%{OUTPUT_SIMV}%": output_simv.path,
            "%{OUTPUT_DAIDIR}%": output_daidir.path,
            "%{OUTPUT_VDB}%": output_vdb.path,
            "%{VCS_LIB_DIR}%": vcs_lib.dirname,
        },
    )

    inputs = verilog_files + ctx.files._vcs_libs + ctx.files.data + ctx.files._sram_backdoor_files + extra_cov_inputs + [wrapper]

    # Note: VCS compilation (VcsCompile) requires access to host mounts, license
    # servers, or container wrappers (such as podman) that cannot initialize inside
    # Bazel's linux-sandbox. Compilation runs inside a per-target '%{OUTDIR_NAME}%_tmp'
    # directory with '-Mdir=csrc', so concurrent local VcsCompile actions never
    # share 'csrc/' in the execroot.
    ctx.actions.run_shell(
        outputs = [output_simv, output_daidir, output_vdb],
        inputs = depset(inputs),
        command = "bash {}".format(wrapper.path),
        mnemonic = "VcsCompile",
        resource_set = vcs_resource_estimator,
        use_default_shell_env = True,
        execution_requirements = {"no-sandbox": "1"},
    )

    cov_runfiles = verilog_files if cm_arg else []
    return [
        DefaultInfo(
            files = depset([output_simv]),
            runfiles = ctx.runfiles(files = [output_simv, output_daidir, output_vdb] + cov_runfiles),
            executable = output_simv,
        ),
    ]

vcs_cocotb_model = rule(
    doc = """Builds a VCS model for cocotb.
    """,
    implementation = _vcs_cocotb_model_impl,
    attrs = {
        "verilog_sources": attr.label_list(providers = [VerilogInfo], allow_files = True),
        "hdl_toplevel": attr.string(mandatory = True),
        "build_args": attr.string_list(default = []),
        "defines": attr.string_dict(default = {}),
        "includes": attr.string_list(default = []),
        "parameters": attr.string_dict(default = {}),
        "data": attr.label_list(allow_files = True, default = []),
        "_vcs_libs": attr.label(
            default = "@coralnpu_pip_deps_cocotb//:cocotb_libs",
            allow_files = True,
        ),
        "_template": attr.label(
            default = Label("@coralnpu_hw//rules:vcs_model_wrapper.sh.template"),
            allow_single_file = True,
        ),
        "_sram_backdoor_files": attr.label(
            default = Label("//hdl/verilog:dpi_files"),
            allow_files = True,
        ),
        "_rtl_coverage": attr.label(
            default = Label("@coralnpu_hw//rules:rtl_coverage"),
        ),
        "_vcs_coverage_hier": attr.label(
            default = Label("@coralnpu_hw//rules:vcs_coverage_hier.cfg"),
            allow_single_file = True,
        ),
    },
    executable = True,
)

verilator_cocotb_model = rule(
    doc = """Builds a verilator model for cocotb.

    This rule takes a verilog source file and a toplevel module name and
    builds a verilator model that can be used with cocotb.

    It returns a DefaultInfo provider with an executable that can be run
    to execute the simulation.

    Attributes:
        verilog_source: The verilog source file to build the model from.
        hdl_toplevel: The name of the toplevel module.
        cflags: A list of flags to pass to the compiler.
        deps: Additional C++/DPI dependencies (CcInfo).
    """,
    implementation = _verilator_cocotb_model_impl,
    attrs = {
        "verilog_source": attr.label(allow_single_file = True, mandatory = False),
        "verilog_sources": attr.label_list(allow_files = [".v", ".sv"]),
        "hdl_toplevel": attr.string(mandatory = True),
        "cflags": attr.string_list(default = []),
        "deps": attr.label_list(providers = [[CcInfo], [VerilogInfo]]),
        "trace": attr.bool(default = False),
        "vlt_tpl": attr.label(
            default = "@coralnpu_hw//rules:default.vlt.tpl",
            allow_single_file = True,
        ),
        "_verilator": attr.label(
            default = "@verilator//:verilator",
            executable = True,
            cfg = "exec",
        ),
        "_verilator_bin": attr.label(
            default = "@verilator//:verilator_bin",
            executable = True,
            cfg = "exec",
        ),
        "_cocotb_verilator_lib": attr.label(
            default = "@coralnpu_pip_deps_cocotb//:cocotb_libs",
            allow_files = True,
        ),
        "_cocotb_verilator_cpp": attr.label(
            default = "@coralnpu_pip_deps_cocotb//:verilator_srcs",
            allow_files = True,
        ),
        "_sram_backdoor": attr.label(
            default = Label("//hdl/verilog:sram_backdoor"),
        ),
        "_rtl_coverage": attr.label(
            default = Label("@coralnpu_hw//rules:rtl_coverage"),
        ),
        "_coverage_waivers": attr.label(
            default = Label("@coralnpu_hw//rules:coverage_waivers.vlt"),
            allow_single_file = True,
        ),
    },
    executable = True,
    toolchains = ["@bazel_tools//tools/cpp:toolchain_type"],
)

def _list_to_argstring(data, argname, attr = None, operation = None):
    result = " --{}=".format(argname) if data else ""
    elems = []
    for value in data:
        elem = value if attr == None else getattr(value, attr)
        elem = elem if operation == None else operation(elem)
        elems.append(elem)
    elems = " ".join(elems)
    result += "'{}'".format(elems.replace("'", "'\\''"))
    return result

def _dict_to_argstring(data, argname):
    result = " --{}".format(argname) if data else ""
    for key, value in data.items():
        entry = "{}={}".format(key, value)
        result += " '{}'".format(entry.replace("'", "'\\''"))
    return result

def _files_to_argstring(data, argname):
    return _list_to_argstring(data, argname, "short_path")

def _pymodules_to_argstring(data, argname):
    remove_py = lambda s: s.removesuffix(".py")
    return _list_to_argstring(data, argname, "basename", remove_py)

def _remove_duplicates_from_list(data):
    result = []
    for e in data:
        if e not in result:
            result.append(e)
    return result

def _collect_verilog_files_for_cocotb(ctx):
    transitive_srcs_list = [
        dep
        for dep in ctx.attr.verilog_sources
        if VerilogInfo in dep
    ]
    transitive_srcs_depset = depset(
        [],
        transitive = [dep[VerilogInfo].dag for dep in transitive_srcs_list],
    )
    verilog_srcs = [
        verilog_info_struct.srcs + verilog_info_struct.hdrs
        for verilog_info_struct in transitive_srcs_depset.to_list()
    ]

    return depset(
        [src for sub_tuple in verilog_srcs for src in sub_tuple] +
        ctx.files.verilog_sources,
    )

def _collect_vhdl_files(ctx):
    return depset(direct = ctx.files.vhdl_sources)

def _collect_python_transitive_imports(ctx):
    return depset(transitive = [
        dep[PyInfo].imports
        for dep in ctx.attr.deps
        if PyInfo in dep
    ])

def _collect_python_direct_imports(ctx):
    return depset(direct = [module.dirname for module in ctx.files.test_module])

def _collect_transitive_files(ctx):
    py_toolchain = ctx.toolchains["@rules_python//python:toolchain_type"].py3_runtime
    return depset(
        direct = [py_toolchain.interpreter],
        transitive = [dep[PyInfo].transitive_sources for dep in ctx.attr.deps] +
                     [ctx.attr.cocotb_wrapper[PyInfo].transitive_sources] +
                     [py_toolchain.files],
    )

def _collect_transitive_runfiles(ctx):
    return ctx.runfiles(files = ctx.files.data).merge_all(
        [dep.default_runfiles for dep in ctx.attr.deps] +
        [dep.default_runfiles for dep in ctx.attr.sim] +
        [dep.default_runfiles for dep in ctx.attr.data] +
        ([ctx.attr.model[DefaultInfo].default_runfiles] if ctx.attr.model else []) +
        [ctx.attr.cocotb_wrapper[DefaultInfo].default_runfiles],
    )

def _get_pythonpath_to_set(ctx):
    direct_imports = _collect_python_direct_imports(ctx).to_list()
    transitive_imports = [
        "../" + path
        for path in _collect_python_transitive_imports(ctx).to_list()
    ]
    imports = _remove_duplicates_from_list(transitive_imports + direct_imports)
    return ":".join(imports)

def _get_path_to_set(ctx):
    sim_paths = _remove_duplicates_from_list([dep.label.workspace_root for dep in ctx.attr.sim if dep.label.workspace_root])
    if not sim_paths:
        return ""
    path = ":".join(["$PWD/" + str(p) for p in sim_paths])
    return path

def _get_test_command(ctx, verilog_files, vhdl_files):
    vhdl_sources_args = _files_to_argstring(vhdl_files, "vhdl_sources")
    verilog_sources_args = _files_to_argstring(verilog_files, "verilog_sources")

    includes_args = _list_to_argstring(ctx.attr.includes, "includes")
    testcase_args = _list_to_argstring(ctx.attr.testcase, "testcase")

    # Expand $(location ...) in build_args using deps and data.
    location_targets = ctx.attr.deps + ctx.attr.data
    expanded_build_args = [ctx.expand_location(arg, location_targets) for arg in ctx.attr.build_args]
    build_args = _list_to_argstring(expanded_build_args, "build_args")
    gpi_interfaces_args = _list_to_argstring(ctx.attr.gpi_interfaces, "gpi_interfaces")
    test_args = _list_to_argstring(ctx.attr.test_args, "test_args")
    plus_args = _list_to_argstring(ctx.attr.plus_args, "plus_args")
    extra_env_args = _list_to_argstring(ctx.attr.extra_env, "extra_env")

    defines_args = _dict_to_argstring(ctx.attr.defines, "defines")
    parameters_args = _dict_to_argstring(ctx.attr.parameters, "parameters")
    verbose_args = " --verbose" if ctx.attr.verbose else ""
    waves_args = " --waves" if ctx.attr.waves else ""
    seed_args = " --seed {}".format(ctx.attr.seed) if ctx.attr.seed != "" else ""

    test_module_args = _pymodules_to_argstring(ctx.files.test_module, "test_module")
    python_interpreter = ctx.toolchains["@rules_python//python:toolchain_type"].py3_runtime.interpreter.short_path

    path_to_set = _get_path_to_set(ctx)
    path_prefix = "PATH={}:$PATH ".format(path_to_set) if path_to_set else ""

    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    legacy_vcs_copy = (
        " && (if [ -d sim_build/simv.vdb ]; then cp -fr sim_build/simv.vdb $TEST_UNDECLARED_OUTPUTS_DIR || true; fi)" if (ctx.attr.sim_name == "vcs" and cov_mode == "off") else ""
    )

    command = (
        path_prefix +
        "{}".format(python_interpreter) +
        " {}".format(ctx.executable.cocotb_wrapper.short_path) +
        " --jobs {}".format(ctx.attr.jobs) +
        " --sim {}".format(ctx.attr.sim_name) +
        " --hdl_library {}".format(ctx.attr.hdl_library) +
        " --hdl_toplevel {}".format(ctx.attr.hdl_toplevel) +
        " --hdl_toplevel_lang {}".format(ctx.attr.hdl_toplevel_lang) +
        verilog_sources_args +
        vhdl_sources_args +
        includes_args +
        testcase_args +
        build_args +
        gpi_interfaces_args +
        test_args +
        plus_args +
        extra_env_args +
        defines_args +
        parameters_args +
        verbose_args +
        waves_args +
        seed_args +
        test_module_args +
        (" --model {} --main_workspace {}".format(ctx.executable.model.short_path, ctx.workspace_name) if ctx.attr.model else "") +
        legacy_vcs_copy
    )

    if ctx.attr.sim_name == "verilator":
        verilator_root = ""
        for dep in ctx.attr.sim:
            if dep.label.workspace_root:
                verilator_root = dep.label.workspace_root
                break
        if not verilator_root:
            verilator_root = "external/verilator"
        command = "VERILATOR_ROOT=$PWD/{} ".format(verilator_root) + command

    return command

def _cocotb_test_impl(ctx):
    verilog_files = _collect_verilog_files_for_cocotb(ctx).to_list()
    vhdl_files = _collect_vhdl_files(ctx).to_list()

    # create test script
    runner_script = ctx.actions.declare_file(ctx.attr.name + "_cocotb_runner.sh")
    ctx.actions.write(
        output = runner_script,
        content = "#!/usr/bin/env bash\n" + _get_test_command(ctx, verilog_files, vhdl_files) + "\n",
        is_executable = True,
    )

    # specify dependencies for the script
    runfiles = ctx.runfiles(
        files = ctx.files.cocotb_wrapper +
                verilog_files +
                vhdl_files +
                ctx.files.test_module +
                ctx.files.model,
        transitive_files = _collect_transitive_files(ctx),
    ).merge(
        _collect_transitive_runfiles(ctx),
    )

    # specify PYTHONPATH for the script
    env = {
        "PYTHONPATH": _get_pythonpath_to_set(ctx),
    }

    if ctx.attr.sim_name == "verilator":
        cc_toolchain = find_cc_toolchain(ctx)
        env["VERILATOR_AR"] = cc_toolchain.ar_executable
        env["VERILATOR_CXX"] = cc_toolchain.compiler_executable

    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    if cov_mode != "off":
        env["CORALFLOW_RTL_COVERAGE"] = cov_mode
        env["CORALFLOW_TEST_LABEL"] = clean_bazel_label(ctx.label)
        env["CORALFLOW_MODEL_LABEL"] = (
            clean_bazel_label(ctx.attr.model.label) if ctx.attr.model else ctx.attr.hdl_toplevel
        )
        env["CORALFLOW_HDL_TOPLEVEL"] = ctx.attr.hdl_toplevel

    # return the information about testing script and its dependencies
    return [
        DefaultInfo(executable = runner_script, runfiles = runfiles),
        testing.TestEnvironment(env),
    ]

_cocotb_test_attrs = {
    "build_args": attr.string_list(
        doc = "Extra build arguments for the simulator",
        default = [],
    ),
    "cocotb_wrapper": attr.label(
        cfg = "exec",
        executable = True,
        doc = "Cocotb wrapper script",
        default = Label("@coralnpu_hw//rules:cocotb_wrapper"),
    ),
    "defines": attr.string_dict(
        doc = "Defines to set",
        default = {},
    ),
    "data": attr.label_list(
        doc = "Data dependencies for runtime and $(location) expansion in build_args.",
        allow_files = True,
        default = [],
    ),
    "deps": attr.label_list(
        doc = "The list of python libraries to be linked in to the simulation target",
        providers = [PyInfo],
    ),
    "extra_env": attr.string_list(
        doc = "Extra environment variables to set",
        default = [],
    ),
    "gpi_interfaces": attr.string_list(
        doc = "List of GPI interfaces to use, with the first one being the entry point",
        default = [],
    ),
    "hdl_library": attr.string(
        doc = "The library name to compile into",
        default = "top",
    ),
    "hdl_toplevel": attr.string(
        doc = "The name of the HDL toplevel module",
        mandatory = True,
    ),
    "hdl_toplevel_lang": attr.string(
        doc = "Language of the HDL toplevel module",
        mandatory = True,
    ),
    "includes": attr.string_list(
        doc = "Verilog include directories",
        default = [],
    ),
    "jobs": attr.int(
        doc = "Maximum parallel jobs for simulator build",
        default = verilator_make_parallelism,
    ),
    "model": attr.label(
        executable = True,
        doc = "Verilated model binary",
        cfg = "exec",
    ),
    "parameters": attr.string_dict(
        doc = "Verilog parameters or VHDL generics",
        default = {},
    ),
    "plus_args": attr.string_list(
        doc = "'plusargs' to set for the simulator",
        default = [],
    ),
    "seed": attr.string(
        doc = "A specific random seed to use",
        default = "",
    ),
    "sim": attr.label_list(
        doc = "Simulator to use",
        default = [],
    ),
    "sim_name": attr.string(
        doc = "Simulator name used in Cocotb",
        default = "verilator",
        values = ["ghdl", "icarus", "questa", "verilator", "vcs"],
    ),
    "test_args": attr.string_list(
        doc = "Extra arguments for the simulator",
        default = [],
    ),
    "test_module": attr.label_list(
        doc = "Name(s) of the Python module(s) containing the tests to run",
        allow_files = [".py"],
        allow_empty = False,
        mandatory = True,
    ),
    "testcase": attr.string_list(
        doc = "Name(s) of a specific testcase(s) to run. If not set, run all testcases found in *test_module*",
        default = [],
    ),
    "verbose": attr.bool(
        doc = "Enable verbose messages",
        default = False,
    ),
    "verilog_sources": attr.label_list(
        doc = "Verilog source files to build",
        providers = [VerilogInfo],
        allow_files = True,
        default = [],
    ),
    "vhdl_sources": attr.label_list(
        doc = "VHDL source files to build",
        allow_files = [".vhd", ".vhdl"],
        default = [],
    ),
    "waves": attr.bool(
        doc = "Record signal traces",
        default = True,
    ),
    "_cc_toolchain": attr.label(
        doc = "CC compiler.",
        default = Label("@bazel_tools//tools/cpp:current_cc_toolchain"),
    ),
    "_rtl_coverage": attr.label(
        default = Label("@coralnpu_hw//rules:rtl_coverage"),
    ),
}

cocotb_test = rule(
    implementation = _cocotb_test_impl,
    attrs = _cocotb_test_attrs,
    toolchains = [
        "@rules_cc//cc:toolchain_type",
        "@rules_python//python:toolchain_type",
    ],
    test = True,
)

def verilator_cocotb_test(
        name,
        model,
        hdl_toplevel,
        test_module,
        deps = [],
        data = [],
        **kwargs):
    """Runs a cocotb test with a verilator model.

    This is a wrapper around the cocotb_test rule that is specific to
    verilator.

    Args:
        name: The name of the test.
        model: The verilator_cocotb_model target to use.
        hdl_toplevel: The name of the toplevel module.
        test_module: The python module that contains the test.
        deps: Additional dependencies for the test.
        data: Data dependencies for the test.
        **kwargs: Additional arguments to pass to the cocotb_test rule.
    """
    tags = list(kwargs.pop("tags", []))
    if not any([t.startswith("cpu:") for t in tags]):
        tags.append("cpu:{}".format(min(NUM_CPUS, 2)))
    kwargs.update(
        hdl_toplevel_lang = "verilog",
        sim_name = "verilator",
        sim = [
            "@verilator//:verilator",
            "@verilator//:verilator_bin",
        ],
        tags = tags,
    )

    # Wrap in py_library so we can forward data
    py_library(
        name = name + "_test_data",
        srcs = [],
        deps = deps + [
            requirement("cocotb"),
            requirement("numpy"),
            requirement("pytest"),
        ],
        # Include sitecustomize to patch Python runfiles resolution for unsandboxed/manifest-only runs.
        data = list(data or []) + ["@coralnpu_hw//third_party/python_runfiles_fix:sitecustomize"],
        tags = tags,
    )

    extra_env = list(kwargs.pop("extra_env", []))
    if not kwargs.get("testcase"):
        extra_env.append("COCOTB_TEST_FILTER=$TESTBRIDGE_TEST_ONLY")
    kwargs["extra_env"] = extra_env

    cocotb_test(
        name = name,
        model = model,
        hdl_toplevel = hdl_toplevel,
        test_module = test_module,
        deps = [
            ":{}_test_data".format(name),
        ],
        **kwargs
    )

def _verilator_cocotb_test_suite(
        name,
        model,
        testcases = [],
        testcases_vname = "",
        tests_kwargs = {},
        **kwargs):
    """Runs a cocotb test with a verilator model.

    This is a wrapper around the cocotb_test rule that is specific to
    verilator.

    Args:
        name: The name of the test.
        model: The verilator_cocotb_model target to use.
        testcases: A list of testcases to run. A test will be generated for each
          testcase.
        tests_kwargs: A dictionary of arguments to pass to the cocotb_test rule.
        **kwargs: Additional arguments to pass to the cocotb_test rule.
    """
    all_tests_kwargs = dict(tests_kwargs)
    all_tests_kwargs.update(kwargs)

    default_tc_size = all_tests_kwargs.pop("default_testcase_size", "")

    if testcases:
        test_targets = []
        for tc in testcases:
            tc_size = default_tc_size
            if type(tc) == "tuple":
                tc, tc_size = tc

            tc_tests_kwargs = dict(all_tests_kwargs)
            if tc_size:
                tc_tests_kwargs.update({"size": tc_size})
                tc_tests_kwargs.pop("timeout", "")
            tags = list(tc_tests_kwargs.pop("tags", []))
            tags.append("verilator_cocotb_single_test")
            verilator_cocotb_test(
                name = "{}_{}".format(name, tc),
                model = model,
                testcase = [tc],
                tags = tags,
                **tc_tests_kwargs
            )
            test_targets.append(":{}_{}".format(name, tc))

    # Generate a meta-target for all tests.
    meta_target_kwargs = dict(all_tests_kwargs)
    tags = list(meta_target_kwargs.pop("tags", []))
    tags.append("manual")
    tags.append("verilator_cocotb_test_suite")
    if testcases_vname:
        tags.append("testcases_vname={}".format(testcases_vname))
    verilator_cocotb_test(
        name = name,
        model = model,
        tags = tags,
        **meta_target_kwargs
    )

def _vcs_simulation_run_impl(ctx):
    seed = ctx.attr.seed.strip()
    if not seed or not seed.isdigit() or int(seed) < 1 or int(seed) > 2147483647:
        fail((
            "vcs_simulation_run '{}' requires a deterministic positive 31-bit integer 'seed' " +
            "in [1, 2147483647] (got {}) because VcsSimulationRun is a cached Bazel build action."
        ).format(
            ctx.label,
            repr(ctx.attr.seed),
        ))

    if not ctx.file.model:
        fail("vcs_simulation_run '{}' requires 'model' to provide a single simulation binary file.".format(ctx.label))

    log_file = ctx.actions.declare_file(ctx.attr.name + ".log")
    fsdb_file = ctx.actions.declare_file(ctx.attr.name + ".fsdb")
    status_file = ctx.actions.declare_file(ctx.attr.name + ".status")
    # CAVEAT: If code coverage (-cm) is ever enabled for netlist targets,
    # you MUST also declare <name>.vdb here in outputs and include it in DefaultInfo!

    args = ctx.actions.args()
    args.add("--sim", "vcs")
    args.add("--hdl_toplevel_lang", "verilog")
    args.add("--seed", seed)

    # CRITICAL: These arguments mirror _get_test_command in _cocotb_test_impl.
    # If standard cocotb tests receive new CLI arguments or flags, they must be added here.
    # Pass the execroot-relative model path (resolved by cocotb_wrapper.resolve_model_path)
    # since `model` is staged directly in target-config action inputs rather than runner runfiles.
    args.add("--model", ctx.file.model.path)
    args.add("--main_workspace", ctx.workspace_name)
    if ctx.attr.testcase:
        args.add("--testcase", ctx.attr.testcase)

    # Dynamically resolve runfiles path of test module
    test_module_file = ctx.file.test_module_file
    if test_module_file:
        if test_module_file.short_path.startswith("../"):
            test_module_path = test_module_file.short_path[3:]
        else:
            test_module_path = ctx.workspace_name + "/" + test_module_file.short_path
        args.add("--test_module_path", test_module_path)

    args.add("--status_file", status_file.path)

    if ctx.attr.hdl_toplevel:
        args.add("--hdl_toplevel", ctx.attr.hdl_toplevel)
    combined_test_args = []
    has_ntb_seed = False
    for arg in ctx.attr.test_args:
        if arg.startswith("+ntb_random_seed"):
            has_ntb_seed = True
        if not arg.startswith("+fsdbfile+"):
            combined_test_args.append(arg)
    if not has_ntb_seed:
        combined_test_args.append("+ntb_random_seed=" + seed)
    if ctx.attr.waves:
        combined_test_args.append("+fsdbfile+" + fsdb_file.path)
    args.add("--test_args", " ".join(combined_test_args))

    # Strip ambient seed-related env vars that use_default_shell_env may inherit,
    # unless explicitly configured by extra_env on this target.
    unset_vars = [
        var
        for var in [
            "RANDOM_SEED",
            "CORALNPU_BUILD_SEED",
            "CORALNPU_RAND_RESET",
            "CORALNPU_BUILD_RAND_RESET",
            "CORALNPU_SRAM_INIT",
        ]
        if var not in ctx.attr.extra_env
    ]
    unset_cmd = "unset " + " ".join(unset_vars) if unset_vars else ""

    # Shell command:
    # 1. Clean status file and scrub ambient seed env vars.
    # 2. Run simulation runner.
    # 3. Detect transient license failures (fail build immediately).
    # 4. Touch output targets to satisfy Bazel declared output constraint.
    # 5. Fail the build if the status file is missing (setup crash).
    # 6. Fail the build if simulator crashed (exit code > 128).
    command = """
{unset_cmd}
rm -f "{status}"
runner="$1"; shift;
"$runner" "$@" > "{log}" 2>&1
exit_code=$?
if grep -q -i -E "Failed to obtain license|License checkout failed|flexnet licensing error|No such feature exists" "{log}"; then
  echo "VCS License/Infra failure detected. Failing build to avoid caching." >&2
  exit 1
fi
touch "{log}" "{fsdb}"
if [ ! -f "{status}" ]; then
  echo "Error: Simulation status file was not created (runner crashed during setup)." >&2
  echo "--- Simulation Log ---" >&2
  cat "{log}" >&2
  exit 1
fi
if [ $exit_code -gt 128 ]; then
  echo "Simulator crashed with exit code $exit_code" >&2
  echo "--- Simulation Log ---" >&2
  cat "{log}" >&2
  exit $exit_code
fi
exit 0
""".format(
        unset_cmd = unset_cmd,
        log = log_file.path,
        fsdb = fsdb_file.path,
        status = status_file.path,
    )

    direct_inputs = []
    if ctx.file.test_module_file:
        direct_inputs.append(ctx.file.test_module_file)

    model_default_info = ctx.attr.model[DefaultInfo]
    inputs = depset(
        direct = direct_inputs,
        transitive = [
            model_default_info.files,
            model_default_info.default_runfiles.files,
        ],
    )

    env = {}
    for k, v in ctx.attr.extra_env.items():
        env[k] = v
    env["CORALNPU_SEED"] = seed
    env["COCOTB_RANDOM_SEED"] = seed
    env["CORALNPU_SRAM_SEED"] = seed

    # Safely forward executable and arguments to run_shell to avoid shell word-splitting.
    # Note: VCS simulation runs require access to cell libraries on autofs mounts
    # when running netlist simulations. On host machines, sandboxed actions
    # cannot trigger autofs mounts, and NFS mounts inside user namespaces can
    # trigger EPERM (Operation not permitted) errors.
    #
    # To support this, targets that require local execution (like netlist tests)
    # should set 'local = True' directly on the test target. This ensures the
    # simulation run action executes locally. We should avoid setting VcsSimulationRun
    # to local globally in .bazelrc, as that can lead to unexpected local execution
    # and conflicts for RTL tests which do not need PDK mounts.

    ctx.actions.run_shell(
        outputs = [log_file, fsdb_file, status_file],
        inputs = inputs,
        tools = [ctx.executable.runner],
        arguments = [ctx.executable.runner.path, args],
        command = command,
        # Required to inherit VCS licensing environment variables (e.g. LM_LICENSE_FILE) from host.
        use_default_shell_env = True,
        env = env,
        mnemonic = "VcsSimulationRun",
    )
    return [
        DefaultInfo(
            files = depset([fsdb_file]),
            runfiles = ctx.runfiles(files = [fsdb_file, log_file, status_file]),
        ),
        VcsSimulationInfo(
            log_file = log_file,
            status_file = status_file,
            fsdb_file = fsdb_file,
        ),
    ]

vcs_simulation_run = rule(
    implementation = _vcs_simulation_run_impl,
    doc = "Executes a VCS simulation build action producing wave and log artifacts.",
    attrs = {
        "runner": attr.label(executable = True, cfg = "exec"),
        "model": attr.label(allow_single_file = True, mandatory = True),
        "testcase": attr.string(),
        "test_module_file": attr.label(allow_single_file = True),
        "hdl_toplevel": attr.string(),
        "extra_env": attr.string_dict(),
        "test_args": attr.string_list(),
        "seed": attr.string(mandatory = True),
        "waves": attr.bool(default = True),
    },
)

def _vcs_simulation_test_impl(ctx):
    exe = ctx.actions.declare_file(ctx.attr.name + "_test_checker.sh")
    sim_info = ctx.attr.run_target[VcsSimulationInfo]
    log_file = sim_info.log_file
    status_file = sim_info.status_file

    # Write a script that checks the status file
    script_content = """#!/bin/bash
if [ -n "${{TEST_SHARD_STATUS_FILE:-}}" ]; then
  touch "$TEST_SHARD_STATUS_FILE"
fi
status_val=$(cat "{status}")
if [ -z "$status_val" ] || [ "$status_val" -ne 0 ]; then
  echo "Simulation failed with exit code ${{status_val:-unknown}}"
  echo "--- Simulation Log ---"
  cat "{log}"
  exit 1
fi
echo "Simulation passed."
exit 0
""".format(
        status = status_file.short_path,
        log = log_file.short_path,
    )

    ctx.actions.write(
        output = exe,
        content = script_content,
        is_executable = True,
    )
    return [
        DefaultInfo(
            files = depset([exe]),
            runfiles = ctx.runfiles(files = [exe, log_file, status_file]),
            executable = exe,
        ),
    ]

vcs_simulation_test = rule(
    implementation = _vcs_simulation_test_impl,
    doc = "Inspects simulation logs to verify test status and report results.",
    attrs = {
        "run_target": attr.label(mandatory = True, providers = [VcsSimulationInfo]),
    },
    test = True,
)

def vcs_simulation_split_test(
        name,
        hdl_toplevel,
        test_module,
        deps = [],
        data = [],
        verilog_model_files = [],
        verilog_sources = [],  # buildifier: disable=unused-variable
        model = None,
        extra_env = [],
        test_args = [],
        **kwargs):
    """Instantiates split build and test targets for VCS cocotb simulation.

    NOTE: This split flow is for gate-level power analysis where FSDB waveforms
    must be Bazel build outputs. For standard testing, use vcs_cocotb_test.

    WARNING: Keep in sync with vcs_cocotb_test / cocotb_test:
    1. CLI Flags: _vcs_simulation_run_impl must manually forward new flags.
    2. Coverage: If using -cm, declare <name>.vdb output in vcs_simulation_run.
    3. Failures: Simulation runs as a build action; failures are BUILD failures.

    Args:
        name: Name of the test target.
        hdl_toplevel: Name of the top-level HDL module.
        test_module: Python module containing tests.
        deps: Python libraries.
        data: Data files.
        verilog_model_files: Verilog simulation models.
        verilog_sources: Verilog sources (ignored).
        model: Compiled VCS model.
        extra_env: Environment variables.
        test_args: Simulator arguments.
        **kwargs: Additional arguments.
    """

    # Pop common attributes to forward to helper targets
    testonly = kwargs.pop("testonly", False)
    visibility = kwargs.pop("visibility", None)

    tags = list(kwargs.pop("tags", []))
    if "vcs" not in tags:
        tags.append("vcs")
    if not any([t.startswith("cpu:") for t in tags]):
        tags.append("cpu:{}".format(min(NUM_CPUS, 2)))

    run_tags = list(tags)
    if "manual" not in run_tags:
        run_tags.append("manual")
    if "requires-network" not in run_tags:
        run_tags.append("requires-network")

    # Check local without removing it from kwargs so it gets forwarded to vcs_simulation_test
    local = kwargs.get("local", False)
    if local and "local" not in run_tags:
        run_tags.append("local")

    if "size" not in kwargs:
        kwargs["size"] = "medium"

    seed = kwargs.pop("seed", "")
    if type(seed) == "list":
        seed = seed[0] if seed else ""
    seed_str = str(seed).strip()
    if not seed_str:
        fail((
            "vcs_simulation_split_test '{}' requires a non-empty deterministic 'seed' " +
            "(positive 31-bit integer) because VcsSimulationRun is a cached Bazel build action."
        ).format(name))
    waves = kwargs.pop("waves", True)

    # Include sitecustomize to patch Python runfiles resolution for unsandboxed/manifest-only runs.
    # Keep `model` out of `_sim_runner`'s `data` (which `vcs_simulation_run.runner`
    # transitions to `cfg = "exec"`): otherwise Bazel builds `vcs_cocotb_model` and
    # upstream synthesis/Chisel targets twice across `target` and `exec` configs.
    full_data = list(data or []) + list(verilog_model_files or []) + ["@coralnpu_hw//third_party/python_runfiles_fix:sitecustomize"]

    # TODO: The underlying vcs_simulation_run rule only supports a single
    # test_module_file. If a list of modules is provided, we only pick the first
    # one. This diverges from vcs_cocotb_test, which supports multiple test
    # modules. If multiple modules are needed for split/netlist tests in the
    # future, the underlying rule must be updated to support a list.
    tm_label = test_module[0] if type(test_module) == "list" else test_module
    full_data.append(tm_label)

    py_library(
        name = name + "_sim_runner_lib",
        srcs = [],
        deps = [
            requirement("cocotb"),
            requirement("numpy"),
            requirement("pytest"),
            "@coralnpu_hw//rules:cocotb_wrapper",
            "@bazel_tools//tools/python/runfiles",
        ],
        tags = run_tags,
        testonly = testonly,
        visibility = visibility,
    )

    py_binary(
        name = name + "_sim_runner",
        srcs = ["@coralnpu_hw//rules:sim_runner.py"],
        main = "@coralnpu_hw//rules:sim_runner.py",
        deps = deps + [":" + name + "_sim_runner_lib"],
        data = full_data,
        tags = run_tags,
        testonly = testonly,
        visibility = visibility,
    )

    env_dict = {}
    for entry in extra_env:
        if "=" in entry:
            k, v = entry.split("=", 1)
            env_dict[k] = v

    # Pop testcase so it is not forwarded to vcs_simulation_test
    tc = kwargs.pop("testcase", "")
    if type(tc) == "list":
        tc = tc[0] if tc else ""

    # Discard compilation/build attributes that are not needed by the run-only test target.
    # vcs_simulation_test is a strict rule and will fail at load-time if custom
    # compilation attributes (like build_args or defines) are forwarded to it.
    kwargs.pop("build_args", None)
    kwargs.pop("defines", None)

    vcs_simulation_run(
        name = name + "_run",
        runner = ":" + name + "_sim_runner",
        model = model,
        testcase = tc,
        test_module_file = tm_label,
        hdl_toplevel = hdl_toplevel,
        extra_env = env_dict,
        test_args = test_args,
        seed = seed_str,
        waves = waves,
        tags = run_tags,
        testonly = testonly,
        visibility = visibility,
    )

    vcs_simulation_test(
        name = name,
        run_target = ":" + name + "_run",
        tags = tags,
        testonly = testonly,
        visibility = visibility,
        **kwargs
    )

def vcs_cocotb_test(
        name,
        hdl_toplevel,
        test_module,
        deps = [],
        data = [],
        verilog_model_files = [],
        model = None,
        **kwargs):
    """Runs a cocotb test with a vcs model.

    This is a wrapper around the cocotb_test rule that is specific to
    vcs.

    Args:
        name: The name of the test.
        hdl_toplevel: The name of the toplevel module.
        test_module: The python module that contains the test.
        deps: Additional dependencies for the test.
        data: Data dependencies for the test.
        verilog_model_files: Labels of Verilog model files to pass to VCS with -v.
        model: Target of precompiled VCS model.
        **kwargs: Additional arguments to pass to the cocotb_test rule.

    CRITICAL DIVERGENCE WARNING:
    If you introduce new runtime arguments, environment variables, or CLI flags
    to this function or its underlying cocotb_test rule, you MUST also update
    _vcs_simulation_run_impl above to ensure the split-test flow remains in sync!
    """
    testonly = kwargs.pop("testonly", False)
    visibility = kwargs.pop("visibility", None)

    if "size" not in kwargs:
        kwargs["size"] = "medium"

    tags = list(kwargs.pop("tags", []))
    tags.append("vcs")
    if not any([t.startswith("cpu:") for t in tags]):
        tags.append("cpu:{}".format(min(NUM_CPUS, 2)))
    kwargs.update(
        hdl_toplevel_lang = "verilog",
        sim_name = "vcs",
        sim = [],
        tags = tags,
    )

    # Wrap in py_library to forward data.
    # Pass 'verilog_model_files' to 'data' as simulator runtime deps, not Python libs.
    py_library(
        name = name + "_test_data",
        srcs = [],
        deps = deps + [
            requirement("cocotb"),
            requirement("numpy"),
            requirement("pytest"),
        ],
        # Include sitecustomize to patch Python runfiles resolution for unsandboxed/manifest-only runs.
        data = list(data or []) + ["@coralnpu_hw//third_party/python_runfiles_fix:sitecustomize"],
        tags = tags,
        testonly = testonly,
        visibility = visibility,
    )

    extra_env = list(kwargs.pop("extra_env", []))
    if not kwargs.get("testcase"):
        extra_env.append("COCOTB_TEST_FILTER=$TESTBRIDGE_TEST_ONLY")
    kwargs["extra_env"] = extra_env

    # Resolve labels to paths and prefix with -v for VCS.
    # Prepend '../' because Cocotb runs from 'sim_build/', so we must go up one level to reach the execution root.
    build_args = list(kwargs.pop("build_args", []))
    for f in verilog_model_files:
        # Note that $(execpath) expands to a space-separated list if the label contains multiple files.
        # VCS expects a separate -v flag for each file. This implementation assumes each entry in
        # verilog_model_files is a single-file label. If filegroups are needed, the expansion logic
        # should probably be moved into the cocotb_test rule implementation.
        build_args.extend(["-v", "../$(execpath {})".format(f)])
    kwargs["build_args"] = build_args

    if model:
        # Pass model only via the `model` attribute (cfg = "exec"). Adding it
        # to `data` (cfg = "target") forces Bazel to compile every Chisel RTL
        # target and VCS model twice across both configurations.
        kwargs["model"] = model
        kwargs.pop("verilog_sources", None)

    cocotb_test(
        name = name,
        hdl_toplevel = hdl_toplevel,
        test_module = test_module,
        deps = [
            ":{}_test_data".format(name),
        ],
        # The 'data' dependencies are now being passed both to the py_library (test_data) and directly to
        # cocotb_test. While this works, it's redundant. Since Patch 0011 adds data support to cocotb_test,
        # we should eventually consolidate data handling there.
        data = data + verilog_model_files,
        testonly = testonly,
        visibility = visibility,
        **kwargs
    )

def _vcs_cocotb_test_suite(
        name,
        verilog_sources,
        testcases = [],
        testcases_vname = "",
        tests_kwargs = {},
        add_ci_tags = True,
        name_fsdb_after_test = False,
        model = None,
        split_build_test = False,
        **kwargs):
    """Runs a cocotb test with a vcs model.

    This is a wrapper around the cocotb_test rule that is specific to
    vcs.

    Args:
        name: The name of the test.
        verilog_sources: The verilog sources to use for the test.
        testcases: A list of testcases to run. A test will be generated for each
          testcase.
        testcases_vname: Variable name of testcases for tagging.
        tests_kwargs: A dictionary of arguments to pass to the cocotb_test rule.
        add_ci_tags: Whether to add CI suite tags.
        name_fsdb_after_test: Whether to name FSDB file after testcase.
        model: Target of precompiled VCS model.
        split_build_test: Whether to split execution into build and test targets.
        **kwargs: Additional arguments to pass to the cocotb_test rule.
    """
    all_tests_kwargs = dict(tests_kwargs)
    all_tests_kwargs.update(kwargs)

    default_tc_size = all_tests_kwargs.pop("default_testcase_size", "")

    hdl_toplevel = all_tests_kwargs.get("hdl_toplevel")
    if not hdl_toplevel:
        fail("hdl_toplevel must be specified in tests_kwargs")

    if not model:
        model = name + "_vcs_model"
        model_build_args = list(kwargs.get("build_args", []))
        for f in kwargs.get("verilog_model_files", []):
            model_build_args.extend(["-v", "../$(execpath {})".format(f)])
        vcs_cocotb_model(
            name = model,
            verilog_sources = verilog_sources,
            hdl_toplevel = hdl_toplevel,
            build_args = model_build_args,
            defines = kwargs.get("defines", {}),
            includes = kwargs.get("includes", []),
            parameters = kwargs.get("parameters", {}),
            data = kwargs.get("data", []) + kwargs.get("verilog_model_files", []),
            tags = ["manual"] + list(kwargs.get("tags", [])),
        )
        model = ":" + model

    if testcases:
        test_targets = []
        for tc in testcases:
            tc_size = default_tc_size
            if type(tc) == "tuple":
                tc, tc_size = tc

            tc_tests_kwargs = dict(all_tests_kwargs)
            if tc_size:
                tc_tests_kwargs.update({"size": tc_size})
                tc_tests_kwargs.pop("timeout", "")
            tags = list(tc_tests_kwargs.pop("tags", []))
            if add_ci_tags:
                tags.append("vcs_cocotb_single_test")
            if testcases_vname:
                tags.append("testcases_vname={}".format(testcases_vname))

            test_args = tc_tests_kwargs.pop("test_args", [""])

            # Fix spacing issue by separating arguments properly
            clean_test_args = [arg for arg in test_args if arg]
            clean_test_args.extend(["-cm_name", str(tc)])

            # Apply correct VCS syntax for fsdb
            if name_fsdb_after_test:
                clean_test_args.append("+fsdbfile+{}_{}.fsdb".format(name, tc))

            if split_build_test:
                # DIVERGENCE Anchor: Ensure keyword arguments passed here match vcs_cocotb_test below
                vcs_simulation_split_test(
                    name = "{}_{}".format(name, tc),
                    testcase = [tc],
                    tags = tags,
                    test_args = clean_test_args,
                    verilog_sources = verilog_sources,
                    model = model,
                    **tc_tests_kwargs
                )
            else:
                vcs_cocotb_test(
                    name = "{}_{}".format(name, tc),
                    testcase = [tc],
                    tags = tags,
                    test_args = clean_test_args,
                    verilog_sources = verilog_sources,
                    model = model,
                    **tc_tests_kwargs
                )
            test_targets.append(":{}_{}".format(name, tc))

    # Generate a meta-target for all tests.
    meta_target_kwargs = dict(all_tests_kwargs)
    tags = list(meta_target_kwargs.pop("tags", []))
    tags.append("manual")
    if add_ci_tags:
        tags.append("vcs_cocotb_test_suite")
    if testcases_vname:
        tags.append("testcases_vname={}".format(testcases_vname))

    # Also handle the meta-target FSDB naming
    if name_fsdb_after_test:
        meta_test_args = meta_target_kwargs.pop("test_args", [""])
        clean_meta_test_args = [arg for arg in meta_test_args if arg]
        clean_meta_test_args.append("+fsdbfile+{}.fsdb".format(name))
        meta_target_kwargs["test_args"] = clean_meta_test_args

    if split_build_test:
        # DIVERGENCE Anchor: Ensure keyword arguments passed here match vcs_cocotb_test below
        vcs_simulation_split_test(
            name = name,
            tags = tags,
            verilog_sources = verilog_sources,
            model = model,
            **meta_target_kwargs
        )
    else:
        vcs_cocotb_test(
            name = name,
            tags = tags,
            verilog_sources = verilog_sources,
            model = model,
            **meta_target_kwargs
        )

def cocotb_test_suite(name, testcases, simulators = ["verilator"], coverage = False, coverage_cfg = None, debug_access = False, **kwargs):
    """Runs a cocotb test with a verilator or vcs model.

    This is a wrapper around the cocotb_test rule that is specific to
    verilator.

    Args:
        name: The name of the test.
        simulators: A list of simulators to run the test with.
          Supported simulators are "verilator" and "vcs".
        **kwargs: Additional arguments to pass to the cocotb_test rule.
          These can be prefixed with the simulator name to apply them to
          only that simulator.
    """

    # Pop tests_kwargs from kwargs, if it exists.
    tests_kwargs = kwargs.pop("tests_kwargs", {})
    testcases_vname = kwargs.pop("testcases_vname", "")
    name_fsdb_after_test = kwargs.pop("name_fsdb_after_test", False)
    for sim in simulators:
        sim_kwargs = {}
        sim_tests_kwargs = {}

        # 1. Start with clean (non-sim-specific) arguments
        for key, value in tests_kwargs.items():
            is_sim_specific = False
            for s in simulators:
                if key.startswith(s + "_"):
                    is_sim_specific = True
                    break
            if not is_sim_specific:
                sim_tests_kwargs[key] = value

        for key, value in kwargs.items():
            is_sim_specific = False
            for s in simulators:
                if key.startswith(s + "_"):
                    is_sim_specific = True
                    break
            if not is_sim_specific:
                sim_kwargs[key] = value

        # 2. Add sim-specific arguments (matching the longest prefix)
        for key, value in tests_kwargs.items():
            best_match = None
            for s in simulators:
                if key.startswith(s + "_"):
                    if best_match == None or len(s) > len(best_match):
                        best_match = s
            if best_match == sim:
                sim_tests_kwargs[key.replace(sim + "_", "", 1)] = value

        for key, value in kwargs.items():
            best_match = None
            for s in simulators:
                if key.startswith(s + "_"):
                    if best_match == None or len(s) > len(best_match):
                        best_match = s
            if best_match == sim:
                sim_kwargs[key.replace(sim + "_", "", 1)] = value

        if coverage and sim in ["vcs", "vcs_netlist"]:
            build_args = list(sim_kwargs.get("build_args", []))
            if "-cm" not in build_args:
                build_args.extend([
                    "-cm",
                    "line+cond+tgl+branch+assert",
                ])
                if coverage_cfg:
                    build_args.extend([
                        "-cm_hier",
                        "../$(execpath {})".format(coverage_cfg),
                    ])
            sim_kwargs["build_args"] = build_args

            test_args = list(sim_tests_kwargs.get("test_args", sim_kwargs.get("test_args", [])))
            if "-cm" not in test_args:
                test_args.extend([
                    "-cm",
                    "line+cond+tgl+branch+assert",
                ])
            sim_tests_kwargs["test_args"] = test_args

            if coverage_cfg:
                data = list(sim_kwargs.get("data", []))
                if coverage_cfg not in data:
                    data.append(coverage_cfg)
                sim_kwargs["data"] = data

        if sim in ["vcs", "vcs_netlist"]:
            build_args = list(sim_kwargs.get("build_args", []))
            if debug_access:
                if "-debug_access+all" not in build_args:
                    build_args.append("-debug_access+all")
            elif "-debug_access+r+w+wn+f+fn+cbk" not in build_args:
                build_args.append("-debug_access+r+w+wn+f+fn+cbk")
            sim_kwargs["build_args"] = build_args

        if sim == "verilator":
            model = sim_kwargs.pop("model", None)
            if not model:
                fail("verilator_model must be specified for verilator tests")
            _verilator_cocotb_test_suite(
                name = name,
                model = model,
                testcases = testcases,
                testcases_vname = testcases_vname,
                tests_kwargs = sim_tests_kwargs,
                **sim_kwargs
            )
        elif sim == "vcs_netlist":
            verilog_sources = sim_kwargs.pop("verilog_sources", [])
            if not verilog_sources:
                fail("vcs_netlist_verilog_sources must be specified for vcs_netlist tests")
            _vcs_cocotb_test_suite(
                name = "{}_{}".format(sim, name),
                verilog_sources = verilog_sources,
                testcases = testcases,
                testcases_vname = testcases_vname,
                tests_kwargs = sim_tests_kwargs,
                add_ci_tags = False,
                name_fsdb_after_test = name_fsdb_after_test,
                **sim_kwargs
            )
        elif sim == "vcs":
            verilog_sources = sim_kwargs.pop("verilog_sources", [])
            if not verilog_sources:
                fail("vcs_verilog_sources must be specified for vcs tests")

            _vcs_cocotb_test_suite(
                name = "{}_{}".format(sim, name),
                verilog_sources = verilog_sources,
                testcases = testcases,
                testcases_vname = testcases_vname,
                tests_kwargs = sim_tests_kwargs,
                name_fsdb_after_test = name_fsdb_after_test,
                **sim_kwargs
            )
        else:
            fail("Unknown simulator: {}".format(sim))

def vcs_test_macro_smoke_test(name, verilog_sources, **kwargs):
    """Smoke test to ensure vcs_cocotb_test and vcs_simulation_split_test signatures match.

    This macro instantiates both flows with dummy targets to catch signature
    mismatches at Bazel load time. Targets are marked 'manual' to avoid execution.
    """
    tags = kwargs.pop("tags", [])
    if "manual" not in tags:
        tags.append("manual")

    # Define a dummy model to pass to both tests
    vcs_cocotb_model(
        name = name + "_dummy_model",
        verilog_sources = verilog_sources,
        hdl_toplevel = kwargs.get("hdl_toplevel"),
        build_args = kwargs.get("build_args", []),
        defines = kwargs.get("defines", {}),
        tags = tags,
    )

    # Test regular flow
    vcs_cocotb_test(
        name = name + "_regular_smoke",
        model = ":" + name + "_dummy_model",
        tags = tags,
        **kwargs
    )

    # Test split flow
    vcs_simulation_split_test(
        name = name + "_split_smoke",
        model = ":" + name + "_dummy_model",
        verilog_sources = verilog_sources,
        tags = tags,
        **kwargs
    )
