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

load("@rules_python//python:defs.bzl", "py_binary", "py_library", "py_test")

package(default_visibility = ["//visibility:public"])

exports_files([
    "build_dfx_static_shell.tcl",
    "build_dfx_rp_iter.tcl",
])

py_library(
    name = "dfx_build_lib",
    srcs = ["dfx_build.py"],
    data = [
        "build_dfx_rp_iter.tcl",
        "build_dfx_static_shell.tcl",
    ],
    deps = ["//fpga/eco:swap_ooc_module_lib"],
)

py_binary(
    name = "dfx_build",
    srcs = ["dfx_build.py"],
    data = [
        "build_dfx_rp_iter.tcl",
        "build_dfx_static_shell.tcl",
    ],
    deps = ["//fpga/eco:swap_ooc_module_lib"],
)

py_test(
    name = "dfx_build_test",
    srcs = ["dfx_build_test.py"],
    deps = [":dfx_build_lib"],
)
