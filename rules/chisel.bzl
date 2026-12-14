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

"""chisel build rules"""

load("@bazel_skylib//rules:common_settings.bzl", "BuildSettingInfo")
load("@coralnpu_host_cpus//:defs.bzl", "NUM_CPUS")
load("@rules_python//python:defs.bzl", "py_test")
load("@rules_scala//scala:scala.bzl", "scala_binary", "scala_library", "scala_test")
load("//rules:verilator.bzl", "verilator_cc_library")
load("//rules:verilog.bzl", "verilog_library")

SCALA_COPTS = [
    "-Ymacro-annotations",
    "-explaintypes",
    "-feature",
    "-language:reflectiveCalls",
    "-unchecked",
    "-deprecation",
    "-Xcheckinit",
    "-Xlint:infer-any",
    "-Xlint:unused",
]

_CHISEL_RUN_CPUS = min(NUM_CPUS, 2)

# Keep JVM flags independent of host CPU count, locale, and timezone so
# scala_binary launcher digests and Chisel elaboration stay hermetic across hosts.
# Cap heap and JIT compiler threads so parallel Chisel emissions on large-RAM
# hosts do not default to 25% of host RAM per JVM or oversubscribe CPU slots.
_CHISEL_RUN_JVM_FLAGS = [
    "-XX:ActiveProcessorCount=2",
    "-XX:CICompilerCount=2",
    "-Xmx3g",
    "-Dfile.encoding=UTF-8",
    "-Duser.timezone=UTC",
    "-Duser.language=en",
    "-Duser.country=US",
]

def _chisel_emit_resource_estimator(_os, _input_size):
    # Full SoC Chisel + firtool emissions peak around 2-3 GB RSS; reserve 4 GB
    # so Bazel's local scheduler bounds concurrent JVMs before host RAM fills.
    return {"cpu": _CHISEL_RUN_CPUS, "memory": 4096}

def _chisel_emit_verilog_impl(ctx):
    args = ["--target-dir=" + ctx.outputs.outs[0].dirname]
    for flag in ctx.attr.gen_flags:
        for tok in flag.split(" "):
            if tok:
                args.append(tok)
    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    if cov_mode != "off" and not ctx.label.package.endswith("/prod"):
        args.append("--emit-source-locators")
        args.append("--emit-coverage-pragmas")
    ctx.actions.run(
        outputs = ctx.outputs.outs,
        executable = ctx.executable.gen_binary,
        arguments = args,
        tools = [
            ctx.attr._firtool[DefaultInfo].files_to_run,
        ],
        env = {
            "CHISEL_FIRTOOL_PATH": ctx.executable._firtool.dirname,
            "TZ": "UTC",
            "LC_ALL": "C.UTF-8",
        },
        mnemonic = "ChiselEmitVerilog",
        progress_message = "[Chisel] Emitting SystemVerilog for %s" % ctx.label,
        resource_set = _chisel_emit_resource_estimator,
    )
    return [DefaultInfo(files = depset(ctx.outputs.outs))]

_chisel_emit_verilog = rule(
    implementation = _chisel_emit_verilog_impl,
    attrs = {
        "gen_binary": attr.label(
            executable = True,
            cfg = "exec",
            mandatory = True,
        ),
        "gen_flags": attr.string_list(default = []),
        "outs": attr.output_list(mandatory = True),
        "_firtool": attr.label(
            default = Label("@coralnpu_hw//third_party/llvm-firtool:firtool"),
            executable = True,
            cfg = "exec",
        ),
        "_rtl_coverage": attr.label(
            default = Label("@coralnpu_hw//rules:rtl_coverage"),
        ),
    },
)

def _chisel_lint_plugins():
    if native.repo_name() != "":
        return []
    return select({
        "@coralnpu_hw//rules:chisel_lint_off": [],
        "//conditions:default": ["@coralnpu_hw//rules/chisel_lint:plugin"],
    })

def _chisel_lint_opts():
    if native.repo_name() != "":
        return []
    return select({
        "@coralnpu_hw//rules:chisel_lint_warn": ["-P:chisel-lint:warn-only"],
        "//conditions:default": [],
    })

def chisel_library(
        name,
        srcs = [],
        deps = [],
        exports = [],
        resources = [],
        resource_strip_prefix = "",
        visibility = None,
        allow_warnings = False,
        check_hermeticity = None,
        check_lint = None,
        scalacopts = []):
    if check_lint == None:
        check_lint = native.repo_name() == ""
    warn_opts = []
    if not allow_warnings:
        warn_opts = select({
            "@coralnpu_hw//rules:chisel_lint_warn": [
                "-Wconf:any:e,msg=\\[chisel-lint\\]:w",
            ],
            "//conditions:default": ["-Xfatal-warnings"],
        }) if check_lint else ["-Xfatal-warnings"]
    if check_hermeticity == None:
        check_hermeticity = native.repo_name() == ""
    plugins = [
        "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
    ]
    if check_hermeticity:
        plugins.append("@coralnpu_hw//rules/chisel_hermeticity:plugin")
    lint_plugins = _chisel_lint_plugins() if check_lint else []
    lint_opts = _chisel_lint_opts() if check_lint else []
    scala_library(
        name = name,
        srcs = srcs,
        deps = [
            "@coralnpu_hw//lib:chisel_lib",
            "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
        ] + deps,
        plugins = plugins + lint_plugins,
        resources = resources,
        resource_strip_prefix = resource_strip_prefix,
        exports = exports,
        scalacopts = SCALA_COPTS + warn_opts + scalacopts + lint_opts,
        visibility = visibility,
    )

def chisel_binary(
        name,
        main_class,
        srcs = [],
        deps = [],
        tags = [],
        check_hermeticity = None,
        check_lint = None,
        visibility = None):
    if check_hermeticity == None:
        check_hermeticity = native.repo_name() == ""
    if check_lint == None:
        check_lint = native.repo_name() == ""
    plugins = [
        "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
    ]
    if check_hermeticity:
        plugins.append("@coralnpu_hw//rules/chisel_hermeticity:plugin")
    lint_plugins = _chisel_lint_plugins() if check_lint else []
    lint_opts = _chisel_lint_opts() if check_lint else []
    scala_binary(
        name = name,
        srcs = srcs,
        main_class = main_class,
        deps = [
            "@coralnpu_hw//lib:chisel_lib",
            "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
            "@coralnpu_hw//lib:common_cells_resources",
            "@coralnpu_hw//lib:cvfpu_resources",
            "@coralnpu_hw//lib:fpu_div_sqrt_mvp_resources",
            "@coralnpu_hw//lib:rvvi_resources",
        ] + deps,
        plugins = plugins + lint_plugins,
        jvm_flags = _CHISEL_RUN_JVM_FLAGS,
        scalacopts = SCALA_COPTS + lint_opts,
        tags = tags,
        visibility = visibility,
    )

def chisel_test(
        name,
        srcs = [],
        deps = [],
        args = [],
        tags = [],
        size = "medium",
        timeout = None,
        visibility = None):
    scalatest_name = name + "_scalatest"
    kwargs = {}
    if timeout:
        kwargs["timeout"] = timeout
    scala_test(
        name = scalatest_name,
        srcs = srcs,
        deps = [
            "@coralnpu_hw//lib:chisel_lib",
            "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
            "@coralnpu_maven//:org_scalatest_scalatest_2_13",
            "@coralnpu_maven//:edu_berkeley_cs_firrtl_2_13",
            "@coralnpu_maven//:org_antlr_antlr4_runtime",
            "@coralnpu_maven//:net_java_dev_jna_jna",
        ] + deps,
        plugins = [
            "@coralnpu_maven//:org_chipsalliance_chisel_plugin_2_13_6",
        ],
        data = [
            "@coralnpu_hw//third_party/llvm-firtool:firtool",
        ],
        env = {
            # Stop verilator from using ccache, this causes CI issues.
            "OBJCACHE": "",
            "CHISEL_FIRTOOL_PATH": "third_party/llvm-firtool",
        },
        args = args,
        jvm_flags = _CHISEL_RUN_JVM_FLAGS,
        tags = tags + ["manual"],
        size = size,
        scalacopts = SCALA_COPTS,
        visibility = visibility,
        **kwargs
    )

    sh_tags = list(tags)
    if not any([t.startswith("cpu:") for t in sh_tags]):
        sh_tags.append("cpu:{}".format(_CHISEL_RUN_CPUS))
    native.sh_test(
        name = name,
        srcs = ["@coralnpu_hw//rules:chisel_test_runner.sh"],
        data = [
            ":{}".format(scalatest_name),
            "@verilator//:verilator_bin",
            "@verilator//:verilator_lib",
            "@coralnpu_hw//third_party/llvm-firtool:firtool",
        ],
        env = {
            # Stop verilator from using ccache, this causes CI issues.
            "OBJCACHE": "",
            "CHISEL_FIRTOOL_PATH": "third_party/llvm-firtool",
        },
        size = size,
        tags = sh_tags,
        visibility = visibility,
        **kwargs
    )

def chisel_verilog(
        name,
        chisel_lib,
        emit_class,
        module_name,
        verilog_deps = [],
        verilog_file_path = "",
        gen_flags = [],
        extra_outs = [],
        tags = []):
    """Emits SystemVerilog from Chisel without coupling to Verilator."""
    gen_binary_name = name + "_emit_verilog_binary"
    chisel_binary(
        name = gen_binary_name,
        deps = [chisel_lib],
        main_class = emit_class,
        tags = tags,
    )
    if verilog_file_path == "":
        verilog_file_path = module_name + ".sv"

    _chisel_emit_verilog(
        name = name + "_emit_verilog",
        gen_binary = ":{}".format(gen_binary_name),
        gen_flags = gen_flags,
        outs = [verilog_file_path] + extra_outs,
        tags = tags,
    )

    verilog_library(
        name = name + "_verilog",
        srcs = [verilog_file_path],
        deps = verilog_deps,
        tags = tags,
    )

def chisel_cc_library(
        name,
        chisel_lib,
        emit_class,
        module_name,
        verilog_deps = [],
        verilog_file_path = "",
        vopts = [],
        gen_flags = [],
        extra_outs = [],
        tags = []):
    chisel_verilog(
        name = name,
        chisel_lib = chisel_lib,
        emit_class = emit_class,
        module_name = module_name,
        verilog_deps = verilog_deps,
        verilog_file_path = verilog_file_path,
        gen_flags = gen_flags,
        extra_outs = extra_outs,
        tags = tags,
    )

    # Most use cases seem to be SystemC - so let's
    # give that the unmodified name.
    verilator_cc_library(
        name = "{}".format(name),
        module = ":{}_verilog".format(name),
        module_top = module_name,
        tags = tags,
        visibility = ["//visibility:public"],
        # TODO(derekjchow): Re-enable the default -Wall?
        vopts = vopts + ["--pins-bv", "2"],
        systemc = True,
    )

    # Regular C++ Verilator output.
    # Append _cc to the library name to differentiate
    # from SystemC.
    verilator_cc_library(
        name = "{}_cc".format(name),
        module = ":{}_verilog".format(name),
        module_top = module_name,
        tags = tags,
        visibility = ["//visibility:public"],
        # TODO(derekjchow): Re-enable the default -Wall?
        vopts = vopts + ["--pins-bv", "2"],
        systemc = False,
    )

def chisel_determinism_test(
        name,
        gen_binary,
        outs,
        gen_flags = [],
        size = "medium",
        timeout = None,
        tags = [],
        visibility = None):
    """Tests that a Chisel emitter produces byte-identical outputs across perturbations."""
    firtool = "@coralnpu_hw//third_party/llvm-firtool:firtool"
    test_args = [
        "--gen-binary=$(rootpath {})".format(gen_binary),
        "--firtool=$(rootpath {})".format(firtool),
    ]
    for out in outs:
        test_args.append("--out={}".format(out))
    for flag in gen_flags:
        for tok in flag.split(" "):
            if tok:
                test_args.append("--gen-flag={}".format(tok))

    test_tags = list(tags)
    if not any([t.startswith("cpu:") for t in test_tags]):
        test_tags.append("cpu:{}".format(_CHISEL_RUN_CPUS))

    kwargs = {}
    if timeout:
        kwargs["timeout"] = timeout

    py_test(
        name = name,
        srcs = ["@coralnpu_hw//rules:chisel_determinism_test.py"],
        main = "@coralnpu_hw//rules:chisel_determinism_test.py",
        args = test_args,
        data = [
            gen_binary,
            firtool,
        ],
        size = size,
        tags = test_tags,
        visibility = visibility,
        **kwargs
    )
