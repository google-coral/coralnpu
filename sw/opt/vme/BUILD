load("@rules_cc//cc:defs.bzl", "cc_library")

package(default_visibility = ["//visibility:public"])

# gemm_unoptimized checks that no compiler vsetvli lands between Zvt instructions
[
    cc_library(
        name = name,
        srcs = [
            "dequantize.cc",
            "gemm.cc",
            "requantize.cc",
            "tile_rows.h",
        ],
        hdrs = [
            "gemm.h",
            "zvt.h",
        ],
        copts = copts,
        target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    )
    for name, copts in {
        "gemm": ["-O3"],
        "gemm_unoptimized": ["-O0"],
    }.items()
]
