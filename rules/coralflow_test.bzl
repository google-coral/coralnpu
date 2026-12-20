# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""CoralFlow: Unified multi-backend Bazel test macro for CoralNPU."""

load("@coralnpu_host_cpus//:defs.bzl", "ACTION_JOBS", "NUM_CPUS")
load("@rules_pkg//pkg:tar.bzl", "pkg_tar")
load(
    "//rules:coco_tb.bzl",
    "vcs_cocotb_test",
    "verilator_cocotb_test",
)
load(
    "//rules:coralnpu_v2.bzl",
    "noitcm_data",
)
load(
    "//tests/cocotb:build_defs.bzl",
    "VCS_TEST_ARGS",
)

_TOPLEVEL_MODELS = {
    "CoreMiniAxi": (
        "//tests/cocotb:core_mini_axi_model",
        "//tests/cocotb:core_mini_axi_vcs_model",
    ),
    "RvvCoreMiniAxi": (
        "//tests/cocotb:rvv_core_mini_axi_model",
        "//tests/cocotb:rvv_core_mini_axi_vcs_model",
    ),
    "RvvCoreMiniHighmemAxi": (
        "//tests/cocotb:rvv_core_mini_highmem_axi_model",
        "//tests/cocotb:rvv_core_mini_highmem_axi_vcs_model",
    ),
    "RvvCoreMini_ITCM512KB_DTCM512KBAxi": (
        "//tests/cocotb:rvv_core_mini_itcm512kb_dtcm512kb_axi_model",
        "//tests/cocotb:rvv_core_mini_itcm512kb_dtcm512kb_axi_vcs_model",
    ),
    "VmeCoreMiniAxi": (
        "//tests/cocotb:vme_core_mini_axi_model",
        "//tests/cocotb:vme_core_mini_axi_vcs_model",
    ),
    "VmeCoreMiniICacheAxi": (
        "//tests/cocotb:vme_core_mini_icache_axi_model",
        "//tests/cocotb:vme_core_mini_icache_axi_vcs_model",
    ),
    "VmeCoreMiniHighmemAxi": (
        "//tests/cocotb:vme_core_mini_highmem_axi_model",
        "//tests/cocotb:vme_core_mini_highmem_axi_vcs_model",
    ),
}

# Toplevel used for `highmem = True`
_HIGHMEM_TOPLEVELS = {
    "RvvCoreMiniAxi": "RvvCoreMiniHighmemAxi",
    "VmeCoreMiniAxi": "VmeCoreMiniHighmemAxi",
}

_NOITCM_TOPLEVELS = (
    "VmeCoreMiniICacheAxi",
)

_SIZE_ORDER = {
    "small": 0,
    "medium": 1,
    "large": 2,
    "enormous": 3,
}

_VCS_SIZE_UPGRADE = {
    "medium": "large",
    "large": "enormous",
}

def _unique(items):
    return list({item: None for item in items}.keys())

def _parse_testcase(tc, default_size):
    if type(tc) == "tuple":
        return tc[0], tc[1]
    return tc, default_size

def _filter_testcases_by_list(testcases, excluded):
    if not testcases or not excluded:
        return testcases
    return [
        tc
        for tc in testcases
        if _parse_testcase(tc, None)[0] not in excluded
    ]

def _filter_testcases(testcases, backend, exclude_testcases):
    if not testcases:
        return testcases
    return _filter_testcases_by_list(testcases, exclude_testcases.get(backend, []))

def _effective_size(default_size, testcases):
    if not testcases:
        return default_size
    best = default_size
    for tc in testcases:
        _, tc_size = _parse_testcase(tc, default_size)
        if _SIZE_ORDER.get(tc_size, 1) > _SIZE_ORDER.get(best, 1):
            best = tc_size
    return best

def _effective_shard_count(shard_count, testcases):
    if not shard_count or shard_count <= 1:
        return None
    if testcases != None:
        if len(testcases) <= 1:
            return None
        return min(shard_count, len(testcases))
    return shard_count

def _elf_env(elf):
    """CORALFLOW_ELF, the runfiles path of the test's `elf`, cocotb ignores test args"""
    if not elf:
        return {}
    label = native.package_relative_label(elf)
    repo = label.repo_name or native.module_name()
    return {"CORALFLOW_ELF": "{}/{}/{}".format(repo, label.package, label.name)}

def _emit_rtl_target(
        name,
        sim,
        rule_fn,
        model,
        hdl_toplevel,
        test_modules,
        testcases,
        excluded_testcases,
        size,
        deps,
        data,
        base_test_args,
        test_tags,
        extra_env,
        kwargs,
        elf = None,
        clamp_shards = True):
    if testcases != None and not testcases:
        return
    single_kwargs = dict(kwargs)
    single_kwargs.pop("timeout", None)
    raw_shards = single_kwargs.pop("shard_count", None)
    eff_shards = _effective_shard_count(raw_shards, testcases) if clamp_shards else raw_shards
    if eff_shards != None:
        single_kwargs["shard_count"] = eff_shards
    env = [
        "CORALFLOW_SUITE=" + name,
        "CORALFLOW_HDL_TOPLEVEL=" + hdl_toplevel,
    ] + ["{}={}".format(k, v) for k, v in _elf_env(elf).items()] + list(extra_env)
    if testcases:
        env.append("CORALFLOW_TESTCASE=" + ",".join([
            _parse_testcase(tc, size)[0]
            for tc in testcases
        ]))
    if excluded_testcases:
        env.append("CORALFLOW_EXCLUDE_TESTCASE=" + ",".join(excluded_testcases))
    target_data = _unique(
        list(data) + ["//hdl/chisel/src/coralnpu:V{}_parameters.json".format(hdl_toplevel)],
    ) if hdl_toplevel in _TOPLEVEL_MODELS else data
    target_size = _effective_size(size, testcases)
    if sim == "vcs":
        target_size = _VCS_SIZE_UPGRADE.get(target_size, target_size)
    rule_fn(
        name = "{}_{}".format(name, sim),
        model = model,
        hdl_toplevel = hdl_toplevel,
        test_module = test_modules,
        testcase = [],
        waves = False,
        seed = "42",
        size = target_size,
        deps = deps,
        data = target_data,
        test_args = base_test_args,
        tags = test_tags,
        extra_env = env,
        **single_kwargs
    )

def _emit_py_test_target(
        name,
        backend,
        srcs,
        main_src,
        data,
        deps,
        fixture_dep,
        testcases,
        excluded_testcases,
        size,
        highmem_env,
        base_tags,
        tags,
        kwargs,
        elf = None,
        extra_env = {}):
    if testcases != None and not testcases:
        return
    py_kwargs = dict(kwargs)
    py_kwargs.pop("timeout", None)
    raw_shards = py_kwargs.pop("shard_count", None)
    if backend != "npusim":
        eff_shards = _effective_shard_count(raw_shards, testcases)
        if eff_shards != None:
            py_kwargs["shard_count"] = eff_shards
    precompile = py_kwargs.pop("precompile", "disabled")
    py_env = {
        "CORALFLOW_SUITE": name,
        "CORALFLOW_TARGET": backend,
        "CORALFLOW_HIGHMEM": highmem_env,
    }
    py_env.update(_elf_env(elf))
    if testcases:
        py_env["CORALFLOW_TESTCASE"] = ",".join([
            _parse_testcase(tc, size)[0]
            for tc in testcases
        ])
    if excluded_testcases:
        py_env["CORALFLOW_EXCLUDE_TESTCASE"] = ",".join(excluded_testcases)
    for k, v in extra_env.items():
        py_env[k] = v
    env_attr = py_env
    if backend == "uvm":
        py_env_on = dict(py_env)
        py_env_on["CORALFLOW_LSU_MEM_CHECK"] = "1"
        py_env_off = dict(py_env)
        py_env_off["CORALFLOW_LSU_MEM_CHECK"] = "0"
        env_attr = select({
            "//tests/uvm:enable_lsu_mem_check": py_env_on,
            "//conditions:default": py_env_off,
        })
    native.py_test(
        name = "{}_{}".format(name, backend),
        srcs = srcs,
        main = main_src,
        data = data,
        env = env_attr,
        precompile = precompile,
        size = size,
        deps = _unique(deps + [fixture_dep]),
        tags = _unique(base_tags + tags),
        **py_kwargs
    )

def _emit_fpga_target(
        name,
        srcs,
        main_src,
        data,
        deps,
        testcases,
        excluded_testcases,
        size,
        tags,
        kwargs,
        extra_env = {},
        elf = None):
    if testcases != None and not testcases:
        return
    fpga_kwargs = dict(kwargs)
    fpga_kwargs.pop("timeout", None)
    fpga_kwargs.pop("shard_count", None)
    precompile = fpga_kwargs.pop("precompile", "disabled")
    fpga_tags = _unique(["nexus_fpga", "manual"] + tags)
    fpga_env = {
        "CORALFLOW_SUITE": name,
        "CORALFLOW_TARGET": "nexus_fpga",
        # Physical Nexus FPGA bitstream (chip_nexus.bin) is Highmem by default.
        "CORALFLOW_HIGHMEM": "1",
    }
    fpga_env.update(_elf_env(elf))
    if testcases:
        fpga_env["CORALFLOW_TESTCASE"] = ",".join([
            _parse_testcase(tc, size)[0]
            for tc in testcases
        ])
    if excluded_testcases:
        fpga_env["CORALFLOW_EXCLUDE_TESTCASE"] = ",".join(excluded_testcases)
    for k, v in extra_env.items():
        fpga_env[k] = v
    native.py_binary(
        name = name + "_nexus_fpga",
        srcs = srcs,
        main = main_src,
        data = data,
        env = fpga_env,
        precompile = precompile,
        deps = _unique(deps + [
            "//coralnpu_test_utils/sim_backends:fpga_test_fixture",
        ]),
        tags = fpga_tags,
        **fpga_kwargs
    )

    pkg_tar(
        name = name + "_nexus_fpga_pkg",
        srcs = _unique(srcs + data + [
            "//sw/utils:metrics",
            "//sw/utils/nexus_loader:nexus_loader",
            "//coralnpu_test_utils:ftdi_spi_master.py",
            "//coralnpu_test_utils:spi_constants.py",
            "//coralnpu_test_utils/coralflow:axi_profiles.py",
            "//coralnpu_test_utils/coralflow:base_fixture.py",
            "//coralnpu_test_utils/coralflow:run_fpga_pkg.sh",
            "//coralnpu_test_utils/coralflow:runner.py",
            "//coralnpu_test_utils/coralflow:standalone_runfiles.py",
            "//coralnpu_test_utils/coralflow:telemetry.py",
            "//coralnpu_test_utils/sim_backends:common_utils.py",
            "//coralnpu_test_utils/sim_backends:fpga_test_fixture.py",
        ]),
        mode = "0644",
        modes = {
            "run.sh": "0755",
            "sw/utils/nexus_loader/nexus_loader": "0755",
        },
        remap_paths = {
            "coralnpu_test_utils/coralflow/run_fpga_pkg.sh": "run.sh",
            "/coralnpu_test_utils/coralflow/run_fpga_pkg.sh": "run.sh",
            "coralnpu_test_utils/coralflow/standalone_runfiles.py": "bazel_tools/tools/python/runfiles.py",
            "/coralnpu_test_utils/coralflow/standalone_runfiles.py": "bazel_tools/tools/python/runfiles.py",
        },
        strip_prefix = "/",
        tags = fpga_tags,
    )

_AXI_SWEEP_MODES = ("none", "both", "only")
_AXI_SWEEP_ALLOWED_TARGETS = ("verilator", "vcs")

def coralflow_test(
        name,
        srcs,
        main = None,
        elf = None,
        deps = [],
        data = [],
        targets = None,
        hdl_toplevel = "RvvCoreMiniAxi",
        highmem = False,
        uvm_batch = False,
        testcases = None,
        exclude_testcases = {},
        test_args = [],
        env = {},
        axi_sweep = "none",
        axi_sweep_shard_count = None,
        axi_sweep_size = None,
        axi_sweep_testcases = None,
        size = "medium",
        tags = [],
        verilator_model = None,
        vcs_model = None,
        **kwargs):
    """Generates multi-backend test targets for a single-source CoralFlow test.

    Expands into:
    - :{name}_npusim: Fast functional ISS test (py_test).
    - :{name}_verilator: Verilator RTL simulation.
    - :{name}_vcs: VCS RTL simulation.
    - :{name}_uvm: UVM + Spike + MPACT 3-way co-simulation.
    - :{name}_nexus_fpga & :{name}_nexus_fpga_pkg: Physical FPGA runner and standalone tarball.
    - :{name}_axi_sweep_verilator / :{name}_axi_sweep_vcs (when `axi_sweep` is
      `"both"` or `"only"`): Opt-in RTL AXI bus sweep targets tagged
      `axi_sweep` with `CORALFLOW_AXI_SWEEP=1` (profiles defined in Python via
      `@coralflow_axi_sweep`).

    Args:
      uvm_batch: If True, :{name}_uvm executes all ELF binaries in `data`/`elf`
        (excluding any listed in `exclude_testcases["uvm"]`) in a single batch
        UVM regression simulator invocation via `UvmTestFixture.run_batch()`.
      exclude_testcases: Optional dict mapping backend name (e.g. "uvm", "npusim",
        "noitcm") to a list of testcase names to skip on that backend or mode.
      env: Optional dict of additional environment variables forwarded to all
        emitted test targets.
      axi_sweep: Controls AXI bus sweep target generation:
        - `"none"` (default): normal targets only.
        - `"both"`: normal targets (all `targets`) plus RTL-only sweep targets.
        - `"only"`: RTL-only sweep targets (no normal presubmit targets).
      axi_sweep_shard_count: Optional Bazel `shard_count` for emitted AXI sweep
        targets (not clamped by `len(testcases)` since each testcase expands
        across profiles in Python).
      axi_sweep_size: Optional Bazel `size` (e.g. `"enormous"`) for emitted AXI
        sweep targets; defaults to `size`.
      axi_sweep_testcases: Optional testcase list overriding `testcases` for
        emitted AXI sweep targets. For files mixing `@coralflow_test`-only and
        `@coralflow_axi_sweep`-only functions, omit `testcases` so the Python
        decorators partition normal vs. sweep tests automatically, or set
        `axi_sweep_testcases` explicitly when `testcases` is required.
      verilator_model: Optional target label for the Verilator simulation model.
        If omitted, the macro uses the default model for `hdl_toplevel`.
      vcs_model: Optional target label for the VCS simulation model.
        If omitted, the macro uses the default model for `hdl_toplevel`.
      **kwargs: Additional attributes forwarded to underlying test rules,
        including `shard_count` (clamped to the backend's filtered `testcases`
        count and forwarded to `verilator`, `vcs`, and `uvm`, while skipped for
        `npusim` and `nexus_fpga`).
    """
    if axi_sweep not in _AXI_SWEEP_MODES:
        fail("axi_sweep must be one of {}, got '{}'".format(_AXI_SWEEP_MODES, axi_sweep))
    if axi_sweep_shard_count != None:
        if axi_sweep == "none":
            fail("axi_sweep_shard_count requires axi_sweep='both' or 'only'")
        if type(axi_sweep_shard_count) != "int" or axi_sweep_shard_count < 1:
            fail("axi_sweep_shard_count must be a positive int, got {}".format(axi_sweep_shard_count))
    if axi_sweep_size != None and axi_sweep == "none":
        fail("axi_sweep_size requires axi_sweep='both' or 'only'")
    if axi_sweep_testcases != None and axi_sweep == "none":
        fail("axi_sweep_testcases requires axi_sweep='both' or 'only'")

    if targets == None:
        if axi_sweep == "only":
            targets = list(_AXI_SWEEP_ALLOWED_TARGETS)
        elif highmem:
            targets = ["npusim", "verilator", "vcs", "nexus_fpga"]
        else:
            targets = ["npusim", "verilator", "vcs", "uvm", "nexus_fpga"]

    if axi_sweep == "only":
        invalid_targets = [t for t in targets if t not in _AXI_SWEEP_ALLOWED_TARGETS]
        if invalid_targets:
            fail("axi_sweep='only' only supports targets in {}, got {}".format(
                _AXI_SWEEP_ALLOWED_TARGETS,
                targets,
            ))
    if axi_sweep in ("both", "only") and ("verilator" not in targets and "vcs" not in targets):
        fail("axi_sweep='{}' requires 'verilator' and/or 'vcs' in targets, got {}".format(
            axi_sweep,
            targets,
        ))

    resolved_toplevel = _HIGHMEM_TOPLEVELS.get(hdl_toplevel, hdl_toplevel) if highmem else hdl_toplevel
    if resolved_toplevel in _TOPLEVEL_MODELS:
        default_verilator_model, default_vcs_model = _TOPLEVEL_MODELS[resolved_toplevel]
    else:
        default_verilator_model, default_vcs_model = None, None

    verilator_model = verilator_model or default_verilator_model
    vcs_model = vcs_model or default_vcs_model

    if "verilator" in targets and not verilator_model:
        fail("Unsupported hdl_toplevel '{}' for coralflow_test (no verilator_model provided). Supported: {}".format(
            resolved_toplevel,
            sorted(_TOPLEVEL_MODELS.keys()),
        ))
    if "vcs" in targets and not vcs_model:
        fail("Unsupported hdl_toplevel '{}' for coralflow_test (no vcs_model provided). Supported: {}".format(
            resolved_toplevel,
            sorted(_TOPLEVEL_MODELS.keys()),
        ))

    common_data = _unique(list(data) + ([elf] if elf else []))
    base_deps = _unique(list(deps) + [
        "//coralnpu_test_utils/coralflow",
    ])
    is_highmem_map = highmem or resolved_toplevel in _HIGHMEM_TOPLEVELS.values() + [
        "RvvCoreMini_ITCM512KB_DTCM512KBAxi",
    ]
    highmem_env = "1" if is_highmem_map else "0"
    main_src = main if main else (srcs[0] if len(srcs) == 1 else None)
    test_module_names = [s if s.endswith(".py") else s + ".py" for s in srcs]
    rtl_deps = _unique(base_deps + [
        "//coralnpu_test_utils/sim_backends:verilator_test_fixture",
    ])

    emit_normal = axi_sweep != "only"
    emit_sweep = axi_sweep in ("both", "only")
    user_env_list = ["{}={}".format(k, v) for k, v in sorted(env.items())]

    if emit_normal and "npusim" in targets:
        _emit_py_test_target(
            name = name,
            backend = "npusim",
            srcs = srcs,
            main_src = main_src,
            data = common_data,
            deps = base_deps,
            fixture_dep = "//coralnpu_test_utils/sim_backends:mpact_npusim_test_fixture",
            testcases = _filter_testcases(testcases, "npusim", exclude_testcases),
            excluded_testcases = exclude_testcases.get("npusim", []),
            size = "small",
            highmem_env = highmem_env,
            base_tags = ["npusim", "fast"],
            tags = [t for t in tags if not t.startswith("cpu:")],
            kwargs = kwargs,
            extra_env = dict(env),
            elf = elf,
        )

    if emit_normal and "nexus_fpga" in targets:
        _emit_fpga_target(
            name = name,
            srcs = srcs,
            main_src = main_src,
            data = common_data,
            deps = base_deps,
            testcases = _filter_testcases(testcases, "nexus_fpga", exclude_testcases),
            excluded_testcases = exclude_testcases.get("nexus_fpga", []),
            size = size,
            tags = tags,
            kwargs = kwargs,
            extra_env = env,
            elf = elf,
        )

    is_noitcm = resolved_toplevel in _NOITCM_TOPLEVELS
    has_rtl_target = "verilator" in targets or "vcs" in targets
    if is_noitcm and has_rtl_target:
        noitcm_target_name = name + "_noitcm_data"
        noitcm_data(
            name = noitcm_target_name,
            deps = common_data,
        )
        rtl_common_data = [":" + noitcm_target_name]
        noitcm_excl = exclude_testcases.get("noitcm", [])
        rtl_extra_tags = ["noitcm"]
    else:
        rtl_common_data = common_data
        noitcm_excl = []
        rtl_extra_tags = []

    toplevel_tag = "hdl_toplevel:" + resolved_toplevel
    ver_excl = _unique(exclude_testcases.get("verilator", []) + noitcm_excl)
    vcs_excl = _unique(exclude_testcases.get("vcs", []) + noitcm_excl)

    if emit_normal and "verilator" in targets:
        _emit_rtl_target(
            name = name,
            sim = "verilator",
            rule_fn = verilator_cocotb_test,
            model = verilator_model,
            hdl_toplevel = resolved_toplevel,
            test_modules = test_module_names,
            testcases = _filter_testcases_by_list(testcases, ver_excl),
            excluded_testcases = ver_excl,
            size = size,
            deps = rtl_deps,
            data = rtl_common_data,
            base_test_args = list(test_args),
            test_tags = _unique(["verilator", "rtl", toplevel_tag] + rtl_extra_tags + tags),
            extra_env = [
                "CORALFLOW_TARGET=verilator",
                "CORALFLOW_HIGHMEM=" + highmem_env,
            ] + user_env_list,
            kwargs = kwargs,
            elf = elf,
        )

    if emit_normal and "vcs" in targets:
        _emit_rtl_target(
            name = name,
            sim = "vcs",
            rule_fn = vcs_cocotb_test,
            model = vcs_model,
            hdl_toplevel = resolved_toplevel,
            test_modules = test_module_names,
            testcases = _filter_testcases_by_list(testcases, vcs_excl),
            excluded_testcases = vcs_excl,
            size = size,
            deps = rtl_deps,
            data = _unique(rtl_common_data + [
                "//tests/cocotb:coverage_exclude.cfg",
                "//tests/cocotb:xprop.cfg",
            ]),
            base_test_args = VCS_TEST_ARGS + list(test_args),
            test_tags = _unique(["vcs", "rtl", "vcs_cocotb_single_test", toplevel_tag] + rtl_extra_tags + tags),
            extra_env = [
                "CORALFLOW_TARGET=vcs",
                "CORALFLOW_HIGHMEM=" + highmem_env,
            ] + user_env_list,
            kwargs = kwargs,
            elf = elf,
        )

    if emit_normal and "uvm" in targets:
        uvm_testcases = None if uvm_batch else _filter_testcases(testcases, "uvm", exclude_testcases)
        uvm_extra_env = dict(env)
        uvm_extra_env["CORALFLOW_DECLARED_TOPLEVEL"] = resolved_toplevel
        if uvm_batch:
            uvm_extra_env.update({
                "CORALFLOW_UVM_BATCH": "1",
                "CORALFLOW_DATA_ELFS": " ".join([
                    "$(rlocationpaths {})".format(d)
                    for d in common_data
                ]),
            })
        if resolved_toplevel == "VmeCoreMiniAxi":
            uvm_sim_dep = select({
                "//tests/uvm:use_vcs_uvm": ["//tests/uvm:uvm_sim_vcs_vme"],
                "//conditions:default": ["//tests/uvm:uvm_sim_verilator_vme"],
            })
        else:
            uvm_sim_dep = select({
                "//tests/uvm:use_vcs_uvm": ["//tests/uvm:uvm_sim_vcs_dut"],
                "//conditions:default": ["//tests/uvm:uvm_sim_verilator_dut"],
            })
        uvm_size = _effective_size(size, uvm_testcases)
        uvm_base_tags = ["uvm", "rtl", toplevel_tag]
        if not any([t.startswith("cpu:") for t in tags]):
            uvm_cpus = ACTION_JOBS if uvm_batch else min(NUM_CPUS, 2)
            uvm_base_tags.append("cpu:{}".format(uvm_cpus))
        _emit_py_test_target(
            name = name,
            backend = "uvm",
            srcs = srcs,
            main_src = main_src,
            data = _unique(common_data) + uvm_sim_dep,
            deps = base_deps,
            fixture_dep = "//coralnpu_test_utils/sim_backends:uvm_test_fixture",
            testcases = uvm_testcases,
            excluded_testcases = exclude_testcases.get("uvm", []),
            size = uvm_size,
            highmem_env = highmem_env,
            base_tags = uvm_base_tags,
            tags = tags,
            kwargs = kwargs,
            elf = elf,
            extra_env = uvm_extra_env,
        )

    if emit_sweep:
        sweep_kwargs = dict(kwargs)
        if axi_sweep_shard_count != None:
            sweep_kwargs["shard_count"] = axi_sweep_shard_count
        sweep_name = name + "_axi_sweep"
        sweep_size = axi_sweep_size if axi_sweep_size != None else size
        sweep_tcs = axi_sweep_testcases if axi_sweep_testcases != None else testcases

        if "verilator" in targets:
            _emit_rtl_target(
                name = sweep_name,
                sim = "verilator",
                rule_fn = verilator_cocotb_test,
                model = verilator_model,
                hdl_toplevel = resolved_toplevel,
                test_modules = test_module_names,
                testcases = _filter_testcases_by_list(sweep_tcs, ver_excl),
                excluded_testcases = ver_excl,
                size = sweep_size,
                deps = rtl_deps,
                data = rtl_common_data,
                base_test_args = list(test_args),
                test_tags = _unique(["verilator", "rtl", toplevel_tag, "axi_sweep"] + rtl_extra_tags + tags),
                extra_env = [
                    "CORALFLOW_TARGET=verilator",
                    "CORALFLOW_HIGHMEM=" + highmem_env,
                    "CORALFLOW_AXI_SWEEP=1",
                ] + user_env_list,
                kwargs = sweep_kwargs,
                elf = elf,
                clamp_shards = False,
            )

        if "vcs" in targets:
            _emit_rtl_target(
                name = sweep_name,
                sim = "vcs",
                rule_fn = vcs_cocotb_test,
                model = vcs_model,
                hdl_toplevel = resolved_toplevel,
                test_modules = test_module_names,
                testcases = _filter_testcases_by_list(sweep_tcs, vcs_excl),
                excluded_testcases = vcs_excl,
                size = sweep_size,
                deps = rtl_deps,
                data = _unique(rtl_common_data + [
                    "//tests/cocotb:coverage_exclude.cfg",
                    "//tests/cocotb:xprop.cfg",
                ]),
                base_test_args = VCS_TEST_ARGS + list(test_args),
                test_tags = _unique(["vcs", "rtl", toplevel_tag, "axi_sweep"] + rtl_extra_tags + tags),
                extra_env = [
                    "CORALFLOW_TARGET=vcs",
                    "CORALFLOW_HIGHMEM=" + highmem_env,
                    "CORALFLOW_AXI_SWEEP=1",
                ] + user_env_list,
                kwargs = sweep_kwargs,
                elf = elf,
                clamp_shards = False,
            )
