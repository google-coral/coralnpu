load("//sw/opt/test:kernel_test.bzl", "kernel_test")

package(default_visibility = ["//visibility:public"])

TESTS = {
    "gemm_test": [
        "//sw/opt/vme:gemm",
        "@tflite_micro//tensorflow/lite/kernels/internal:common",
    ],
    "gemm_unoptimized_test": [
        "//sw/opt/vme:gemm_unoptimized",
        "@tflite_micro//tensorflow/lite/kernels/internal:common",
    ],
    "conv_test": [
        "//sw/opt/test:kernel_cases",
        "//sw/opt/vme:conv",
    ],
    "depthwise_conv_test": [
        "//sw/opt/test:kernel_cases",
        "//sw/opt/vme:conv",
    ],
    "fully_connected_test": [
        "//sw/opt/test:kernel_cases",
        "//sw/opt/test:kernel_runner",
        "//sw/opt/vme:fully_connected",
        "@tflite_micro//tensorflow/lite/micro:op_resolvers",
        "@tflite_micro//tensorflow/lite/micro:test_helpers",
    ],
}

[
    kernel_test(
        name = name,
        srcs = [name.replace("_unoptimized", "") + ".cc"],
        hdl_toplevel = "VmeCoreMiniAxi",
        deps = deps,
    )
    for name, deps in TESTS.items()
]
