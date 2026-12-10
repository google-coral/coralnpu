load("@rules_cc//cc:defs.bzl", "cc_library")

package(default_visibility = ["//visibility:public"])

cc_library(
    name = "test_log",
    hdrs = ["test_log.h"],
)

cc_library(
    name = "test_util",
    srcs = ["test_util.cc"],
    hdrs = ["test_util.h"],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
    deps = [":test_log"],
)

# Host main that runs a test ELF, see spike_test.bzl
cc_library(
    name = "spike_runner",
    srcs = ["spike_runner.cc"],
    deps = [
        ":test_log",
        "//sw/coralnpu_sim:spike_simulator",
        "//tests/verilator_sim:elf",
    ],
    alwayslink = True,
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
