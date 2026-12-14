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

load("@rules_scala//scala:scala.bzl", "scala_library", "scala_test")

scala_library(
    name = "plugin",
    srcs = ["ChiselLintPlugin.scala"],
    resource_strip_prefix = "rules/chisel_lint",
    resources = ["scalac-plugin.xml"],
    scalacopts = [
        "-Xfatal-warnings",
        "-Xlint:unused",
        "-deprecation",
        "-unchecked",
    ],
    visibility = ["//visibility:public"],
    deps = [
        "@rules_scala//scala/private/toolchain_deps:scala_compile_classpath",
    ],
)

scala_test(
    name = "chisel_lint_plugin_test",
    size = "small",
    srcs = ["ChiselLintPluginTest.scala"],
    deps = [
        ":plugin",
        "//hdl/chisel/src/common:library",
        "//lib:chisel_lib",
        "@rules_scala//scala/private/toolchain_deps:scala_compile_classpath",
    ],
)
