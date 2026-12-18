load("@rules_cc//cc:defs.bzl", "cc_library", "cc_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")

package(default_visibility = ["//visibility:public"])

cc_library(
    name = "test_util",
    srcs = ["test_util.cc"],
    hdrs = [
        "test_log.h",
        "test_util.h",
    ],
    target_compatible_with = ["//platforms/cpu:coralnpu_v2"],
)

# Each test is a device ELF that returns its failure count, run on Spike by a host cc_test
TESTS = {
    "gemm_test": [
        "//sw/opt/vme:gemm",
        "@tflite_micro//tensorflow/lite/kernels/internal:common",
    ],
}

[
    coralnpu_v2_binary(
        name = name + "_elf",
        srcs = [name + ".cc"],
        dtcm_size_kbytes = 1024,
        enable_vmem = False,
        itcm_size_kbytes = 1024,
        stack_size_bytes = 16384,
        deps = deps + [":test_util"],
    )
    for name, deps in TESTS.items()
]

[
    cc_test(
        name = name,
        size = "small",
        srcs = [
            "spike_runner.cc",
            "test_log.h",
        ],
        args = ["$(rootpath :%s_elf.elf)" % name],
        data = [":%s_elf.elf" % name],
        deps = [
            "//sw/coralnpu_sim:spike_simulator",
            "//tests/verilator_sim:elf",
        ],
    )
    for name in TESTS
]
