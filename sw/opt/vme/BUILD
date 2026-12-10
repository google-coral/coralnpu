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

cc_library(
    name = "kernel_util",
    srcs = ["kernel_util.cc"],
    hdrs = ["kernel_util.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":gemm",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    ],
)

cc_library(
    name = "conv",
    srcs = ["conv.cc"],
    hdrs = ["conv.h"],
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
