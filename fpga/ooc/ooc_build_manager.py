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
"""Parallel content-addressed Out-of-Context (OOC) synthesizer for CoralNPU.

Splits heavy, independently-evolving CoralNPU blocks (e.g., RvvCore, SCore,
Vme, LsuV3, CoreAxi, isp_wrapper) out of monolithic SystemVerilog sources,
hashes each block's exact transitive RTL + defines + Vivado settings with
SHA-256, hits a local OOC checkpoint cache for unchanged blocks, synthesizes
stale blocks in parallel, and emits:
  - <out-dir>/<Module>_bb.sv       (exact (* black_box *) port stub)
  - <out-dir>/ooc_manifest.json    (per-block SHA-256 key, hit/miss, DCP path)
  - <out-dir>/link_ooc_blocks.tcl  (non-project read_checkpoint stitch helper)
"""

from __future__ import annotations

import argparse
import concurrent.futures
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from fpga.eco import swap_ooc_module

DEFAULT_PART = swap_ooc_module.DEFAULT_PART
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "coralnpu_ooc_dcp"

# Heavy CoralNPU modules suitable for independent OOC caching when present in
# the supplied SystemVerilog inputs.
RECOMMENDED_BLOCKS: tuple[str, ...] = (
    "RvvCore",
    "SCore",
    "Vme",
    "isp_wrapper",
)


@dataclass(frozen=True)
class OocBlockResult:
    module: str
    cache_key: str
    cache_hit: bool
    dcp_path: str
    stub_path: str
    extracted_sv_path: str
    extracted_modules: list[str]
    elapsed_sec: float


def extract_blackbox_stub(sv_text: str, module_name: str) -> str:
    """Extracts the exact `module <module_name> ... (...);` header as a black_box stub."""
    clean = swap_ooc_module.strip_sv_comments_and_strings(sv_text)
    pat = re.compile(
        rf"(?m)^[ \t]*(?:\(\*.*?\*\)\s*)*(?:module|macromodule)\s+"
        rf"(?:automatic\s+|static\s+)?{re.escape(module_name)}(?![A-Za-z0-9_$])"
    )
    m = pat.search(clean)
    if not m:
        raise ValueError(
            f"Could not locate module declaration for '{module_name}'."
        )
    # Advance to the 'module' keyword so we don't duplicate existing attributes.
    kw_match = re.search(r"\b(?:module|macromodule)\b", clean[m.start():])
    assert kw_match is not None
    start = m.start() + kw_match.start()

    depth = 0
    seen_paren = False
    end = -1
    n = len(clean)
    i = start
    while i < n:
        ch = clean[i]
        if ch == "(":
            depth += 1
            seen_paren = True
        elif ch == ")":
            depth -= 1
        elif ch == ";" and depth == 0 and (seen_paren or i > start):
            # Support both ANSI port lists (`module Foo (...);`) and empty
            # header declarations (`module Foo;`).
            end = i + 1
            break
        i += 1
    if end < 0:
        raise ValueError(
            f"Could not parse module port header for '{module_name}'."
        )
    header = sv_text[start:end].strip()
    return f"(* black_box *)\n{header}\nendmodule : {module_name}\n"


def detect_vivado_version(vivado_bin: str) -> str:
    """Returns a short Vivado version identifier for cache keying."""
    resolved = shutil.which(vivado_bin)
    if resolved is None and Path(vivado_bin).is_file():
        resolved = str(Path(vivado_bin).resolve())
    if resolved is None:
        return "vivado-unknown"
    try:
        proc = subprocess.run(
            [resolved, "-version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        first_line = (proc.stdout or proc.stderr or "").strip().splitlines()
        if first_line:
            return first_line[0].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path(resolved).as_posix()


def compute_cache_key(
    *,
    module_name: str,
    extracted_sv: str,
    part: str,
    profile: str,
    clock_mhz: float,
    clock_port: str,
    defines: list[str],
    include_dirs: list[Path],
    muxf_remap: bool,
    vivado_version: str,
) -> str:
    """Computes a deterministic 16-hex-char SHA-256 key for an OOC block."""
    h = hashlib.sha256()
    meta = {
        "schema": "coralnpu-ooc-v1",
        "module": module_name,
        "part": part,
        "profile": profile,
        "clock_mhz": f"{clock_mhz:.3f}",
        "clock_port": clock_port,
        "defines": ",".join(defines),
        "muxf_remap": str(int(muxf_remap)),
        "vivado_version": vivado_version,
    }
    for k in sorted(meta):
        h.update(f"{k}={meta[k]}\n".encode("utf-8"))
    h.update(b"---SV---\n")
    h.update(extracted_sv.encode("utf-8"))
    for inc_dir in sorted(include_dirs):
        h.update(f"---INCDIR:{inc_dir.name}---\n".encode("utf-8"))
        for hdr in sorted(inc_dir.rglob("*")):
            if hdr.is_file() and hdr.suffix in (".svh", ".vh", ".sv", ".v"):
                rel = hdr.relative_to(inc_dir).as_posix()
                h.update(f"HDR:{rel}\n".encode("utf-8"))
                h.update(hdr.read_bytes())
    return h.hexdigest()[:16]


def write_ooc_synth_tcl(
    tcl_path: Path,
    *,
    module_name: str,
    sv_files: list[Path],
    include_dirs: list[Path],
    defines: list[str],
    part: str,
    profile: str,
    clock_mhz: float,
    clock_port: str,
    muxf_remap: bool,
    threads: int,
    out_dcp: Path,
    rpt_dir: Path,
) -> None:
    """Emits a non-project Vivado batch Tcl script for OOC block synthesis."""
    q = swap_ooc_module._tcl_quote
    directive = "RuntimeOptimized" if profile == "fast" else "Default"
    period_ns = 1000.0 / clock_mhz
    half_ns = period_ns / 2.0
    xdc_path = tcl_path.parent / f"{module_name}_ooc.xdc"
    clk_candidates = " ".join(
        c.strip() for c in clock_port.split(",") if c.strip()
    )
    xdc_path.write_text(
        f"# Auto-generated OOC clock constraint for {module_name}\n"
        f"set _clk_ports [list]\n"
        f"foreach _cname [list {clk_candidates}] {{\n"
        f"    set _p [get_ports -quiet $_cname]\n"
        f"    if {{[llength $_p] > 0}} {{ lappend _clk_ports [lindex $_p 0]; break }}\n"
        f"}}\n"
        f"if {{[llength $_clk_ports] > 0}} {{\n"
        f"    create_clock -period {period_ns:.3f} -name ooc_clk "
        f"-waveform {{0 {half_ns:.3f}}} $_clk_ports\n"
        f"}}\n"
    )

    sv_list = " ".join(q(str(p.resolve())) for p in sv_files)
    inc_list = " ".join(q(str(p.resolve())) for p in include_dirs)
    def_list = " ".join(q(d) for d in defines)

    remap_block = ""
    if muxf_remap:
        remap_block = (
            "set _muxf [get_cells -quiet -hierarchical -filter "
            "{REF_NAME =~ MUXF* && NAME !~ *u_zvt_rs*}]\n"
            "if {[llength $_muxf] > 0} {\n"
            "    puts \"INFO: [OOC] Remapping [llength $_muxf] MUXF* cells...\"\n"
            "    set_property MUXF_REMAP 1 $_muxf\n"
            "    opt_design -muxf_remap\n"
            "}\n"
        )

    lines = [
        f"# Auto-generated OOC synthesis script for {module_name}",
        f"catch {{set_param general.maxThreads {threads}}}",
        f"create_project -in_memory -part {q(part)}",
        "set_param project.singleFileAddWarning.threshold 0",
    ]
    if include_dirs:
        lines.append(
            f"set_property include_dirs [list {inc_list}] [current_fileset]"
        )
    if defines:
        lines.append(
            f"set_property verilog_define [list {def_list}] [current_fileset]"
        )
    lines.extend([
        f"read_verilog -sv [list {sv_list}]",
        f"read_xdc -mode out_of_context {q(str(xdc_path.resolve()))}",
        f"set_property USED_IN {{synthesis out_of_context}} "
        f"[get_files {q(str(xdc_path.resolve()))}]",
        f"synth_design -top {q(module_name)} -part {q(part)} "
        f"-mode out_of_context -directive {q(directive)} "
        f"-flatten_hierarchy rebuilt",
        remap_block.rstrip(),
        f"report_utilization -file {q(str((rpt_dir / f'{module_name}_util.rpt').resolve()))}",
        f"write_checkpoint -force {q(str(out_dcp.resolve()) + '.tmp')}",
        f"file rename -force {q(str(out_dcp.resolve()) + '.tmp')} {q(str(out_dcp.resolve()))}",
        "close_project",
    ])
    tcl_path.write_text("\n".join(l for l in lines if l) + "\n")


def write_link_tcl(link_path: Path, results: list[OocBlockResult]) -> None:
    """Emits a Vivado helper script to bind all cached OOC DCPs into a shell netlist."""
    q = swap_ooc_module._tcl_quote
    lines = [
        "# Auto-generated by fpga/ooc/ooc_build_manager.py",
        "# Source after synthesizing the top-level shell (with *_bb.sv stubs)",
        "# and before opt_design / place_design to bind cached OOC checkpoints.",
        "",
    ]
    for res in results:
        lines.extend([
            f"set _cells [get_cells -quiet -hierarchical -filter "
            f"{{IS_BLACKBOX == 1 && (REF_NAME == {res.module} || ORIG_REF_NAME == {res.module})}}]",
            f"if {{[llength $_cells] == 0}} {{",
            f"    puts \"WARNING: [OOCLink] No black-box instance found for module '{res.module}'.\"",
            f"}} else {{",
            f"    foreach _c $_cells {{",
            f"        puts \"INFO: [OOCLink] Binding {res.module} ({res.cache_key}) -> $_c\"",
            f"        read_checkpoint -cell $_c {q(res.dcp_path)}",
            f"    }}",
            f"}}",
            "",
        ])
    link_path.write_text("\n".join(lines))


def _synthesize_single_block(
    *,
    module_name: str,
    raw_sv_texts: list[str],
    sv_paths: list[Path],
    no_extract: bool,
    include_dirs: list[Path],
    defines: list[str],
    part: str,
    profile: str,
    clock_mhz: float,
    clock_port: str,
    muxf_remap: bool,
    cache_dir: Path,
    out_dir: Path,
    threads: int,
    vivado_bin: str,
    vivado_version: str,
    dry_run: bool,
) -> OocBlockResult:
    if no_extract:
        extracted_sv = "\n".join(raw_sv_texts)
        mod_names = [module_name]
        synth_sv_files = list(sv_paths)
        extracted_path = sv_paths[0]
    else:
        extracted_sv, mod_names = swap_ooc_module.extract_transitive_sv(
            raw_sv_texts, module_name
        )
        extracted_path = out_dir / f"{module_name}_extracted.sv"
        extracted_path.write_text(extracted_sv)
        synth_sv_files = [extracted_path]

    stub_text = extract_blackbox_stub(extracted_sv, module_name)
    stub_path = out_dir / f"{module_name}_bb.sv"
    stub_path.write_text(stub_text)

    cache_key = compute_cache_key(
        module_name=module_name,
        extracted_sv=extracted_sv,
        part=part,
        profile=profile,
        clock_mhz=clock_mhz,
        clock_port=clock_port,
        defines=defines,
        include_dirs=include_dirs,
        muxf_remap=muxf_remap,
        vivado_version=vivado_version,
    )
    dcp_path = cache_dir / f"{module_name}_{cache_key}.dcp"

    work_dir = cache_dir / f"work_{module_name}_{cache_key}"
    work_dir.mkdir(parents=True, exist_ok=True)
    tcl_path = work_dir / f"synth_{module_name}.tcl"
    write_ooc_synth_tcl(
        tcl_path,
        module_name=module_name,
        sv_files=synth_sv_files,
        include_dirs=include_dirs,
        defines=defines,
        part=part,
        profile=profile,
        clock_mhz=clock_mhz,
        clock_port=clock_port,
        muxf_remap=muxf_remap,
        threads=threads,
        out_dcp=dcp_path,
        rpt_dir=work_dir,
    )

    if dcp_path.is_file():
        return OocBlockResult(
            module=module_name,
            cache_key=cache_key,
            cache_hit=True,
            dcp_path=str(dcp_path.resolve()),
            stub_path=str(stub_path.resolve()),
            extracted_sv_path=str(extracted_path.resolve()),
            extracted_modules=mod_names,
            elapsed_sec=0.0,
        )

    if dry_run:
        return OocBlockResult(
            module=module_name,
            cache_key=cache_key,
            cache_hit=False,
            dcp_path=str(dcp_path.resolve()),
            stub_path=str(stub_path.resolve()),
            extracted_sv_path=str(extracted_path.resolve()),
            extracted_modules=mod_names,
            elapsed_sec=0.0,
        )

    t0 = time.monotonic()
    cmd = [
        vivado_bin,
        "-mode",
        "batch",
        "-nojournal",
        "-nolog",
        "-notrace",
        "-source",
        str(tcl_path.resolve()),
    ]
    log_path = work_dir / "console.log"
    with open(log_path, "w") as lf:
        proc = subprocess.run(
            cmd,
            cwd=work_dir,
            stdout=lf,
            stderr=subprocess.STDOUT,
            check=False
        )
    elapsed = time.monotonic() - t0
    if proc.returncode != 0 or not dcp_path.is_file():
        raise RuntimeError(
            f"OOC synthesis failed for '{module_name}' (rc={proc.returncode}); "
            f"see log: {log_path}"
        )
    return OocBlockResult(
        module=module_name,
        cache_key=cache_key,
        cache_hit=False,
        dcp_path=str(dcp_path.resolve()),
        stub_path=str(stub_path.resolve()),
        extracted_sv_path=str(extracted_path.resolve()),
        extracted_modules=mod_names,
        elapsed_sec=round(elapsed, 2),
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=(
            "Parallel SHA-256 content-addressed OOC synthesizer for heavy "
            "CoralNPU blocks."
        )
    )
    p.add_argument(
        "--sv",
        type=Path,
        action="append",
        required=True,
        help="Input SystemVerilog file(s) containing the target modules.",
    )
    p.add_argument(
        "--block",
        action="append",
        default=[],
        help=(
            "Verilog module name to synthesize OOC (repeatable, e.g. "
            "--block RvvCore --block SCore --block Vme). If omitted, "
            "auto-detects present blocks from: " +
            ", ".join(RECOMMENDED_BLOCKS)
        ),
    )
    p.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help=
        "Output directory for blackbox stubs, manifest JSON, and link Tcl.",
    )
    p.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=
        f"Content-addressed OOC DCP cache dir (default: {DEFAULT_CACHE_DIR}).",
    )
    p.add_argument(
        "--include-dir",
        type=Path,
        action="append",
        default=[],
        help="Verilog include directory (repeatable).",
    )
    p.add_argument(
        "--preset",
        choices=sorted(swap_ooc_module.PRESET_DEFINES),
        default="vector",
        help="Verilog macro preset (default: vector).",
    )
    p.add_argument(
        "--define",
        action="append",
        default=[],
        help="Additional KEY=VAL Verilog macro (repeatable).",
    )
    p.add_argument(
        "--part",
        default=DEFAULT_PART,
        help=f"Target Xilinx FPGA part (default: {DEFAULT_PART}).",
    )
    p.add_argument(
        "--profile",
        choices=["fast", "signoff"],
        default="fast",
        help="Synthesis directive profile (default: fast).",
    )
    p.add_argument(
        "--clock-mhz",
        type=float,
        default=50.0,
        help="OOC target clock frequency in MHz (default: 50.0).",
    )
    p.add_argument(
        "--clock-port",
        default="clock,clk,clk_i,io_clk",
        help=
        "Comma-separated candidate clock port names for OOC constraint (default: clock,clk,clk_i,io_clk).",
    )
    p.add_argument(
        "--no-muxf-remap",
        action="store_true",
        help="Disable post-synth MUXF* to LUT remapping.",
    )
    p.add_argument(
        "--no-extract",
        action="store_true",
        help=
        "Pass --sv directly to Vivado without transitive module extraction.",
    )
    p.add_argument(
        "--jobs",
        type=int,
        default=2,
        help="Number of concurrent Vivado OOC synthesis workers (default: 2).",
    )
    p.add_argument(
        "--threads-per-job",
        type=int,
        default=4,
        help="Vivado general.maxThreads per worker (default: 4).",
    )
    p.add_argument(
        "--vivado-bin",
        default="vivado",
        help="Vivado executable name or path (default: vivado).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help=
        "Extract SV, compute hashes, write stubs/Tcl/manifest without invoking Vivado.",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    resolve = swap_ooc_module._resolve_user_path

    sv_paths = [resolve(p) for p in args.sv]
    include_dirs = [resolve(p) for p in args.include_dir]
    out_dir = resolve(args.out_dir)
    cache_dir = resolve(args.cache_dir)
    if os.sep in args.vivado_bin:
        args.vivado_bin = str(resolve(Path(args.vivado_bin)))

    for p in sv_paths:
        if not p.is_file():
            print(f"ERROR: SV source not found: {p}", file=sys.stderr)
            return 1
    for d in include_dirs:
        if not d.is_dir():
            print(f"ERROR: Include dir not found: {d}", file=sys.stderr)
            return 1
    if args.jobs < 1 or args.threads_per_job < 1:
        print(
            "ERROR: --jobs and --threads-per-job must be >= 1.",
            file=sys.stderr
        )
        return 1

    if not args.dry_run:
        if (shutil.which(args.vivado_bin) is None
                and not Path(args.vivado_bin).is_file()):
            print(
                f"ERROR: Vivado executable not found: {args.vivado_bin}",
                file=sys.stderr,
            )
            return 1

    raw_sv_texts = [p.read_text() for p in sv_paths]
    blocks = list(args.block)
    if not blocks:
        combined = "\n".join(raw_sv_texts)
        for cand in RECOMMENDED_BLOCKS:
            if re.search(rf"\bmodule\s+{re.escape(cand)}\b", combined):
                blocks.append(cand)
        if not blocks:
            print(
                "ERROR: No --block specified and none of the recommended "
                f"blocks ({', '.join(RECOMMENDED_BLOCKS)}) were found in --sv.",
                file=sys.stderr,
            )
            return 1

    defines = list(swap_ooc_module.PRESET_DEFINES[args.preset])
    for extra in args.define:
        if extra not in defines:
            defines.append(extra)

    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    vivado_version = (
        "dry-run" if args.dry_run else detect_vivado_version(args.vivado_bin)
    )

    results: list[OocBlockResult] = []
    t_all = time.monotonic()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs
                                                   ) as pool:
            futures = {
                pool.submit(
                    _synthesize_single_block,
                    module_name=blk,
                    raw_sv_texts=raw_sv_texts,
                    sv_paths=sv_paths,
                    no_extract=args.no_extract,
                    include_dirs=include_dirs,
                    defines=defines,
                    part=args.part,
                    profile=args.profile,
                    clock_mhz=args.clock_mhz,
                    clock_port=args.clock_port,
                    muxf_remap=not args.no_muxf_remap,
                    cache_dir=cache_dir,
                    out_dir=out_dir,
                    threads=args.threads_per_job,
                    vivado_bin=args.vivado_bin,
                    vivado_version=vivado_version,
                    dry_run=args.dry_run,
                ):
                blk
                for blk in blocks
            }
            by_name: dict[str, OocBlockResult] = {}
            for fut in concurrent.futures.as_completed(futures):
                res = fut.result()
                by_name[res.module] = res
                status = (
                    "HIT" if res.cache_hit else (
                        "DRY-RUN"
                        if args.dry_run else f"BUILT ({res.elapsed_sec}s)"
                    )
                )
                print(
                    f"[OOC] {res.module:20s} key={res.cache_key} "
                    f"mods={len(res.extracted_modules):3d} status={status}"
                )
            results = [by_name[b] for b in blocks]
    except Exception as exc:  # pylint: disable=broad-except
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    manifest_path = out_dir / "ooc_manifest.json"
    manifest = {
        "part": args.part,
        "profile": args.profile,
        "clock_mhz": args.clock_mhz,
        "vivado_version": vivado_version,
        "total_elapsed_sec": round(time.monotonic() - t_all, 2),
        "blocks": [asdict(r) for r in results],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

    link_tcl = out_dir / "link_ooc_blocks.tcl"
    write_link_tcl(link_tcl, results)

    hits = sum(1 for r in results if r.cache_hit)
    print(
        f"[OOC] Completed {len(results)} block(s) ({hits} cache hit(s)) "
        f"-> {manifest_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
