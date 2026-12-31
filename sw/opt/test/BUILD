load("@rules_cc//cc:defs.bzl", "cc_library")

package(default_visibility = ["//visibility:public"])

exports_files(["kernel_test.py"])

cc_library(
    name = "test_util",
    srcs = ["test_util.cc"],
    hdrs = ["test_util.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
)

cc_library(
    name = "kernel_runner",
    srcs = ["kernel_runner.cc"],
    hdrs = ["kernel_runner.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":test_util",
        "@tflite_micro//tensorflow/lite/micro:micro_utils",
        "@tflite_micro//tensorflow/lite/micro/kernels:kernel_runner",
    ],
)

cc_library(
    name = "kernel_cases",
    srcs = ["kernel_cases.cc"],
    hdrs = ["kernel_cases.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [
        ":kernel_runner",
        ":test_util",
        "@tflite_micro//tensorflow/lite/kernels:padding",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
        "@tflite_micro//tensorflow/lite/micro:test_helpers",
    ],
)
