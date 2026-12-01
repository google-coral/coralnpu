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
"""Verifies byte-level determinism of Chisel RTL emitters under perturbations.

Runs a Chisel emitter binary in parallel across a baseline configuration and a
combined perturbation (monotonic identity hashes via -XX:hashCode=3, SerialGC,
non-UTC timezone, LC_ALL=C, FIRTOOL_ENABLE_THREADING=1, and alternate cwd/tmp
paths), then asserts every emitted artifact (.sv, .zip, headers) is
byte-identical and free of timezone-dependent ZIP UT extra fields.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import difflib
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Sequence
import zipfile

_MODULE_RE = re.compile(r"^(module|interface|package)\s+(\w+)\b", re.MULTILINE)
_EXTENDED_TIMESTAMP_EXTRA_ID = b"UT"


@dataclass(frozen=True)
class Perturbation:
    """Single execution environment perturbation for determinism testing."""

    name: str
    jvm_flags: tuple[str, ...] = ()
    env_overrides: tuple[tuple[str, str], ...] = ()
    alt_cwd: bool = False


DEFAULT_PERTURBATIONS: tuple[Perturbation, ...] = (
    Perturbation(
        name="baseline",
        env_overrides=(
            ("TZ", "UTC"),
            ("LC_ALL", "C.UTF-8"),
            ("FIRTOOL_ENABLE_THREADING", "0"),
        ),
    ),
    Perturbation(
        name="perturbed_hash_gc_env_path_firtool",
        jvm_flags=(
            # Switch identity hash from HotSpot xorshift (mode 5) to monotonic
            # sequence (mode 3) and GC from G1GC to SerialGC, while overriding
            # JVM timezone to ensure ZIP timestamps stay timezone-independent.
            "--jvm_flag=-XX:+UnlockExperimentalVMOptions",
            "--jvm_flag=-XX:hashCode=3",
            "--jvm_flag=-XX:+UseSerialGC",
            "--jvm_flag=-Duser.timezone=America/Los_Angeles",
        ),
        env_overrides=(
            ("TZ", "America/Los_Angeles"),
            ("LC_ALL", "C"),
            ("LANG", "C"),
            # Verify ChiselEmitter itself enforces --mlir-disable-threading.
            ("FIRTOOL_ENABLE_THREADING", "1"),
        ),
        alt_cwd=True,
    ),
)


def sha256_file(path: Path) -> str:
    """Computes the SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def split_sv_sections(text: str) -> dict[str, str]:
    """Splits monolithic SystemVerilog text by module/interface/package."""
    sections: dict[str, str] = {}
    matches = list(_MODULE_RE.finditer(text))
    if not matches:
        return {"<file>": text}
    sections["<preamble>"] = text[:matches[0].start()]
    for idx, match in enumerate(matches):
        base_key = f"{match.group(1)} {match.group(2)}"
        key = base_key
        suffix = 1
        while key in sections:
            suffix += 1
            key = f"{base_key}#{suffix}"
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections[key] = text[match.start():end]
    return sections


def check_zip_metadata(zip_path: Path) -> list[str]:
    """Checks that ZIP entries omit timezone-dependent UT extra fields."""
    errors: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if _has_ut_extra_field(info.extra):
                errors.append(
                    f"{zip_path.name}:{info.filename} contains 0x5455 (UT) "
                    f"extended timestamp extra field ({info.extra.hex()}), "
                    "which is timezone-dependent in OpenJDK ZipOutputStream."
                )
    return errors


def _has_ut_extra_field(extra: bytes) -> bool:
    """Parses ZIP extra field header blocks looking for 0x5455 ('UT')."""
    pos = 0
    while pos + 4 <= len(extra):
        header_id = extra[pos:pos + 2]
        size = int.from_bytes(extra[pos + 2:pos + 4], "little")
        if header_id == _EXTENDED_TIMESTAMP_EXTRA_ID:
            return True
        pos += 4 + size
    return False


def format_sv_diff(
    base_path: Path,
    other_path: Path,
    other_name: str,
    max_sections: int = 5,
    max_lines_per_section: int = 20,
) -> str:
    """Produces a compact module-grouped diff between two SystemVerilog files."""
    base_sections = split_sv_sections(
        base_path.read_text(encoding="utf-8", errors="replace")
    )
    other_sections = split_sv_sections(
        other_path.read_text(encoding="utf-8", errors="replace")
    )
    all_keys = list(
        dict.
        fromkeys(list(base_sections.keys()) + list(other_sections.keys()))
    )
    changed = [
        k for k in all_keys if base_sections.get(k) != other_sections.get(k)
    ]
    lines = [f"  Changed SV sections ({len(changed)}): {changed[:10]}"]
    for key in changed[:max_sections]:
        lines.append(f"  --- section: {key}")
        diff = list(
            difflib.unified_diff(
                base_sections.get(key, "").splitlines(),
                other_sections.get(key, "").splitlines(),
                fromfile="baseline",
                tofile=other_name,
                n=1,
            )
        )
        for dl in diff[:max_lines_per_section]:
            lines.append(f"    {dl}")
        if len(diff) > max_lines_per_section:
            lines.append(
                f"    ... ({len(diff) - max_lines_per_section} more lines)"
            )
    return "\n".join(lines)


def format_zip_diff(base_path: Path, other_path: Path) -> str:
    """Summarizes structural differences between two ZIP archives."""
    with zipfile.ZipFile(base_path, "r") as zb, zipfile.ZipFile(other_path,
                                                                "r") as zo:
        b_infos = zb.infolist()
        o_infos = zo.infolist()
        b_names = [i.filename for i in b_infos]
        o_names = [i.filename for i in o_infos]
        if b_names != o_names:
            return f"  ZIP entry list/order differs: {b_names} vs {o_names}"
        diffs = []
        for bi, oi in zip(b_infos, o_infos):
            b_data = zb.read(bi.filename)
            o_data = zo.read(oi.filename)
            if b_data != o_data:
                diffs.append(f"  ZIP entry content differs: {bi.filename}")
            elif (bi.date_time, bi.extra, bi.compress_type) != (
                    oi.date_time,
                    oi.extra,
                    oi.compress_type,
            ):
                diffs.append(
                    f"  ZIP entry metadata differs ({bi.filename}): "
                    f"base=({bi.date_time}, extra={bi.extra.hex()}) vs "
                    f"other=({oi.date_time}, extra={oi.extra.hex()})"
                )
        if diffs:
            return "\n".join(diffs[:10])
        return "  ZIP entries and metadata match; raw compressed bytes differ."


def compare_outputs(
    run_dirs: dict[str, Path],
    expected_outs: Sequence[str],
    baseline_name: str = "baseline",
) -> list[str]:
    """Compares expected output artifacts across perturbation runs."""
    errors: list[str] = []
    base_dir = run_dirs[baseline_name]

    for rel_out in expected_outs:
        base_file = base_dir / rel_out
        if not base_file.is_file():
            errors.append(
                f"[{baseline_name}] Missing expected output: {rel_out}"
            )
            continue
        base_sha = sha256_file(base_file)
        if base_file.suffix == ".zip":
            errors.extend(check_zip_metadata(base_file))

        for run_name, run_dir in run_dirs.items():
            if run_name == baseline_name:
                continue
            other_file = run_dir / rel_out
            if not other_file.is_file():
                errors.append(
                    f"[{run_name}] Missing expected output: {rel_out}"
                )
                continue
            if other_file.suffix == ".zip":
                errors.extend(check_zip_metadata(other_file))
            other_sha = sha256_file(other_file)
            if other_sha != base_sha:
                msg = (
                    f"Non-deterministic output '{rel_out}': "
                    f"{baseline_name}={base_sha[:16]} vs "
                    f"{run_name}={other_sha[:16]}"
                )
                if other_file.suffix in (".sv", ".v"):
                    msg += "\n" + format_sv_diff(
                        base_file, other_file, run_name
                    )
                elif other_file.suffix == ".zip":
                    msg += "\n" + format_zip_diff(base_file, other_file)
                errors.append(msg)
    return errors


def _build_run_env(
    firtool_dir: Path,
    tmp_dir: Path,
    base_env: dict[str, str],
    perturbation: Perturbation,
) -> dict[str, str]:
    env = {
        "PATH": base_env.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "CHISEL_FIRTOOL_PATH": str(firtool_dir),
        "TMPDIR": str(tmp_dir),
        "TEST_TMPDIR": str(tmp_dir),
    }
    # Preserve Bazel runfiles pointers so alt_cwd runs still locate JARs/JDK.
    for key in (
            "RUNFILES_DIR",
            "RUNFILES_MANIFEST_FILE",
            "JAVA_RUNFILES",
            "TEST_SRCDIR",
    ):
        if key in base_env and base_env[key]:
            env[key] = os.path.abspath(base_env[key])
    for key, val in perturbation.env_overrides:
        env[key] = val
    return env


def run_determinism_check(
    gen_binary: Path,
    firtool_bin: Path,
    expected_outs: Sequence[str],
    gen_flags: Sequence[str],
    perturbations: Sequence[Perturbation] = DEFAULT_PERTURBATIONS,
) -> list[str]:
    """Executes gen_binary under each perturbation and compares all outputs."""
    # Keep runfiles symlinks intact so wrapper scripts locate sibling runfiles.
    gen_abs = Path(os.path.abspath(str(gen_binary)))
    firtool_dir = Path(os.path.abspath(str(firtool_bin))).parent
    orig_cwd = Path(os.getcwd()).resolve()
    base_env = dict(os.environ)

    test_tmpdir = os.environ.get("TEST_TMPDIR")
    owns_root_tmp = not bool(test_tmpdir)
    root_tmp = Path(
        test_tmpdir if test_tmpdir else tempfile.mkdtemp(prefix="chisel_det_")
    )
    work_root = root_tmp / "chisel_determinism_work"
    try:
        if work_root.exists():
            shutil.rmtree(work_root)
        work_root.mkdir(parents=True)

        def _run_one(
            idx_pert: tuple[int, Perturbation]
        ) -> tuple[str, Path | None, str | None]:
            idx, pert = idx_pert
            if pert.alt_cwd:
                out_dir = work_root / f"nested_{idx}" / pert.name / "out"
                tmp_dir = work_root / f"nested_{idx}" / pert.name / "tmp"
                cwd_dir = work_root / f"nested_{idx}" / pert.name / "cwd"
                cwd_dir.mkdir(parents=True)
            else:
                out_dir = work_root / pert.name / "out"
                tmp_dir = work_root / pert.name / "tmp"
                cwd_dir = orig_cwd
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir.mkdir(parents=True, exist_ok=True)

            env = _build_run_env(firtool_dir, tmp_dir, base_env, pert)
            cmd = ([
                str(gen_abs),
                f"--jvm_flag=-Djava.io.tmpdir={tmp_dir}",
            ] + list(pert.jvm_flags) + [f"--target-dir={out_dir}"] +
                   list(gen_flags))
            proc = subprocess.run(
                cmd,
                cwd=str(cwd_dir),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if proc.returncode != 0:
                return (
                    pert.name,
                    None,
                    f"[{pert.name}] Emitter exited with code "
                    f"{proc.returncode}.\n"
                    f"Command: {' '.join(cmd)}\n"
                    f"Stdout:\n{proc.stdout[-1000:]}\n"
                    f"Stderr:\n{proc.stderr[-1000:]}",
                )
            return (pert.name, out_dir, None)

        run_dirs: dict[str, Path] = {}
        max_workers = max(1, min(len(perturbations), 2))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(_run_one, enumerate(perturbations)))
        for name, out_dir, err in results:
            if err is not None:
                return [err]
            assert out_dir is not None
            run_dirs[name] = out_dir

        return compare_outputs(
            run_dirs=run_dirs,
            expected_outs=expected_outs,
            baseline_name=perturbations[0].name,
        )
    finally:
        if owns_root_tmp:
            shutil.rmtree(root_tmp, ignore_errors=True)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify byte-level determinism of a Chisel RTL emitter."
    )
    parser.add_argument(
        "--gen-binary",
        required=True,
        type=Path,
        help="Path to the Chisel emitter scala_binary.",
    )
    parser.add_argument(
        "--firtool",
        required=True,
        type=Path,
        help="Path to the hermetic firtool wrapper executable.",
    )
    parser.add_argument(
        "--out",
        action="append",
        dest="outs",
        required=True,
        help="Expected output filename under --target-dir (repeatable).",
    )
    parser.add_argument(
        "--gen-flag",
        action="append",
        dest="gen_flags",
        default=[],
        help="Flag forwarded to the Chisel emitter (repeatable).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    expanded_flags: list[str] = []
    for flag in args.gen_flags:
        for tok in flag.split(" "):
            if tok:
                expanded_flags.append(tok)

    errors = run_determinism_check(
        gen_binary=args.gen_binary,
        firtool_bin=args.firtool,
        expected_outs=args.outs,
        gen_flags=expanded_flags,
    )
    if errors:
        print("FAIL: Chisel determinism check failed:", file=sys.stderr)
        for err in errors:
            print(err, file=sys.stderr)
        return 1

    print(
        f"PASS: Verified byte-identical outputs ({', '.join(args.outs)}) "
        f"across {len(DEFAULT_PERTURBATIONS)} perturbations."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
