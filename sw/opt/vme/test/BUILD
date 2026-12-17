load("//sw/opt/test:kernel_test.bzl", "kernel_test")

package(default_visibility = ["//visibility:public"])

TESTS = {
    "gemm_test": ["//sw/opt/vme:gemm"],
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
    deps = ["//sw/opt/vme:gemm_unoptimized"],
)
