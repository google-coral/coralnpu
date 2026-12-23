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

cc_library(
    name = "kernel_util",
    srcs = ["kernel_util.cc"],
    hdrs = ["kernel_util.h"],
    # Vectorizes the weight packing, also in fastbuild
    copts = [
        "-O3",
        "-mrvv-max-lmul=m8",
    ],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":gemm",
        "//sw/opt:rvv_opt",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    ],
)

cc_library(
    name = "conv",
    srcs = ["conv.cc"],
    hdrs = ["conv.h"],
    copts = ["-O3"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":gemm",
        ":kernel_util",
        "//sw/opt:rvv_opt",
        "//sw/opt/litert-micro:depthwise_conv",
        "//sw/opt/litert-micro:memory_util",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    ],
)

cc_library(
    name = "fully_connected",
    srcs = ["fully_connected.cc"],
    hdrs = ["fully_connected.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":gemm",
        ":kernel_util",
        "//sw/opt:rvv_opt",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    ],
)
