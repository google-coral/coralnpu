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
"""Encoding helpers and instruction text emitters for RISC-V Zvt extension."""

from typing import Optional, Tuple

OP_LOAD_FP = 0x07
OP_STORE_FP = 0x27
OP_V = 0x57
OP_VE = 0x77

# TSS patterns per Zvt v0.5 §12.1.1.5
TSS_PATTERN_ROW = 0
TSS_PATTERN_COL = 1
TSS_TILE_MASK = 0x0F
TSS_TILE_SHIFT = 27
TSS_PATTERN_MASK = 0x07
TSS_PATTERN_SHIFT = 24
TSS_INDEX_MASK = 0xFFFFFF

# CSR mtype layout (Zvt v0.5 §12.1.1.2)
MTYPE_TM_MASK = 0x3FFF
MTYPE_TM_SHIFT = 10
MTYPE_TK_MASK = 0x07
MTYPE_TK_SHIFT = 5
MTYPE_MTWIDEN_MASK = 0x03

# vtype layout for Zvt
SEW_8 = 8
SEW_16 = 16
SEW_32 = 32
VSEW_8 = 0
VSEW_16 = 1
VSEW_32 = 2
VSEW_ENCODINGS = {SEW_8: VSEW_8, SEW_16: VSEW_16, SEW_32: VSEW_32}
ALTFMT_MASK = 0x01
ALTFMT_SHIFT = 8
VSEW_SHIFT = 3

# Register field shifts and masks
REG_MASK = 0x1F
RS1_SHIFT = 15
RS2_SHIFT = 20
RD_SHIFT = 7

# Instruction base match patterns
MATCH_MSETMTYPE = 0x84007057
MATCH_MSETTN = 0x88007057
MATCH_MSETTM = 0x88107057
MATCH_MSETTK = 0x88207057
MATCH_MSETMTYPEI = 0x88407057
MATCH_VTZERO = 0x43E06057
MATCH_VTDISCARD = 0x43C06057
MATCH_VTMV_V_T = 0x43F06057
MATCH_VTMV_T_V = 0x5E006057

# msetmtypei field shifts
MSETMTYPEI_VSEW_SHIFT = 23
MSETMTYPEI_MTWIDEN_SHIFT = 15
MSETMTYPEI_MTWIDEN_MASK = 0x03

# Tile indexing and shifts
TILE_MASK = 0x0F
TILE_INDEX_SHIFT = 1

# Matmul base matches and bit fields
MATCH_VTMM = 0xF2000077
MATCH_VTFMM = 0xF2001077
MATMUL_TILE_MASK = 0x0E
MATMUL_ALT_BIT = 1

# vtle / vtse Funct7 and match maps
FUNCT7_VTLE_8 = 0b0001001
FUNCT7_VTLE_16 = 0b0011001
FUNCT7_VTLE_32 = 0b0101001
FUNCT7_VTLE_MAP = {
    SEW_8: FUNCT7_VTLE_8,
    SEW_16: FUNCT7_VTLE_16,
    SEW_32: FUNCT7_VTLE_32,
}

MATCH_VTLE_8 = 0x12007007
MATCH_VTLE_16 = 0x32007007
MATCH_VTLE_32 = 0x52007007
MATCH_VTLE_MAP = {
    SEW_8: MATCH_VTLE_8,
    SEW_16: MATCH_VTLE_16,
    SEW_32: MATCH_VTLE_32,
}

MATCH_VTSE_8 = 0x12007027
MATCH_VTSE_16 = 0x32007027
MATCH_VTSE_32 = 0x52007027
MATCH_VTSE_MAP = {
    SEW_8: MATCH_VTSE_8,
    SEW_16: MATCH_VTSE_16,
    SEW_32: MATCH_VTSE_32,
}


def encode_tss(tile: int, pattern: int, index: int) -> int:
    """Encodes a Tile-Subset Selector (TSS) into a 32-bit scalar value.

    Args:
      tile: Tile specifier (0..15).
      pattern: Access pattern (0: row, 1: col).
      index: Row or column index (0..15 for TE=16).

    Returns:
      32-bit unsigned TSS word.
    """
    return (((tile & TSS_TILE_MASK) << TSS_TILE_SHIFT)
            | ((pattern & TSS_PATTERN_MASK) << TSS_PATTERN_SHIFT)
            | (index & TSS_INDEX_MASK))


def encode_mtype(tm: int, tk: int, mtwiden: int) -> int:
    """Encodes architectural mtype CSR value for msetmtype.

    Args:
      tm: Row capacity (0..16).
      tk: Outer dimension reduction parameter.
      mtwiden: Tile widening mode (0..3).

    Returns:
      Architectural mtype CSR value.
    """
    return (((tm & MTYPE_TM_MASK) << MTYPE_TM_SHIFT)
            | ((tk & MTYPE_TK_MASK) << MTYPE_TK_SHIFT)
            | (mtwiden & MTYPE_MTWIDEN_MASK))


def encode_vtype_zvt(sew: int, altfmt: int = 0) -> int:
    """Encodes architectural vtype value for msetmtype.

    Args:
      sew: Selected element width (8, 16, or 32).
      altfmt: Alternative floating-point format flag (0 or 1).

    Returns:
      Architectural vtype CSR value.
    """
    vsew = VSEW_ENCODINGS[sew]
    return ((altfmt & ALTFMT_MASK) << ALTFMT_SHIFT) | (vsew << VSEW_SHIFT)


def encode_msetmtype(
    rs1: int,
    rs2: int,
    sew: Optional[int] = None,
    mtwiden: Optional[int] = None,
) -> Tuple[int, str]:
    """Encodes msetmtype x0, x{rs1}, x{rs2}.

    Args:
      rs1: Source GPR for mtype.
      rs2: Source GPR for vtype.
      sew: Optional element width for descriptive comment.
      mtwiden: Optional widening mode for descriptive comment.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_MSETMTYPE
        | ((rs2 & REG_MASK) << RS2_SHIFT)
        | ((rs1 & REG_MASK) << RS1_SHIFT)
    )
    comment = f"# zvt: msetmtype x0, x{rs1}, x{rs2}"
    if sew is not None and mtwiden is not None:
        comment += f" sew={sew}, mtwiden={mtwiden}"
    asm = f".insn r 0b1010111, 0b111, 0b1000010, x0, x{rs1}, x{rs2}  {comment}"
    return word, asm


def encode_msettn(rd: int, rs1: int) -> Tuple[int, str]:
    """Encodes msettn x{rd}, x{rs1}.

    Args:
      rd: Destination GPR.
      rs1: Source GPR containing requested tn.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_MSETTN
        | ((rs1 & REG_MASK) << RS1_SHIFT)
        | ((rd & REG_MASK) << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1010111, 0b111, 0b1000100, x{rd}, x{rs1}, x0  # zvt: msettn"
        f" x{rd}, x{rs1}"
    )
    return word, asm


def encode_msettm(rd: int, rs1: int) -> Tuple[int, str]:
    """Encodes msettm x{rd}, x{rs1}.

    Args:
      rd: Destination GPR.
      rs1: Source GPR containing requested tm.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_MSETTM
        | ((rs1 & REG_MASK) << RS1_SHIFT)
        | ((rd & REG_MASK) << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1010111, 0b111, 0b1000100, x{rd}, x{rs1}, x1  # zvt: msettm"
        f" x{rd}, x{rs1}"
    )
    return word, asm


def encode_msettk(rd: int, rs1: int) -> Tuple[int, str]:
    """Encodes msettk x{rd}, x{rs1}.

    Args:
      rd: Destination GPR.
      rs1: Source GPR containing requested tk.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_MSETTK
        | ((rs1 & REG_MASK) << RS1_SHIFT)
        | ((rd & REG_MASK) << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1010111, 0b111, 0b1000100, x{rd}, x{rs1}, x2  # zvt: msettk"
        f" x{rd}, x{rs1}"
    )
    return word, asm


def encode_msetmtypei(sew: int, mtwiden: int) -> Tuple[int, str]:
    """Encodes msetmtypei with immediate sew and mtwiden.

    Args:
      sew: Selected element width (8, 16, or 32).
      mtwiden: Tile widening mode (0..3).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    vsew = VSEW_ENCODINGS[sew]
    word = (
        MATCH_MSETMTYPEI
        | (vsew << MSETMTYPEI_VSEW_SHIFT)
        | ((mtwiden & MSETMTYPEI_MTWIDEN_MASK) << MSETMTYPEI_MTWIDEN_SHIFT)
    )
    asm = f".word 0x{word:08x}  # zvt: msetmtypei sew={sew}, mtwiden={mtwiden}"
    return word, asm


def encode_vtzero(tile: int) -> Tuple[int, str]:
    """Encodes vtzero mt{tile}.

    Args:
      tile: Target matrix tile index (0..15).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    rd_val = (tile & TILE_MASK) << TILE_INDEX_SHIFT
    word = MATCH_VTZERO | (rd_val << RD_SHIFT)
    asm = f".word 0x{word:08x}  # zvt: vtzero mt{tile}"
    return word, asm


def encode_vtdiscard() -> Tuple[int, str]:
    """Encodes vtdiscard.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = MATCH_VTDISCARD
    asm = f".word 0x{word:08x}  # zvt: vtdiscard"
    return word, asm


def encode_vtmv_v_t(vd: int, rs1: int) -> Tuple[int, str]:
    """Encodes vtmv.v.t v{vd}, x{rs1}.

    Args:
      vd: Destination vector register index (0..31).
      rs1: Source GPR containing TSS.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_VTMV_V_T
        | ((rs1 & REG_MASK) << RS1_SHIFT)
        | ((vd & REG_MASK) << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1010111, 0b110, 0b0100001, x{vd}, x{rs1}, x31  # zvt:"
        f" vtmv.v.t v{vd}, x{rs1}"
    )
    return word, asm


def encode_vtmv_t_v(rs1: int, vs2: int) -> Tuple[int, str]:
    """Encodes vtmv.t.v x{rs1}, v{vs2}.

    Args:
      rs1: Destination GPR containing TSS.
      vs2: Source vector register index (0..31).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    word = (
        MATCH_VTMV_T_V
        | ((vs2 & REG_MASK) << RS2_SHIFT)
        | ((rs1 & REG_MASK) << RS1_SHIFT)
    )
    asm = (
        f".insn r 0b1010111, 0b110, 0b0101111, x0, x{rs1}, x{vs2}  # zvt:"
        f" vtmv.t.v x{rs1}, v{vs2}"
    )
    return word, asm


def encode_vtle(eew: int, rs1: int, rs2: int) -> Tuple[int, str]:
    """Encodes vtle{eew} x{rs2}, (x{rs1}).

    Args:
      eew: Effective element width (8, 16, or 32).
      rs1: Base address GPR.
      rs2: Source GPR containing TSS.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    funct7 = FUNCT7_VTLE_MAP[eew]
    word = (
        MATCH_VTLE_MAP[eew]
        | ((rs2 & REG_MASK) << RS2_SHIFT)
        | ((rs1 & REG_MASK) << RS1_SHIFT)
    )
    f7_bin = f"{funct7:07b}"
    asm = (
        f".insn r 0b0000111, 0b111, 0b{f7_bin}, x0, x{rs1}, x{rs2}  # zvt:"
        f" vtle{eew} x{rs2}, (x{rs1})"
    )
    return word, asm


def encode_vtse(eew: int, rs1: int, rs2: int) -> Tuple[int, str]:
    """Encodes vtse{eew} x{rs2}, (x{rs1}).

    Args:
      eew: Effective element width (8, 16, or 32).
      rs1: Base address GPR.
      rs2: Source GPR containing TSS.

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    funct7 = FUNCT7_VTLE_MAP[eew]
    word = (
        MATCH_VTSE_MAP[eew]
        | ((rs2 & REG_MASK) << RS2_SHIFT)
        | ((rs1 & REG_MASK) << RS1_SHIFT)
    )
    f7_bin = f"{funct7:07b}"
    asm = (
        f".insn r 0b0100111, 0b111, 0b{f7_bin}, x0, x{rs1}, x{rs2}  # zvt:"
        f" vtse{eew} x{rs2}, (x{rs1})"
    )
    return word, asm


def encode_vtmmu_tvv(tile: int, vs2: int, vs1: int) -> Tuple[int, str]:
    """Encodes vtmmu.tvv mt{tile}, v{vs2}, v{vs1}.

    Args:
      tile: Destination tile index (0..15).
      vs2: Multiplier vector register index (0..31).
      vs1: Multiplicand vector register index (0..31).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    rd_val = (tile & MATMUL_TILE_MASK) << TILE_INDEX_SHIFT
    word = (
        MATCH_VTMM
        | ((vs2 & REG_MASK) << RS2_SHIFT)
        | ((vs1 & REG_MASK) << RS1_SHIFT)
        | (rd_val << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1110111, 0b000, 0b1111001, x{rd_val}, x{vs1}, x{vs2}  #"
        f" zvt: vtmmu.tvv mt{tile}, v{vs2}, v{vs1}"
    )
    return word, asm


def encode_vtmms_tvv(tile: int, vs2: int, vs1: int) -> Tuple[int, str]:
    """Encodes vtmms.tvv mt{tile}, v{vs2}, v{vs1}.

    Args:
      tile: Destination tile index (0..15).
      vs2: Multiplier vector register index (0..31).
      vs1: Multiplicand vector register index (0..31).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    rd_val = ((tile & MATMUL_TILE_MASK) << TILE_INDEX_SHIFT) | MATMUL_ALT_BIT
    word = (
        MATCH_VTMM
        | ((vs2 & REG_MASK) << RS2_SHIFT)
        | ((vs1 & REG_MASK) << RS1_SHIFT)
        | (rd_val << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1110111, 0b000, 0b1111001, x{rd_val}, x{vs1}, x{vs2}  #"
        f" zvt: vtmms.tvv mt{tile}, v{vs2}, v{vs1}"
    )
    return word, asm


def encode_vtfmm_tvv(tile: int, vs2: int, vs1: int) -> Tuple[int, str]:
    """Encodes vtfmm.tvv mt{tile}, v{vs2}, v{vs1}.

    Args:
      tile: Destination tile index (0..15).
      vs2: Multiplier vector register index (0..31).
      vs1: Multiplicand vector register index (0..31).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    rd_val = (tile & MATMUL_TILE_MASK) << TILE_INDEX_SHIFT
    word = (
        MATCH_VTFMM
        | ((vs2 & REG_MASK) << RS2_SHIFT)
        | ((vs1 & REG_MASK) << RS1_SHIFT)
        | (rd_val << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1110111, 0b001, 0b1111001, x{rd_val}, x{vs1}, x{vs2}  #"
        f" zvt: vtfmm.tvv mt{tile}, v{vs2}, v{vs1}"
    )
    return word, asm


def encode_vtfmm_alt_tvv(tile: int, vs2: int, vs1: int) -> Tuple[int, str]:
    """Encodes vtfmm.alt.tvv mt{tile}, v{vs2}, v{vs1}.

    Args:
      tile: Destination tile index (0..15).
      vs2: Multiplier vector register index (0..31).
      vs1: Multiplicand vector register index (0..31).

    Returns:
      Tuple of (encoded instruction word, assembly string).
    """
    rd_val = ((tile & MATMUL_TILE_MASK) << TILE_INDEX_SHIFT) | MATMUL_ALT_BIT
    word = (
        MATCH_VTFMM
        | ((vs2 & REG_MASK) << RS2_SHIFT)
        | ((vs1 & REG_MASK) << RS1_SHIFT)
        | (rd_val << RD_SHIFT)
    )
    asm = (
        f".insn r 0b1110111, 0b001, 0b1111001, x{rd_val}, x{vs1}, x{vs2}  #"
        f" zvt: vtfmm.alt.tvv mt{tile}, v{vs2}, v{vs1}"
    )
    return word, asm
