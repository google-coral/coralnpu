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
"""Pre-assembly invariant validator for CoralNPU ISG.

Checks the generated .S payload text. The encoded ELF is checked separately by
postlink.py.
"""

import argparse
import os
import re
import sys
from typing import List, Optional, Tuple

from tests.isg.gen.constraints import (
    BRANCH_OPS,
    CSR_NAMES,
    DATA_BASE_REG,
    FLOAT_LOAD_OPS,
    FLOAT_RM_OPS,
    FLOAT_STORE_OPS,
    FORBIDDEN_OPS,
    ILLEGAL_STIMULUS_WORDS,
    LOAD_OPS,
    SAFE_READABLE_CSRS,
    SCRATCH_SIZE,
    STATIC_ROUNDING_MODES,
    STORE_OPS,
    UNSUPPORTED_FLOAT_OPS,
    get_access_size,
    writable_csrs,
)

from tests.isg.gen.rvv_constraints import (
    ALL_RVV_OPS,
    LEGAL_CONFIGS,
    LMUL_QUARTER,
    MAX_LMUL,
    STR_TO_LMUL,
    VEC_CARRY_BORROW_MASK,
    VEC_COMPARE_VI,
    VEC_COMPARE_VV,
    VEC_COMPARE_VX,
    VEC_EXT_OPS,
    VEC_FLOAT_CMP_OPS,
    VEC_FLOAT_NARROW,
    VEC_FLOAT_WIDEN,
    VEC_LOAD_INDEXED,
    VEC_LOAD_MASK,
    VEC_LOAD_STRIDED,
    VEC_LOAD_UNIT,
    VEC_LOAD_WHOLE,
    VEC_MASK_LOGICAL,
    VEC_MASK_SCALAR,
    VEC_MASK_UNARY,
    VEC_NARROW_WI,
    VEC_NARROW_WV,
    VEC_NARROW_WX,
    VEC_REDUCE_OPS,
    VEC_SEG_LOAD_INDEXED,
    VEC_SEG_MEM_OPS,
    VEC_SEG_STORE_INDEXED,
    VEC_SEG_STORE_OPS,
    VEC_STORE_INDEXED,
    VEC_STORE_MASK,
    VEC_STORE_STRIDED,
    VEC_STORE_UNIT,
    VEC_STORE_WHOLE,
    VEC_WHOLE_REG_MOVE,
    VEC_WIDEN_INT_OPS,
    VEC_WIDEN_WV,
    VEC_WIDEN_WX,
    VTYPE_BITS_TO_LMUL,
    VTYPE_BITS_TO_SEW,
    VectorState,
    extract_eew,
    is_rvv_op,
    parse_seg_op,
)

ALL_LOAD_OPS = LOAD_OPS | FLOAT_LOAD_OPS
ALL_STORE_OPS = STORE_OPS | FLOAT_STORE_OPS
MASK_PRODUCING_OPS = (
    VEC_COMPARE_VV
    | VEC_COMPARE_VX
    | VEC_COMPARE_VI
    | VEC_CARRY_BORROW_MASK
    | VEC_FLOAT_CMP_OPS
    | VEC_MASK_LOGICAL
    | VEC_MASK_UNARY
)
ALL_NARROW_OPS = VEC_NARROW_WV | VEC_NARROW_WX | VEC_NARROW_WI | VEC_FLOAT_NARROW
ALL_WIDEN_OPS = VEC_WIDEN_INT_OPS | VEC_FLOAT_WIDEN
ALL_VEC_STORE_OPS = (
    VEC_STORE_UNIT
    | VEC_STORE_STRIDED
    | VEC_STORE_INDEXED
    | VEC_STORE_WHOLE
    | VEC_STORE_MASK
    | VEC_SEG_STORE_OPS
)
ALL_VEC_MEM_OPS = (
    VEC_LOAD_UNIT
    | VEC_LOAD_STRIDED
    | VEC_LOAD_INDEXED
    | VEC_LOAD_WHOLE
    | VEC_LOAD_MASK
    | VEC_SEG_MEM_OPS
    | ALL_VEC_STORE_OPS
)

OP_IDX = 0
RD_IDX = 1
RS1_IDX = 1
RS2_IDX = 2
MEM_OFFSET_IDX = 2
MEM_BASE_IDX = 3
BRANCH_TARGET_IDX = 3
JUMP_TARGET_IDX = 2
JALR_BASE_IDX = 3
AUIPC_IMM_IDX = 2
MIN_TOKENS_FOR_AUIPC = 3
JALR_TARGET_OFFSET = 8
WORD_TOKENS_LEN = 2
WORD_STIMULUS_IDX = 1
CSR_RD_IDX = 1
CSR_REG_IDX = 2
CSR_SRC_IDX = 3
CSR_PSEUDO_REG_IDX = 1
CSR_PSEUDO_SRC_IDX = 2
AUTO_RADIX = 0
VS1_OPERAND_IDX = 3
VMV_WHOLE_NREG_IDX = 3
VL_WHOLE_NREG_IDX = 2
RGATHER_EI16_SEW = 16.0
MIN_NARROW_LMUL = 0.125
LMUL_SCALE_HALF = 2.0
SCALAR_OR_CONFIG_OPS = (
    frozenset({
        "vmv.x.s",
        "vmv.s.x",
        "vfmv.f.s",
        "vfmv.s.f",
        "vsetvli",
        "vsetivli",
        "vsetvl",
        "vlm.v",
        "vsm.v",
    })
    | VEC_MASK_LOGICAL
    | VEC_MASK_SCALAR
    | VEC_MASK_UNARY
)

# Real CSR instructions: op -> always writes (regardless of source operand).
_CSR_REAL_OPS = {
    "csrrw": True,
    "csrrs": False,
    "csrrc": False,
    "csrrwi": True,
    "csrrsi": False,
    "csrrci": False,
}
# CSR pseudo-instructions with no rd: op -> always writes.
_CSR_WRITE_PSEUDO_OPS = {
    "csrw": True,
    "csrs": False,
    "csrc": False,
    "csrwi": True,
    "csrsi": False,
    "csrci": False,
}

_ZERO_OPERANDS = {"x0", "zero", "0"}
_PLUS_4 = ".+4"
_BASE_REG_SET_RE = re.compile(r"^\.set\s+isg_base_reg\s*,\s*(\d+)\b")
_BASE_REG_COMMENT_RE = re.compile(r"^#\s*Base register:\s*x(\d+)\b")


def extract_base_reg(lines: List[str], default: int = DATA_BASE_REG) -> int:
    """Extracts the program's scratchpad base register from assembly lines."""
    for raw_line in lines:
        line = raw_line.strip()
        m = _BASE_REG_SET_RE.match(line) or _BASE_REG_COMMENT_RE.match(line)
        if m:
            return int(m.group(1))
    return default


class InvariantViolationError(Exception):
    """Raised when an instruction violates straight-line invariants."""


def _parse_csr(token: str, idx: int, line: str) -> int:
    if token in CSR_NAMES:
        return CSR_NAMES[token]
    try:
        return int(token, AUTO_RADIX)
    except ValueError:
        raise InvariantViolationError(
            f"Line {idx}: Unrecognized CSR operand '{token}': {line}"
        ) from None


def _csr_access(op: str,
                tokens: List[str]) -> Optional[Tuple[str, str, str, bool]]:
    """Returns (rd, csr, src, always_writes) for CSR ops, else None."""
    if op in _CSR_REAL_OPS:
        return (
            tokens[CSR_RD_IDX],
            tokens[CSR_REG_IDX],
            tokens[CSR_SRC_IDX],
            _CSR_REAL_OPS[op],
        )
    if op == "csrr":
        return tokens[CSR_RD_IDX], tokens[CSR_REG_IDX], "x0", False
    if op in _CSR_WRITE_PSEUDO_OPS:
        return (
            "x0",
            tokens[CSR_PSEUDO_REG_IDX],
            tokens[CSR_PSEUDO_SRC_IDX],
            _CSR_WRITE_PSEUDO_OPS[op],
        )
    return None


def _is_payload_instruction(code: str) -> bool:
    """Returns True if the stripped code line represents an instruction."""
    if not code or code.endswith(":"):
        return False
    if code.startswith(".") and not (code.startswith(".word")
                                     or code.startswith(".insn")):
        return False
    return True


def extract_payload_lines(lines: List[str]) -> List[str]:
    """Returns payload instruction lines between the ISG payload markers.

    Directives, labels, comments and blank lines are dropped, except `.word`,
    which emits an instruction word and therefore counts as payload.
    """
    in_payload = False
    payload_lines: List[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if "ISG RANDOMIZED PAYLOAD START" in line:
            in_payload = True
            continue
        if "ISG RANDOMIZED PAYLOAD END" in line:
            in_payload = False
            continue
        if not in_payload:
            continue
        code = line.split("#")[0].strip()
        if _is_payload_instruction(code):
            payload_lines.append(line)

    return payload_lines


def validate_assembly_lines(
    lines: List[str],
    traps_enabled: bool = False,
    base_reg: Optional[int] = None,
) -> None:
    """Validates all straight-line execution invariants in the assembly stream."""
    effective_base_reg = (
        base_reg if base_reg is not None else extract_base_reg(lines)
    )
    payload_lines = extract_payload_lines(lines)

    if not payload_lines:
        raise InvariantViolationError(
            "No payload instructions found between markers"
        )

    prev_auipc_reg: Optional[str] = None
    last_addi_imm: dict[str, int] = {}
    vstate = VectorState()

    for idx, line in enumerate(payload_lines):
        # Strip comments
        code = line.split("#")[0].strip()
        if not code:
            continue

        tokens = re.split(r"[\s,()]+", code)
        tokens = [t for t in tokens if t]
        try:
            prev_auipc_reg = _check_line(
                idx,
                line,
                tokens,
                traps_enabled,
                prev_auipc_reg,
                vstate,
                base_reg=effective_base_reg,
                last_addi_imm=last_addi_imm,
            )
            if (tokens[OP_IDX] == "addi" and len(tokens) >= 4
                    and tokens[2] in _ZERO_OPERANDS):
                last_addi_imm[tokens[1]] = int(tokens[3], AUTO_RADIX)
        except (IndexError, ValueError) as e:
            raise InvariantViolationError(
                f"Line {idx}: Malformed operands ({e}): {line}"
            ) from None


def _check_dest_base_reg(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    base_reg: int = DATA_BASE_REG,
) -> None:
    """Verifies that instructions never overwrite the base register."""
    if len(tokens) > 1 and tokens[RD_IDX] == f"x{base_reg}":
        if op not in ALL_STORE_OPS and op not in BRANCH_OPS:
            raise InvariantViolationError(
                f"Line {idx}: Destination register cannot be x{base_reg}: {line}"
            )


def _check_memory_line(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    base_reg: int = DATA_BASE_REG,
) -> None:
    """Verifies that memory operations use base_reg and have bounded offset."""
    kind = "Load" if op in ALL_LOAD_OPS else "Store"
    offset = int(tokens[MEM_OFFSET_IDX])
    base = tokens[MEM_BASE_IDX]
    size = get_access_size(op)
    if base != f"x{base_reg}":
        raise InvariantViolationError(
            f"Line {idx}: {kind} base register must be x{base_reg}, got {base}: {line}"
        )
    if not (0 <= offset <= SCRATCH_SIZE - size):
        raise InvariantViolationError(
            f"Line {idx}: {kind} offset {offset} out of bounds [0, {SCRATCH_SIZE - size}]: {line}"
        )


def _check_branch_line(idx: int, line: str, tokens: List[str]) -> None:
    """Verifies that branch operations are reflexive and target .+4."""
    rs1 = tokens[RS1_IDX]
    rs2 = tokens[RS2_IDX]
    if rs1 != rs2:
        raise InvariantViolationError(
            f"Line {idx}: Branch rs1 ({rs1}) must equal rs2 ({rs2}): {line}"
        )
    if "".join(tokens[BRANCH_TARGET_IDX:]) != _PLUS_4:
        raise InvariantViolationError(
            f"Line {idx}: Branch target must be .+4: {line}"
        )


def _check_jal_line(idx: int, line: str, tokens: List[str]) -> None:
    """Verifies that direct jumps target .+4."""
    if "".join(tokens[JUMP_TARGET_IDX:]) != _PLUS_4:
        raise InvariantViolationError(
            f"Line {idx}: jal target must be .+4: {line}"
        )


def _check_jalr_line(
    idx: int, line: str, tokens: List[str], prev_auipc_reg: Optional[str]
) -> None:
    """Verifies that indirect jumps are paired with preceding auipc."""
    xd = tokens[RD_IDX]
    offset = int(tokens[MEM_OFFSET_IDX])
    xt = tokens[JALR_BASE_IDX]
    if (xt in _ZERO_OPERANDS or prev_auipc_reg != xt
            or offset != JALR_TARGET_OFFSET):
        raise InvariantViolationError(
            f"Line {idx}: jalr {xd}, {offset}({xt}) not paired with auipc {xt}, 0: {line}"
        )


def _check_word_stimulus(idx: int, line: str, tokens: List[str]) -> None:
    """Verifies that .word only emits valid illegal instruction stimulus."""
    if (len(tokens) != WORD_TOKENS_LEN
            or int(tokens[WORD_STIMULUS_IDX],
                   AUTO_RADIX) not in ILLEGAL_STIMULUS_WORDS):
        raise InvariantViolationError(
            f"Line {idx}: .word is not an illegal-instruction stimulus: {line}"
        )


def _check_csr_line(
    idx: int, line: str, op: str, tokens: List[str], traps_enabled: bool
) -> None:
    """Verifies CSR access permissions against security invariants."""
    access = _csr_access(op, tokens)
    if access is None:
        return
    rd, csr_tok, src, always_writes = access
    csr_addr = _parse_csr(csr_tok, idx, line)
    writes = always_writes or src not in _ZERO_OPERANDS
    if writes and csr_addr not in writable_csrs(traps_enabled, always_writes):
        raise InvariantViolationError(
            f"Line {idx}: Write to unauthorized CSR 0x{csr_addr:03x}: {line}"
        )
    if rd not in _ZERO_OPERANDS and csr_addr not in SAFE_READABLE_CSRS:
        raise InvariantViolationError(
            f"Line {idx}: Read of unsafe CSR 0x{csr_addr:03x} into {rd}: {line}"
        )


def _check_float_line(idx: int, line: str, op: str, tokens: List[str]) -> None:
    """Verifies floating-point static rounding mode and ISA extensions."""
    if "dyn" in tokens[1:]:
        raise InvariantViolationError(
            f"Line {idx}: Dynamic rounding mode is not allowed: {line}"
        )
    if op in FLOAT_RM_OPS and tokens[-1] not in STATIC_ROUNDING_MODES:
        raise InvariantViolationError(
            f"Line {idx}: Missing static rounding mode (assembler default is dyn): {line}"
        )
    if op in UNSUPPORTED_FLOAT_OPS:
        raise InvariantViolationError(
            f"Line {idx}: Unsupported floating-point opcode: {line}"
        )


def _check_trap_stimulus(
    idx: int, line: str, op: str, traps_enabled: bool
) -> None:
    """Verifies trap stimulus presence against test configuration."""
    if not traps_enabled and op in ("ecall", ".word"):
        raise InvariantViolationError(
            f"Line {idx}: Trap instruction '{op}' present in non-trapping payload: {line}"
        )


def _check_auipc_tracker(op: str, tokens: List[str]) -> Optional[str]:
    """Tracks auipc destination register for pairing with jalr."""
    if (op == "auipc" and len(tokens) >= MIN_TOKENS_FOR_AUIPC
            and tokens[AUIPC_IMM_IDX] == "0"):
        return tokens[RD_IDX]
    return None


def _check_opcode_invariants(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    prev_auipc_reg: Optional[str],
    base_reg: int = DATA_BASE_REG,
) -> None:
    """Dispatches opcode-specific checks for memory and control flow."""
    if op in ALL_LOAD_OPS or op in ALL_STORE_OPS:
        _check_memory_line(idx, line, op, tokens, base_reg=base_reg)
        return
    if op in BRANCH_OPS:
        _check_branch_line(idx, line, tokens)
        return
    if op == "jal":
        _check_jal_line(idx, line, tokens)
        return
    if op == "jalr":
        _check_jalr_line(idx, line, tokens, prev_auipc_reg)
        return
    if op == ".word":
        _check_word_stimulus(idx, line, tokens)
        return


def _check_forbidden_ops(idx: int, line: str, op: str) -> None:
    """Verifies that forbidden opcodes never appear in payload."""
    if op in FORBIDDEN_OPS:
        raise InvariantViolationError(
            f"Line {idx}: Forbidden opcode in payload: {line}"
        )


def _check_vec_config(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    vstate: VectorState,
    last_addi_imm: Optional[dict[str, int]] = None,
) -> None:
    """Verifies vector configuration instruction parameters."""
    if op == "vsetvl":
        vtype_imm = (
            last_addi_imm.get(tokens[3]) if last_addi_imm is not None else None
        )
        if vtype_imm is None or (vtype_imm >> 6) != 0:
            raise InvariantViolationError(
                f"Line {idx}: vsetvl must use preceding addi with tu, mu: {line}"
            )
        sew = VTYPE_BITS_TO_SEW.get((vtype_imm >> 3) & 0x7)
        lmul = VTYPE_BITS_TO_LMUL.get(vtype_imm & 0x7)
        if sew is None or lmul is None or (sew, lmul) not in LEGAL_CONFIGS:
            raise InvariantViolationError(
                f"Line {idx}: Illegal vsetvl (SEW={sew}, LMUL={lmul}) configuration: {line}"
            )
        vstate.sew = sew
        vstate.lmul = lmul
        return

    if "tu" not in tokens or "mu" not in tokens:
        raise InvariantViolationError(
            f"Line {idx}: Vector configuration must use tu, mu: {line}"
        )
    sew_matches = [
        int(t[1:]) for t in tokens if t.startswith("e") and t[1:].isdigit()
    ]
    if not sew_matches:
        raise InvariantViolationError(
            f"Line {idx}: Could not parse SEW in vector config: {line}"
        )
    sew = sew_matches[0]
    lmul_matches = [STR_TO_LMUL[t] for t in tokens if t in STR_TO_LMUL]
    if not lmul_matches:
        raise InvariantViolationError(
            f"Line {idx}: Could not parse LMUL in vector config: {line}"
        )
    lmul = lmul_matches[0]
    if (sew, lmul) not in LEGAL_CONFIGS:
        raise InvariantViolationError(
            f"Line {idx}: Illegal (SEW={sew}, LMUL={lmul}) configuration: {line}"
        )
    vstate.sew = sew
    vstate.lmul = lmul


def _check_vec_mem(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    vstate: VectorState,
    base_reg: int = DATA_BASE_REG,
) -> None:
    """Verifies vector memory base register and indexed/segment operand spans."""
    if f"x{base_reg}" not in tokens:
        raise InvariantViolationError(
            f"Line {idx}: Vector load/store must use base x{base_reg}: {line}"
        )
    if op in VEC_SEG_MEM_OPS:
        nf, eew = parse_seg_op(op)
        vd = int(tokens[1][1:])
        is_indexed = op in (VEC_SEG_LOAD_INDEXED | VEC_SEG_STORE_INDEXED)
        raw_data_emul = (
            vstate.lmul if is_indexed else (eew / vstate.sew) * vstate.lmul
        )
        data_emul = max(1, int(raw_data_emul))
        if (raw_data_emul < LMUL_QUARTER or nf * raw_data_emul > MAX_LMUL
                or vd % data_emul != 0 or vd + nf * data_emul > 32):
            raise InvariantViolationError(
                f"Line {idx}: Segment op {op} register v{vd} invalid for NF={nf}, EMUL={raw_data_emul}: {line}"
            )
        if is_indexed:
            raw_idx_emul = (eew / vstate.sew) * vstate.lmul
            idx_emul = max(1, int(raw_idx_emul))
            vs2_token = next(
                t for t in tokens[2:]
                if t.startswith("v") and not t.endswith(".t")
            )
            vs2 = int(vs2_token[1:])
            if (raw_idx_emul < LMUL_QUARTER or raw_idx_emul > MAX_LMUL
                    or vs2 % idx_emul != 0):
                raise InvariantViolationError(
                    f"Line {idx}: Indexed segment op {op} vs2 v{vs2} invalid for EMUL={raw_idx_emul}: {line}"
                )
            if op in VEC_SEG_LOAD_INDEXED:
                vd_span = set(range(vd, vd + nf * data_emul))
                vs2_span = set(range(vs2, vs2 + idx_emul))
                if vd_span & vs2_span:
                    raise InvariantViolationError(
                        f"Line {idx}: Indexed segment load vd ({vd}) overlaps vs2 ({vs2}): {line}"
                    )
        return
    if op in (VEC_LOAD_UNIT | VEC_STORE_UNIT | VEC_LOAD_STRIDED
              | VEC_STORE_STRIDED):
        eew = extract_eew(op)
        raw_emul = (eew / vstate.sew) * vstate.lmul
        if raw_emul < LMUL_QUARTER or raw_emul > MAX_LMUL:
            raise InvariantViolationError(
                f"Line {idx}: {op} invalid EMUL={raw_emul} for SEW={vstate.sew}, LMUL={vstate.lmul}: {line}"
            )
        return
    if op in (VEC_LOAD_INDEXED | VEC_STORE_INDEXED):
        idx_eew = int(op.split("ei")[1].split(".")[0])
        raw_idx_emul = (idx_eew / vstate.sew) * vstate.lmul
        if raw_idx_emul < LMUL_QUARTER or raw_idx_emul > MAX_LMUL:
            raise InvariantViolationError(
                f"Line {idx}: {op} invalid index EMUL={raw_idx_emul} for SEW={vstate.sew}, LMUL={vstate.lmul}: {line}"
            )
        if op in (VEC_LOAD_INDEXED | VEC_STORE_INDEXED):
            vd = int(tokens[1][1:])
            vs2_token = next(
                t for t in tokens[2:]
                if t.startswith("v") and not t.endswith(".t")
            )
            vs2 = int(vs2_token[1:])
            data_emul = max(1, int(vstate.lmul))
            idx_emul = max(1, int(raw_idx_emul))
            vd_span = set(range(vd, vd + data_emul))
            vs2_span = set(range(vs2, vs2 + idx_emul))
            if (op in VEC_LOAD_INDEXED
                    or idx_eew != vstate.sew) and (vd_span & vs2_span):
                raise InvariantViolationError(
                    f"Line {idx}: Indexed {op} data ({vd}) cannot overlap vs2 ({vs2}): {line}"
                )


def _check_vec_narrow(
    idx: int, line: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies narrowing operation alignment and operand non-overlap."""
    dst_lmul = vstate.lmul
    src_lmul = 2.0 * vstate.lmul
    vd = int(tokens[1][1:])
    vs2 = int(tokens[2][1:])
    if vd % max(1, int(dst_lmul)) != 0:
        raise InvariantViolationError(
            f"Line {idx}: Narrowing vd v{vd} misaligned for LMUL={dst_lmul}: {line}"
        )
    if vs2 % max(1, int(src_lmul)) != 0:
        raise InvariantViolationError(
            f"Line {idx}: Narrowing vs2 v{vs2} misaligned for LMUL={src_lmul}: {line}"
        )
    vd_span = set(range(vd, vd + max(1, int(dst_lmul))))
    vs2_span = set(range(vs2, vs2 + max(1, int(src_lmul))))
    if vd_span & vs2_span:
        raise InvariantViolationError(
            f"Line {idx}: Narrowing vd ({vd}) cannot overlap vs2 ({vs2}): {line}"
        )
    if len(tokens) > 3 and tokens[3].startswith(
            "v") and not tokens[3].endswith(".t"):
        vs1 = int(tokens[3][1:])
        if vs1 % max(1, int(dst_lmul)) != 0:
            raise InvariantViolationError(
                f"Line {idx}: Narrowing vs1 v{vs1} misaligned for LMUL={dst_lmul}: {line}"
            )
        vs1_span = set(range(vs1, vs1 + max(1, int(dst_lmul))))
        if vs1_span & vs2_span:
            raise InvariantViolationError(
                f"Line {idx}: Narrowing vs1 ({vs1}) cannot overlap vs2 ({vs2}): {line}"
            )


def _check_vec_widen(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies widening operation alignment and operand non-overlap."""
    dst_lmul = 2.0 * vstate.lmul
    vd = int(tokens[1][1:])
    if vd % max(1, int(dst_lmul)) != 0:
        raise InvariantViolationError(
            f"Line {idx}: Widening vd v{vd} misaligned for LMUL={dst_lmul}: {line}"
        )
    vd_span = set(range(vd, vd + max(1, int(dst_lmul))))
    vs2_wide_span: Optional[set[int]] = None
    for i, t in enumerate(tokens[2:], start=2):
        if not t.startswith("v") or t.endswith(".t"):
            continue
        r = int(t[1:])
        src_lmul = (
            dst_lmul if
            (i == 2 and op in (VEC_WIDEN_WV | VEC_WIDEN_WX)) else vstate.lmul
        )
        if r % max(1, int(src_lmul)) != 0:
            raise InvariantViolationError(
                f"Line {idx}: Widening source v{r} misaligned for LMUL={src_lmul}: {line}"
            )
        src_span = set(range(r, r + max(1, int(src_lmul))))
        if i == 2 and op in VEC_WIDEN_WV:
            vs2_wide_span = src_span
        if src_lmul == vstate.lmul and (vd_span & src_span):
            raise InvariantViolationError(
                f"Line {idx}: Widening vd ({vd}) cannot overlap source v{r}: {line}"
            )
        if i == 3 and vs2_wide_span is not None and (vs2_wide_span & src_span):
            raise InvariantViolationError(
                f"Line {idx}: Widening .wv vs2 cannot overlap vs1 v{r}: {line}"
            )


def _check_vec_gather_slide(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies vector gather, slide, and extension non-overlap constraints."""
    vd = int(tokens[1][1:])
    vs2 = int(tokens[2][1:])
    eff_lmul = vstate.lmul
    vd_span = set(range(vd, vd + max(1, int(eff_lmul))))
    vs2_span = set(range(vs2, vs2 + max(1, int(eff_lmul))))
    if vd_span & vs2_span:
        raise InvariantViolationError(
            f"Line {idx}: {op} vd ({vd}) cannot overlap vs2 ({vs2}): {line}"
        )
    if op in ("vrgather.vv", "vrgatherei16.vv"):
        vs1 = int(tokens[VS1_OPERAND_IDX][1:])
        idx_lmul = ((RGATHER_EI16_SEW / vstate.sew) *
                    vstate.lmul if op == "vrgatherei16.vv" else vstate.lmul)
        vs1_span = set(range(vs1, vs1 + max(1, int(idx_lmul))))
        if vd_span & vs1_span:
            raise InvariantViolationError(
                f"Line {idx}: {op} vd ({vd}) cannot overlap vs1 ({vs1}): {line}"
            )


def _check_vec_mask_v0(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies masked and v0-carry/merge vector operations never use v0 as a data/source operand."""
    has_mask = "v0.t" in tokens or op.endswith(
        (".vvm", ".vxm", ".vim", ".vfm")
    )
    if not has_mask:
        return
    operand_tokens = [
        t for t in tokens[1:-1] if t.startswith("v") and not t.endswith(".t")
    ]
    for pos, tok in enumerate(operand_tokens):
        reg = int(tok[1:])
        if pos == 0:
            if op in ALL_WIDEN_OPS:
                span = max(1, int(2.0 * vstate.lmul))
            elif op in VEC_SEG_MEM_OPS:
                nf, eew = parse_seg_op(op)
                field_emul = (
                    vstate.lmul if op
                    in (VEC_SEG_LOAD_INDEXED | VEC_SEG_STORE_INDEXED) else
                    (eew / vstate.sew) * vstate.lmul
                )
                span = nf * max(1, int(field_emul))
            elif op in (VEC_LOAD_UNIT | VEC_STORE_UNIT | VEC_LOAD_STRIDED
                        | VEC_STORE_STRIDED):
                eew = extract_eew(op)
                span = max(1, int((eew / vstate.sew) * vstate.lmul))
            elif op in VEC_REDUCE_OPS or op in MASK_PRODUCING_OPS:
                span = 1
            else:
                span = max(1, int(vstate.lmul))
        elif pos == 1 and op in (ALL_NARROW_OPS | VEC_WIDEN_WV | VEC_WIDEN_WX):
            span = max(1, int(2.0 * vstate.lmul))
        elif op in (VEC_LOAD_INDEXED | VEC_STORE_INDEXED | VEC_SEG_LOAD_INDEXED
                    | VEC_SEG_STORE_INDEXED):
            idx_eew = int(op.split("ei")[1].split(".")[0])
            span = max(1, int((idx_eew / vstate.sew) * vstate.lmul))
        elif pos == 2 and op in VEC_REDUCE_OPS:
            span = 1
        else:
            span = max(1, int(vstate.lmul))
        reg_span = set(range(reg, reg + span))
        if 0 in reg_span and not (pos == 0 and op in
                                  (VEC_COMPARE_VV | VEC_COMPARE_VX
                                   | VEC_COMPARE_VI | VEC_FLOAT_CMP_OPS)):
            raise InvariantViolationError(
                f"Line {idx}: Masked operation cannot use v0 in {tok}: {line}"
            )


def _check_whole_reg_alignment(
    idx: int, line: str, op: str, tokens: List[str]
) -> None:
    """Verifies whole-register operations align to their register group size."""
    n_regs = int(
        op[VMV_WHOLE_NREG_IDX] if op.
        startswith("vmv") else op[VL_WHOLE_NREG_IDX]
    )
    for t in tokens[1:]:
        if t.startswith("v") and not t.endswith(".t"):
            r = int(t[1:])
            if r % n_regs != 0:
                raise InvariantViolationError(
                    f"Line {idx}: Whole-register op {op} register v{r} misaligned for N={n_regs}: {line}"
                )


def _check_reduce_alignment(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies reduction vs2 operand aligns to active LMUL and widening reductions avoid vs1 overlap."""
    vs2 = int(tokens[2][1:])
    emul = max(1, int(vstate.lmul))
    if vs2 % emul != 0:
        raise InvariantViolationError(
            f"Line {idx}: Reduction vs2 v{vs2} misaligned for LMUL={vstate.lmul}: {line}"
        )
    if op in ("vwredsumu.vs", "vwredsum.vs"):
        vs1 = int(tokens[3][1:])
        if vs1 in set(range(vs2, vs2 + emul)):
            raise InvariantViolationError(
                f"Line {idx}: Widening reduction vs1 v{vs1} overlaps vs2 v{vs2}: {line}"
            )


def _check_mask_index_or_compress(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies viota.m and vcompress.vm alignment and overlap rules."""
    emul = max(1, int(vstate.lmul))
    vd = int(tokens[1][1:])
    vs2 = int(tokens[2][1:])
    vd_span = set(range(vd, vd + emul))
    if vd % emul != 0:
        raise InvariantViolationError(
            f"Line {idx}: {op} vd v{vd} misaligned for LMUL={vstate.lmul}: {line}"
        )
    if op == "viota.m":
        if vs2 in vd_span:
            raise InvariantViolationError(
                f"Line {idx}: viota.m vd ({vd}) cannot overlap vs2 ({vs2}): {line}"
            )
        return
    vs1 = int(tokens[3][1:])
    vs2_span = set(range(vs2, vs2 + emul))
    if vs2 % emul != 0 or (vd_span & vs2_span) or vs1 in (vd_span | vs2_span):
        raise InvariantViolationError(
            f"Line {idx}: vcompress.vm invalid alignment or overlap: {line}"
        )


def _check_standard_reg_alignment(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies vector operands align to active LMUL (or effective EMUL for memory/narrowing)."""
    for t in tokens[1:]:
        if t.startswith("v") and not t.endswith(".t"):
            r = int(t[1:])
            if t == tokens[1] and op in ALL_NARROW_OPS:
                eff_lmul = max(MIN_NARROW_LMUL, vstate.lmul / LMUL_SCALE_HALF)
            elif op in (VEC_LOAD_UNIT | VEC_STORE_UNIT | VEC_LOAD_STRIDED
                        | VEC_STORE_STRIDED):
                eew = extract_eew(op)
                eff_lmul = (eew / vstate.sew) * vstate.lmul
            elif op in (VEC_LOAD_INDEXED
                        | VEC_STORE_INDEXED) and t != tokens[1]:
                idx_eew = int(op.split("ei")[1].split(".")[0])
                eff_lmul = (idx_eew / vstate.sew) * vstate.lmul
            else:
                eff_lmul = vstate.lmul
            if r % max(1, int(eff_lmul)) != 0:
                raise InvariantViolationError(
                    f"Line {idx}: Register v{r} misaligned for LMUL={eff_lmul}: {line}"
                )


def _check_vec_alignment(
    idx: int, line: str, op: str, tokens: List[str], vstate: VectorState
) -> None:
    """Verifies vector register grouping alignment against active LMUL."""
    if (op in VEC_WHOLE_REG_MOVE or op in VEC_LOAD_WHOLE
            or op in VEC_STORE_WHOLE):
        _check_whole_reg_alignment(idx, line, op, tokens)
    elif op in VEC_REDUCE_OPS:
        _check_reduce_alignment(idx, line, op, tokens, vstate)
    elif op in (ALL_WIDEN_OPS | ALL_NARROW_OPS | VEC_SEG_MEM_OPS):
        return
    elif op in ("viota.m", "vcompress.vm"):
        _check_mask_index_or_compress(idx, line, op, tokens, vstate)
    elif op not in SCALAR_OR_CONFIG_OPS:
        _check_standard_reg_alignment(idx, line, op, tokens, vstate)


def _check_vector_line(
    idx: int,
    line: str,
    op: str,
    tokens: List[str],
    vstate: VectorState,
    base_reg: int = DATA_BASE_REG,
    last_addi_imm: Optional[dict[str, int]] = None,
) -> None:
    """Verifies vector instruction syntax, configuration, alignments, and hazards."""
    if not is_rvv_op(op):
        return
    if op in ("vsetvli", "vsetivli", "vsetvl"):
        _check_vec_config(idx, line, op, tokens, vstate, last_addi_imm)
    elif op in ALL_VEC_MEM_OPS:
        _check_vec_mem(idx, line, op, tokens, vstate, base_reg=base_reg)
    elif op in ALL_NARROW_OPS:
        _check_vec_narrow(idx, line, tokens, vstate)
    elif op in ALL_WIDEN_OPS:
        _check_vec_widen(idx, line, op, tokens, vstate)
    elif (op.startswith("vrgather") or op.startswith("vslideup")
          or op in ("vslide1up.vx", "vfslide1up.vf") or op in VEC_EXT_OPS):
        _check_vec_gather_slide(idx, line, op, tokens, vstate)

    _check_vec_mask_v0(idx, line, op, tokens, vstate)
    _check_vec_alignment(idx, line, op, tokens, vstate)


def _check_zvt_line(
    idx: int,
    line: str,
    vstate: VectorState,
    base_reg: int = DATA_BASE_REG,
) -> bool:
    """Validates Zvt matrix instruction annotations and updates state."""
    if "# zvt:" not in line:
        return False
    zvt_part = line.split("# zvt:")[1].strip()
    zvt_tokens = re.split(r"[\s,()]+", zvt_part)
    zvt_tokens = [t for t in zvt_tokens if t]
    zvt_op = zvt_tokens[0]
    if zvt_op.startswith("vtle") or zvt_op.startswith("vtse"):
        if len(zvt_tokens) <= 2 or zvt_tokens[2] != f"x{base_reg}":
            raise InvariantViolationError(
                f"Line {idx}: {zvt_op} must use base x{base_reg}: {line}"
            )
    elif zvt_op in ("msettn", "msettm", "msettk"):
        if len(zvt_tokens) > 1 and zvt_tokens[1] == f"x{base_reg}":
            raise InvariantViolationError(
                f"Line {idx}: {zvt_op} destination cannot be x{base_reg}: {line}"
            )
    elif zvt_op in ("msetmtype", "msetmtypei"):
        m_sew = re.search(r"sew=(\d+)", line)
        m_mtwiden = re.search(r"mtwiden=(\d+)", line)
        if m_sew and m_mtwiden:
            sew_val = int(m_sew.group(1))
            mtwiden_val = int(m_mtwiden.group(1))
            if sew_val == 8 and mtwiden_val == 2:
                raise InvariantViolationError(
                    f"Line {idx}: (sew=8, mtwiden=2) is illegal in Zvt v0.5: {line}"
                )
            if mtwiden_val == 0:
                vstate.sew = 32
                vstate.lmul = 1.0
            else:
                vstate.sew = sew_val
                vstate.lmul = 1.0 if sew_val == 8 else (
                    2.0 if sew_val == 16 else 4.0
                )
    return True


def _check_line(
    idx: int,
    line: str,
    tokens: List[str],
    traps_enabled: bool,
    prev_auipc_reg: Optional[str],
    vstate: VectorState,
    base_reg: int = DATA_BASE_REG,
    last_addi_imm: Optional[dict[str, int]] = None,
) -> Optional[str]:
    """Checks one payload instruction.

    Returns:
      The register written by this line if it is `auipc xT, 0` (for jalr
      pairing), else None.

    Raises:
      InvariantViolationError: The line violates an invariant.
      IndexError, ValueError: The line's operands are malformed.
    """
    op = tokens[OP_IDX]

    if _check_zvt_line(idx, line, vstate, base_reg=base_reg):
        return None

    _check_forbidden_ops(idx, line, op)
    _check_dest_base_reg(idx, line, op, tokens, base_reg=base_reg)
    _check_opcode_invariants(
        idx, line, op, tokens, prev_auipc_reg, base_reg=base_reg
    )
    _check_csr_line(idx, line, op, tokens, traps_enabled)
    _check_float_line(idx, line, op, tokens)
    _check_trap_stimulus(idx, line, op, traps_enabled)
    _check_vector_line(
        idx,
        line,
        op,
        tokens,
        vstate,
        base_reg=base_reg,
        last_addi_imm=last_addi_imm
    )

    return _check_auipc_tracker(op, tokens)


def main() -> None:
    """Parses arguments and runs the invariant validator on an assembly file."""
    parser = argparse.ArgumentParser(
        description="CoralNPU ISG Invariant Validator"
    )
    parser.add_argument(
        "--assembly", required=True, help="Path to assembly .S file"
    )
    parser.add_argument(
        "--traps-enabled",
        action="store_true",
        help="Whether traps are enabled in test",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print validation pass messages to stdout",
    )
    args = parser.parse_args()
    verbose = args.verbose or os.environ.get("ISG_VERBOSE", "").strip().lower(
    ) in ("1", "true")

    with open(args.assembly, "r", encoding="utf-8") as f:
        lines = f.readlines()

    try:
        validate_assembly_lines(lines, traps_enabled=args.traps_enabled)
        if verbose:
            print(f"Validation PASSED for {args.assembly}")
    except InvariantViolationError as e:
        print(f"Validation FAILED: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
