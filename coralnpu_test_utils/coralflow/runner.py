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
"""Test runner decorator and async event loop bridge for CoralFlow."""

from __future__ import annotations

from collections.abc import Sequence
import argparse
import asyncio
import functools
import importlib
import logging
import os
import sys
import time
from typing import Any, Callable, Coroutine

from coralnpu_test_utils.coralflow.axi_profiles import (
    AXI_BUS_PARAM_KEYS,
    AxiProfile,
    AxiProfileLike,
    AxiProfileSetLike,
    resolve_axi_profiles,
)
from coralnpu_test_utils.coralflow.telemetry import (
    _format_display_path,
    is_telemetry_enabled,
    record_test_telemetry,
    telemetry_cli_scope,
)

_ASYNC_FIXTURE_METHODS = {
    "check_memory_accessible",
    "load_elf_and_lookup_symbols",
    "read",
    "read_word",
    "reset_hardware",
    "run_to_fault",
    "run_to_halt",
    "soft_reset",
    "write",
    "write_ptr",
    "write_word",
}


class _AsyncFixtureWrapper:
    """Transparent wrapper allowing synchronous fixture methods to be awaited."""

    def __init__(self, fixture: Any):
        self._fixture = fixture

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._fixture, name)
        if name in _ASYNC_FIXTURE_METHODS and callable(attr):
            if asyncio.iscoroutinefunction(attr):
                return attr

            async def _async_call(*args: Any, **kwargs: Any) -> Any:
                return attr(*args, **kwargs)

            return _async_call
        return attr


def is_cocotb_simulation() -> bool:
    """Returns True if executing inside a Cocotb discrete-event simulation environment."""
    target = os.environ.get("CORALFLOW_TARGET", "").lower().strip()
    if target in ("npusim", "uvm", "nexus_fpga"):
        return False
    if target in ("verilator", "vcs", "rtl"):
        return True
    return "COCOTB_SIM" in os.environ or "cocotb" in sys.modules


def is_axi_sweep_mode() -> bool:
    """Returns True when executing an opt-in AXI bus sweep target."""
    return os.environ.get("CORALFLOW_AXI_SWEEP", "").strip() in (
        "1",
        "true",
        "True",
    )


def get_target_environment() -> str:
    """Determines current execution target from environment or defaults."""
    if "CORALFLOW_TARGET" in os.environ:
        return os.environ["CORALFLOW_TARGET"].lower().strip()
    return "verilator" if is_cocotb_simulation() else "npusim"


def _parse_fpga_cli_args(argv: list[str] | None = None) -> dict[str, Any]:
    """Parses optional FPGA CLI flags (--usb-serial, --highmem, --lowmem, --verify)."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--usb-serial", "--usb_serial", dest="usb_serial", default=None
    )
    mem_group = parser.add_mutually_exclusive_group()
    mem_group.add_argument("--highmem", action="store_true", default=None)
    mem_group.add_argument("--lowmem", action="store_true", default=None)
    parser.add_argument("--verify", action="store_true", default=None)
    ns, _ = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    cli_kwargs: dict[str, Any] = {}
    if ns.usb_serial:
        cli_kwargs["usb_serial"] = ns.usb_serial
    if ns.highmem:
        cli_kwargs["highmem"] = True
    elif ns.lowmem:
        cli_kwargs["highmem"] = False
    if ns.verify:
        cli_kwargs["verify"] = True
    return cli_kwargs


async def _create_fixture(target: str, **kwargs: Any) -> Any:
    """Dynamically instantiates and initializes the fixture for the requested target.

    Dynamic imports ensure CoralFlow does not statically depend on EDA simulators
    or physical hardware libraries.
    """
    normalized_target = target.lower().strip()
    if normalized_target == "nexus_fpga":
        for k, v in _parse_fpga_cli_args().items():
            kwargs.setdefault(k, v)

    if "highmem" not in kwargs:
        if "CORALFLOW_HIGHMEM" in os.environ:
            if normalized_target in (
                    "npusim",
                    "verilator",
                    "vcs",
                    "rtl",
                    "nexus_fpga",
            ):
                kwargs["highmem"] = os.environ["CORALFLOW_HIGHMEM"].strip(
                ) in (
                    "1",
                    "true",
                    "True",
                )
        elif normalized_target == "nexus_fpga":
            kwargs["highmem"] = True

    if normalized_target == "npusim":
        mod = importlib.import_module(
            "coralnpu_test_utils.sim_backends.mpact_npusim_test_fixture"
        )
        return await mod.MpactNpuSimTestFixture.Create(**kwargs)

    elif normalized_target in ("verilator", "vcs", "rtl"):
        mod = importlib.import_module(
            "coralnpu_test_utils.sim_backends.verilator_test_fixture"
        )
        return await mod.VerilatorTestFixture.Create(**kwargs)

    elif normalized_target == "uvm":
        mod = importlib.import_module(
            "coralnpu_test_utils.sim_backends.uvm_test_fixture"
        )
        return await mod.UvmTestFixture.Create(**kwargs)

    elif normalized_target == "nexus_fpga":
        mod = importlib.import_module(
            "coralnpu_test_utils.sim_backends.fpga_test_fixture"
        )
        if "usb_serial" not in kwargs:
            kwargs["usb_serial"] = (
                os.environ.get("CORALNPU_FPGA_SERIAL")
                or os.environ.get("FPGA_USB_SERIAL", "")
            )
        inst = mod.FpgaTestFixture.create(**kwargs)
        return _AsyncFixtureWrapper(inst)

    else:
        raise ValueError(
            f"Unknown target environment: '{target}'. "
            "Supported targets are: 'npusim', 'verilator', 'uvm', 'nexus_fpga'."
        )


_TARGET_METADATA = {
    "npusim": "Behavioral ISS",
    "verilator": "Discrete-Event RTL Sim",
    "vcs": "Discrete-Event RTL Sim",
    "rtl": "Discrete-Event RTL Sim",
    "uvm": "Spike Lock-Step RTL",
    "nexus_fpga": "Physical FPGA Silicon",
}

_BACKEND_SUFFIXES = (
    "_nexus_fpga",
    "_verilator",
    "_npusim",
    "_vcs",
    "_uvm",
    "_rtl",
)
_UNSET: Any = object()


def _resolve_test_name(test_func: Callable[..., Any]) -> str:
    """Returns a clean module.function name for the test coroutine."""
    qualname = getattr(test_func, "__qualname__", test_func.__name__)
    func_name = test_func.__name__ if "<locals>" in qualname else qualname
    mod = getattr(test_func, "__module__", "")
    if mod and mod not in ("__main__", "coralnpu_test_utils.coralflow.runner"):
        return f"{mod}.{func_name}"
    if sys.argv and sys.argv[0]:
        script = os.path.splitext(os.path.basename(sys.argv[0]))[0]
        if script:
            return f"{script}.{func_name}"
    return func_name


def _suite_from_test_target() -> str | None:
    """Extracts the base suite name from Bazel's TEST_TARGET env var."""
    test_target = os.environ.get("TEST_TARGET", "").strip()
    if not test_target:
        return None
    target_name = test_target.rsplit(":", 1)[-1].strip()
    if not target_name:
        return None
    for suffix in _BACKEND_SUFFIXES:
        if target_name.endswith(suffix) and len(target_name) > len(suffix):
            return target_name[:-len(suffix)]
    return target_name


def _split_suite_and_test(full_test_name: str) -> tuple[str, str]:
    """Splits 'suite.test_func' into (suite, test_func), preferring target metadata."""
    short_name = (
        full_test_name.rsplit(".", 1)[1]
        if "." in full_test_name else full_test_name
    )

    env_suite = os.environ.get("CORALFLOW_SUITE", "").strip()
    if env_suite:
        return env_suite, short_name

    target_suite = _suite_from_test_target()
    if target_suite:
        return target_suite, short_name

    if "." in full_test_name:
        raw_suite = full_test_name.rsplit(".", 1)[0]
        parts = [p for p in raw_suite.split(".") if p and p != "<locals>"]
        if parts:
            return ".".join(parts), short_name

    if sys.argv and sys.argv[0]:
        script = os.path.splitext(os.path.basename(sys.argv[0]))[0]
        if script:
            return script, short_name
    return "coralflow", short_name


def _classify_outcome(error_obj: BaseException | None) -> tuple[str, bool]:
    """Classifies a test outcome as (status, is_passed)."""
    if error_obj is None:
        return "PASSED", True
    exc_type = type(error_obj)
    exc_name = exc_type.__name__
    exc_mod = getattr(exc_type, "__module__", "")
    if exc_name == "TestSuccess" and exc_mod.startswith("cocotb"):
        return "PASSED", True
    if (exc_name == "Skipped" and exc_mod.startswith("_pytest")) or (
            exc_name == "SkipTest" and exc_mod.startswith("unittest")):
        return "SKIPPED", False
    return "FAILED", False


def _format_axi_config(axi_cfg: dict[str, int | None] | None) -> str | None:
    """Formats non-default AXI bus parameters for the execution banner."""
    if not axi_cfg:
        return None
    parts = []
    read_delay = axi_cfg.get("read_delay_cycles", 0)
    write_delay = axi_cfg.get("write_delay_cycles", 0)
    max_tx = axi_cfg.get("max_tx")
    ext_width = axi_cfg.get("ext_bus_width_bits")
    if read_delay:
        parts.append(f"read_delay={read_delay}")
    if write_delay:
        parts.append(f"write_delay={write_delay}")
    if max_tx is not None:
        parts.append(f"max_tx={max_tx}")
    if ext_width is not None:
        parts.append(f"ext_bus_width={ext_width}b")
    return ", ".join(parts) if parts else None


def _format_and_print_banner(
    test_name: str,
    target: str,
    passed: bool,
    duration_sec: float,
    fixture: Any = None,
    error: BaseException | None = None,
    dut: Any = None,
    telemetry_path: str | None = None,
    cycles: int | None = _UNSET,
    status: str | None = None,
    axi_config: dict[str, int | None] | None = _UNSET,
) -> None:
    """Prints a standardized universal CoralFlow execution banner to stdout and logs."""
    normalized_target = target.lower().strip()
    backend_desc = _TARGET_METADATA.get(normalized_target, "Target Backend")

    if cycles is _UNSET:
        cycles = None
        if passed and fixture and hasattr(fixture, "get_cycle_count"):
            try:
                cycles = fixture.get_cycle_count()
            except Exception:
                pass

    if axi_config is _UNSET:
        axi_config = None
        if fixture and hasattr(fixture, "get_axi_config"):
            try:
                axi_config = fixture.get_axi_config()
            except Exception:
                pass

    axi_str = _format_axi_config(axi_config)

    status_str = status or ("PASSED" if passed else "FAILED")
    banner_lines = [
        "=" * 88,
        f"[CORALFLOW] TEST {status_str}: {test_name}",
        "-" * 88,
        f"  Target Backend   : {normalized_target} ({backend_desc})",
        f"  Status           : {status_str}",
        f"  Wall Time        : {duration_sec:.2f}s",
    ]
    if cycles is not None:
        banner_lines.append(f"  Core Cycles      : {cycles:,} cycles")
    if axi_str is not None:
        banner_lines.append(f"  AXI Bus Config   : {axi_str}")
    if telemetry_path:
        banner_lines.append(
            f"  Telemetry File   : {_format_display_path(telemetry_path)}"
        )

    if error is not None and status_str == "FAILED":
        err_cls = error.__class__.__name__
        first_line = str(error).strip().splitlines()[0] if str(error).strip(
        ) else "Test failed"
        banner_lines.append(f"  Failure Reason   : {err_cls}: {first_line}")

    banner_lines.append("=" * 88)
    banner = "\n" + "\n".join(banner_lines) + "\n"

    if dut is not None and hasattr(dut, "_log") and hasattr(dut._log, "info"):
        try:
            dut._log.info(banner)
            return
        except Exception:
            pass
    print(banner, flush=True)


async def _close_fixture(fixture: Any) -> None:
    """Safely closes a fixture after test execution."""
    if fixture is not None and hasattr(fixture, "close") and callable(
            fixture.close):
        res = fixture.close()
        if asyncio.iscoroutine(res):
            await res


async def _execute_test_with_telemetry(
    test_func: Callable[..., Coroutine[Any, Any, None]],
    fixture: Any,
    test_name: str,
    target: str,
    dut: Any = None,
) -> None:
    """Executes a test coroutine on fixture and records telemetry if enabled."""
    start_time = time.perf_counter()
    error_obj: BaseException | None = None
    try:
        try:
            await test_func(fixture)
        except BaseException as e:
            error_obj = e
            raise
        finally:
            duration = time.perf_counter() - start_time
            status_str, passed = _classify_outcome(error_obj)
            cycles: int | None = None
            if passed and fixture and hasattr(fixture, "get_cycle_count"):
                try:
                    cycles = fixture.get_cycle_count()
                except Exception:
                    cycles = None

            axi_config: dict[str, int | None] | None = None
            if fixture and hasattr(fixture, "get_axi_config"):
                try:
                    axi_config = fixture.get_axi_config()
                except Exception:
                    axi_config = None

            telemetry_path: str | None = None
            try:
                if is_telemetry_enabled():
                    suite, short_name = _split_suite_and_test(test_name)
                    board_id = getattr(fixture, "usb_serial", None) or None
                    err_summary = None
                    if error_obj is not None and status_str == "FAILED":
                        err_cls = error_obj.__class__.__name__
                        first_line = (
                            str(error_obj).strip().splitlines()[0]
                            if str(error_obj).strip() else "Test failed"
                        )
                        err_summary = f"{err_cls}: {first_line}"
                    telemetry_path = record_test_telemetry(
                        suite=suite,
                        test_name=short_name,
                        target=target,
                        status=status_str,
                        cycles=cycles,
                        wall_time_sec=duration,
                        board_id=board_id,
                        error=err_summary,
                        axi_config=axi_config,
                    )
            except Exception as tel_err:
                logging.warning("Failed to record test telemetry: %s", tel_err)

            _format_and_print_banner(
                test_name=test_name,
                target=target,
                passed=passed,
                duration_sec=duration,
                fixture=fixture,
                error=error_obj,
                dut=dut,
                telemetry_path=telemetry_path,
                cycles=cycles,
                status=status_str,
                axi_config=axi_config,
            )
    finally:
        await _close_fixture(fixture)


_REGISTERED_TESTS: dict[str, Callable[..., None]] = {}
_COCOTB_TEST_COUNTS: dict[str, int] = {}


def _resolve_shard_config() -> tuple[int, int]:
    """Resolves Bazel test sharding (shard_index, total_shards) and touches status file."""
    status_file = os.environ.get("TEST_SHARD_STATUS_FILE", "").strip()
    if status_file:
        parent = os.path.dirname(status_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(status_file, "a", encoding="utf-8"):
            pass

    total_str = os.environ.get("TEST_TOTAL_SHARDS", "").strip()
    index_str = os.environ.get("TEST_SHARD_INDEX", "").strip()
    if total_str and index_str:
        total_shards = int(total_str)
        shard_index = int(index_str)
        if total_shards > 1:
            if not (0 <= shard_index < total_shards):
                raise ValueError(
                    f"Invalid Bazel shard configuration: TEST_SHARD_INDEX={shard_index}, "
                    f"TEST_TOTAL_SHARDS={total_shards}"
                )
            return shard_index, total_shards
    return 0, 1


def _reject_direct_axi_kwargs(kwargs: dict[str, Any], context: str) -> None:
    """Raises ValueError if direct AXI timing kwargs are mixed with a sweep."""
    bad_keys = sorted(k for k in kwargs if k in AXI_BUS_PARAM_KEYS)
    if bad_keys:
        raise ValueError(
            f"Direct AXI bus parameters {bad_keys} are not allowed with "
            f"@coralflow_axi_sweep ({context}); configure AXI parameters "
            "via AxiProfile / AxiBusProfile / AxiProfileSet instead."
        )


def _should_skip_cocotb_test(
    candidate_names: tuple[str, ...],
    mod_key: str,
) -> bool:
    """Evaluates testcase filters and Bazel sharding for a Cocotb test."""
    shard_index, total_shards = _resolve_shard_config()
    tc_filter = os.environ.get("CORALFLOW_TESTCASE", "").strip()
    allowed = {t.strip() for t in tc_filter.split(",") if t.strip()}
    excl_filter = os.environ.get("CORALFLOW_EXCLUDE_TESTCASE", "").strip()
    excluded = {t.strip() for t in excl_filter.split(",") if t.strip()}

    if (allowed and not any(n in allowed for n in candidate_names)) or any(
            n in excluded for n in candidate_names):
        return True

    test_index = _COCOTB_TEST_COUNTS.get(mod_key, 0)
    _COCOTB_TEST_COUNTS[mod_key] = test_index + 1
    return total_shards > 1 and (test_index % total_shards) != shard_index


def coralflow_test(*args: Any, **fixture_kwargs: Any) -> Any:
    """Decorator enabling an asynchronous test coroutine to run across backends.

    Can be used as ``@coralflow_test`` or ``@coralflow_test(highmem=True)``.
    Can be stacked with ``@coralflow_axi_sweep`` in either order so a test runs
    once in normal targets (all backends) and sweeps AXI profiles in opt-in
    sweep targets (RTL backends). In sweep mode (``CORALFLOW_AXI_SWEEP=1``),
    normal-only tests are skipped and ``fixture_kwargs`` from stacked
    ``@coralflow_test`` decorators are inherited by ``@coralflow_axi_sweep``.
    """

    def decorator(test_func: Callable[..., Coroutine[Any, Any, None]]) -> Any:
        raw_func = getattr(test_func, "_coralflow_raw_func", test_func)
        has_sweep = bool(
            getattr(test_func, "_coralflow_axi_sweep_marker", False)
        )
        if has_sweep:
            _reject_direct_axi_kwargs(
                fixture_kwargs, "stacked @coralflow_test"
            )

        if is_axi_sweep_mode():
            if not is_cocotb_simulation():
                raise RuntimeError(
                    "CORALFLOW_AXI_SWEEP is only supported on RTL simulation "
                    "targets (verilator/vcs)."
                )
            shared_kwargs = getattr(
                test_func, "_coralflow_sweep_shared_kwargs", None
            )
            if shared_kwargs is not None:
                for k, v in fixture_kwargs.items():
                    shared_kwargs.setdefault(k, v)
            setattr(raw_func, "_coralflow_raw_func", raw_func)
            setattr(
                raw_func, "_coralflow_fixture_kwargs", dict(fixture_kwargs)
            )
            return test_func

        test_name = _resolve_test_name(raw_func)

        if is_cocotb_simulation():
            import cocotb  # Lazy import only inside simulation

            mod_key = getattr(raw_func, "__module__", "") or "__main__"
            skip_test = _should_skip_cocotb_test((raw_func.__name__, ),
                                                 mod_key)

            @cocotb.test(skip=skip_test)
            @functools.wraps(raw_func)
            async def cocotb_wrapper(dut: Any) -> None:
                target = os.environ.get("CORALFLOW_TARGET",
                                        "verilator").lower().strip()
                fixture = await _create_fixture(
                    target, dut=dut, **fixture_kwargs
                )
                await _execute_test_with_telemetry(
                    test_func=raw_func,
                    fixture=fixture,
                    test_name=test_name,
                    target=target,
                    dut=dut,
                )

            setattr(cocotb_wrapper, "_coralflow_raw_func", raw_func)
            setattr(
                cocotb_wrapper,
                "_coralflow_fixture_kwargs",
                dict(fixture_kwargs),
            )
            return cocotb_wrapper

        else:

            @functools.wraps(raw_func)
            def standalone_wrapper(**call_kwargs: Any) -> None:
                merged_kwargs = {**fixture_kwargs, **call_kwargs}
                target = get_target_environment()

                async def _run() -> None:
                    fixture = await _create_fixture(target, **merged_kwargs)
                    await _execute_test_with_telemetry(
                        test_func=raw_func,
                        fixture=fixture,
                        test_name=test_name,
                        target=target,
                    )

                asyncio.run(_run())

            setattr(standalone_wrapper, "_coralflow_raw_func", raw_func)
            setattr(
                standalone_wrapper,
                "_coralflow_fixture_kwargs",
                dict(fixture_kwargs),
            )
            _REGISTERED_TESTS[raw_func.__name__] = standalone_wrapper
            return standalone_wrapper

    if len(args) == 1 and callable(args[0]):
        return decorator(args[0])
    return decorator


def _format_sweep_test_name(base_test_name: str, expanded_name: str) -> str:
    """Replaces the trailing function segment of a resolved test name."""
    if "." in base_test_name:
        prefix = base_test_name.rsplit(".", 1)[0]
        return f"{prefix}.{expanded_name}"
    return expanded_name


def coralflow_axi_sweep(
    *args: Any,
    profile_sets: Sequence[AxiProfileSetLike] | None = None,
    profiles: Sequence[AxiProfileLike] | None = None,
    **fixture_kwargs: Any,
) -> Any:
    """Decorator registering per-profile RTL AXI bus sweep tests in Python.

    Usage patterns:
      - Normal-only test: decorate with ``@coralflow_test`` only.
      - Sweep-only test (e.g., full-model benchmark): decorate with
        ``@coralflow_axi_sweep`` only (not registered in normal targets).
      - Normal + sweep test (e.g., op-level benchmark): stack
        ``@coralflow_test`` and ``@coralflow_axi_sweep`` in either order.

    Fixture kwargs (such as ``highmem=True``, ``ext_mem_base_addr=...``,
    ``ext_mem_size=...``, ``csr_base_addr=...``):
      - For sweep-only tests, pass them directly to ``@coralflow_axi_sweep``.
      - When stacked with ``@coralflow_test(...)`` (in either order),
        ``@coralflow_axi_sweep`` automatically inherits ``@coralflow_test``'s
        fixture kwargs so they do not need to be repeated; explicit kwargs on
        ``@coralflow_axi_sweep`` override inherited ones.
      - Direct AXI bus timing kwargs (``read_delay_cycles``,
        ``write_delay_cycles``, ``max_tx``, ``ext_bus_width_bits``) are
        explicitly rejected on both ``@coralflow_axi_sweep`` and any stacked
        ``@coralflow_test`` so AXI timing comes solely from sweep profiles.

    Profile selection:
      - Omit both ``profile_sets`` and ``profiles`` to use
        ``DEFAULT_AXI_PROFILES``.
      - Pass zero-to-many ``profile_sets`` (e.g., ``[AxiProfileSet.CLK_800MHZ]``)
        and/or zero-to-many extra ``profiles`` (``AxiBusProfile`` or custom
        ``AxiProfile`` instances). Identical profiles are deduplicated in
        deterministic order; colliding names with different params fail loudly.

    In sweep mode (``CORALFLOW_AXI_SWEEP=1``), each profile is registered as a
    separate ``@cocotb.test`` named ``<func>__<profile.name>`` on the test's
    module so Cocotb isolates tasks between profiles and Bazel ``shard_count``
    distributes profiles in parallel.
    """
    _reject_direct_axi_kwargs(fixture_kwargs, "@coralflow_axi_sweep")
    resolved_profiles = resolve_axi_profiles(
        profile_sets=profile_sets,
        profiles=profiles,
    )

    def decorator(test_func: Callable[..., Coroutine[Any, Any, None]]) -> Any:
        raw_func = getattr(test_func, "_coralflow_raw_func", test_func)
        inherited_kwargs = getattr(
            test_func, "_coralflow_fixture_kwargs", None
        )
        if inherited_kwargs:
            _reject_direct_axi_kwargs(
                inherited_kwargs, "stacked @coralflow_test"
            )

        setattr(test_func, "_coralflow_axi_sweep_marker", True)
        setattr(raw_func, "_coralflow_axi_sweep_marker", True)
        setattr(raw_func, "_coralflow_raw_func", raw_func)

        if not is_axi_sweep_mode():
            return test_func

        if not is_cocotb_simulation():
            raise RuntimeError(
                "CORALFLOW_AXI_SWEEP is only supported on RTL simulation "
                "targets (verilator/vcs)."
            )

        import cocotb  # Lazy import only inside simulation

        shared_kwargs: dict[str, Any] = {}
        if inherited_kwargs:
            shared_kwargs.update(inherited_kwargs)
        shared_kwargs.update(fixture_kwargs)
        setattr(raw_func, "_coralflow_sweep_shared_kwargs", shared_kwargs)

        base_name = raw_func.__name__
        base_test_name = _resolve_test_name(raw_func)
        mod_key = getattr(raw_func, "__module__", "") or "__main__"
        target_mod = sys.modules.get(mod_key)

        registered_wrappers: dict[str, Any] = {}
        for profile in resolved_profiles:
            expanded_name = f"{base_name}__{profile.name}"
            if target_mod is not None and hasattr(target_mod, expanded_name):
                raise ValueError(
                    f"Generated AXI sweep test {expanded_name!r} collides with "
                    f"existing attribute on module {mod_key!r}."
                )

            profile_test_name = _format_sweep_test_name(
                base_test_name, expanded_name
            )
            skip_test = _should_skip_cocotb_test((expanded_name, base_name),
                                                 mod_key)

            def _make_wrapper(
                prof: AxiProfile,
                prof_test_name: str,
                exp_name: str,
            ) -> Any:

                @functools.wraps(raw_func)
                async def sweep_wrapper(dut: Any) -> None:
                    target = os.environ.get("CORALFLOW_TARGET",
                                            "verilator").lower().strip()
                    merged_kwargs = {
                        **shared_kwargs,
                        **prof.to_fixture_kwargs(),
                    }
                    fixture = await _create_fixture(
                        target, dut=dut, **merged_kwargs
                    )
                    await _execute_test_with_telemetry(
                        test_func=raw_func,
                        fixture=fixture,
                        test_name=prof_test_name,
                        target=target,
                        dut=dut,
                    )

                sweep_wrapper.__name__ = exp_name
                sweep_wrapper.__qualname__ = exp_name
                return cocotb.test(skip=skip_test)(sweep_wrapper)

            wrapped = _make_wrapper(profile, profile_test_name, expanded_name)
            registered_wrappers[expanded_name] = wrapped
            if target_mod is not None:
                setattr(target_mod, expanded_name, wrapped)

        setattr(raw_func, "_coralflow_sweep_tests", registered_wrappers)
        return raw_func

    if len(args) == 1 and callable(args[0]):
        return decorator(args[0])
    if args:
        raise TypeError(
            "@coralflow_axi_sweep does not accept positional arguments other "
            "than the decorated test function; use profile_sets= or profiles=."
        )
    return decorator


def _is_batch_elf_path(path: str) -> bool:
    """Returns True if path is a runnable ELF binary in runfiles."""
    name = os.path.basename(path)
    if (name.endswith("_highmem.elf")
            and os.environ.get("CORALFLOW_HIGHMEM") != "1"):
        return False
    if name.endswith(".elf"):
        return True
    if name.startswith("rv32u") and not name.endswith(".dump"):
        return True
    return False


def _discover_uvm_batch_elfs(
    excluded: set[str],
    tc_filter: str,
    shard_index: int,
    total_shards: int,
) -> list[str]:
    """Filters ELF binaries from CORALFLOW_DATA_ELFS for UVM batch execution."""
    raw_paths = os.environ.get("CORALFLOW_DATA_ELFS", "").split()
    elf_paths: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        if not _is_batch_elf_path(raw):
            continue
        basename = os.path.basename(raw)
        stem = os.path.splitext(basename)[0]
        if basename in excluded or stem in excluded:
            continue
        if any(pat.startswith("*") and pat.endswith("*")
               and pat[1:-1] in basename for pat in excluded):
            continue
        if raw not in seen:
            seen.add(raw)
            elf_paths.append(raw)

    elf_paths.sort(key=os.path.basename)

    if tc_filter:
        requested = [t.strip() for t in tc_filter.split(",") if t.strip()]
        filtered: list[str] = []
        for req in requested:
            if req in excluded:
                continue
            exact = [
                p for p in elf_paths if os.path.basename(p) == req
                or os.path.splitext(os.path.basename(p))[0] == req
            ]
            if exact:
                for p in exact:
                    if p not in filtered:
                        filtered.append(p)
            else:
                matches = [p for p in elf_paths if req in os.path.basename(p)]
                if not matches:
                    available = [
                        os.path.splitext(os.path.basename(p))[0]
                        for p in elf_paths
                    ]
                    raise ValueError(
                        f"No UVM batch ELF matches testcase '{req}'. "
                        f"Available: {available}"
                    )
                for p in matches:
                    if p not in filtered:
                        filtered.append(p)
        elf_paths = filtered

    if total_shards > 1:
        elf_paths = elf_paths[shard_index::total_shards]

    return elf_paths


def coralflow_main(argv: list[str] | None = None) -> None:
    """Entrypoint to execute registered @coralflow_test functions in standalone mode.

    Supports filtering a specific testcase via `--testcase <name>`,
    `CORALFLOW_TESTCASE`, `CORALFLOW_EXCLUDE_TESTCASE`, or Bazel's
    `TESTBRIDGE_TEST_ONLY` (`--test_filter`), as well as Bazel test sharding
    (`TEST_TOTAL_SHARDS`, `TEST_SHARD_INDEX`).
    """
    if is_cocotb_simulation():
        return
    if is_axi_sweep_mode():
        raise RuntimeError(
            "CORALFLOW_AXI_SWEEP is only supported on RTL simulation targets "
            "(verilator/vcs)."
        )

    shard_index, total_shards = _resolve_shard_config()

    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--testcase", default=None)
    parser.add_argument("-v", "--verbose", action="store_true", default=False)
    ns, _ = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    verbose = ns.verbose or os.environ.get("CORALFLOW_VERBOSE",
                                           "").strip() in (
                                               "1",
                                               "true",
                                               "True",
                                           )
    if verbose:
        os.environ["CORALFLOW_VERBOSE"] = "1"
        logging.basicConfig(
            level=logging.INFO,
            format="[%(levelname)s] %(message)s",
            stream=sys.stdout,
            force=True,
        )

    excl_filter = os.environ.get("CORALFLOW_EXCLUDE_TESTCASE", "").strip()
    excluded = {t.strip() for t in excl_filter.split(",") if t.strip()}

    tc_filter = (
        ns.testcase or os.environ.get("TESTBRIDGE_TEST_ONLY")
        or os.environ.get("CORALFLOW_TESTCASE") or ""
    ).strip()

    with telemetry_cli_scope(argv):
        if (get_target_environment() == "uvm" and os.environ.get(
                "CORALFLOW_UVM_BATCH", "").strip() in ("1", "true", "True")):
            try:
                elf_paths = _discover_uvm_batch_elfs(
                    excluded=excluded,
                    tc_filter=tc_filter,
                    shard_index=shard_index,
                    total_shards=total_shards,
                )
            except ValueError:
                if not tc_filter or not any(
                        req in name
                        for req in (t.strip()
                                    for t in tc_filter.split(",")
                                    if t.strip())
                        for name in _REGISTERED_TESTS):
                    raise
                elf_paths = None

            if elf_paths is not None:
                if not elf_paths:
                    return

                async def _uvm_batch_coro(fixture: Any) -> None:
                    await fixture.run_batch(elf_paths, timeout_cycles=200000)

                _uvm_batch_coro.__name__ = "uvm_batch_test"
                _uvm_batch_coro.__qualname__ = "uvm_batch_test"
                batch_wrapper = coralflow_test(_uvm_batch_coro)
                batch_wrapper()
                return

        available = {
            name: fn
            for name, fn in _REGISTERED_TESTS.items()
            if name not in excluded
        }

        if not tc_filter:
            selected = list(available.values())
        else:
            requested = [t.strip() for t in tc_filter.split(",") if t.strip()]
            selected = []
            for req in requested:
                if req in excluded:
                    continue
                if req in available:
                    selected.append(available[req])
                else:
                    matches = [
                        fn for name, fn in available.items() if req in name
                    ]
                    if not matches:
                        raise ValueError(
                            f"No registered @coralflow_test matches testcase '{req}'. "
                            f"Available: {list(available)}"
                        )
                    selected.extend(matches)

        if total_shards > 1:
            selected = selected[shard_index::total_shards]

        for wrapper in selected:
            wrapper()
