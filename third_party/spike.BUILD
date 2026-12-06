# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

load("@coralnpu_host_cpus//:defs.bzl", "MAKE_JOBS")
load("@rules_foreign_cc//foreign_cc:configure.bzl", "configure_make")

filegroup(
    name = "all_srcs",
    srcs = glob(["**"]),
)

configure_make(
    name = "riscv_isa_sim",
    args = ["-j{}".format(MAKE_JOBS)],
    configure_options = [
        "--enable-commitlog",
        "--with-isa=rv32imf_zve32f_zvl128b_zicsr_zifencei_zbb_zicclsm_zfbfmin_zvfbfmin_zvfbfwma_zvfbfa_zvt16t_zvti8i32mm_zvtbf16fmm_zvtfmm_zvdot4a",
    ],
    env = {
        "CXXFLAGS": "-std=c++20",
    } | select({
        # configure needs a dtc path, which Spike execs only to build a
        # device tree. spike_simulator disables that (dtb_enabled=false), so
        # the binary does not have to exist; Bazel's strict action PATH hides
        # Homebrew, so name the conventional location explicitly.
        # Bazel's macOS archiver is Apple libtool, which rejects `$(AR) rcs`.
        "@platforms//os:macos": {
            "AR": "/usr/bin/ar",
            "DTC": "/opt/homebrew/bin/dtc",
        },
        "//conditions:default": {},
    }),
    lib_source = ":all_srcs",
    out_binaries = ["spike"],
    out_static_libs = [
        "libriscv.a",
        "libsoftfloat.a",
        "libfesvr.a",
        "libdisasm.a",
        "libfdt.a",
    ],
    postfix_script = "cp lib*.a $$INSTALLDIR/lib/",
    visibility = ["//visibility:public"],
)
