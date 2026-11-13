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
"""Synthesizes an OOC Verilog module and swaps it into a post-route Vivado DCP."""

import argparse
import bisect
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

DEFAULT_PART = "xcvu13p-fhga2104-2-e"
DEFAULT_DDR_PROC = (
    "i_ddr4/inst/u_ddr4_mem_intfc/u_ddr_cal_riu/mcs0/inst/microblaze_I"
)

PRESET_DEFINES: dict[str, list[str]] = {
    "matrix": [
        "USE_GENERIC=1",
        "FPGA_XILINX=1",
        "TB_SUPPORT=1",
        "VLEN_128=1",
        "ZVE32F_ON=1",
        "ZVT_ON=1",
        "ZVTBF16FMM_ON=1",
        "ZVTI16I32MM_ON=1",
    ],
    "vector": [
        "USE_GENERIC=1",
        "FPGA_XILINX=1",
        "TB_SUPPORT=1",
        "VLEN_128=1",
        "ZVE32F_ON=1",
    ],
    "none": [],
}

_MODULE_BLOCK_RE = re.compile(
    r"(?ms)^[ \t]*(?:\(\*.*?\*\)\s*)*(?:module|macromodule)\s+"
    r"(?:automatic\s+|static\s+)?([A-Za-z_][A-Za-z0-9_$]*)(?![A-Za-z0-9_$]).*?"
    r"(?<![A-Za-z0-9_$])endmodule(?![A-Za-z0-9_$])"
    r"(?:\s*:\s*[A-Za-z_][A-Za-z0-9_$]*)?"
)

_PACKAGE_BLOCK_RE = re.compile(
    r"(?ms)^[ \t]*package\s+([A-Za-z_][A-Za-z0-9_$]*)(?![A-Za-z0-9_$]).*?"
    r"(?<![A-Za-z0-9_$])endpackage(?![A-Za-z0-9_$])"
    r"(?:\s*:\s*[A-Za-z_][A-Za-z0-9_$]*)?"
)

_CIRCT_FILE_MARKER_RE = re.compile(
    r'(?m)^// ----- 8< ----- FILE "([^"]+)" ----- 8< -----[ \t]*\r?\n?'
)

# ChiselEmitter wraps verification/ sections by prepending `ifndef SYNTHESIS
# before the FILE marker; strip a dangling wrapper tail if a verification/
# section immediately follows an embedded header section.
_CHISEL_VERIF_WRAPPER_TAIL_RE = re.compile(
    r"(?:\r?\n)*[ \t]*`ifndef[ \t]+SYNTHESIS[ \t]*"
    r"//[^\n]*ChiselEmitter Verification Wrapper[^\n]*\Z"
)

_TOPLEVEL_IMPORT_RE = re.compile(
    r"(?m)^[ \t]*(import\s+[A-Za-z_][A-Za-z0-9_$]*\s*::[^;]+;)"
)

_TOPLEVEL_INCLUDE_RE = re.compile(r"(?m)^[ \t]*`include\b[^\n]*")
_INCLUDE_TARGET_RE = re.compile(r'`include\s+["<]([^">]+)[">]')
_TOPLEVEL_IFACE_RE = re.compile(
    r"(?m)^[ \t]*interface\s+[A-Za-z_][A-Za-z0-9_$]*\b"
)
_TOPLEVEL_TYPEDEF_RE = re.compile(r"(?m)^[ \t]*typedef\b")
_TOPLEVEL_DEFINE_RE = re.compile(
    r"(?m)^[ \t]*`define[ \t]+([A-Za-z_][A-Za-z0-9_$]*)([^\n]*)"
)
_IFNDEF_LINE_RE = re.compile(
    r"^[ \t]*`ifndef[ \t]+([A-Za-z_][A-Za-z0-9_$]*)[ \t]*$"
)

# CIRCT simulation-only randomization boilerplate macros emitted at file scope.
_CIRCT_SIM_DEFINES = frozenset({
    "RANDOMIZE",
    "ENABLE_INITIAL_REG_",
    "ENABLE_INITIAL_MEM_",
    "RANDOM",
    "INIT_RANDOM",
    "RANDOMIZE_DELAY",
    "INIT_RANDOM_PROLOG_",
})

_IDENT_RE = re.compile(
    r"(?<![A-Za-z0-9_$])([A-Za-z_][A-Za-z0-9_$]*)(?![A-Za-z0-9_$])"
)


@dataclass(frozen=True)
class SvModule:
    name: str
    raw_text: str
    clean_text: str
    order: int
    file_imports: tuple[str, ...] = ()


def strip_sv_comments_and_strings(text: str) -> str:
    """Replaces comments and string literal bodies with spaces while keeping newlines."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n
                                 and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
        elif ch == '"':
            out.append('"')
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            if i < n:
                out.append('"')
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_circt_sections(raw_file: str) -> list[tuple[str | None, str]]:
    """Splits a CIRCT-emitted SV file on FILE markers, if present."""
    matches = list(_CIRCT_FILE_MARKER_RE.finditer(raw_file))
    if not matches:
        return [(None, raw_file)]
    sections: list[tuple[str | None, str]] = []
    if matches[0].start() > 0:
        sections.append((None, raw_file[:matches[0].start()]))
    for idx, match in enumerate(matches):
        body_start = match.end()
        body_end = (
            matches[idx + 1].start() if idx +
            1 < len(matches) else len(raw_file)
        )
        sections.append((match.group(1), raw_file[body_start:body_end]))
    return sections


def _merge_spans(
    spans: list[tuple[int, int]],
) -> tuple[list[int], list[tuple[int, int]]]:
    """Merges possibly overlapping intervals and returns (starts, merged)."""
    if not spans:
        return [], []
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return [s for s, _ in merged], merged


def _in_spans(
    pos: int, starts: list[int], spans: list[tuple[int, int]]
) -> bool:
    idx = bisect.bisect_right(starts, pos) - 1
    return idx >= 0 and pos < spans[idx][1]


def _is_include_guard_define(
    clean_text: str, def_start: int, macro_name: str, macro_rhs: str
) -> bool:
    """Returns True for empty `ifndef GUARD / `define GUARD pairs."""
    if macro_rhs.strip():
        return False
    for line in reversed(clean_text[:def_start].splitlines()):
        if not line.strip():
            continue
        m = _IFNDEF_LINE_RE.match(line)
        return m is not None and m.group(1) == macro_name
    return False


def extract_transitive_sv(sv_texts: list[str],
                          top_module: str) -> tuple[str, list[str]]:
    """Extracts headers, packages, imports, and transitive modules for top_module."""
    preamble_chunks: list[str] = []
    seen_headers: set[str] = set()
    embedded_header_names: set[str] = set()
    seen_packages: set[str] = set()
    modules: dict[str, SvModule] = {}
    order_counter = 0

    uncovered_includes: set[str] = set()
    uncovered_kinds: set[str] = set()

    for raw_file in sv_texts:
        for section_path, section_text in _split_circt_sections(raw_file):
            if section_path is not None:
                norm_path = re.sub(r"^(?:\./)+", "", section_path.strip())
                if (norm_path.startswith("verification/")
                        or "/verification/" in norm_path):
                    continue
                if norm_path.endswith((".svh", ".vh")):
                    embedded_header_names.add(Path(norm_path).name)
                    if norm_path not in seen_headers:
                        seen_headers.add(norm_path)
                        stripped_hdr = _CHISEL_VERIF_WRAPPER_TAIL_RE.sub(
                            "", section_text.strip()
                        ).strip()
                        if stripped_hdr:
                            preamble_chunks.append(stripped_hdr)
                    continue

            clean_sec = strip_sv_comments_and_strings(section_text)
            raw_spans: list[tuple[int, int]] = []

            for pkg_match in _PACKAGE_BLOCK_RE.finditer(clean_sec):
                raw_spans.append((pkg_match.start(), pkg_match.end()))
                pkg_name = pkg_match.group(1)
                if pkg_name not in seen_packages:
                    seen_packages.add(pkg_name)
                    preamble_chunks.append(
                        section_text[pkg_match.start():pkg_match.end()]
                    )

            section_mod_matches = list(_MODULE_BLOCK_RE.finditer(clean_sec))
            for mod_match in section_mod_matches:
                raw_spans.append((mod_match.start(), mod_match.end()))

            span_starts, covered_spans = _merge_spans(raw_spans)

            section_imports: list[str] = []
            for imp_match in _TOPLEVEL_IMPORT_RE.finditer(clean_sec):
                if not _in_spans(imp_match.start(), span_starts,
                                 covered_spans):
                    imp_stmt = section_text[imp_match.start(1):imp_match.
                                            end(1)].strip()
                    if imp_stmt not in section_imports:
                        section_imports.append(imp_stmt)
            section_imports_tuple = tuple(section_imports)

            for mod_match in section_mod_matches:
                mod_name = mod_match.group(1)
                if "_Verification_Assert" in mod_name:
                    continue
                if mod_name in modules:
                    print(
                        f"WARNING: Duplicate module definition '{mod_name}' found; "
                        "using later definition.",
                        file=sys.stderr,
                    )
                raw_block = section_text[mod_match.start():mod_match.end()]
                clean_block = clean_sec[mod_match.start():mod_match.end()]
                modules[mod_name] = SvModule(
                    name=mod_name,
                    raw_text=raw_block,
                    clean_text=clean_block,
                    order=order_counter,
                    file_imports=section_imports_tuple,
                )
                order_counter += 1

            for inc_match in _TOPLEVEL_INCLUDE_RE.finditer(clean_sec):
                if not _in_spans(inc_match.start(), span_starts,
                                 covered_spans):
                    raw_inc = section_text[inc_match.start():inc_match.end()]
                    target_match = _INCLUDE_TARGET_RE.search(raw_inc)
                    target_name = (
                        Path(target_match.group(1)).name
                        if target_match else raw_inc.strip()
                    )
                    uncovered_includes.add(target_name)

            for iface_match in _TOPLEVEL_IFACE_RE.finditer(clean_sec):
                if not _in_spans(iface_match.start(), span_starts,
                                 covered_spans):
                    uncovered_kinds.add("interface")
                    break

            for td_match in _TOPLEVEL_TYPEDEF_RE.finditer(clean_sec):
                if not _in_spans(td_match.start(), span_starts, covered_spans):
                    uncovered_kinds.add("typedef")
                    break

            for def_match in _TOPLEVEL_DEFINE_RE.finditer(clean_sec):
                pos = def_match.start()
                if _in_spans(pos, span_starts, covered_spans):
                    continue
                macro_name = def_match.group(1)
                if macro_name in _CIRCT_SIM_DEFINES:
                    continue
                if _is_include_guard_define(clean_sec, pos, macro_name,
                                            def_match.group(2)):
                    continue
                uncovered_kinds.add("`define")
                break

    if uncovered_includes - embedded_header_names:
        uncovered_kinds.add("`include")
    if uncovered_kinds:
        kinds_str = ", ".join(sorted(uncovered_kinds))
        print(
            f"WARNING: Input SV contains file-level {kinds_str} declarations "
            "outside module/package blocks; pass --no-extract if OOC synthesis "
            "requires them.",
            file=sys.stderr,
        )

    if top_module not in modules:
        raise ValueError(
            f"Top module '{top_module}' was not found in the provided SV files."
        )

    needed: set[str] = {top_module}
    stack: list[str] = [top_module]
    while stack:
        curr = stack.pop()
        curr_mod = modules[curr]
        for ident_match in _IDENT_RE.finditer(curr_mod.clean_text):
            cand = ident_match.group(1)
            if cand != curr and cand in modules and cand not in needed:
                needed.add(cand)
                stack.append(cand)

    ordered_mods = sorted((modules[m] for m in needed), key=lambda m: m.order)
    file_imports: list[str] = []
    seen_imports: set[str] = set()
    for mod in ordered_mods:
        for imp_stmt in mod.file_imports:
            if imp_stmt not in seen_imports:
                seen_imports.add(imp_stmt)
                file_imports.append(imp_stmt)

    chunks = preamble_chunks + file_imports + [
        m.raw_text for m in ordered_mods
    ]
    return "\n\n".join(chunks) + "\n", [m.name for m in ordered_mods]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Synthesize a modified Verilog module Out-of-Context and swap it "
            "into a boundary-preserved post-route Vivado checkpoint."
        )
    )
    parser.add_argument(
        "--checkpoint",
        type=Path,
        required=True,
        help="Input post-route .dcp (or pre-locked shell .dcp).",
    )
    parser.add_argument(
        "--module",
        required=True,
        help=
        "Verilog module name to synthesize OOC and swap (for example, LsuV3).",
    )
    parser.add_argument(
        "--cell",
        default="",
        help=(
            "Optional hierarchical cell path in the checkpoint. Defaults to "
            "auto-detecting the unique cell with REF_NAME == --module."
        ),
    )
    parser.add_argument(
        "--sv",
        type=Path,
        action="append",
        default=[],
        help=(
            "SystemVerilog/Verilog source file(s) containing the updated "
            "module (required unless only --save-shell is specified)."
        ),
    )
    parser.add_argument(
        "--include-dir",
        type=Path,
        action="append",
        default=[],
        help="Optional Verilog include directory (may be repeated).",
    )
    parser.add_argument(
        "--preset",
        choices=sorted(PRESET_DEFINES.keys()),
        default="matrix",
        help="CoralNPU Nexus Verilog macro preset (default: matrix).",
    )
    parser.add_argument(
        "--define",
        action="append",
        default=[],
        help="Additional Verilog macro definition KEY=VAL (may be repeated).",
    )
    parser.add_argument(
        "--part",
        default=DEFAULT_PART,
        help=f"Target FPGA part (default: {DEFAULT_PART}).",
    )
    parser.add_argument(
        "--out-dcp",
        type=Path,
        default=None,
        help="Optional path to save the swapped and routed .dcp.",
    )
    parser.add_argument(
        "--out-bin",
        type=Path,
        default=None,
        help=(
            "Optional path to write the final SelectMAP .bin bitstream "
            "(also writes a sibling .bit file)."
        ),
    )
    parser.add_argument(
        "--save-shell",
        type=Path,
        default=None,
        help=(
            "Optional path to save the black-boxed, placement-locked shell .dcp "
            "so subsequent iterations skip black-boxing and lock_design."
        ),
    )
    parser.add_argument(
        "--pblock",
        default="",
        help=(
            "Optional Pblock range for the swapped module (for example, "
            "CLOCKREGION_X0Y12:CLOCKREGION_X7Y15), or 'none' to disable Pblock "
            "confinement. Defaults to automatic SLR confinement on multi-SLR "
            "devices."
        ),
    )
    parser.add_argument(
        "--directive",
        choices=["RuntimeOptimized", "Quick", "Default"],
        default="RuntimeOptimized",
        help=(
            "Vivado directive for incremental place_design and route_design "
            "(default: RuntimeOptimized for timing-driven P&R and hold fixing; "
            "use Quick for fastest non-timing-driven turnaround)."
        ),
    )
    parser.add_argument(
        "--place-directive",
        choices=["RuntimeOptimized", "Quick", "Default"],
        default=None,
        help="Optional directive override specifically for place_design.",
    )
    parser.add_argument(
        "--route-directive",
        choices=["RuntimeOptimized", "Quick", "Default"],
        default=None,
        help="Optional directive override specifically for route_design.",
    )
    parser.add_argument(
        "--mmi",
        type=Path,
        default=None,
        help=
        "Optional memories.mmi file for DDR4 MicroBlaze updatemem stitching.",
    )
    parser.add_argument(
        "--elf",
        type=Path,
        default=None,
        help="Optional calibration_ddr.elf file for DDR4 updatemem stitching.",
    )
    parser.add_argument(
        "--ddr-proc",
        default=DEFAULT_DDR_PROC,
        help="Processor instance path passed to updatemem.",
    )
    parser.add_argument(
        "--no-extract",
        action="store_true",
        help=
        "Pass --sv files directly to Vivado without transitive module extraction.",
    )
    parser.add_argument(
        "--vivado-bin",
        default="vivado",
        help="Vivado executable name or path (default: vivado).",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="Optional working directory (preserved if specified).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=
        "Prepare extracted RTL and Vivado Tcl config without invoking Vivado.",
    )
    return parser.parse_args(argv)


def _tcl_quote(val: str) -> str:
    """Safely quotes an arbitrary Python string as a single Tcl word."""
    if not val:
        return "{}"
    # Brace-quoting is literal in Tcl unless the value contains braces,
    # newlines, or a trailing backslash (which would escape the closing brace).
    if ("{" not in val and "}" not in val and "\n" not in val
            and "\r" not in val and not val.endswith("\\")):
        return "{" + val + "}"
    escaped = (
        val.replace("\\",
                    "\\\\").replace('"', '\\"').replace("$", "\\$").replace(
                        "[", "\\["
                    ).replace("]", "\\]").replace("\n",
                                                  "\\n").replace("\r", "\\r")
    )
    return '"' + escaped + '"'


def write_vivado_config_tcl(
    cfg_path: Path,
    *,
    checkpoint: Path,
    module_name: str,
    cell_path: str,
    sv_files: list[Path],
    include_dirs: list[Path],
    defines: list[str],
    part: str,
    ooc_dcp: Path,
    ooc_edf: Path,
    pblock: str,
    place_directive: str,
    route_directive: str,
    save_shell: Path | None,
    out_dcp: Path | None,
    out_bin: Path | None,
    mmi: Path | None,
    elf: Path | None,
    ddr_proc: str,
) -> None:
    """Writes Tcl configuration variables consumed by swap_ooc_module.tcl."""
    lines = [
        "# Auto-generated configuration for swap_ooc_module.tcl",
        f"set ::ECO_CHECKPOINT {_tcl_quote(str(checkpoint.resolve()))}",
        f"set ::ECO_MODULE {_tcl_quote(module_name)}",
        f"set ::ECO_CELL {_tcl_quote(cell_path)}",
        f"set ::ECO_PART {_tcl_quote(part)}",
        f"set ::ECO_OOC_DCP {_tcl_quote(str(ooc_dcp.resolve()))}",
        f"set ::ECO_OOC_EDF {_tcl_quote(str(ooc_edf.resolve()))}",
        f"set ::ECO_PBLOCK {_tcl_quote(pblock)}",
        f"set ::ECO_PLACE_DIRECTIVE {_tcl_quote(place_directive)}",
        f"set ::ECO_ROUTE_DIRECTIVE {_tcl_quote(route_directive)}",
        "set ::ECO_SV_FILES [list " +
        " ".join(_tcl_quote(str(p.resolve())) for p in sv_files) + "]",
        "set ::ECO_INCLUDE_DIRS [list " +
        " ".join(_tcl_quote(str(p.resolve())) for p in include_dirs) + "]",
        "set ::ECO_DEFINES [list " + " ".join(_tcl_quote(d)
                                              for d in defines) + "]",
        f"set ::ECO_SAVE_SHELL {_tcl_quote(str(save_shell.resolve()) if save_shell else '')}",
        f"set ::ECO_OUT_DCP {_tcl_quote(str(out_dcp.resolve()) if out_dcp else '')}",
        f"set ::ECO_OUT_BIN {_tcl_quote(str(out_bin.resolve()) if out_bin else '')}",
        f"set ::ECO_MMI {_tcl_quote(str(mmi.resolve()) if mmi else '')}",
        f"set ::ECO_ELF {_tcl_quote(str(elf.resolve()) if elf else '')}",
        f"set ::ECO_DDR_PROC {_tcl_quote(ddr_proc)}",
    ]
    cfg_path.write_text("\n".join(lines) + "\n")


def _resolve_user_path(path: Path) -> Path:
    """Resolves relative CLI paths against BUILD_WORKING_DIRECTORY under bazel run."""
    if path.is_absolute():
        return path
    bwd = os.environ.get("BUILD_WORKING_DIRECTORY")
    if bwd:
        return Path(bwd) / path
    return path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    args.checkpoint = _resolve_user_path(args.checkpoint)
    args.sv = [_resolve_user_path(p) for p in args.sv]
    args.include_dir = [_resolve_user_path(p) for p in args.include_dir]
    if args.out_dcp is not None:
        args.out_dcp = _resolve_user_path(args.out_dcp)
    if args.out_bin is not None:
        args.out_bin = _resolve_user_path(args.out_bin)
    if args.save_shell is not None:
        args.save_shell = _resolve_user_path(args.save_shell)
    if args.mmi is not None:
        args.mmi = _resolve_user_path(args.mmi)
    if args.elf is not None:
        args.elf = _resolve_user_path(args.elf)
    if args.work_dir is not None:
        args.work_dir = _resolve_user_path(args.work_dir)
    if os.sep in args.vivado_bin:
        args.vivado_bin = str(_resolve_user_path(Path(args.vivado_bin)))

    if args.out_dcp is None and args.out_bin is None and args.save_shell is None:
        print(
            "ERROR: Specify at least one output (--out-bin, --out-dcp, or --save-shell).",
            file=sys.stderr,
        )
        return 1

    shell_only = args.out_dcp is None and args.out_bin is None
    if not shell_only and not args.sv:
        print(
            "ERROR: --sv is required when generating --out-dcp or --out-bin.",
            file=sys.stderr,
        )
        return 1
    if not args.checkpoint.is_file():
        print(
            f"ERROR: Checkpoint not found: {args.checkpoint}", file=sys.stderr
        )
        return 1
    for sv_path in args.sv:
        if not sv_path.is_file():
            print(f"ERROR: SV source not found: {sv_path}", file=sys.stderr)
            return 1
    for inc_dir in args.include_dir:
        if not inc_dir.is_dir():
            print(
                f"ERROR: Include directory not found: {inc_dir}",
                file=sys.stderr,
            )
            return 1
    if (args.mmi is None) != (args.elf is None):
        print(
            "ERROR: --mmi and --elf must be provided together when stitching DDR4 FW.",
            file=sys.stderr,
        )
        return 1
    if args.mmi is not None and not args.mmi.is_file():
        print(f"ERROR: MMI file not found: {args.mmi}", file=sys.stderr)
        return 1
    if args.elf is not None and not args.elf.is_file():
        print(f"ERROR: ELF file not found: {args.elf}", file=sys.stderr)
        return 1
    if args.out_bin is not None and args.out_bin.suffix.lower() == ".bit":
        print(
            f"ERROR: --out-bin must not end in '.bit' (collides with sibling "
            f".bit output): {args.out_bin}",
            file=sys.stderr,
        )
        return 1

    defines: list[str] = list(PRESET_DEFINES[args.preset])
    for extra_def in args.define:
        if extra_def not in defines:
            defines.append(extra_def)

    place_directive = args.place_directive or args.directive
    route_directive = args.route_directive or args.directive

    temp_ctx = None
    if args.work_dir is not None:
        work_dir = args.work_dir
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix=f"eco_{args.module}_")
        work_dir = Path(temp_ctx.name)

    try:
        if shell_only:
            synth_sv_files = []
        elif args.no_extract:
            synth_sv_files = list(args.sv)
        else:
            raw_texts = [p.read_text() for p in args.sv]
            extracted_sv, mod_names = extract_transitive_sv(
                raw_texts, args.module
            )
            extracted_path = work_dir / f"{args.module}_extracted.sv"
            extracted_path.write_text(extracted_sv)
            print(
                f"Extracted {len(mod_names)} module(s) "
                f"({len(extracted_sv.splitlines())} lines) -> {extracted_path}: "
                f"{', '.join(mod_names)}"
            )
            synth_sv_files = [extracted_path]

        cfg_tcl = work_dir / "eco_swap_config.tcl"
        ooc_dcp = work_dir / f"{args.module}_ooc.dcp"
        ooc_edf = work_dir / f"{args.module}_ooc.edf"
        write_vivado_config_tcl(
            cfg_tcl,
            checkpoint=args.checkpoint,
            module_name=args.module,
            cell_path=args.cell,
            sv_files=synth_sv_files,
            include_dirs=args.include_dir,
            defines=defines,
            part=args.part,
            ooc_dcp=ooc_dcp,
            ooc_edf=ooc_edf,
            pblock=args.pblock,
            place_directive=place_directive,
            route_directive=route_directive,
            save_shell=args.save_shell,
            out_dcp=args.out_dcp,
            out_bin=args.out_bin,
            mmi=args.mmi,
            elf=args.elf,
            ddr_proc=args.ddr_proc,
        )

        driver_tcl = Path(__file__).resolve().parent / "swap_ooc_module.tcl"
        if not driver_tcl.is_file():
            print(
                f"ERROR: Vivado Tcl driver not found: {driver_tcl}",
                file=sys.stderr,
            )
            return 1
        if args.dry_run:
            if temp_ctx is not None:
                print(
                    "Dry run complete (temporary working directory cleaned up "
                    "on exit; pass --work-dir to inspect generated artifacts)."
                )
            else:
                print(f"Dry run complete. Config written to: {cfg_tcl}")
            return 0

        if shutil.which(args.vivado_bin
                        ) is None and not Path(args.vivado_bin).is_file():
            print(
                f"ERROR: Vivado executable not found: {args.vivado_bin}",
                file=sys.stderr,
            )
            return 1

        cmd = [
            args.vivado_bin,
            "-mode",
            "batch",
            "-nojournal",
            "-nolog",
            "-notrace",
            "-source",
            str(driver_tcl),
            "-tclargs",
            str(cfg_tcl),
        ]
        print("Running:", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=work_dir, check=False)
        return proc.returncode
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


if __name__ == "__main__":
    sys.exit(main())
