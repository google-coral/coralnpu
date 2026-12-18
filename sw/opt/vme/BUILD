load("@rules_cc//cc:defs.bzl", "cc_library")

package(default_visibility = ["//visibility:public"])

cc_library(
    name = "gemm",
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
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
)
