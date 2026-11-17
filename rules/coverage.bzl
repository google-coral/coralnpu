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

"""Shared helpers and rules for CoralFlow RTL coverage instrumentation."""

load("@bazel_skylib//rules:common_settings.bzl", "BuildSettingInfo")

def verilator_coverage_flags(cov_mode):
    """Maps //rules:rtl_coverage mode to Verilator compile-time flags."""
    if cov_mode == "off":
        return []
    if cov_mode == "line":
        return ["--coverage-line"]

    # Toggle counters prevent V3SplitVar from splitting packed combinational
    # trees (such as fpnew lzc.sel_nodes), which triggers Warning-UNOPTFLAT.
    if cov_mode == "toggle":
        return ["--coverage-toggle", "--coverage-max-width", "256", "-Wno-UNOPTFLAT"]
    if cov_mode == "all":
        return ["--coverage", "--coverage-max-width", "256", "-Wno-UNOPTFLAT"]
    fail("Unsupported rtl_coverage mode: '{}'".format(cov_mode))

def vcs_coverage_cm_arg(cov_mode):
    """Maps //rules:rtl_coverage mode to the VCS -cm metric string."""

    # Keep in sync with _vcs_cm_arg in rules/cocotb_wrapper.py and
    # coralnpu_test_utils/sim_backends/uvm_test_fixture.py.
    if cov_mode == "off":
        return ""
    if cov_mode == "line":
        return "line"
    if cov_mode == "toggle":
        return "tgl"
    if cov_mode == "all":
        return "line+cond+tgl+fsm+branch+assert"
    fail("Unsupported rtl_coverage mode: '{}'".format(cov_mode))

def clean_bazel_label(label):
    """Normalizes a Bazel Label into a canonical main-repo '//pkg:target' string."""
    s = str(label)
    if s.startswith("@@//"):
        return s[2:]
    if s.startswith("@//"):
        return s[1:]
    if s.startswith("@coralnpu_hw//"):
        return s[len("@coralnpu_hw"):]
    if s.startswith("@@coralnpu_hw//"):
        return s[len("@@coralnpu_hw"):]
    return s

def _rtl_coverage_mode_file_impl(ctx):
    cov_mode = ctx.attr._rtl_coverage[BuildSettingInfo].value
    ctx.actions.write(
        output = ctx.outputs.out,
        content = cov_mode + "\n",
    )
    return [
        DefaultInfo(
            files = depset([ctx.outputs.out]),
            runfiles = ctx.runfiles(files = [ctx.outputs.out]),
        ),
    ]

rtl_coverage_mode_file = rule(
    implementation = _rtl_coverage_mode_file_impl,
    attrs = {
        "out": attr.output(mandatory = True),
        "_rtl_coverage": attr.label(
            default = Label("@coralnpu_hw//rules:rtl_coverage"),
        ),
    },
)
