"""Kernel tests run on Spike with the Zvt extensions"""

load("@rules_cc//cc:defs.bzl", "cc_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")

def spike_test(name, srcs, deps = []):
    """Device ELF from srcs whose main returns its failure count, run on Spike by a host cc_test

    Device code logs with Log() from //sw/opt/test:test_util, which the host test prints.

    Args:
      name: Name of the cc_test, the ELF is <name>_elf.elf.
      srcs: Device sources.
      deps: Device dependencies.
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
    cc_test(
        name = name,
        size = "small",
        args = ["$(rootpath :%s_elf.elf)" % name],
        data = [":%s_elf.elf" % name],
        deps = ["//sw/opt/test:spike_runner"],
    )
