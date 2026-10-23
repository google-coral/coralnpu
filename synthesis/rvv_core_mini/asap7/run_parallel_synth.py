#!/usr/bin/env python3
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
"""16-partition parallel Yosys synthesis orchestrator for RvvCoreMiniAxi on ASAP7."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import datetime
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

BANNER_LINE = "=" * 72

TARGET_KEYS: tuple[str, ...] = (
    "rvv_backend_mac_unit_0",
    "rvv_backend_mac_unit_1",
    "rvv_backend_falu_unit_0",
    "rvv_backend_falu_unit_1",
    "rvv_backend_alu_unit_0",
    "rvv_backend_alu_unit_1",
    "rvv_backend_div",
    "rvv_backend_pmtrdt",
    "rvv_backend_vrf",
    "rvv_backend_dispatch",
    "rvv_backend_rob",
    "RvvFrontEnd",
    "LsuV3",
    "SCore",
    "rvv_backend",
    "RvvCoreMiniAxi",
)

TARGET_MAP: dict[str, str] = {
    "rvv_backend_mac_unit_0": (
        "rvv_backend_mac_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_mulmac.INST_MAC[0].u_mac"
    ),
    "rvv_backend_mac_unit_1": (
        "rvv_backend_mac_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_mulmac.INST_MAC[1].u_mac"
    ),
    "rvv_backend_falu_unit_0": (
        "rvv_backend_falu_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_falu.uop_unit[0].falu_uop_unit"
    ),
    "rvv_backend_falu_unit_1": (
        "rvv_backend_falu_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_falu.uop_unit[1].falu_uop_unit"
    ),
    "rvv_backend_alu_unit_0": (
        "rvv_backend_alu_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_alu.u_alu_cmp_unit"
    ),
    "rvv_backend_alu_unit_1": (
        "rvv_backend_alu_unit$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_alu.ALU_UNIT[1].u_alu_unit"
    ),
    "rvv_backend_div": (
        "rvv_backend_div$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_div"
    ),
    "rvv_backend_pmtrdt": (
        "rvv_backend_pmtrdt$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_pmtrdt"
    ),
    "rvv_backend_vrf": (
        "rvv_backend_vrf$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_vrf"
    ),
    "rvv_backend_dispatch": (
        "rvv_backend_dispatch$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_dispatch"
    ),
    "rvv_backend_rob": (
        "rvv_backend_rob$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_rob"
    ),
    "RvvFrontEnd":
    ("RvvFrontEnd$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.frontend"),
    "LsuV3":
    "LsuV3$RvvCoreMiniAxi.core.score.lsu",
    "SCore":
    "SCore$RvvCoreMiniAxi.core.score",
    "rvv_backend":
    ("rvv_backend$RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend"),
    "RvvCoreMiniAxi":
    "RvvCoreMiniAxi",
}

NON_ARITH_PARTITIONS: frozenset[str] = frozenset({
    "SCore",
    "RvvFrontEnd",
    "rvv_backend_dispatch",
    "rvv_backend_rob",
    "rvv_backend_pmtrdt",
    "rvv_backend_vrf",
    "rvv_backend",
    "RvvCoreMiniAxi",
})

ALL_MANGLED_NAMES: tuple[str, ...] = tuple(TARGET_MAP[k] for k in TARGET_KEYS)
CHILD_PARTITION_KEYS: tuple[str, ...] = tuple(
    k for k in TARGET_KEYS if k != "RvvCoreMiniAxi"
)


def verify_partition_targets(
    canonical_checkpoint: Path,
    target_map: dict[str, str],
) -> None:
    """Verifies that all partition targets exist in the canonical RTLIL (RTL Intermediate Language) checkpoint."""
    if not canonical_checkpoint.is_file():
        print(
            f"Error: Canonical checkpoint not found at: {canonical_checkpoint}",
            file=sys.stderr,
        )
        sys.exit(1)

    declared_modules: set[str] = set()
    with canonical_checkpoint.open("r", encoding="utf-8",
                                   errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped.startswith("module "):
                parts = stripped.split()
                if len(parts) >= 2:
                    mod_name = parts[1].lstrip("\\")
                    declared_modules.add(mod_name)
                    declared_modules.add(parts[1])

    missing_targets: list[str] = []
    for key, mangled_name in target_map.items():
        clean_name = mangled_name.lstrip("\\")
        if clean_name not in declared_modules and mangled_name not in declared_modules:
            missing_targets.append(f"'{key}': {mangled_name}")

    if missing_targets:
        print(
            f"Error: {len(missing_targets)} partition target(s) missing from {canonical_checkpoint}:\n"
            + "\n".join(f"  - {t}" for t in missing_targets),
            file=sys.stderr,
        )
        sys.exit(1)


@dataclass(frozen=True)
class SynthConfig:
    """Immutable configuration for 16-partition parallel Yosys synthesis."""

    work_home: Path
    variant: str
    platform: str
    design: str
    results_dir: Path
    log_dir: Path
    reports_dir: Path
    objects_dir: Path
    checkpoint: Path
    scripts_dir: Path
    yosys_exe: str
    max_parallel_jobs: int
    base_env: dict[str, str]


class ParallelSynthArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that prints concise errors to stderr and exits with 1."""

    def error(self, message: str) -> None:
        print(f"Error: {message}", file=sys.stderr)
        self.exit(1)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid positive integer: '{value}'"
        ) from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"value must be > 0, got {parsed}")
    return parsed


_MAKE_VAR_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*)$")

MAKE_SYNTH_QUERY_VARS: tuple[str, ...] = (
    "SYNTH_LIB_FILES",
    "SYNTH_DFF_LIB_FILE",
    "ABC_DRIVER_CELL",
    "ABC_LOAD_IN_FF",
    "ABC_AREA",
    "TIEHI_CELL_AND_PORT",
    "TIELO_CELL_AND_PORT",
    "MIN_BUF_CELL_AND_PORTS",
    "ADDER_MAP_FILE",
    "LATCH_MAP_FILE",
    "CLKGATE_MAP_FILE",
    "DONT_USE_CELLS",
    "SYNTH_ARGS",
    "SYNTH_MEMORY_MAX_BITS",
)

REQUIRED_SYNTH_VARS: tuple[str, ...] = (
    "LIB_FILES",
    "DFF_LIB_FILE",
    "ABC_DRIVER_CELL",
    "ABC_LOAD_IN_FF",
    "ABC_AREA",
    "TIEHI_CELL_AND_PORT",
    "TIELO_CELL_AND_PORT",
    "MIN_BUF_CELL_AND_PORTS",
    "ADDER_MAP_FILE",
    "LATCH_MAP_FILE",
    "CLKGATE_MAP_FILE",
    "DONT_USE_CELLS",
)


def query_make_vars(
    flow_home: Path,
    design_config: Path,
    var_names: Iterable[str],
    extra_args: list[str] | None = None,
) -> dict[str, str]:
    """Queries GNU Make for resolved variable values; raises RuntimeError on failure."""
    var_list = list(var_names)
    cmd = [
        "make",
        "-s",
        "-C",
        str(flow_home),
        f"DESIGN_CONFIG={design_config}",
        *(extra_args or []),
        *(f"print-{var}" for var in var_list),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise RuntimeError(
            f"Failed to execute 'make' in {flow_home}: {exc}"
        ) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or "(no output)"
        raise RuntimeError(
            f"'make' exited with code {proc.returncode} querying {design_config}:\n{detail}"
        )
    expected = set(var_list)
    result: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        match = _MAKE_VAR_LINE_RE.match(line)
        if match and match.group(1) in expected:
            result[match.group(1)] = match.group(2).strip()
    return result


def build_synth_config(
    work_home: Path,
    variant: str,
    max_jobs: int,
) -> SynthConfig:
    """Constructs the ASAP7 synthesis configuration and environment."""
    env = os.environ.copy()
    platform = env.get("PLATFORM") or "asap7"
    design = env.get("DESIGN") or "RvvCoreMiniAxi"

    results_dir = work_home / "results" / platform / design / variant
    log_dir = work_home / "logs" / platform / design / variant
    reports_dir = work_home / "reports" / platform / design / variant
    objects_dir = work_home / "objects" / platform / design / variant
    checkpoint = results_dir / "1_1_yosys_canonicalize.rtlil"

    flow_home = Path(
        env.get("FLOW_HOME") or (
            Path(env["OPENROAD_FLOW_HOME"]) / "flow"
            if env.get("OPENROAD_FLOW_HOME") else "/OpenROAD-flow-scripts/flow"
        )
    )
    scripts_dir = Path(env.get("SCRIPTS_DIR") or (flow_home / "scripts"))
    platform_dir = Path(
        env.get("PLATFORM_DIR") or (flow_home / "platforms" / platform)
    )
    python_exe = env.get("PYTHON_EXE") or "python3"
    yosys_exe = env.get("YOSYS_EXE") or "yosys"
    design_config = Path(
        env.get("DESIGN_CONFIG")
        or (Path(__file__).resolve().parent / "config.mk")
    )

    # Query config.mk via GNU Make if invoked standalone without pre-populated env vars.
    missing = [k for k in REQUIRED_SYNTH_VARS if not env.get(k)]
    if missing:
        try:
            make_vars = query_make_vars(
                flow_home,
                design_config,
                MAKE_SYNTH_QUERY_VARS,
                extra_args=[f"FLOW_VARIANT={variant}"],
            )
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        for k, val in make_vars.items():
            if val and not env.get(k):
                env[k] = val
        if make_vars.get("SYNTH_LIB_FILES") and not env.get("LIB_FILES"):
            env["LIB_FILES"] = make_vars["SYNTH_LIB_FILES"]
        if make_vars.get("SYNTH_DFF_LIB_FILE") and not env.get("DFF_LIB_FILE"):
            env["DFF_LIB_FILE"] = make_vars["SYNTH_DFF_LIB_FILE"]
        missing = [k for k in REQUIRED_SYNTH_VARS if not env.get(k)]

    if missing:
        print(
            f"Error: Missing required configuration variables: {', '.join(missing)}.\n"
            f"Ensure {design_config} and platform configs define them.",
            file=sys.stderr,
        )
        sys.exit(1)

    env.update({
        "VARIANT":
        variant,
        "FLOW_VARIANT":
        variant,
        "FLOW_HOME":
        str(flow_home),
        "SCRIPTS_DIR":
        str(scripts_dir),
        "PLATFORM_DIR":
        str(platform_dir),
        "RESULTS_DIR":
        str(results_dir),
        "LOG_DIR":
        str(log_dir),
        "REPORTS_DIR":
        str(reports_dir),
        "OBJECTS_DIR":
        str(objects_dir),
        "PYTHON_EXE":
        python_exe,
        "YOSYS_EXE":
        yosys_exe,
        "KEEP_VARS":
        "1",
        "SYNTH_GUT":
        env.get("SYNTH_GUT") or "0",
        "SYNTH_MOCK_LARGE_MEMORIES":
        (env.get("SYNTH_MOCK_LARGE_MEMORIES") or "0"),
        "SYNTH_HIERARCHICAL":
        env.get("SYNTH_HIERARCHICAL") or "0",
        "SYNTH_INSBUF":
        env.get("SYNTH_INSBUF") or "0",
        "SYNTH_REPEATABLE_BUILD":
        env.get("SYNTH_REPEATABLE_BUILD") or "1",
        # Arithmetic partitions intentionally default to wrapped/swapped operators
        # even though config.mk sets 0 for canonicalization and PnR.
        "SYNTH_WRAPPED_OPERATORS":
        env.get("SYNTH_WRAPPED_OPERATORS") or "1",
        "SWAP_ARITH_OPERATORS":
        env.get("SWAP_ARITH_OPERATORS") or "1",
    })

    return SynthConfig(
        work_home=work_home,
        variant=variant,
        platform=platform,
        design=design,
        results_dir=results_dir,
        log_dir=log_dir,
        reports_dir=reports_dir,
        objects_dir=objects_dir,
        checkpoint=checkpoint,
        scripts_dir=scripts_dir,
        yosys_exe=yosys_exe,
        max_parallel_jobs=max_jobs,
        base_env=env,
    )


def tail_lines(file_path: Path, n: int = 25, max_bytes: int = 65536) -> str:
    """Returns up to the last n lines from the tail of a text file."""
    if n <= 0:
        return ""
    try:
        with file_path.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            if size == 0:
                return ""
            f.seek(max(0, size - max_bytes), os.SEEK_SET)
            lines = f.read().decode(
                "utf-8", errors="replace"
            ).splitlines(keepends=True)
            if size > max_bytes and len(lines) > 1:
                lines = lines[1:]
            return "".join(lines[-n:])
    except OSError:
        return ""


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copies src to dst atomically via a sibling temporary file."""
    tmp = dst.with_name(
        f".{dst.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    )
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def parse_args(argv: list[str], default_work_home: Path) -> argparse.Namespace:
    """Parses CLI arguments for parallel synthesis."""
    parser = ParallelSynthArgumentParser(
        description=(
            "Run 16-partition parallel Yosys synthesis for RvvCoreMiniAxi on ASAP7."
        )
    )
    parser.add_argument(
        "work_home",
        nargs="?",
        default=os.environ.get("WORK_HOME") or str(default_work_home),
        help=(
            "Working directory for synthesis outputs "
            "(default: $WORK_HOME or <script_dir>/work)."
        ),
    )
    parser.add_argument(
        "variant",
        nargs="?",
        default=(
            os.environ.get("FLOW_VARIANT") or os.environ.get("VARIANT")
            or "base"
        ),
        help="Flow variant name (default: $FLOW_VARIANT, $VARIANT, or base).",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=_positive_int,
        default=os.environ.get("MAX_PARALLEL_JOBS") or "16",
        help=
        "Maximum concurrent Yosys worker processes (overrides MAX_PARALLEL_JOBS).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Main entry point for 16-partition parallel Yosys synthesis."""
    if argv is None:
        argv = sys.argv[1:]

    script_dir = Path(__file__).resolve().parent
    args = parse_args(argv, script_dir / "work")

    work_home = Path(args.work_home or (script_dir / "work"))
    variant = args.variant or "base"
    cfg = build_synth_config(work_home, variant, max_jobs=args.jobs)

    for directory in (
            cfg.results_dir,
            cfg.log_dir,
            cfg.reports_dir,
            cfg.objects_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    print(BANNER_LINE)
    print(
        f" Starting 16-Partition Parallel Synthesis for {cfg.design} on ASAP7"
    )
    print(f" Checkpoint: {cfg.checkpoint}")
    print(f" Number of Workers: {len(TARGET_KEYS)}")
    print(BANNER_LINE, flush=True)

    verify_partition_targets(cfg.checkpoint, TARGET_MAP)

    active_procs: set[subprocess.Popen] = set()
    procs_lock = threading.Lock()
    abort_event = threading.Event()
    print_lock = threading.Lock()

    def _terminate_procs(
        procs: Iterable[subprocess.Popen],
        grace_sec: float = 2.0,
    ) -> None:
        alive = [p for p in procs if p.poll() is None]
        if not alive:
            return
        for proc in alive:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + grace_sec
        still_alive: list[subprocess.Popen] = []
        for proc in alive:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                still_alive.append(proc)
        for proc in still_alive:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        kill_deadline = time.monotonic() + 1.0
        for proc in still_alive:
            try:
                proc.wait(timeout=max(0.0, kill_deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass

    def terminate_all_workers() -> None:
        with procs_lock:
            abort_event.set()
            procs = list(active_procs)
        _terminate_procs(procs)

    def _signal_handler(signum: int, _frame: object) -> None:
        signal.signal(signum, signal.SIG_DFL)
        raise SystemExit(128 + signum)

    prev_sigint = signal.signal(signal.SIGINT, _signal_handler)
    prev_sigterm = signal.signal(signal.SIGTERM, _signal_handler)

    def run_worker(out_name: str) -> int:
        if abort_event.is_set():
            return 1

        mangled_name = TARGET_MAP[out_name]
        existing_netlist = cfg.results_dir / f"1_2_yosys_{out_name}.v"
        if existing_netlist.is_file() and existing_netlist.stat().st_size > 0:
            with print_lock:
                print(
                    f"[REUSE] Partition {out_name} already synthesized -> 1_2_yosys_{out_name}.v",
                    flush=True,
                )
            return 0

        p_wrapped = (
            "0" if out_name in NON_ARITH_PARTITIONS else
            cfg.base_env["SYNTH_WRAPPED_OPERATORS"]
        )
        p_swap = (
            "0" if out_name in NON_ARITH_PARTITIONS else
            cfg.base_env["SWAP_ARITH_OPERATORS"]
        )

        with print_lock:
            print(
                f"[LAUNCH] Spawning partition worker for: {out_name} ({mangled_name}) (SYNTH_WRAPPED_OPERATORS={p_wrapped})",
                flush=True,
            )

        blackbox_list = " ".join(
            m for m in ALL_MANGLED_NAMES if m != mangled_name
        )

        worker_res_dir = cfg.results_dir / "workers" / out_name
        worker_log_dir = cfg.log_dir / "workers" / out_name
        worker_rep_dir = cfg.reports_dir / "workers" / out_name
        worker_obj_dir = cfg.objects_dir / "workers" / out_name
        for directory in (
                worker_res_dir,
                worker_log_dir,
                worker_rep_dir,
                worker_obj_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

        # Clean any stale worker netlist before invoking yosys
        worker_netlist = worker_res_dir / "1_2_yosys.v"
        worker_sdc = worker_res_dir / "1_2_yosys.sdc"
        for stale_file in (worker_netlist, worker_sdc):
            if stale_file.exists():
                try:
                    stale_file.unlink()
                except OSError:
                    pass

        t_start = int(time.time())
        worker_env = cfg.base_env.copy()
        worker_env.update({
            "SYNTH_CHECKPOINT":
            str(cfg.checkpoint),
            "SYNTH_BLACKBOXES":
            blackbox_list,
            "DESIGN_NAME":
            mangled_name,
            "SYNTH_ARGS":
            cfg.base_env.get("SYNTH_ARGS") or "-noshare",
            "SYNTH_MEMORY_MAX_BITS":
            (cfg.base_env.get("SYNTH_MEMORY_MAX_BITS") or "32768"),
            "SYNTH_WRAPPED_OPERATORS":
            p_wrapped,
            "SWAP_ARITH_OPERATORS":
            p_swap,
            "SYNTH_SKIP_KEEP":
            "1",
            "RESULTS_DIR":
            str(worker_res_dir),
            "LOG_DIR":
            str(worker_log_dir),
            "REPORTS_DIR":
            str(worker_rep_dir),
            "OBJECTS_DIR":
            str(worker_obj_dir),
            "KEEP_VARS":
            "1",
        })

        worker_start_time = (
            datetime.datetime.now().astimezone().
            strftime("%a %b %d %H:%M:%S %Z %Y")
        )
        worker_log_file = worker_log_dir / f"1_2_yosys_{out_name}.log"
        try:
            with worker_log_file.open("w", encoding="utf-8") as log_f:
                log_f.write(
                    f"Worker [{out_name}] started at {worker_start_time} (SYNTH_WRAPPED_OPERATORS={p_wrapped})\n"
                )
                log_f.flush()

                with procs_lock:
                    if abort_event.is_set():
                        return 1
                    proc = subprocess.Popen(
                        [
                            cfg.yosys_exe, "-c",
                            str(cfg.scripts_dir / "synth.tcl")
                        ],
                        stdout=log_f,
                        stderr=subprocess.STDOUT,
                        env=worker_env,
                        start_new_session=True,
                    )
                    active_procs.add(proc)
                try:
                    ret = proc.wait()
                finally:
                    with procs_lock:
                        active_procs.discard(proc)
                    _terminate_procs((proc, ))
        except OSError as exc:
            with print_lock:
                print(
                    f"[FATAL] Failed to execute '{cfg.yosys_exe}' for partition {out_name}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            return 1

        if ret != 0:
            if not abort_event.is_set():
                with print_lock:
                    print(
                        f"[FATAL] Partition {out_name} exited with code {ret} "
                        f"(see {worker_log_file}).",
                        file=sys.stderr,
                    )
                    tail_str = tail_lines(worker_log_file, 25)
                    if tail_str:
                        sys.stderr.write(tail_str)
                    sys.stderr.flush()
            return ret

        if not worker_netlist.is_file() or worker_netlist.stat().st_size == 0:
            with print_lock:
                print(
                    f"[FATAL] Partition {out_name} failed to produce non-empty netlist.",
                    file=sys.stderr,
                )
                tail_str = tail_lines(worker_log_file, 25)
                if tail_str:
                    sys.stderr.write(tail_str)
                sys.stderr.flush()
            return 1

        _atomic_copy(
            worker_netlist, cfg.results_dir / f"1_2_yosys_{out_name}.v"
        )
        if worker_sdc.is_file():
            _atomic_copy(
                worker_sdc, cfg.results_dir / f"1_2_yosys_{out_name}.sdc"
            )

        dur = int(time.time()) - t_start
        with print_lock:
            print(
                f"[SUCCESS] Partition {out_name} mapped in {dur}s -> 1_2_yosys_{out_name}.v",
                flush=True,
            )
        return 0

    try:
        with ThreadPoolExecutor(max_workers=cfg.max_parallel_jobs) as executor:
            pending: set = set()
            try:
                futures = {
                    executor.submit(run_worker, out_name): out_name
                    for out_name in TARGET_KEYS
                }
                pending = set(futures.keys())
                while pending:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for fut in done:
                        part_name = futures[fut]
                        try:
                            worker_rc = fut.result()
                        except Exception as exc:  # pylint: disable=broad-except
                            print(
                                f"[ERROR] Unexpected exception in worker '{part_name}': {exc}",
                                file=sys.stderr,
                            )
                            worker_rc = 1
                        if worker_rc != 0:
                            abort_event.set()
                            print(
                                f"[ERROR] Partition '{part_name}' synthesis failed. "
                                "Terminating remaining workers...",
                                file=sys.stderr,
                                flush=True,
                            )
                            for p_fut in pending:
                                p_fut.cancel()
                            terminate_all_workers()
                            return 1
            except BaseException:
                abort_event.set()
                for p_fut in pending:
                    p_fut.cancel()
                terminate_all_workers()
                raise
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)

    print(BANNER_LINE)
    print(f" All {len(TARGET_KEYS)} partition targets synthesized cleanly.")
    print(BANNER_LINE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
