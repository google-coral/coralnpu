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
"""End-to-end 16-partition OpenROAD ASAP7 flow orchestrator for RvvCoreMiniAxi."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

try:
    from run_parallel_synth import (
        MAKE_SYNTH_QUERY_VARS,
        TARGET_KEYS,
        query_make_vars,
    )
except ImportError:
    from synthesis.rvv_core_mini.asap7.run_parallel_synth import (
        MAKE_SYNTH_QUERY_VARS,
        TARGET_KEYS,
        query_make_vars,
    )

BANNER_LINE = "=" * 72


@dataclass(frozen=True)
class Stage:
    """Metadata and target definition for a single physical design stage."""

    number: int
    name: str
    description: str
    required_checkpoints: tuple[str, ...]
    pnr_targets: tuple[str, ...]

    @property
    def required_checkpoint(self) -> str | None:
        """Backward-compatible accessor for primary required checkpoint."""
        return self.required_checkpoints[
            0] if self.required_checkpoints else None


STAGES: tuple[Stage, ...] = (
    Stage(
        number=1,
        name="synth",
        description="Synthesis & 16-Partitioning (from RTL)",
        required_checkpoints=(),
        pnr_targets=(
            "do-1_synth",
            "do-floorplan",
            "do-place",
            "do-cts",
            "do-route",
            "do-finish",
        ),
    ),
    Stage(
        number=2,
        name="floorplan",
        description="Floorplanning (from 1_synth.odb)",
        required_checkpoints=("1_synth.odb", ),
        pnr_targets=(
            "do-floorplan",
            "do-place",
            "do-cts",
            "do-route",
            "do-finish",
        ),
    ),
    Stage(
        number=3,
        name="place",
        description="Global & Detailed Placement (from 2_floorplan.odb)",
        required_checkpoints=("2_floorplan.odb", ),
        pnr_targets=("do-place", "do-cts", "do-route", "do-finish"),
    ),
    Stage(
        number=4,
        name="cts",
        description="Clock Tree Synthesis (from 3_place.odb)",
        required_checkpoints=("3_place.odb", ),
        pnr_targets=("do-cts", "do-route", "do-finish"),
    ),
    Stage(
        number=5,
        name="grt",
        description="Global Routing (from 4_cts.odb)",
        required_checkpoints=("4_cts.odb", ),
        pnr_targets=("do-grt", "do-route", "do-finish"),
    ),
    Stage(
        number=6,
        name="route",
        description="Detailed Routing (from 5_1_grt.odb)",
        required_checkpoints=("5_1_grt.odb", ),
        pnr_targets=("do-route", "do-finish"),
    ),
    Stage(
        number=7,
        name="report",
        description=
        "Post-Route Extraction & STA Reporting (from 5_2_route.odb)",
        required_checkpoints=(
            "5_2_route.odb",
            "5_route.odb",
            "6_final.odb",
        ),
        pnr_targets=("do-finish", ),
    ),
)

STAGE_BY_NUM: dict[int, Stage] = {s.number: s for s in STAGES}
STAGE_LOOKUP: dict[str, Stage] = {
    **{
        str(s.number): s
        for s in STAGES
    },
    **{
        s.name: s
        for s in STAGES
    },
    "full": STAGE_BY_NUM[1],
}


@dataclass(frozen=True)
class FlowConfig:
    """Resolved paths and execution parameters for the OpenROAD flow."""

    script_dir: Path
    orfs_root: Path
    flow_home: Path
    scripts_dir: Path
    platform_dir: Path
    work_home: Path
    variant: str
    platform: str
    design: str
    results_dir: Path
    log_dir: Path
    reports_dir: Path
    objects_dir: Path
    sdc_file: Path
    design_config: Path
    verilog_files: str
    num_cores: str
    routing_cores: str
    clk_period_ps: int
    explicit_clock_period: bool
    synth_env: dict[str, str]
    yosys_exe: str
    dry_run: bool
    synth_only: bool


class FlowArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that prints concise errors to stderr and exits with 1."""

    def error(self, message: str) -> None:
        print(f"Error: {message}", file=sys.stderr)
        self.exit(1)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid positive integer in ps: '{value}'"
        ) from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError(
            f"clock period must be > 0 ps, got {parsed}"
        )
    return parsed


def _env_bool(var_name: str) -> bool:
    val = (os.environ.get(var_name) or "").strip().lower()
    return val in ("1", "true", "yes")


def build_arg_parser() -> FlowArgumentParser:
    """Constructs the CLI argument parser with mutually exclusive stage flags."""
    epilog_lines = [
        "Stage Specifiers (--from):",
        *[f"  {s.number} | {s.name:<9} : {s.description}" for s in STAGES],
        "",
        "Interactive Behavior:",
        "  When existing checkpoints are found in the results directory and no CLI bypass",
        "  flag (--from, --resume, --rerun) is supplied:",
        "    - In an interactive terminal, prompts for stage selection (1-7, name, or rerun).",
        "    - In a non-interactive environment, exits with error code 1.",
    ]
    parser = FlowArgumentParser(
        description=
        "End-to-End 16-Partition Fast Flow for RvvCoreMiniAxi on ASAP7.",
        epilog="\n".join(epilog_lines),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--from",
        dest="from_stage",
        metavar="<1-7|name>",
        help="Start execution from a specific stage (1-7 or name).",
    )
    mode_group.add_argument(
        "--resume",
        action="store_true",
        help="Automatically resume from latest detected completed checkpoint.",
    )
    mode_group.add_argument(
        "--rerun",
        action="store_true",
        help="Force full clean rerun from scratch without prompting.",
    )
    parser.add_argument(
        "--synth-only",
        action="store_true",
        default=_env_bool("SYNTH_ONLY"),
        help=(
            "Stop after synthesis, partition stitching, and 1_synth.odb "
            "generation (do-1_synth), skipping PnR."
        ),
    )
    parser.add_argument(
        "--clock-period",
        type=_positive_int,
        default=None,
        metavar="<ps>",
        help=
        "Target clock period in picoseconds (default: derived from config.mk, e.g. 5000 / 200 MHz).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=_env_bool("DRY_RUN"),
        help="Print flow steps without executing synthesis or PnR commands.",
    )
    return parser


def resolve_stage(stage_input: str) -> Stage | None:
    """Maps a numeric or named stage identifier to its Stage definition."""
    return STAGE_LOOKUP.get(stage_input)


def detect_latest_checkpoint_stage(results_dir: Path) -> Stage:
    """Detects the next flow stage to resume from based on existing .odb files."""
    if not results_dir.is_dir():
        return STAGE_BY_NUM[1]
    for stage in reversed(STAGES):
        if stage.required_checkpoints and any(
            (results_dir / fname).is_file()
                for fname in stage.required_checkpoints):
            return stage
    return STAGE_BY_NUM[1]


def check_required_checkpoint(
    stage: Stage,
    results_dir: Path,
    dry_run: bool,
) -> bool:
    """Verifies that prerequisite stage inputs required by ORFS Make targets exist."""
    if not stage.required_checkpoints:
        return True
    for fname in stage.required_checkpoints:
        if (results_dir / fname).is_file():
            return True
    if dry_run:
        print(
            f">>> [DRY-RUN] [WARNING] None of required checkpoints {stage.required_checkpoints} exist on disk in {results_dir}."
        )
        return True
    expected = " or ".join(f"'{f}'" for f in stage.required_checkpoints)
    print(
        f"Error: Required checkpoint ({expected}) not found for stage {stage.number} ({stage.name}).",
        file=sys.stderr,
    )
    return False


def discover_orfs_root(script_dir: Path) -> Path | None:
    """Locates OpenROAD-flow-scripts via env, system root, or parent walk."""
    env_orfs = os.environ.get("OPENROAD_FLOW_HOME") or ""
    if env_orfs and Path(env_orfs).is_dir():
        return Path(env_orfs)
    sys_orfs = Path("/OpenROAD-flow-scripts")
    if sys_orfs.is_dir():
        return sys_orfs
    for directory in (script_dir, *script_dir.parents):
        candidate = directory / "OpenROAD-flow-scripts"
        if candidate.is_dir():
            return candidate
    return None


def report_missing_orfs(argv: list[str]) -> None:
    """Prints actionable error guidance when OpenROAD-flow-scripts is missing."""
    args_str = f" {' '.join(argv)}" if argv else ""
    lines = [
        "Error: OpenROAD-flow-scripts (ORFS) installation not found.",
        "",
        "The ASAP7 physical design flow requires OpenROAD-flow-scripts to query",
        "Makefile variables and drive synthesis / PnR (including for --dry-run).",
        "",
        "To run this flow:",
        "",
        "  1. Via Docker (Recommended):",
        '     ORFS_IMAGE="${ORFS_IMAGE:-openroad/orfs:latest}"',
        '     ORFS_IMAGE_DIGEST="$(docker image inspect \\',
        "       --format='{{if .RepoDigests}}{{index .RepoDigests 0}}"
        "{{else}}{{.Id}}{{end}}' \"${ORFS_IMAGE}\" 2>/dev/null \\",
        '       || echo "${ORFS_IMAGE}")"',
        "     docker run --rm \\",
        "       -u $(id -u):$(id -g) \\",
        "       -e HOME=/tmp \\",
        "       -e XDG_CACHE_HOME=/tmp/cache \\",
        "       -e XDG_CONFIG_HOME=/tmp/config \\",
        '       -e ORFS_IMAGE_DIGEST="${ORFS_IMAGE_DIGEST}" \\',
        "       -v $(pwd):/work \\",
        '       "${ORFS_IMAGE}" \\',
        f"       /work/synthesis/rvv_core_mini/asap7/run_full_flow.sh{args_str}",
        "",
        "  2. Natively (untested; requires OpenROAD-flow-scripts):",
        "     export OPENROAD_FLOW_HOME=/path/to/OpenROAD-flow-scripts",
        f"     ./synthesis/rvv_core_mini/asap7/run_full_flow.sh{args_str}",
        "",
        "See synthesis/README.md for prerequisites and setup details.",
    ]
    print("\n".join(lines), file=sys.stderr)


def source_orfs_env(orfs_root: Path) -> None:
    """Sources ${ORFS_ROOT}/env.sh in a bash subshell and merges exported vars."""
    env_sh = orfs_root / "env.sh"
    if not env_sh.is_file():
        return
    proc = subprocess.run(
        [
            "bash", "-c", 'source "$1" >/dev/null 2>&1 && env -0', "_",
            str(env_sh)
        ],
        capture_output=True,
        env=os.environ,
        check=False,
    )
    if proc.returncode == 0:
        for entry in proc.stdout.split(b"\0"):
            if b"=" in entry:
                k_bytes, v_bytes = entry.split(b"=", 1)
                k = k_bytes.decode("utf-8", errors="surrogateescape")
                v = v_bytes.decode("utf-8", errors="surrogateescape")
                os.environ[k] = v


MAKE_FLOW_VARS: tuple[str, ...] = (
    "VERILOG_FILES",
    "SDC_FILE",
    "CLK_PERIOD_PS",
) + MAKE_SYNTH_QUERY_VARS


def ensure_container_env() -> None:
    """Sets defensive environment fallbacks for non-root container runs."""
    if not os.environ.get("HOME"):
        os.environ["HOME"] = "/tmp"
    if not os.environ.get("XDG_CACHE_HOME"):
        os.environ["XDG_CACHE_HOME"] = "/tmp/cache"
    if not os.environ.get("XDG_CONFIG_HOME"):
        os.environ["XDG_CONFIG_HOME"] = "/tmp/config"


def build_flow_config(
    script_dir: Path,
    orfs_root: Path,
    args: argparse.Namespace,
) -> FlowConfig:
    """Constructs the resolved FlowConfig and exports environment variables."""
    variant = (
        os.environ.get("FLOW_VARIANT") or os.environ.get("VARIANT") or "base"
    )
    work_home = Path(os.environ.get("WORK_HOME") or (script_dir / "work"))
    platform = os.environ.get("PLATFORM") or "asap7"
    design = os.environ.get("DESIGN") or "RvvCoreMiniAxi"
    flow_home = Path(os.environ.get("FLOW_HOME") or (orfs_root / "flow"))
    scripts_dir = Path(
        os.environ.get("SCRIPTS_DIR") or (flow_home / "scripts")
    )
    platform_dir = Path(
        os.environ.get("PLATFORM_DIR") or (flow_home / "platforms" / platform)
    )
    results_dir = Path(
        os.environ.get("RESULTS_DIR")
        or (work_home / "results" / platform / design / variant)
    )
    log_dir = Path(
        os.environ.get("LOG_DIR")
        or (work_home / "logs" / platform / design / variant)
    )
    reports_dir = Path(
        os.environ.get("REPORTS_DIR")
        or (work_home / "reports" / platform / design / variant)
    )
    objects_dir = Path(
        os.environ.get("OBJECTS_DIR")
        or (work_home / "objects" / platform / design / variant)
    )
    design_config = Path(
        os.environ.get("DESIGN_CONFIG") or (script_dir / "config.mk")
    )

    try:
        make_vars = query_make_vars(
            flow_home,
            design_config,
            MAKE_FLOW_VARS,
            extra_args=[f"FLOW_VARIANT={variant}"],
        )
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    explicit_clock_period = args.clock_period is not None
    if explicit_clock_period:
        clk_period_ps = args.clock_period
    elif os.environ.get("CLK_PERIOD_PS"):
        try:
            clk_period_ps = _positive_int(os.environ["CLK_PERIOD_PS"])
        except argparse.ArgumentTypeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        explicit_clock_period = True
    elif make_vars.get("CLK_PERIOD_PS"):
        try:
            clk_period_ps = _positive_int(make_vars["CLK_PERIOD_PS"])
        except argparse.ArgumentTypeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        clk_period_ps = 5000

    sdc_file = Path(
        os.environ.get("SDC_FILE") or make_vars.get("SDC_FILE")
        or (script_dir / "constraint.sdc")
    )
    verilog_files = (
        os.environ.get("VERILOG_FILES") or make_vars.get("VERILOG_FILES") or ""
    )

    num_cores = os.environ.get("NUM_CORES") or "64"
    routing_cores = os.environ.get("ROUTING_CORES") or "64"
    yosys_exe = os.environ.get("YOSYS_EXE") or "yosys"

    exported_env = {
        "WORK_HOME": str(work_home),
        "VARIANT": variant,
        "FLOW_VARIANT": variant,
        "PLATFORM": platform,
        "DESIGN": design,
        "DESIGN_NAME": os.environ.get("DESIGN_NAME") or design,
        "FLOW_HOME": str(flow_home),
        "SCRIPTS_DIR": str(scripts_dir),
        "PLATFORM_DIR": str(platform_dir),
        "RESULTS_DIR": str(results_dir),
        "LOG_DIR": str(log_dir),
        "REPORTS_DIR": str(reports_dir),
        "OBJECTS_DIR": str(objects_dir),
        "SDC_FILE": str(sdc_file),
        "DESIGN_CONFIG": str(design_config),
        "NUM_CORES": num_cores,
        "ROUTING_CORES": routing_cores,
        "CLK_PERIOD_PS": str(clk_period_ps),
        "YOSYS_EXE": yosys_exe,
        "KEEP_VARS": "1",
    }
    if verilog_files:
        exported_env["VERILOG_FILES"] = verilog_files
    os.environ.update(exported_env)

    synth_env = {
        k: make_vars[k]
        for k in MAKE_SYNTH_QUERY_VARS
        if k in make_vars and not os.environ.get(k)
    }
    synth_env["CLK_PERIOD_PS"] = str(clk_period_ps)
    if "SYNTH_LIB_FILES" in make_vars and not os.environ.get("LIB_FILES"):
        synth_env["LIB_FILES"] = make_vars["SYNTH_LIB_FILES"]
    if "SYNTH_DFF_LIB_FILE" in make_vars and not os.environ.get("DFF_LIB_FILE"
                                                                ):
        synth_env["DFF_LIB_FILE"] = make_vars["SYNTH_DFF_LIB_FILE"]

    return FlowConfig(
        script_dir=script_dir,
        orfs_root=orfs_root,
        flow_home=flow_home,
        scripts_dir=scripts_dir,
        platform_dir=platform_dir,
        work_home=work_home,
        variant=variant,
        platform=platform,
        design=design,
        results_dir=results_dir,
        log_dir=log_dir,
        reports_dir=reports_dir,
        objects_dir=objects_dir,
        sdc_file=sdc_file,
        design_config=design_config,
        verilog_files=verilog_files,
        num_cores=num_cores,
        routing_cores=routing_cores,
        clk_period_ps=clk_period_ps,
        explicit_clock_period=explicit_clock_period,
        synth_env=synth_env,
        yosys_exe=yosys_exe,
        dry_run=bool(args.dry_run),
        synth_only=bool(args.synth_only),
    )


def prompt_stage_interactively(
    results_dir: Path,
    dry_run: bool,
) -> Stage | None:
    """Prompts the user on an interactive TTY to choose a starting stage."""
    print(BANNER_LINE)
    print(f" Existing checkpoints detected in: {results_dir}")
    print(" Available stages to run:")
    for stg in STAGES:
        print(f"   {stg.number} / {stg.name:<9} : {stg.description}")
    print(
        "   0 / rerun     : Clean all checkpoints and run full flow from scratch"
    )
    print(BANNER_LINE)

    while True:
        sys.stdout.write("Select stage to run from [1-7, name, or rerun]: ")
        sys.stdout.flush()
        line = sys.stdin.readline()
        if not line:
            print("", file=sys.stderr)
            print("Error: End of input encountered.", file=sys.stderr)
            return None
        user_choice = line.strip().lower()
        if user_choice in ("0", "rerun"):
            clean_checkpoints(results_dir, dry_run)
            return STAGE_BY_NUM[1]
        stage = resolve_stage(user_choice)
        if stage is not None:
            return stage
        print(
            f"Invalid choice '{user_choice}'. Please enter 1-7, rerun, or one of: "
            + ", ".join(s.name for s in STAGES) + "."
        )


def determine_starting_stage(
    cfg: FlowConfig,
    args: argparse.Namespace,
) -> Stage | None:
    """Determines the starting flow stage from CLI arguments or disk state."""
    if args.rerun:
        clean_checkpoints(cfg.results_dir, cfg.dry_run)
        return STAGE_BY_NUM[1]

    if args.from_stage is not None:
        choice = args.from_stage.strip().lower()
        if choice in ("0", "rerun"):
            clean_checkpoints(cfg.results_dir, cfg.dry_run)
            return STAGE_BY_NUM[1]
        stage = resolve_stage(choice)
        if stage is None:
            print(
                f"Error: Invalid stage '{args.from_stage}'. Must be 1-7, rerun, or one of: "
                + ", ".join(s.name for s in STAGES) + ".",
                file=sys.stderr,
            )
            return None
        return stage

    if args.resume:
        stage = detect_latest_checkpoint_stage(cfg.results_dir)
        print(
            f">>> [RESUME] Automatically resuming from stage {stage.number} ({stage.name})."
        )
        return stage

    has_checkpoints = cfg.results_dir.is_dir() and any(
        cfg.results_dir.glob("*.odb")
    )
    if not has_checkpoints:
        print(
            f">>> No existing checkpoints found in {cfg.results_dir}. "
            "Proceeding automatically from stage 1 (synth)."
        )
        return STAGE_BY_NUM[1]

    if sys.stdin.isatty():
        return prompt_stage_interactively(cfg.results_dir, cfg.dry_run)

    print(
        "Error: Existing checkpoints found in non-interactive environment. "
        "Please specify --resume, --rerun, or --from <stage>.",
        file=sys.stderr,
    )
    return None


def clean_checkpoints(results_dir: Path, dry_run: bool) -> None:
    """Removes existing .odb and synthesis checkpoints for a clean rerun."""
    print(
        f">>> [RERUN] Full clean rerun selected. Resetting checkpoints in {results_dir}..."
    )
    if dry_run:
        print(
            f">>> [DRY-RUN] Would remove existing .odb and partition files in {results_dir}"
        )
        return
    if not results_dir.is_dir():
        return
    for pattern in ("*.odb", "1_2_yosys*.v", "1_2_yosys*.sdc",
                    "1_1_yosys*.rtlil"):
        for filepath in results_dir.glob(pattern):
            try:
                filepath.unlink()
            except OSError:
                pass


def ensure_top_rtl(cfg: FlowConfig) -> int:
    """Verifies top-level RTL exists or emits it via Bazel Chisel pipeline."""
    tokens = cfg.verilog_files.split()
    top_sv = Path(tokens[0]
                  ) if tokens else (cfg.script_dir / "RvvCoreMiniAxi.sv")
    if top_sv.is_file():
        print(f">>> [PRE-STAGE] Reusing existing top-level RTL: {top_sv}")
        return 0

    print(
        f">>> [PRE-STAGE] Top-level RTL {top_sv} not found. Checking for Bazel..."
    )
    if shutil.which("bazel") is None:
        print(
            f">>> [ERROR] Top-level RTL {top_sv} not found and Bazel is not available.",
            file=sys.stderr,
        )
        return 1

    print(
        f">>> [PRE-STAGE] Emitting {top_sv} via Bazel Chisel pipeline...",
        flush=True,
    )
    emit_sh = cfg.script_dir.parent / "emit_rtl.sh"
    if cfg.dry_run:
        print(f">>> [DRY-RUN] Would run: {emit_sh} {top_sv}")
        return 0

    proc = subprocess.run([str(emit_sh), str(top_sv)], check=False)
    return proc.returncode


def run_synthesis_pipeline(cfg: FlowConfig, ) -> tuple[int, str, str, str]:
    """Executes Pre-Stage RTL check and Stages 1-3 (Canonicalize, Synth, Stitch)."""
    rc = ensure_top_rtl(cfg)
    if rc != 0:
        return rc, "0s", "0s", "0s"

    # --- Stage 1: Canonicalization Pass ---
    print(
        ">>> [STAGE 1/4] Running Yosys Canonicalization Pass...",
        flush=True,
    )
    t_canon_start = int(time.time())
    canon_cmd = [
        "make",
        "-C",
        str(cfg.flow_home),
        f"DESIGN_CONFIG={cfg.design_config}",
        f"WORK_HOME={cfg.work_home}",
        f"FLOW_VARIANT={cfg.variant}",
        "do-yosys-canonicalize",
    ]
    if cfg.dry_run:
        print(f">>> [DRY-RUN] Would run: {' '.join(canon_cmd)}")
        canon_dur = 0
    else:
        proc = subprocess.run(canon_cmd, check=False)
        if proc.returncode != 0:
            return proc.returncode, "0s", "0s", "0s"
        canon_dur = int(time.time()) - t_canon_start
    print(f">>> [STAGE 1/4] Canonicalization completed in {canon_dur}s.")

    # --- Stage 2: 16-Partition Parallel Synthesis ---
    print(
        ">>> [STAGE 2/4] Running 16-Partition Parallel Synthesis...",
        flush=True,
    )
    t_synth_start = int(time.time())
    par_py = cfg.script_dir / "run_parallel_synth.py"
    if cfg.dry_run:
        print(
            f">>> [DRY-RUN] Would run: {par_py} {cfg.work_home} {cfg.variant}"
        )
        synth_dur = 0
    else:
        proc = subprocess.run(
            [sys.executable,
             str(par_py),
             str(cfg.work_home), cfg.variant],
            env={
                **os.environ,
                **cfg.synth_env
            },
            check=False,
        )
        if proc.returncode != 0:
            return proc.returncode, f"{canon_dur}s", "0s", "0s"
        synth_dur = int(time.time()) - t_synth_start
    print(f">>> [STAGE 2/4] Parallel Synthesis completed in {synth_dur}s.")

    # --- Stage 3: Netlist Stitching ---
    print(
        ">>> [STAGE 3/4] Running Netlist Stitching and Validation...",
        flush=True,
    )
    t_stitch_start = int(time.time())
    stitch_tcl = cfg.script_dir / "stitch_partitions.tcl"
    if cfg.dry_run:
        print(f">>> [DRY-RUN] Would run: {cfg.yosys_exe} -c {stitch_tcl}")
        stitch_dur = 0
    else:
        child_partitions = [k for k in TARGET_KEYS if k != cfg.design]
        stitch_env = {
            **os.environ,
            "KEEP_VARS": "1",
            "DESIGN_NAME": cfg.design,
            "PARTITION_NAMES": " ".join(child_partitions),
        }
        if "LIB_FILES" in cfg.synth_env and not os.environ.get("LIB_FILES"):
            stitch_env["LIB_FILES"] = cfg.synth_env["LIB_FILES"]
        proc = subprocess.run(
            [cfg.yosys_exe, "-c", str(stitch_tcl)],
            env=stitch_env,
            check=False,
        )
        if proc.returncode != 0:
            return proc.returncode, f"{canon_dur}s", f"{synth_dur}s", "0s"
        cfg.results_dir.mkdir(parents=True, exist_ok=True)
        (cfg.results_dir / "1_2_yosys.v").touch()
        (cfg.results_dir / "1_2_yosys.sdc").touch()
        stitch_dur = int(time.time()) - t_stitch_start
    print(f">>> [STAGE 3/4] Netlist Stitching completed in {stitch_dur}s.")

    return 0, f"{canon_dur}s", f"{synth_dur}s", f"{stitch_dur}s"


def run_pnr_pipeline(cfg: FlowConfig, stage: Stage) -> tuple[int, str]:
    """Executes Stage 4 (OpenROAD PnR or do-1_synth if --synth-only)."""
    if cfg.synth_only:
        print(
            ">>> [STAGE 4/4] Synthesis-only mode requested (--synth-only). "
            "Generating 1_synth.odb and STA reports...",
            flush=True,
        )
        synth_cmd = [
            "make",
            "-C",
            str(cfg.flow_home),
            f"DESIGN_CONFIG={cfg.design_config}",
            f"WORK_HOME={cfg.work_home}",
            f"FLOW_VARIANT={cfg.variant}",
        ]
        if cfg.explicit_clock_period:
            synth_cmd.append(f"CLK_PERIOD_PS={cfg.clk_period_ps}")
        synth_cmd.append("do-1_synth")

        if cfg.dry_run:
            print(f">>> [DRY-RUN] Would run: {' '.join(synth_cmd)}")
        else:
            cfg.results_dir.mkdir(parents=True, exist_ok=True)
            (cfg.results_dir / "clock_period.txt").write_text(
                f"{cfg.clk_period_ps}\n", encoding="utf-8"
            )
            proc = subprocess.run(synth_cmd, check=False)
            if proc.returncode != 0:
                return proc.returncode, "0 (skipped: synth-only)"
        return 0, "0 (skipped: synth-only)"

    targets_str = " ".join(stage.pnr_targets)
    print(
        f">>> [STAGE 4/4] Running Flat PnR ({targets_str} | "
        f"Cores: {cfg.num_cores}/{cfg.routing_cores})...",
        flush=True,
    )
    t_pnr_start = int(time.time())
    pnr_cmd = [
        "make",
        "-C",
        str(cfg.flow_home),
        f"DESIGN_CONFIG={cfg.design_config}",
        f"WORK_HOME={cfg.work_home}",
        f"FLOW_VARIANT={cfg.variant}",
        f"NUM_CORES={cfg.num_cores}",
        f"ROUTING_CORES={cfg.routing_cores}",
    ]
    if cfg.explicit_clock_period:
        pnr_cmd.append(f"CLK_PERIOD_PS={cfg.clk_period_ps}")
    pnr_cmd.extend(stage.pnr_targets)

    if cfg.dry_run:
        print(f">>> [DRY-RUN] Would run: {' '.join(pnr_cmd)}")
        pnr_dur = 0
    else:
        cfg.results_dir.mkdir(parents=True, exist_ok=True)
        (cfg.results_dir / "clock_period.txt").write_text(
            f"{cfg.clk_period_ps}\n", encoding="utf-8"
        )
        proc = subprocess.run(pnr_cmd, check=False)
        if proc.returncode != 0:
            return proc.returncode, "0s"
        pnr_dur = int(time.time()) - t_pnr_start

    print(f">>> [STAGE 4/4] PnR completed in {pnr_dur}s.")
    return 0, f"{pnr_dur}s"


def now_date_str() -> str:
    """Formats current local timestamp."""
    return (
        datetime.datetime.now().astimezone().
        strftime("%a %b %d %H:%M:%S %Z %Y")
    )


def _cmd_first_line(cmd: list[str]) -> str:
    """Runs cmd and returns its first non-empty stdout line, or '' on failure."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def record_build_metadata(cfg: FlowConfig) -> dict[str, str]:
    """Collects container/tool provenance and writes build_metadata.txt."""
    metadata: dict[str, str] = {
        "timestamp": now_date_str(),
        "design": cfg.design,
        "platform": cfg.platform,
        "flow_variant": cfg.variant,
        "clk_period_ps": str(cfg.clk_period_ps),
    }
    image_digest = (
        os.environ.get("ORFS_IMAGE_DIGEST") or os.environ.get("ORFS_IMAGE")
        or ""
    )
    if image_digest:
        metadata["orfs_image_digest"] = image_digest
    if (cfg.orfs_root / ".git").exists():
        git_sha = _cmd_first_line([
            "git", "-C", str(cfg.orfs_root), "rev-parse", "HEAD"
        ])
        if git_sha:
            metadata["orfs_git_sha"] = git_sha
    yosys_ver = _cmd_first_line([cfg.yosys_exe, "-V"])
    if yosys_ver:
        metadata["yosys_version"] = yosys_ver
    if not cfg.dry_run:
        cfg.results_dir.mkdir(parents=True, exist_ok=True)
        lines = [f"{k}={v}\n" for k, v in metadata.items()]
        (cfg.results_dir / "build_metadata.txt").write_text(
            "".join(lines), encoding="utf-8"
        )
    return metadata


def audit_netlist_cells(netlist_path: Path) -> None:
    """Counts ASAP7 standard cells, full adders, and half adders in 1_2_yosys.v."""
    if not netlist_path.is_file():
        return
    fa_count = 0
    ha_count = 0
    total_cells = 0
    with netlist_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if "FAx1_ASAP7_75t_R" in line:
                fa_count += 1
            if "HAxp5_ASAP7_75t_R" in line:
                ha_count += 1
            if "_ASAP7_" in line:
                total_cells += 1

    print(BANNER_LINE)
    print(f" SYNTHESIS NETLIST CELL AUDIT ({netlist_path})")
    print(BANNER_LINE)
    print(f" Total ASAP7 Standard Cells:     {total_cells}")
    print(f" Full Adders (FAx1_ASAP7_75t_R): {fa_count}")
    print(f" Half Adders (HAxp5_ASAP7_75t_R): {ha_count}")
    print(BANNER_LINE)


def main(argv: list[str] | None = None) -> int:
    """Main entry point for the ASAP7 full flow orchestrator."""
    if argv is None:
        argv = sys.argv[1:]

    parser = build_arg_parser()
    args = parser.parse_args(argv)

    ensure_container_env()

    script_dir = Path(__file__).resolve().parent
    orfs_root = discover_orfs_root(script_dir)
    if orfs_root is None:
        report_missing_orfs(argv)
        return 1

    source_orfs_env(orfs_root)
    os.environ["FLOW_HOME"] = (
        os.environ.get("FLOW_HOME") or str(orfs_root / "flow")
    )
    os.environ["YOSYS_EXE"] = os.environ.get("YOSYS_EXE") or "yosys"
    os.environ["KEEP_VARS"] = "1"

    cfg = build_flow_config(script_dir, orfs_root, args)

    stage = determine_starting_stage(cfg, args)
    if stage is None:
        return 1

    build_meta = record_build_metadata(cfg)

    print(BANNER_LINE)
    print(
        " Starting End-to-End 16-Partition Fast Flow for RvvCoreMiniAxi on ASAP7"
    )
    print(f" Starting Stage: {stage.number} ({stage.name})")
    if "orfs_image_digest" in build_meta:
        print(f" ORFS Image:     {build_meta['orfs_image_digest']}")
    elif "orfs_git_sha" in build_meta:
        print(f" ORFS Git SHA:   {build_meta['orfs_git_sha']}")
    print(f" Start Time:     {now_date_str()}")
    print(BANNER_LINE, flush=True)

    t_start = int(time.time())

    if stage.number <= 1:
        rc, canon_dur, synth_dur, stitch_dur = run_synthesis_pipeline(cfg)
        if rc != 0:
            return rc
    else:
        if not check_required_checkpoint(stage, cfg.results_dir, cfg.dry_run):
            return 1
        print(
            f">>> [RESUME] Skipping Stages 1-3. Resuming flow from stage "
            f"{stage.number} ({stage.name})..."
        )
        canon_dur = "0 (reused)"
        synth_dur = "0 (reused)"
        stitch_dur = "0 (reused)"

    rc, pnr_dur = run_pnr_pipeline(cfg, stage)
    if rc != 0:
        return rc

    total_dur = int(time.time()) - t_start
    print(BANNER_LINE)
    print(" FLOW EXECUTION SUMMARY")
    print(BANNER_LINE)
    print(f" Starting Stage:        {stage.number} ({stage.name})")
    if "orfs_image_digest" in build_meta:
        print(f" ORFS Image:            {build_meta['orfs_image_digest']}")
    elif "orfs_git_sha" in build_meta:
        print(f" ORFS Git SHA:          {build_meta['orfs_git_sha']}")
    print(f" Canonicalization Time: {canon_dur}")
    print(f" Parallel Synth Time:   {synth_dur}")
    print(f" Netlist Stitch Time:   {stitch_dur}")
    print(f" PnR (64 Cores) Time:   {pnr_dur}")
    print(f" Total Wall-Clock Time: {total_dur}s")
    print(f" Finished at:           {now_date_str()}")
    print(BANNER_LINE)

    audit_netlist_cells(cfg.results_dir / "1_2_yosys.v")
    return 0


if __name__ == "__main__":
    sys.exit(main())
