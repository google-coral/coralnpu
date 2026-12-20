load("//sw/opt/test:kernel_test.bzl", "kernel_test")

package(default_visibility = ["//visibility:public"])

KERNEL_TEST_DEPS = [
    "//sw/opt/test:kernel_runner",
    "@tflite_micro//tensorflow/lite/kernels:padding",
    "@tflite_micro//tensorflow/lite/micro:op_resolvers",
    "@tflite_micro//tensorflow/lite/micro:test_helpers",
]

TESTS = {
    "gemm_test": [
        "//sw/opt/vme:gemm",
        "@tflite_micro//tensorflow/lite/kernels/internal:common",
    ],
    "conv_test": ["//sw/opt/vme:conv"] + KERNEL_TEST_DEPS,
    "depthwise_conv_test": ["//sw/opt/vme:conv"] + KERNEL_TEST_DEPS,
    "fully_connected_test": ["//sw/opt/vme:fully_connected"] + KERNEL_TEST_DEPS,
}

[
    kernel_test(
        name = name,
        srcs = [name + ".cc"],
        hdl_toplevel = "VmeCoreMiniAxi",
        deps = deps,
    )
    for name, deps in TESTS.items()
]

kernel_test(
    name = "gemm_unoptimized_test",
    srcs = ["gemm_test.cc"],
    hdl_toplevel = "VmeCoreMiniAxi",
    deps = [
        "//sw/opt/vme:gemm_unoptimized",
        "@tflite_micro//tensorflow/lite/kernels/internal:common",
    ],
)
