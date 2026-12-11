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

load("@bazel_skylib//rules:common_settings.bzl", "bool_flag", "string_flag")
load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@rules_python//python:defs.bzl", "py_binary", "py_test")
load("//rules:coverage.bzl", "rtl_coverage_mode_file")

package(default_visibility = ["//visibility:public"])

exports_files(glob(["*.bzl"]))

exports_files([
    "default.vlt.tpl",
    "coverage_waivers.vlt",
    "vcs_coverage_hier.cfg",
    "chisel_determinism_test.py",
    "chisel_test_runner.sh",
    "vcs_model_wrapper.sh.template",
    # Sourced by cocotb rules. Must be referenced via fully qualified label:
    # "@coralnpu_hw//rules:sim_runner.py" to support multi-workspace execution.
    "sim_runner.py",
    "cocotb_wrapper.py",
])

string_flag(
    name = "rtl_coverage",
    build_setting_default = "off",
    scope = "universal",
    values = [
        "off",
        "line",
        "toggle",
        "all",
    ],
)

bool_flag(
    name = "enable_itcm",
    build_setting_default = True,
)

config_setting(
    name = "enable_itcm_false",
    flag_values = {":enable_itcm": "false"},
)

rtl_coverage_mode_file(
    name = "rtl_coverage_mode_info",
    out = "rtl_coverage_mode.txt",
)

config_setting(
    name = "rtl_coverage_off",
    flag_values = {":rtl_coverage": "off"},
)

config_setting(
    name = "rtl_coverage_line",
    flag_values = {":rtl_coverage": "line"},
)

config_setting(
    name = "rtl_coverage_toggle",
    flag_values = {":rtl_coverage": "toggle"},
)

config_setting(
    name = "rtl_coverage_all",
    flag_values = {":rtl_coverage": "all"},
)

string_flag(
    name = "chisel_lint",
    build_setting_default = "error",
    scope = "universal",
    values = [
        "off",
        "warn",
        "error",
    ],
)

config_setting(
    name = "chisel_lint_off",
    flag_values = {":chisel_lint": "off"},
)

config_setting(
    name = "chisel_lint_warn",
    flag_values = {":chisel_lint": "warn"},
)

py_binary(
    name = "cocotb_wrapper",
    srcs = ["cocotb_wrapper.py"],
    python_version = "PY3",
    srcs_version = "PY3",
    visibility = ["//visibility:public"],
    deps = ["@bazel_tools//tools/python/runfiles"],
)

py_test(
    name = "cocotb_wrapper_test",
    size = "small",
    srcs = ["cocotb_wrapper_test.py"],
    data = [
        ":vcs_model_wrapper.sh.template",
    ],
    deps = [
        ":cocotb_wrapper",
        requirement("cocotb"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

py_test(
    name = "chisel_determinism_test_test",
    size = "small",
    srcs = [
        "chisel_determinism_test.py",
        "chisel_determinism_test_test.py",
    ],
    main = "chisel_determinism_test_test.py",
)
