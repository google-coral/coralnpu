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
"""Operand synthesis and stateful legality rules for RISC-V Zvt (Matrix) in CoralNPU ISG."""

from dataclasses import dataclass
import random
from typing import Callable, Dict, List, Optional, Set, Tuple

from tests.isg.gen.rvv_constraints import AvoidRegs, VectorState, _normalize_avoid, get_gpr_pool
from tests.isg.isa import zvt_encoding as zenc

# Architectural constants
DEFAULT_TE = 16
BITS_PER_BYTE = 8
ZVT_STORAGE_TILES = 16
ZVT_TOTAL_STORAGE_BYTES = 4096

# Base registers and scratch GPRs
DATA_BASE_REG = 31
MAX_VREGS = 32
GPR_RS1_DEFAULT = 10
GPR_RS2_DEFAULT = 11
GPR_SCRATCH_CANDIDATES = tuple(range(GPR_RS1_DEFAULT, DATA_BASE_REG))


def _get_scratch_gprs(
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[int, int]:
    """Returns two scratch GPRs distinct from base_reg and avoid_gpr."""
    avoid_set = _normalize_avoid(avoid_gpr)
    scratches = [
        r for r in GPR_SCRATCH_CANDIDATES
        if r != base_reg and r not in avoid_set
    ]
    if len(scratches) < 2:
        scratches = get_gpr_pool(base_reg, avoid_gpr=avoid_gpr)
    return scratches[0], scratches[1]


# SEW / TEW values
SEW_8 = 8
SEW_16 = 16
SEW_32 = 32
TEW_8 = 8
TEW_16 = 16
TEW_32 = 32
TEW_64 = 64
MAX_TEW = 32

# Tile widening modes
MTWIDEN_UNCONFIGURED = 0
MTWIDEN_1X = 1
MTWIDEN_2X = 2
MTWIDEN_4X = 3

TWIDEN_FACTOR_1X = 1
TWIDEN_FACTOR_2X = 2
TWIDEN_FACTOR_4X = 4

# KMAX reduction limits
KMAX_BASE_BITS = 32
MAX_TK_SEW8 = 4
MAX_TK_SEW16 = 2
MAX_TK_SEW32 = 1

# Default active dimensions
DIM_FULL = 16
VLMAX_DEFAULT = 16
VL_RESTORE = 4

# LMUL values
LMUL_1 = 1.0
LMUL_2 = 2.0
LMUL_4 = 4.0

# Number of tiles per TEW
NTILES_TEW8 = 16
NTILES_TEW16 = 8
NTILES_TEW32 = 4
NTILES_TEW64 = 2

# Immediate emission constants (emit_li)
MASK_32BIT = 0xFFFFFFFF
IMM_12BIT_MASK = 0xFFF
IMM_20BIT_MASK = 0xFFFFF
IMM_12BIT_MAX = 2047
IMM_12BIT_NEG_BASE = 0xFFFFF800
IMM_SIGN_EXTEND_32 = 0x100000000
IMM_LUI_ROUNDUP = 0x800
IMM_LUI_SHIFT = 12
IMM_12BIT_WRAP = 2048
IMM_12BIT_MODULO = 4096

# Punning layout constants (Zvt v0.5 §12.1.1.1)
PUNNING_BLOCK_4 = 4
PUNNING_BLOCK_2 = 2
PUNNING_STRIDE_16 = 16
PUNNING_COL_STRIDE_8 = 8

# Matrix Multiply destination tiles and source register pools
MATMUL_VALID_DEST_TILES = (0, 4, 8, 12)
MATMUL_INT8_VS1_CANDIDATES = (0, 1, 8, 9, 16, 17, 24, 25)
MATMUL_INT8_VS2_CANDIDATES = (0, 1, 8, 9, 16, 17, 24, 25)
MATMUL_FP32_VS_CANDIDATES = (16, 24)
MATMUL_BF16_VS_CANDIDATES = (16, 18, 24, 26)
MATMUL_FP_VS1 = 16
MATMUL_FP_VS2 = 16

# Configuration choices (Zvt v0.5 §12.1.1.4: (SEW_8, MTWIDEN_2X) is illegal)
MSETMTYPE_CHOICES = (
    (SEW_8, MTWIDEN_1X),
    (SEW_8, MTWIDEN_4X),
    (SEW_16, MTWIDEN_1X),
    (SEW_16, MTWIDEN_2X),
    (SEW_32, MTWIDEN_1X),
)
TN_CHOICES = (0, 1, 4, 8, 16, 20)
TM_CHOICES = (0, 1, 4, 8, 16, 20)
TK_CHOICES = (0, 1, 2, 4, 8)

# Opcode families in Zvt
ZVT_CONFIG_OPS: Set[str] = {
    "msetmtype",
    "msetmtypei",
    "msettn",
    "msettm",
    "msettk",
}

ZVT_TILE_OPS: Set[str] = {
    "vtzero",
    "vtdiscard",
    "vtmv.v.t",
    "vtmv.t.v",
}

ZVT_LOAD_OPS: Set[str] = {
    "vtle8",
    "vtle16",
    "vtle32",
}

ZVT_STORE_OPS: Set[str] = {
    "vtse8",
    "vtse16",
    "vtse32",
}

ZVT_MEM_OPS: Set[str] = ZVT_LOAD_OPS | ZVT_STORE_OPS

ZVT_MATMUL_OPS: Set[str] = {
    "vtmmu.tvv",
    "vtmms.tvv",
    "vtfmm.tvv",
    "vtfmm.alt.tvv",
}

ALL_ZVT_OPS: Set[str] = (
    ZVT_CONFIG_OPS | ZVT_TILE_OPS | ZVT_MEM_OPS | ZVT_MATMUL_OPS
)


def is_zvt_op(op: str) -> bool:
    """Returns True if the opcode belongs to the RISC-V Zvt extension."""
    return op in ALL_ZVT_OPS


# RVV ops that are safe to emit inside a matrix epoch without agnostics risk
EPOCH_SAFE_RVV_OPS: Set[str] = {
    "vadd.vv",
    "vadd.vx",
    "vadd.vi",
    "vsub.vv",
    "vsub.vx",
    "vminu.vv",
    "vminu.vx",
    "vmin.vv",
    "vmin.vx",
    "vmaxu.vv",
    "vmaxu.vx",
    "vmax.vv",
    "vmax.vx",
    "vand.vv",
    "vand.vx",
    "vand.vi",
    "vor.vv",
    "vor.vx",
    "vor.vi",
    "vxor.vv",
    "vxor.vx",
    "vxor.vi",
    "vmv.v.v",
    "vmv.v.x",
    "vmv.v.i",
    "vle32.v",
    "vse32.v",
    "vle16.v",
    "vse16.v",
    "vle8.v",
    "vse8.v",
}


@dataclass
class MatrixState:
    """Architectural state tracking for RISC-V Vector-Matrix Extension (Zvt).

    Attributes:
      mtwiden: Tile widening mode (0=unconfigured, 1, 2, 3).
      tm: Row capacity (0..16).
      tk: Outer dimension reduction parameter (0..4).
      tn: Column capacity (0..16).
      sew: Selected element width (8, 16, 32).
      altfmt: Alternative floating-point format selector (0, 1).
      lmul: Hardware-derived vector length multiplier.
      in_epoch: True when a matrix epoch is open.
    """

    mtwiden: int = MTWIDEN_UNCONFIGURED
    tm: int = 0
    tk: int = 0
    tn: int = 0
    sew: int = SEW_32
    altfmt: int = 0
    lmul: float = LMUL_1
    in_epoch: bool = False

    @property
    def vlmax(self) -> int:
        """Returns maximum vector length for current VLEN and SEW."""
        return VLMAX_DEFAULT

    @property
    def kmax(self) -> int:
        """Returns reduction dimension limit for current SEW."""
        return max(1, KMAX_BASE_BITS // self.sew)

    @property
    def tew(self) -> int:
        """Tile Element Width in bits."""
        if self.mtwiden == MTWIDEN_UNCONFIGURED:
            return self.sew
        twiden = {
            MTWIDEN_1X: TWIDEN_FACTOR_1X,
            MTWIDEN_2X: TWIDEN_FACTOR_2X,
            MTWIDEN_4X: TWIDEN_FACTOR_4X,
        }.get(self.mtwiden, TWIDEN_FACTOR_1X)
        return min(MAX_TEW, self.sew * twiden)

    @property
    def ntiles(self) -> int:
        """Returns number of architectural tiles available at current TEW."""
        tew = self.tew
        if tew <= TEW_8:
            return NTILES_TEW8
        elif tew <= TEW_16:
            return NTILES_TEW16
        elif tew <= TEW_32:
            return NTILES_TEW32
        return NTILES_TEW64

    def get_valid_tiles(self) -> List[int]:
        """Returns valid tile indices for current TEW."""
        step = ZVT_STORAGE_TILES // self.ntiles
        return list(range(0, ZVT_STORAGE_TILES, step))

    def derive_lmul(self) -> float:
        """Derives hardware vlmul per Zvt v0.5 §12.1.1.4 and RTL implementation.

        For VLEN=128, TE=16: SEW8 -> LMUL1 (1.0), SEW16 -> LMUL2 (2.0), SEW32 ->
        LMUL4 (4.0).

        Returns:
          Derived vector register multiplier.
        """
        if self.sew == SEW_8:
            return LMUL_1
        elif self.sew == SEW_16:
            return LMUL_2
        elif self.sew == SEW_32:
            return LMUL_4
        return LMUL_1

    def apply_msetmtype(
        self, sew: int, mtwiden: int, altfmt: int, tk: int, tm: int
    ) -> None:
        """Applies msetmtype register configuration to state.

        Args:
          sew: Selected element width (8, 16, 32).
          mtwiden: Tile widening mode (0..3).
          altfmt: Alternative format flag.
          tk: Reduction dimension parameter.
          tm: Row capacity parameter.
        """
        self.sew = sew
        self.mtwiden = mtwiden
        self.altfmt = altfmt
        if mtwiden != MTWIDEN_UNCONFIGURED:
            self.in_epoch = True
            self.lmul = self.derive_lmul()
            self.tn = 0
            self.tk = min(tk, self.kmax)
            self.tm = min(tm, DIM_FULL)
        else:
            self.close_epoch()

    def apply_msetmtypei(self, sew: int, mtwiden: int) -> None:
        """Applies msetmtypei immediate configuration to state.

        Args:
          sew: Selected element width (8, 16, 32).
          mtwiden: Tile widening mode (0..3).
        """
        self.sew = sew
        self.mtwiden = mtwiden
        self.altfmt = 0
        if mtwiden != MTWIDEN_UNCONFIGURED:
            self.in_epoch = True
            self.lmul = self.derive_lmul()
            self.tn = 0
            self.tk = 0
            self.tm = 0
        else:
            self.close_epoch()

    def apply_msettn(self, req: int) -> int:
        """Sets active column capacity tn.

        Args:
          req: Requested tn value.

        Returns:
          Clamped architectural tn value.
        """
        if not self.in_epoch:
            self.tn = req
        else:
            self.tn = min(req, DIM_FULL)
        return self.tn

    def apply_msettm(self, req: int) -> int:
        """Sets active row capacity tm.

        Args:
          req: Requested tm value.

        Returns:
          Clamped architectural tm value.
        """
        if not self.in_epoch:
            self.tm = 0
        else:
            self.tm = min(req, DIM_FULL)
        return self.tm

    def apply_msettk(self, req: int) -> int:
        """Sets active reduction dimension tk.

        Args:
          req: Requested tk value.

        Returns:
          Clamped architectural tk value.
        """
        if not self.in_epoch:
            self.tk = 0
        else:
            self.tk = min(req, self.kmax)
        return self.tk

    def close_epoch(self) -> None:
        """Closes active matrix epoch and resets state."""
        self.mtwiden = MTWIDEN_UNCONFIGURED
        self.in_epoch = False
        self.tn = 0
        self.tm = 0
        self.tk = 0


class TileShadow:
    """Shadow model of the 4096-byte tile matrix storage tracking byte-level definedness."""

    def __init__(self, te: int = DEFAULT_TE) -> None:
        self.te = te
        self.storage_size = ZVT_STORAGE_TILES * te * te
        self.defined = [False] * self.storage_size
        self.last_writer_tile: Optional[int] = None

    def punning_offset(self, tile: int, row: int, col: int, tew: int) -> int:
        """Computes byte offset for element (tile, row, col) per Zvt v0.5 §12.1.1.1.

        Args:
          tile: Tile index (0..15).
          row: Matrix row index (0..15).
          col: Matrix col index (0..15).
          tew: Tile element width in bits (8, 16, 32, 64).

        Returns:
          Byte offset into the 4096-byte tile storage array.
        """
        te = self.te
        block4 = PUNNING_BLOCK_4
        block2 = PUNNING_BLOCK_2
        if tew == TEW_8:
            ptile = tile
            minor_offset = (
                (block2 * (row // (te // block2)) +
                 (row % block2)) * block4 + (col % block4)
            )
            major_offset = (((row // block2) % (te // block4)) *
                            (te // block4) + (col // block4))
        elif tew == TEW_16:
            ptile = tile + (row // (te // block2))
            minor_offset = ((row % block2) * block4 + (col % block2) * block2 +
                            ((col // block2) % block2) * PUNNING_COL_STRIDE_8)
            major_offset = (((row // block2) % (te // block4)) *
                            (te // block4) + (col // block4))
        elif tew == TEW_32:
            ptile = (
                tile + block2 * (row // (te // block2)) + ((col & block2) >> 1)
            )
            minor_offset = ((row % block2) * PUNNING_COL_STRIDE_8 +
                            (col % block2) * block4)
            major_offset = (((row // block2) % (te // block4)) *
                            (te // block4) + (col // block4))
        elif tew == TEW_64:
            ptile = tile + (row // (te // block4))
            minor_offset = (col % block2) * PUNNING_COL_STRIDE_8
            major_offset = (row % (te // block4)) * (te // block4) + (
                col // block2
            )
        else:
            raise ValueError(f"Unsupported TEW: {tew}")

        offset = ((ptile * te * te) + (major_offset * PUNNING_STRIDE_16) +
                  minor_offset)
        return offset

    def get_element_byte_range(
        self, tile: int, row: int, col: int, tew: int
    ) -> range:
        """Returns the range of byte addresses occupied by an element."""
        base = self.punning_offset(tile, row, col, tew)
        return range(base, base + max(1, tew // BITS_PER_BYTE))

    def mark_element(
        self, tile: int, row: int, col: int, tew: int, val: bool
    ) -> None:
        """Marks the bytes of an element as defined or undefined."""
        for b in self.get_element_byte_range(tile, row, col, tew):
            self.defined[b] = val

    def zero_tile(self, tile: int, tm: int, tn: int, tew: int) -> None:
        """Zeroes [0, tm) x [0, tn) submatrix of tile, poisoning tail elements."""
        for r in range(self.te):
            for c in range(self.te):
                is_body = r < tm and c < tn
                self.mark_element(tile, r, c, tew, is_body)
        self.last_writer_tile = tile

    def write_row(self, tile: int, row: int, tn: int, tew: int) -> None:
        """Writes row elements [0, tn), poisoning tail elements [tn, TE)."""
        for c in range(self.te):
            self.mark_element(tile, row, c, tew, c < tn)
        self.last_writer_tile = tile

    def write_col(self, tile: int, col: int, tm: int, tew: int) -> None:
        """Writes col elements [0, tm), poisoning tail elements [tm, TE)."""
        for r in range(self.te):
            self.mark_element(tile, r, col, tew, r < tm)
        self.last_writer_tile = tile

    def write_matmul(self, tile: int, tm: int, tn: int, tew: int) -> None:
        """Accumulates into [0, tm) x [0, tn), poisoning tails."""
        for r in range(self.te):
            for c in range(self.te):
                is_body = r < tm and c < tn
                self.mark_element(tile, r, c, tew, is_body)
        self.last_writer_tile = tile

    def is_row_readable(
        self, tile: int, row: int, count: int, tew: int
    ) -> bool:
        """Checks if all count elements of row are defined."""
        if count == 0:
            return True
        for c in range(count):
            for b in self.get_element_byte_range(tile, row, c, tew):
                if not self.defined[b]:
                    return False
        return True

    def is_col_readable(
        self, tile: int, col: int, count: int, tew: int
    ) -> bool:
        """Checks if all count elements of col are defined."""
        if count == 0:
            return True
        for r in range(count):
            for b in self.get_element_byte_range(tile, r, col, tew):
                if not self.defined[b]:
                    return False
        return True

    def _is_tss_readable(
        self, tile: int, pat: int, idx: int, count: int, tew: int
    ) -> bool:
        """Checks if a single TSS descriptor is readable."""
        if pat == zenc.TSS_PATTERN_ROW:
            return self.is_row_readable(tile, idx, count, tew)
        return self.is_col_readable(tile, idx, count, tew)

    def _find_readable_index(
        self,
        tile: int,
        pat: int,
        count: int,
        tew: int,
        rng: random.Random,
    ) -> Optional[int]:
        """Finds a readable index within a tile and pattern."""
        indices = list(range(self.te))
        rng.shuffle(indices)
        for idx in indices:
            if self._is_tss_readable(tile, pat, idx, count, tew):
                return idx
        return None

    def find_readable_tss(
        self,
        mstate: MatrixState,
        preferred_pattern: Optional[int] = None,
        rng: Optional[random.Random] = None,
    ) -> Optional[Tuple[int, int, int]]:
        """Finds a legal, fully-defined TSS (tile, pattern, index) for reading.

        Args:
          mstate: Current architectural matrix state.
          preferred_pattern: Optional preferred pattern (ROW or COL).
          rng: Optional random generator.

        Returns:
          Tuple of (tile, pattern, index) or None if no readable TSS found.
        """
        if rng is None:
            rng = random.Random(0)
        valid_tiles = mstate.get_valid_tiles()
        rng.shuffle(valid_tiles)

        patterns = ([preferred_pattern] if preferred_pattern is not None else
                    [zenc.TSS_PATTERN_ROW, zenc.TSS_PATTERN_COL])
        rng.shuffle(patterns)

        count = min(mstate.tn if mstate.tn > 0 else DIM_FULL, self.te)

        for tile in valid_tiles:
            for pat in patterns:
                idx = self._find_readable_index(
                    tile, pat, count, mstate.tew, rng
                )
                if idx is not None:
                    return (tile, pat, idx)
        return None

    def discard(self) -> None:
        """Marks entire 4096-byte tile storage undefined (vtdiscard)."""
        for i in range(self.storage_size):
            self.defined[i] = False
        self.last_writer_tile = None


def emit_li(rd: int, val: int) -> List[str]:
    """Emits instructions to load a 32-bit immediate into rd without pseudo-op expansion.

    Args:
      rd: Destination register.
      val: Integer value to load.

    Returns:
      List of assembly instruction lines.
    """
    val = val & MASK_32BIT
    if val <= IMM_12BIT_MAX:
        return [f"addi     x{rd}, x0, {val}"]
    elif val >= IMM_12BIT_NEG_BASE:
        simm = val - IMM_SIGN_EXTEND_32
        return [f"addi     x{rd}, x0, {simm}"]
    elif (val & IMM_12BIT_MASK) == 0:
        return [f"lui      x{rd}, 0x{val >> IMM_LUI_SHIFT:x}"]
    else:
        hi = ((val + IMM_LUI_ROUNDUP) >> IMM_LUI_SHIFT) & IMM_20BIT_MASK
        lo = val & IMM_12BIT_MASK
        if lo >= IMM_12BIT_WRAP:
            lo -= IMM_12BIT_MODULO
        return [
            f"lui      x{rd}, 0x{hi:x}",
            f"addi     x{rd}, x{rd}, {lo}",
        ]


def _extract_mem_eew(op: str) -> int:
    """Extracts effective element width from a memory opcode."""
    if "8" in op:
        return SEW_8
    elif "16" in op:
        return SEW_16
    return SEW_32


_STATIC_EPOCH_CONFIGS: Dict[str, Tuple[int, int, int, int, int, int]] = {
    "vtmmu.tvv": (SEW_8, MTWIDEN_4X, 0, MAX_TK_SEW8, DIM_FULL, DIM_FULL),
    "vtmms.tvv": (SEW_8, MTWIDEN_4X, 0, MAX_TK_SEW8, DIM_FULL, DIM_FULL),
    "vtfmm.tvv": (SEW_32, MTWIDEN_1X, 0, MAX_TK_SEW32, DIM_FULL, DIM_FULL),
    "vtfmm.alt.tvv": (SEW_16, MTWIDEN_2X, 1, MAX_TK_SEW16, DIM_FULL, DIM_FULL),
}

_TEW_EPOCH_CHOICES: Dict[int, Tuple[Tuple[int, int], ...]] = {
    TEW_8: ((SEW_8, MTWIDEN_1X), ),
    TEW_16: ((SEW_16, MTWIDEN_1X), ),
    TEW_32: (
        (SEW_32, MTWIDEN_1X),
        (SEW_16, MTWIDEN_2X),
        (SEW_8, MTWIDEN_4X),
    ),
}


def _get_epoch_config(
    op: str,
    mstate: MatrixState,
    rng: Optional[random.Random] = None
) -> Tuple[int, int, int, int, int, int]:
    """Computes (sew, mtwiden, altfmt, req_tk, req_tm, req_tn) for target op."""
    if op in _STATIC_EPOCH_CONFIGS:
        return _STATIC_EPOCH_CONFIGS[op]
    if op in ZVT_MEM_OPS:
        choices = _TEW_EPOCH_CHOICES[_extract_mem_eew(op)]
        sew, mtwiden = rng.choice(choices) if rng is not None else choices[0]
        return (sew, mtwiden, 0, MAX_TK_SEW32, DIM_FULL, DIM_FULL)
    if op in ("vtmv.v.t", "vtmv.t.v"):
        valid_sews = {SEW_8, SEW_16, SEW_32}
        sew = mstate.tew if mstate.tew in valid_sews else SEW_32
        return (sew, MTWIDEN_1X, 0, MAX_TK_SEW32, DIM_FULL, DIM_FULL)
    target_tew = mstate.tew if mstate.tew in _TEW_EPOCH_CHOICES else TEW_32
    choices = _TEW_EPOCH_CHOICES[target_tew]
    sew, mtwiden = rng.choice(choices) if rng is not None else choices[0]
    return (sew, mtwiden, 0, MAX_TK_SEW32, DIM_FULL, DIM_FULL)


def _emit_epoch_open(
    sew: int,
    mtwiden: int,
    altfmt: int,
    req_tk: int,
    req_tm: int,
    req_tn: int,
    mstate: MatrixState,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[str]:
    """Emits instructions to open matrix epoch and configure dimensions."""
    lines: List[str] = []
    gpr_tmp, gpr_rs2 = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    if altfmt != 0:
        mtype_val = zenc.encode_mtype(req_tm, req_tk, mtwiden)
        vtype_val = zenc.encode_vtype_zvt(sew, altfmt=altfmt)
        lines.extend(emit_li(gpr_tmp, mtype_val))
        lines.extend(emit_li(gpr_rs2, vtype_val))
        _, asm = zenc.encode_msetmtype(
            gpr_tmp, gpr_rs2, sew=sew, mtwiden=mtwiden
        )
        lines.append(asm)
        mstate.apply_msetmtype(sew, mtwiden, altfmt, req_tk, req_tm)

        lines.extend(emit_li(gpr_tmp, req_tn))
        _, tn_asm = zenc.encode_msettn(gpr_tmp, gpr_tmp)
        lines.append(tn_asm)
        mstate.apply_msettn(req_tn)
    else:
        _, asm = zenc.encode_msetmtypei(sew, mtwiden)
        lines.append(asm)
        mstate.apply_msetmtypei(sew, mtwiden)

        lines.extend(emit_li(gpr_tmp, req_tn))
        _, tn_asm = zenc.encode_msettn(gpr_tmp, gpr_tmp)
        lines.append(tn_asm)
        mstate.apply_msettn(req_tn)

        lines.extend(emit_li(gpr_tmp, req_tm))
        _, tm_asm = zenc.encode_msettm(gpr_tmp, gpr_tmp)
        lines.append(tm_asm)
        mstate.apply_msettm(req_tm)

        lines.extend(emit_li(gpr_tmp, req_tk))
        _, tk_asm = zenc.encode_msettk(gpr_tmp, gpr_tmp)
        lines.append(tk_asm)
        mstate.apply_msettk(req_tk)

    return lines


def open_matrix_epoch_for_op(
    op: str,
    mstate: MatrixState,
    vstate: Optional[VectorState] = None,
    rng: Optional[random.Random] = None,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[str]:
    """Generates instructions to transition from scalar/RVV into a legal matrix epoch.

    Args:
      op: Target Zvt instruction mnemonic.
      mstate: Current architectural matrix state.
      vstate: Optional companion vector state to keep in sync.
      rng: Optional random generator.
      base_reg: Active scratchpad base GPR.
      avoid_gpr: Optional GPR or set of GPRs excluded from scratch operands.

    Returns:
      List of assembly instruction lines.
    """
    sew, mtwiden, altfmt, req_tk, req_tm, req_tn = _get_epoch_config(
        op, mstate, rng=rng
    )
    lines = _emit_epoch_open(
        sew,
        mtwiden,
        altfmt,
        req_tk,
        req_tm,
        req_tn,
        mstate,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )

    if vstate is not None:
        vstate.sew = mstate.sew
        vstate.lmul = mstate.lmul
        vstate.vl = mstate.tn
        vstate.vta = 1
        vstate.vma = 1

    return lines


def close_matrix_epoch(
    mstate: MatrixState,
    vstate: Optional[VectorState] = None,
) -> List[str]:
    """Generates instructions to close matrix epoch and restore undisturbed RVV state.

    Args:
      mstate: Current architectural matrix state.
      vstate: Optional companion vector state to restore.

    Returns:
      List of assembly instruction lines.
    """
    lines: List[str] = ["vsetivli x0, 4, e32, m1, tu, mu"]
    mstate.close_epoch()
    if vstate is not None:
        vstate.sew = SEW_32
        vstate.lmul = LMUL_1
        vstate.vl = VL_RESTORE
        vstate.vta = 0
        vstate.vma = 0
    return lines


def emit_safe_vtzero(
    tile: int,
    mstate: MatrixState,
    vstate: Optional[VectorState] = None,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[str]:
    """Emits vtzero ensuring hardware legality checks (check_tm and check_tn > 0) are satisfied.

    Args:
      tile: Destination tile index.
      mstate: Current architectural matrix state.
      vstate: Optional companion vector state.
      base_reg: Active scratchpad base GPR.
      avoid_gpr: Optional GPR or set of GPRs excluded from scratch operands.

    Returns:
      List of assembly instruction lines.
    """
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    if mstate.tn == 0:
        lines.extend(emit_li(gpr_tmp, DIM_FULL))
        _, tn_asm = zenc.encode_msettn(gpr_tmp, gpr_tmp)
        lines.append(tn_asm)
        mstate.apply_msettn(DIM_FULL)
        if vstate is not None:
            vstate.vl = DIM_FULL
    if mstate.tm == 0:
        lines.extend(emit_li(gpr_tmp, DIM_FULL))
        _, tm_asm = zenc.encode_msettm(gpr_tmp, gpr_tmp)
        lines.append(tm_asm)
        mstate.apply_msettm(DIM_FULL)
    _, asm = zenc.encode_vtzero(tile)
    lines.append(asm)
    return lines


def _op_needs_epoch_reopen(op: str, mstate: MatrixState) -> bool:
    """Checks if the active epoch's configuration is incompatible with op."""
    if not mstate.in_epoch:
        return True
    if op in ("vtmmu.tvv", "vtmms.tvv"):
        return not (mstate.sew == SEW_8 and mstate.mtwiden == MTWIDEN_4X)
    if op == "vtfmm.tvv":
        return not (
            mstate.sew == SEW_32 and mstate.mtwiden == MTWIDEN_1X
            and mstate.altfmt == 0
        )
    if op == "vtfmm.alt.tvv":
        return not (
            mstate.sew == SEW_16 and mstate.mtwiden == MTWIDEN_2X
            and mstate.altfmt == 1
        )
    if op in ZVT_MEM_OPS:
        eew = _extract_mem_eew(op)
        return mstate.tew != eew
    if op in ("vtmv.v.t", "vtmv.t.v"):
        return mstate.sew != mstate.tew or mstate.mtwiden != MTWIDEN_1X
    return False


def _ensure_active_dimensions(
    op: str,
    mstate: MatrixState,
    vstate: Optional[VectorState],
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[str]:
    """Ensures non-zero tn, tm, tk for tile ops and matmuls."""
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    if mstate.tn == 0 and (op in ("vtzero", "vtmv.t.v")
                           or op in ZVT_MATMUL_OPS):
        lines.extend(emit_li(gpr_tmp, DIM_FULL))
        _, tn_asm = zenc.encode_msettn(gpr_tmp, gpr_tmp)
        lines.append(tn_asm)
        mstate.apply_msettn(DIM_FULL)
        if vstate is not None:
            vstate.vl = mstate.tn
    if mstate.tm == 0 and (op == "vtzero" or op in ZVT_MATMUL_OPS):
        lines.extend(emit_li(gpr_tmp, DIM_FULL))
        _, tm_asm = zenc.encode_msettm(gpr_tmp, gpr_tmp)
        lines.append(tm_asm)
        mstate.apply_msettm(DIM_FULL)
    if mstate.tk == 0 and op in ZVT_MATMUL_OPS:
        lines.extend(emit_li(gpr_tmp, mstate.kmax))
        _, tk_asm = zenc.encode_msettk(gpr_tmp, gpr_tmp)
        lines.append(tk_asm)
        mstate.apply_msettk(mstate.kmax)
    return lines


def _check_and_prepare_epoch(
    op: str,
    mstate: MatrixState,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[str]:
    """Verifies epoch state and prepares valid dimensions for op."""
    lines: List[str] = []
    if op in ZVT_MATMUL_OPS or op in ZVT_MEM_OPS or op in ZVT_TILE_OPS:
        if _op_needs_epoch_reopen(op, mstate):
            lines.extend(
                open_matrix_epoch_for_op(
                    op,
                    mstate,
                    vstate,
                    rng,
                    base_reg=base_reg,
                    avoid_gpr=avoid_gpr,
                )
            )
        if mstate.in_epoch:
            lines.extend(
                _ensure_active_dimensions(
                    op,
                    mstate,
                    vstate,
                    base_reg=base_reg,
                    avoid_gpr=avoid_gpr,
                )
            )
    return lines


def _sync_vstate(mstate: MatrixState, vstate: Optional[VectorState]) -> None:
    """Synchronizes vector state with matrix configuration."""
    if vstate is not None:
        vstate.sew = mstate.sew
        vstate.lmul = mstate.lmul
        vstate.vl = mstate.tn
        vstate.vta = 1
        vstate.vma = 1


def _synthesize_msetmtype(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes an msetmtype instruction with random legal fields."""
    del op, tile_shadow
    lines: List[str] = []
    sew, mtwiden = rng.choice(MSETMTYPE_CHOICES)
    raw_altfmt = rng.choice([0, 1])
    altfmt = raw_altfmt if sew in (SEW_8, SEW_16) else 0
    tk = rng.randint(1, max(1, KMAX_BASE_BITS // sew))
    tm = rng.randint(1, DIM_FULL)
    mtype_val = zenc.encode_mtype(tm, tk, mtwiden)
    vtype_val = zenc.encode_vtype_zvt(sew, altfmt)
    rs1, rs2 = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    lines.extend(emit_li(rs1, mtype_val))
    lines.extend(emit_li(rs2, vtype_val))
    _, asm = zenc.encode_msetmtype(rs1, rs2, sew=sew, mtwiden=mtwiden)
    lines.append(asm)
    mstate.apply_msetmtype(sew, mtwiden, altfmt, tk, tm)
    _sync_vstate(mstate, vstate)
    return lines, None, None


def _synthesize_msetmtypei(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes an msetmtypei instruction with random legal fields."""
    del op, tile_shadow, base_reg, avoid_gpr
    lines: List[str] = []
    sew, mtwiden = rng.choice(MSETMTYPE_CHOICES)
    _, asm = zenc.encode_msetmtypei(sew, mtwiden)
    lines.append(asm)
    mstate.apply_msetmtypei(sew, mtwiden)
    _sync_vstate(mstate, vstate)
    return lines, None, None


def _synthesize_mset_dim(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes msettn, msettm, or msettk instructions."""
    del tile_shadow
    lines: List[str] = []
    rd = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
    rs1, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    if op == "msettn":
        if not mstate.in_epoch:
            lines.extend(
                open_matrix_epoch_for_op(
                    op,
                    mstate,
                    vstate,
                    rng,
                    base_reg=base_reg,
                    avoid_gpr=avoid_gpr,
                )
            )
        req = rng.choice(TN_CHOICES)
        lines.extend(emit_li(rs1, req))
        _, asm = zenc.encode_msettn(rd, rs1)
        lines.append(asm)
        mstate.apply_msettn(req)
        if vstate is not None:
            vstate.vl = mstate.tn
    elif op == "msettm":
        if not mstate.in_epoch:
            lines.extend(
                open_matrix_epoch_for_op(
                    op,
                    mstate,
                    vstate,
                    rng,
                    base_reg=base_reg,
                    avoid_gpr=avoid_gpr,
                )
            )
        req = rng.choice(TM_CHOICES)
        lines.extend(emit_li(rs1, req))
        _, asm = zenc.encode_msettm(rd, rs1)
        lines.append(asm)
        mstate.apply_msettm(req)
    else:  # msettk
        if not mstate.in_epoch:
            lines.extend(
                open_matrix_epoch_for_op(
                    op,
                    mstate,
                    vstate,
                    rng,
                    base_reg=base_reg,
                    avoid_gpr=avoid_gpr,
                )
            )
        req = rng.choice(TK_CHOICES)
        lines.extend(emit_li(rs1, req))
        _, asm = zenc.encode_msettk(rd, rs1)
        lines.append(asm)
        mstate.apply_msettk(req)
    return lines, None, rd


def _synthesize_vtzero(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtzero clearing a valid tile."""
    del op
    valid_tiles = mstate.get_valid_tiles()
    tile = rng.choice(valid_tiles)
    lines = emit_safe_vtzero(
        tile, mstate, vstate, base_reg=base_reg, avoid_gpr=avoid_gpr
    )
    tile_shadow.zero_tile(tile, mstate.tm, mstate.tn, mstate.tew)
    return lines, None, None


def _synthesize_vtdiscard(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtdiscard invalidating matrix storage."""
    del op, mstate, vstate, rng, base_reg, avoid_gpr
    _, asm = zenc.encode_vtdiscard()
    tile_shadow.discard()
    return [asm], None, None


def _synthesize_vtmv_v_t(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtmv.v.t ensuring valid readable source row."""
    del op
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    if mstate.tn != DIM_FULL:
        lines.extend(emit_li(gpr_tmp, DIM_FULL))
        _, tn_asm = zenc.encode_msettn(gpr_tmp, gpr_tmp)
        lines.append(tn_asm)
        mstate.apply_msettn(DIM_FULL)
        if vstate is not None:
            vstate.vl = DIM_FULL

    tss_info = tile_shadow.find_readable_tss(
        mstate, preferred_pattern=zenc.TSS_PATTERN_ROW, rng=rng
    )
    if tss_info is None:
        tile = mstate.get_valid_tiles()[0]
        lines.extend(
            emit_safe_vtzero(
                tile, mstate, vstate, base_reg=base_reg, avoid_gpr=avoid_gpr
            )
        )
        tile_shadow.zero_tile(tile, mstate.tm, mstate.tn, mstate.tew)
        tss_info = (tile, zenc.TSS_PATTERN_ROW, 0)

    tile, pattern, row = tss_info
    tss_val = zenc.encode_tss(tile, pattern, row)
    lines.extend(emit_li(gpr_tmp, tss_val))

    step = max(1, int(mstate.lmul))
    vd_candidates = [r for r in range(0, MAX_VREGS, step)]
    vd = rng.choice(vd_candidates)
    _, asm = zenc.encode_vtmv_v_t(vd, gpr_tmp)
    lines.append(asm)
    return lines, vd, None


def _synthesize_vtmv_t_v(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtmv.t.v writing a vector into a matrix row or column."""
    del op, vstate
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    valid_tiles = mstate.get_valid_tiles()
    tile = rng.choice(valid_tiles)
    pattern = rng.choice([zenc.TSS_PATTERN_ROW, zenc.TSS_PATTERN_COL])
    idx = rng.randint(0, DEFAULT_TE - 1)
    tss_val = zenc.encode_tss(tile, pattern, idx)
    lines.extend(emit_li(gpr_tmp, tss_val))

    step = max(1, int(mstate.lmul))
    vs2_candidates = [r for r in range(0, MAX_VREGS, step)]
    vs2 = rng.choice(vs2_candidates)
    _, asm = zenc.encode_vtmv_t_v(gpr_tmp, vs2)
    lines.append(asm)
    if pattern == zenc.TSS_PATTERN_ROW:
        tile_shadow.write_row(tile, idx, mstate.tn, mstate.tew)
    else:
        tile_shadow.write_col(tile, idx, mstate.tm, mstate.tew)
    return lines, None, None


def _synthesize_load_op(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtle8/16/32 loading matrix data from memory."""
    del vstate
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    eew = _extract_mem_eew(op)
    valid_tiles = mstate.get_valid_tiles()
    tile = rng.choice(valid_tiles)
    pattern = rng.choice([zenc.TSS_PATTERN_ROW, zenc.TSS_PATTERN_COL])
    idx = rng.randint(0, DEFAULT_TE - 1)
    tss_val = zenc.encode_tss(tile, pattern, idx)
    lines.extend(emit_li(gpr_tmp, tss_val))
    _, asm = zenc.encode_vtle(eew, base_reg, gpr_tmp)
    lines.append(asm)
    if pattern == zenc.TSS_PATTERN_ROW:
        tile_shadow.write_row(tile, idx, mstate.tn, mstate.tew)
    else:
        tile_shadow.write_col(tile, idx, mstate.tm, mstate.tew)
    return lines, None, None


def _synthesize_store_op(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes vtse8/16/32 storing matrix data to memory."""
    lines: List[str] = []
    gpr_tmp, _ = _get_scratch_gprs(base_reg, avoid_gpr=avoid_gpr)
    eew = _extract_mem_eew(op)
    tss_info = tile_shadow.find_readable_tss(mstate, rng=rng)
    if tss_info is None:
        tile = mstate.get_valid_tiles()[0]
        lines.extend(
            emit_safe_vtzero(
                tile, mstate, vstate, base_reg=base_reg, avoid_gpr=avoid_gpr
            )
        )
        tile_shadow.zero_tile(tile, mstate.tm, mstate.tn, mstate.tew)
        tss_info = (tile, zenc.TSS_PATTERN_ROW, 0)
    tile, pattern, idx = tss_info
    tss_val = zenc.encode_tss(tile, pattern, idx)
    lines.extend(emit_li(gpr_tmp, tss_val))
    _, asm = zenc.encode_vtse(eew, base_reg, gpr_tmp)
    lines.append(asm)
    return lines, None, None


def _synthesize_matmul_op(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes integer or floating-point matrix multiply instruction."""
    del vstate, base_reg, avoid_gpr
    lines: List[str] = []
    tile = rng.choice(MATMUL_VALID_DEST_TILES)
    if op in ("vtmmu.tvv", "vtmms.tvv"):
        vs1 = rng.choice(MATMUL_INT8_VS1_CANDIDATES)
        vs2 = rng.choice(MATMUL_INT8_VS2_CANDIDATES)
        if op == "vtmmu.tvv":
            _, asm = zenc.encode_vtmmu_tvv(tile, vs2, vs1)
        else:
            _, asm = zenc.encode_vtmms_tvv(tile, vs2, vs1)
    else:
        lines.append("csrrwi x0, 0x002, 1")
        lines.append("csrrwi x0, 0x002, 0")
        if op == "vtfmm.tvv":
            vs1 = rng.choice(MATMUL_FP32_VS_CANDIDATES)
            vs2 = rng.choice(MATMUL_FP32_VS_CANDIDATES)
            _, asm = zenc.encode_vtfmm_tvv(tile, vs2, vs1)
        else:
            vs1 = rng.choice(MATMUL_BF16_VS_CANDIDATES)
            vs2 = rng.choice(MATMUL_BF16_VS_CANDIDATES)
            _, asm = zenc.encode_vtfmm_alt_tvv(tile, vs2, vs1)

    lines.append(asm)
    tile_shadow.write_matmul(tile, mstate.tm, mstate.tn, mstate.tew)
    return lines, None, None


_OP_HANDLERS: Dict[
    str,
    Callable[
        [
            str,
            MatrixState,
            TileShadow,
            Optional[VectorState],
            random.Random,
            int,
            AvoidRegs,
        ],
        Tuple[List[str], Optional[int], Optional[int]],
    ],
] = {
    "msetmtype": _synthesize_msetmtype,
    "msetmtypei": _synthesize_msetmtypei,
    "msettn": _synthesize_mset_dim,
    "msettm": _synthesize_mset_dim,
    "msettk": _synthesize_mset_dim,
    "vtzero": _synthesize_vtzero,
    "vtdiscard": _synthesize_vtdiscard,
    "vtmv.v.t": _synthesize_vtmv_v_t,
    "vtmv.t.v": _synthesize_vtmv_t_v,
    "vtle8": _synthesize_load_op,
    "vtle16": _synthesize_load_op,
    "vtle32": _synthesize_load_op,
    "vtse8": _synthesize_store_op,
    "vtse16": _synthesize_store_op,
    "vtse32": _synthesize_store_op,
    "vtmmu.tvv": _synthesize_matmul_op,
    "vtmms.tvv": _synthesize_matmul_op,
    "vtfmm.tvv": _synthesize_matmul_op,
    "vtfmm.alt.tvv": _synthesize_matmul_op,
}


def synthesize_zvt_instruction(
    op: str,
    mstate: MatrixState,
    tile_shadow: TileShadow,
    vstate: Optional[VectorState] = None,
    rng: Optional[random.Random] = None,
    prev_vrd: Optional[int] = None,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int]]:
    """Synthesizes instruction sequence for a Zvt opcode respecting shadow definedness.

    Args:
      op: Target Zvt opcode mnemonic.
      mstate: Current architectural matrix state.
      tile_shadow: Shadow tracking byte-level definedness.
      vstate: Optional companion vector state.
      rng: Optional random number generator.
      prev_vrd: Optional previous vector register result.
      base_reg: Active scratchpad base GPR.
      avoid_gpr: Optional GPR or set of GPRs excluded from scratch operands.

    Returns:
      Tuple of (emitted assembly lines, produced vrd, produced gpr rd).
    """
    del prev_vrd
    if rng is None:
        rng = random.Random(0)

    lines: List[str] = _check_and_prepare_epoch(
        op, mstate, vstate, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
    )
    produced_vrd: Optional[int] = None
    produced_rd: Optional[int] = None

    handler = _OP_HANDLERS.get(op)
    if handler is not None:
        sub_lines, produced_vrd, produced_rd = handler(
            op, mstate, tile_shadow, vstate, rng, base_reg, avoid_gpr
        )
        lines.extend(sub_lines)

    return lines, produced_vrd, produced_rd
