"""Kernel tests run by CoralFlow"""

load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")

def kernel_test(name, srcs, deps = [], hdl_toplevel = "RvvCoreMiniAxi"):
    """Device ELF from srcs whose main returns its failure count, run by kernel_test.py

    Device code logs with Log() from //sw/opt/test:test_util, which the test prints.

    Args:
      name: Name of the coralflow_test, the ELF is <name>_elf.elf.
      srcs: Device sources.
      deps: Device dependencies.
      hdl_toplevel: Core of the manual <name>_verilator target, VmeCoreMiniAxi for matrix
        instructions.
    """
    coralnpu_v2_binary(
        name = name + "_elf",
        srcs = srcs,
        dtcm_size_kbytes = 1024,
        enable_vmem = False,
        itcm_size_kbytes = 1024,
        stack_size_bytes = 16384,
        deps = deps + ["//sw/opt/test:test_util"],
    )
    test_kwargs = dict(
        name = name,
        srcs = ["//sw/opt/test:kernel_test.py"],
        elf = ":%s_elf.elf" % name,
        hdl_toplevel = hdl_toplevel,
        highmem = True,
    )
    coralflow_test(
        size = "medium",
        targets = [
            "npusim",
            "nexus_fpga",
        ],
        **test_kwargs
    )

    # The device also runs TFLM's scalar reference kernels, which take tens of minutes on RTL
    coralflow_test(
        size = "enormous",
        tags = ["manual"],
        targets = ["verilator"],
        **test_kwargs
    )
