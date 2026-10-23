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

load("@rules_python//python:defs.bzl", "py_library", "py_test")

package(default_visibility = ["//visibility:public"])

py_library(
    name = "run_parallel_synth_lib",
    srcs = ["run_parallel_synth.py"],
)

py_library(
    name = "run_full_flow_lib",
    srcs = ["run_full_flow.py"],
    deps = [":run_parallel_synth_lib"],
)

py_test(
    name = "flow_scripts_test",
    size = "small",
    srcs = ["flow_scripts_test.py"],
    deps = [
        ":run_full_flow_lib",
        ":run_parallel_synth_lib",
    ],
)

# Validates that TARGET_MAP module names and hierarchy paths in run_parallel_synth.py
# match the Chisel-elaborated SystemVerilog netlist, preventing synthesis drift in CI.
py_test(
    name = "synthesis_partition_map_drift_test",
    size = "small",
    srcs = ["synthesis_partition_map_drift_test.py"],
    data = [
        "//hdl/chisel/src/coralnpu/prod:RvvCoreMiniAxi.sv",
    ],
    env = {
        "RTL_NETLIST": "$(rootpath //hdl/chisel/src/coralnpu/prod:RvvCoreMiniAxi.sv)",
    },
    deps = [
        ":run_parallel_synth_lib",
    ],
)
