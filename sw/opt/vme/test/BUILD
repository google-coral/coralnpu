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
