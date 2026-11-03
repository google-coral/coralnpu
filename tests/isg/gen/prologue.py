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
"""Prologue generator for CoralNPU ISG tests."""

from typing import List

from tests.isg.gen.constraints import DATA_BASE_REG

NUM_FPRS = 32
NUM_GPRS = 32


def generate_prologue(
    traps_enabled: bool = False,
    enable_vector: bool = False,
    enable_matrix: bool = False,
    base_reg: int = DATA_BASE_REG,
) -> List[str]:
    """Generates architectural state normalization and base setup prologue."""
    lines: List[str] = [
        ".section .text",
        ".balign 4",
        ".global _start",
        ".type _start, @function",
        "_start:",
        "    # Zero .bss (isg_scratch, isg_trap_save). This _start overrides the",
        "    # CRT's weak _start, so nothing else clears it; without this, RTL TCM",
        "    # contents and ISS zero-initialized memory could disagree on loads.",
        "    # __bss_start__ is 16-byte aligned by the linker script. Words are",
        "    # cleared up to the word-aligned end, then any byte tail.",
        ".option push",
        ".option norelax",
        "    la   x1, __bss_start__",
        "    la   x2, __bss_end__",
        ".option pop",
        "    andi x3, x2, -4",
        "    bgeu x1, x3, 2f",
        "1:",
        "    sw   x0, 0(x1)",
        "    addi x1, x1, 4",
        "    bltu x1, x3, 1b",
        "2:",
        "    bgeu x1, x2, 4f",
        "3:",
        "    sb   x0, 0(x1)",
        "    addi x1, x1, 1",
        "    bltu x1, x2, 3b",
        "4:",
        "",
        f"    # Architectural GPR normalization (zero x1..x31 except x{base_reg})",
    ]
    for reg in range(1, NUM_GPRS):
        if reg != base_reg:
            lines.append(f"    li   x{reg}, 0")

    lines.append("")
    lines.append("    # Enable FPU (FS=01) in mstatus")
    lines.append("    li   x1, 0x00002000")
    lines.append("    csrs mstatus, x1")
    lines.append("")
    lines.append("    # FPR normalization (zero f0..f31 and clear fcsr)")
    for freg in range(NUM_FPRS):
        lines.append(f"    fmv.w.x f{freg}, x0")
    lines.append("    csrw fcsr, x0")
    lines.append("    li   x1, 0")

    if enable_vector:
        lines.append("")
        lines.append("    # Enable Vector (VS=01) in mstatus")
        lines.append("    li   x1, 0x00000200")
        lines.append("    csrs mstatus, x1")
        lines.append("")
        lines.append(
            "    # Vector register normalization (zero v0..v31 with m8)"
        )
        lines.append("    vsetvli  x1, x0, e32, m8, tu, mu")
        lines.append("    vmv.v.i  v0, 0")
        lines.append("    vmv.v.i  v8, 0")
        lines.append("    vmv.v.i  v16, 0")
        lines.append("    vmv.v.i  v24, 0")
        lines.append("    csrw     vstart, x0")
        lines.append("    csrw     vxrm, x0")
        lines.append("    csrw     vxsat, x0")
        lines.append("    vsetvli  x1, x0, e32, m1, tu, mu")
        lines.append("    li       x1, 0")

    if enable_matrix:
        lines.append("")
        lines.append(
            "    # Matrix tile normalization (zero all 4 TEW32 tiles mt0, mt1, mt2, mt3)"
        )
        lines.append("    .word 0x8940f057  # msetmtypei sew=32, mtwiden=1")
        lines.append("    li       x1, 16")
        lines.append(
            "    .insn r 0b1010111, 0b111, 0b1000100, x0, x1, x0  # msettn tn=16"
        )
        lines.append(
            "    .insn r 0b1010111, 0b111, 0b1000100, x0, x1, x1  # msettm tm=16"
        )
        lines.append("    .word 0x43e06057  # vtzero mt0")
        lines.append("    .word 0x43e06457  # vtzero mt4")
        lines.append("    .word 0x43e06857  # vtzero mt8")
        lines.append("    .word 0x43e06c57  # vtzero mt12")
        lines.append(
            "    vsetivli x0, 4, e32, m1, tu, mu  # close matrix epoch"
        )
        lines.append("    li       x1, 0")

    if traps_enabled:
        lines.append("")
        lines.append("    # Trap vector and mscratch save area initialization")
        lines.append(".option push")
        lines.append(".option norelax")
        lines.append("    la   x5, isg_trap_handler")
        lines.append("    csrw mtvec, x5")
        lines.append("    la   x5, isg_trap_save")
        lines.append("    csrw mscratch, x5")
        lines.append(".option pop")
        lines.append("    li   x5, 0")

    lines.extend([
        "",
        f"    # Materialize scratchpad buffer base address into x{base_reg}",
        ".global isg_base_reg",
        f".set isg_base_reg, {base_reg}",
        ".option push",
        ".option norelax",
        f"    la   x{base_reg}, isg_scratch",
        ".option pop",
        "",
        ".global isg_payload_start",
        "isg_payload_start:",
        "    # === ISG RANDOMIZED PAYLOAD START ===",
    ])
    return lines
