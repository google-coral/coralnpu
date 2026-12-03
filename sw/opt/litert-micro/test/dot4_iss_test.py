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
"""Runs dot4_iss_test.elf (idea 1, #8, step 3) and checks its results."""

import os

from bazel_tools.tools.python.runfiles import runfiles
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

_SYMBOLS = [
    "done",
    "insn_mismatches",
    "lmul1_mismatches",
    "masked_mismatches",
    "mac_mismatches",
    "checks",
    "vwmacc_instret",
    "dot4_instret",
    "first_bad_count",
    "first_bad",
]

_ENCODINGS = [
    "vdot4a.vv", "vdot4au.vv", "vdot4asu.vv", "vdot4a.vx", "vdot4au.vx",
    "vdot4asu.vx", "vdot4aus.vx", "vdot4a.vv m1"
]


def _signed(value):
    return value - (1 << 32) if value >= 1 << 31 else value


@coralflow_test()
async def run_dot4_iss_test(fixture):
    r = runfiles.Create()
    elf_file = r.Rlocation(
        "coralnpu_hw/sw/opt/litert-micro/test/dot4_iss_test.elf"
    )
    if not os.path.exists(elf_file):
        raise FileNotFoundError(f"ELF file not found: {elf_file}")
    await fixture.load_elf_and_lookup_symbols(elf_file, _SYMBOLS)
    await fixture.run_to_halt(timeout_cycles=50_000_000)

    values = {
        s: await fixture.read_word(s)
        for s in _SYMBOLS
        if s != "first_bad"
    }
    for k in range(min(_signed(values["first_bad_count"]), 8)):
        rec = [
            _signed(
                await fixture.read_word("first_bad", offset=4 * (7 * k + j))
            ) for j in range(7)
        ]
        print(
            f"mismatch {_ENCODINGS[rec[0]]} i={rec[1]} vd={rec[2]} "
            f"a={rec[3] & 0xffffffff:#010x} b={rec[4] & 0xffffffff:#010x} "
            f"got={rec[5]} want={rec[6]}",
            flush=True
        )
    vwmacc = values["vwmacc_instret"]
    dot4 = values["dot4_instret"]
    print(
        f"MAC block instret: vwmacc.vx {vwmacc}, vdot4a.vx {dot4} "
        f"({vwmacc / max(dot4, 1):.2f}x fewer)",
        flush=True
    )
    assert values["done"] == 1, "program did not finish"
    assert _signed(values["checks"]) > 0, values
    assert _signed(values["insn_mismatches"]) == 0, values
    assert _signed(values["lmul1_mismatches"]) == 0, values
    assert _signed(values["masked_mismatches"]) == 0, values
    assert _signed(values["mac_mismatches"]) == 0, values
    assert dot4 < vwmacc, values


if __name__ == "__main__":
    coralflow_main()
