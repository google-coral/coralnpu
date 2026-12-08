# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Reads the results of fpga/sw/f2_mobilenet.cc (#16).

The layout of struct F2Mnet is kept here. `parse` takes the raw bytes of f2_mnet (from the npusim
test, or from `f2_loader --read_data_addr=<f2_mnet> --read_data_size=SIZE` on F2), `check`
lists what is wrong with them, and `report` formats them.

    python3 f2_mobilenet.py results.bin
"""

import struct
import sys

MAGIC = 0x4D4E4554
MAX_LAYERS = 32
_HEADER = struct.Struct("<11I8b")
_ARRAYS = [("is_dw", "i"), ("bytes", "i"), ("layer_cycles", "I"),
           ("equal", "i"), ("plus_one", "i"), ("other", "i")]
# Stall counters (#59), in the order of sw/utils/perf_counters.h.
PERF_COUNTERS = [
    "memStall", "lsuFull", "tcmWait", "extWait", "fetchWait", "vecDataWait",
    "noDispatch", "rvvFull"
]
_PERF = struct.Struct(f"<I{2 * len(PERF_COUNTERS)}I")
_PERF_ARRAYS = ["layer_mem_stall", "layer_ext_wait", "layer_no_dispatch"]
# Power soak (#17): runs, cycles lo and hi, runs with a wrong checksum.
_SOAK = struct.Struct("<4I")
SIZE = (
    _HEADER.size + len(_ARRAYS) * 4 * MAX_LAYERS + _PERF.size +
    len(_PERF_ARRAYS) * 4 * MAX_LAYERS + _SOAK.size
)
CLOCK_HZ = 50_000_000  # the core clock on F2


def parse(blob):
    if len(blob) < SIZE:
        raise ValueError(f"f2_mnet: {len(blob)} bytes, expected {SIZE}")
    h = _HEADER.unpack_from(blob, 0)
    r = {
        "magic": h[0],
        "stage": h[1],
        "layers": h[2],
        "cycles": h[3] | h[4] << 32,
        "instret": h[5] | h[6] << 32,
        "checksum_timed": h[7],
        "checksum_checked": h[8],
        "total_plus_one": h[9],
        "total_other": h[10],
        "output": list(h[11:19]),
    }
    off = _HEADER.size
    for name, fmt in _ARRAYS:
        r[name] = list(struct.unpack_from(f"<{MAX_LAYERS}{fmt}", blob, off))
        off += 4 * MAX_LAYERS
    p = _PERF.unpack_from(blob, off)
    off += _PERF.size
    r["perf_valid"] = p[0] == 1
    r["perf"] = {
        name: p[1 + 2 * i] | p[2 + 2 * i] << 32
        for i, name in enumerate(PERF_COUNTERS)
    }
    for name in _PERF_ARRAYS:
        r[name] = list(struct.unpack_from(f"<{MAX_LAYERS}I", blob, off))
        off += 4 * MAX_LAYERS
    s = _SOAK.unpack_from(blob, off)
    r["soak_runs"] = s[0]
    r["soak_cycles"] = s[1] | s[2] << 32
    r["soak_bad"] = s[3]
    return r


def check(r, soak=0):
    """Lists what is wrong. With soak=N, expects a power soak of N runs instead of pass 2."""
    errors = []
    if r["magic"] != MAGIC:
        errors.append(f"magic {r['magic']:#x}: the program did not start")
    if soak:
        if r["stage"] != 6:
            errors.append(f"stage {r['stage']:#x}: the soak did not finish")
        if r["soak_runs"] != soak:
            errors.append(f"soak: {r['soak_runs']} of {soak} runs")
        if r["soak_bad"]:
            errors.append(
                f"soak: {r['soak_bad']} runs with a wrong output checksum"
            )
        return errors
    if r["stage"] != 4:
        errors.append(f"stage {r['stage']:#x}: the program did not finish")
    if r["layers"] == 0:
        errors.append("no conv or depthwise layer ran")
    bad = [k for k in range(r["layers"]) if r["other"][k] != 0]
    if bad:
        errors.append(
            f"layers differing from TFLite other than by #23 ties: {bad}"
        )
    if r["checksum_timed"] != r["checksum_checked"]:
        errors.append(
            f"checksums differ: timed {r['checksum_timed']:#010x}, "
            f"checked {r['checksum_checked']:#010x}"
        )
    return errors


def report(r):
    n = r["layers"]
    lines = [
        f"f2_mobilenet: {r['cycles']} cycles, {r['instret']} instructions "
        f"(Invoke, optimized kernels)",
        f"  output checksum {r['checksum_timed']:#010x} (checked pass "
        f"{r['checksum_checked']:#010x}), first bytes {r['output']}",
        f"  {n} conv/dw layers, {sum(r['bytes'][:n])} bytes checked against "
        f"TFLite: +1 (#23 ties) {r['total_plus_one']}, other {r['total_other']}",
    ]
    if r["soak_runs"]:
        lines.append(
            f"  soak: {r['soak_runs']} runs, {r['soak_cycles']} cycles "
            f"({r['soak_cycles'] / CLOCK_HZ:.1f} s at 50 MHz), "
            f"{r['soak_bad']} with a wrong checksum"
        )
    if r["perf_valid"]:
        cyc = max(r["cycles"], 1)
        lines.append(
            "  stalls (Invoke): " + ", ".join(
                f"{name} {v} ({100.0 * v / cyc:.1f}%)"
                for name, v in r["perf"].items()
            )
        )
    conv_dw = sum(r["layer_cycles"][:n])
    lines.append(
        f"  conv/dw cycles {conv_dw} ({100.0 * conv_dw / max(r['cycles'], 1):.1f}% "
        f"of the model)"
    )
    for k in range(n):
        lines.append(
            f"  layer {k:2d} {'dw  ' if r['is_dw'][k] else 'conv'} "
            f"cycles {r['layer_cycles'][k]:10d} bytes {r['bytes'][k]:7d} "
            f"equal {r['equal'][k]:7d} +1 {r['plus_one'][k]:5d} "
            f"other {r['other'][k]}" + (
                f" memStall {r['layer_mem_stall'][k]} "
                f"extWait {r['layer_ext_wait'][k]} "
                f"noDispatch {r['layer_no_dispatch'][k]}"
                if r["perf_valid"] else ""
            )
        )
    return "\n".join(lines)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: f2_mobilenet.py <f2_mnet bytes>")
    with open(sys.argv[1], "rb") as f:
        r = parse(f.read())
    print(report(r))
    errors = check(r)
    if errors:
        raise SystemExit("FAIL:\n  " + "\n  ".join(errors))
    print("PASS")


if __name__ == "__main__":
    main()
