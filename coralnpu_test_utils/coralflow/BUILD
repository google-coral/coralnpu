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

"""CoralFlow: Unified Test Orchestration package for CoralNPU."""

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")

package(default_visibility = ["//visibility:public"])

# Layer 0: Core Fixture API, Runner, and Protocol
py_library(
    name = "coralflow",
    srcs = [
        "axi_profiles.py",
        "base_fixture.py",
        "runner.py",
        "telemetry.py",
    ],
    deps = [
        requirement("numpy"),
    ],
)

exports_files([
    "axi_profiles.py",
    "base_fixture.py",
    "run_fpga_pkg.sh",
    "runner.py",
    "standalone_runfiles.py",
    "telemetry.py",
])
