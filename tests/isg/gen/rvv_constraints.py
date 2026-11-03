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
"""Operand synthesis and stateful legality rules for RVV (zve32f) in CoralNPU ISG."""

from dataclasses import dataclass
import random
import re
from typing import AbstractSet, Dict, List, Optional, Sequence, Set, Tuple, Union

DATA_BASE_REG = 31
SCRATCH_SIZE = 2048

VLEN_BITS = 128
VREG_COUNT = 32
VREG_INT_MAX = 16
VREG_FLOAT_MIN = 16

GPR_POOL = list(range(1, 31))
FPR_POOL = list(range(0, 32))

AvoidRegs = Optional[Union[int, AbstractSet[int], Sequence[int]]]


def _normalize_avoid(avoid: AvoidRegs) -> Set[int]:
    """Normalizes an optional single register or collection of registers into a set."""
    if avoid is None:
        return set()
    if isinstance(avoid, int):
        return {avoid}
    return set(avoid)


def get_gpr_pool(
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> List[int]:
    """Returns general-purpose registers available for payload operands (excluding x0, base_reg, and avoid_gpr)."""
    avoid_set = _normalize_avoid(avoid_gpr)
    pool = [r for r in range(1, 32) if r != base_reg and r not in avoid_set]
    return pool if pool else [r for r in range(1, 32) if r != base_reg]


def get_fpr_pool(avoid_fpr: AvoidRegs = None) -> List[int]:
    """Returns floating-point registers available for payload operands (excluding avoid_fpr)."""
    avoid_set = _normalize_avoid(avoid_fpr)
    pool = [r for r in FPR_POOL if r not in avoid_set]
    return pool if pool else list(FPR_POOL)


SEW_8 = 8
SEW_16 = 16
SEW_32 = 32

LMUL_EIGHTH = 0.125
LMUL_QUARTER = 0.25
LMUL_HALF = 0.5
LMUL_ONE = 1.0
LMUL_TWO = 2.0
LMUL_FOUR = 4.0
LMUL_EIGHT = 8.0

MAX_LMUL = LMUL_EIGHT
NARROW_MAX_LMUL = LMUL_FOUR
INDEXED_LOAD_MAX_LMUL = LMUL_FOUR

SIMM5_MIN = -16
SIMM5_MAX = 15
UIMM5_MAX = 31

MASK_PROBABILITY = 0.15
INDEX_BYTE_MASK = "0x7C"
INDEX_HWORD_MASK = "0x7FC"

VMV_WHOLE_NREG_IDX = 3
VL_WHOLE_NREG_IDX = 2
BITS_PER_BYTE = 8
STRIDE_CANDIDATES = (0, 1, 2, 4, 8, 16)
NONZERO_STRIDE_CANDIDATES = (1, 2, 4, 8, 16)

SEW_TO_VTYPE_BITS = {8: 0, 16: 1, 32: 2}
LMUL_TO_VTYPE_BITS = {
    1.0: 0,
    2.0: 1,
    4.0: 2,
    8.0: 3,
    0.25: 6,
    0.5: 7,
}
VTYPE_BITS_TO_SEW = {v: k for k, v in SEW_TO_VTYPE_BITS.items()}
VTYPE_BITS_TO_LMUL = {v: k for k, v in LMUL_TO_VTYPE_BITS.items()}

# Legal (SEW, LMUL) combinations for zve32f (VLEN=128, ELEN=32).
# Constraint: SEW <= 32 * LMUL.
LEGAL_CONFIGS = [
    # SEW = 8 (min LMUL = 8/32 = 1/4 = 0.25)
    (8, 0.25),
    (8, 0.5),
    (8, 1.0),
    (8, 2.0),
    (8, 4.0),
    (8, 8.0),
    # SEW = 16 (min LMUL = 16/32 = 1/2 = 0.5)
    (16, 0.5),
    (16, 1.0),
    (16, 2.0),
    (16, 4.0),
    (16, 8.0),
    # SEW = 32 (min LMUL = 32/32 = 1.0)
    (32, 1.0),
    (32, 2.0),
    (32, 4.0),
    (32, 8.0),
]

LMUL_TO_STR = {
    0.125: "mf8",
    0.25: "mf4",
    0.5: "mf2",
    1.0: "m1",
    2.0: "m2",
    4.0: "m4",
    8.0: "m8",
}

STR_TO_LMUL = {v: k for k, v in LMUL_TO_STR.items()}


@dataclass
class VectorState:
    """Maintains dynamic vector architectural configuration state."""

    sew: int = 32  # 8, 16, 32
    lmul: float = 1.0  # 0.125 .. 8.0
    vl: int = 4
    vta: int = 0  # 0: undisturbed (tu)
    vma: int = 0  # 0: undisturbed (mu)

    @property
    def vlmax(self) -> int:
        """Returns maximum vector length for current SEW and LMUL configuration."""
        return max(1, int(VLEN_BITS * self.lmul // self.sew))

    def get_valid_vregs(self,
                        custom_lmul: Optional[float] = None) -> List[int]:
        """Returns valid vector register group indices aligned to effective LMUL."""
        eff_lmul = self.lmul if custom_lmul is None else custom_lmul
        step = max(1, int(eff_lmul))
        return list(range(0, VREG_COUNT, step))

    def get_reg_span(self,
                     reg: int,
                     custom_lmul: Optional[float] = None) -> Set[int]:
        """Returns the set of physical vector registers occupied by a register group."""
        eff_lmul = self.lmul if custom_lmul is None else custom_lmul
        count = max(1, int(eff_lmul))
        return set(range(reg, min(VREG_COUNT, reg + count)))


# Vector Opcode Groupings
VSET_OPS = {"vsetvli", "vsetivli", "vsetvl"}

VEC_INTEGER_VV = {
    "vadd.vv",
    "vsub.vv",
    "vminu.vv",
    "vmin.vv",
    "vmaxu.vv",
    "vmax.vv",
    "vand.vv",
    "vor.vv",
    "vxor.vv",
    "vsaddu.vv",
    "vsadd.vv",
    "vssubu.vv",
    "vssub.vv",
    "vsll.vv",
    "vsmul.vv",
    "vsrl.vv",
    "vsra.vv",
    "vssrl.vv",
    "vssra.vv",
    "vaaddu.vv",
    "vaadd.vv",
    "vasubu.vv",
    "vasub.vv",
    "vdivu.vv",
    "vdiv.vv",
    "vremu.vv",
    "vrem.vv",
    "vmulhu.vv",
    "vmul.vv",
    "vmulhsu.vv",
    "vmulh.vv",
}

VEC_INTEGER_VX = {
    "vadd.vx",
    "vsub.vx",
    "vrsub.vx",
    "vminu.vx",
    "vmin.vx",
    "vmaxu.vx",
    "vmax.vx",
    "vand.vx",
    "vor.vx",
    "vxor.vx",
    "vsaddu.vx",
    "vsadd.vx",
    "vssubu.vx",
    "vssub.vx",
    "vsll.vx",
    "vsmul.vx",
    "vsrl.vx",
    "vsra.vx",
    "vssrl.vx",
    "vssra.vx",
    "vaaddu.vx",
    "vaadd.vx",
    "vasubu.vx",
    "vasub.vx",
    "vdivu.vx",
    "vdiv.vx",
    "vremu.vx",
    "vrem.vx",
    "vmulhu.vx",
    "vmul.vx",
    "vmulhsu.vx",
    "vmulh.vx",
}

VEC_INTEGER_VI = {
    "vadd.vi",
    "vrsub.vi",
    "vand.vi",
    "vor.vi",
    "vxor.vi",
    "vsaddu.vi",
    "vsadd.vi",
    "vsll.vi",
    "vsrl.vi",
    "vsra.vi",
    "vssrl.vi",
    "vssra.vi",
}

VEC_INT_MAC_VV = {"vmadd.vv", "vnmsub.vv", "vmacc.vv", "vnmsac.vv"}
VEC_INT_MAC_VX = {"vmadd.vx", "vnmsub.vx", "vmacc.vx", "vnmsac.vx"}

VEC_WIDEN_VV = {
    "vwaddu.vv",
    "vwadd.vv",
    "vwsubu.vv",
    "vwsub.vv",
    "vwmulu.vv",
    "vwmulsu.vv",
    "vwmul.vv",
}
VEC_WIDEN_VX = {
    "vwaddu.vx",
    "vwadd.vx",
    "vwsubu.vx",
    "vwsub.vx",
    "vwmulu.vx",
    "vwmulsu.vx",
    "vwmul.vx",
}
VEC_WIDEN_WV = {"vwaddu.wv", "vwadd.wv", "vwsubu.wv", "vwsub.wv"}
VEC_WIDEN_WX = {"vwaddu.wx", "vwadd.wx", "vwsubu.wx", "vwsub.wx"}
VEC_WIDEN_MAC_VV = {"vwmaccu.vv", "vwmacc.vv", "vwmaccsu.vv"}
VEC_WIDEN_MAC_VX = {"vwmaccu.vx", "vwmacc.vx", "vwmaccus.vx", "vwmaccsu.vx"}
VEC_WIDEN_INT_OPS = (
    VEC_WIDEN_VV
    | VEC_WIDEN_VX
    | VEC_WIDEN_WV
    | VEC_WIDEN_WX
    | VEC_WIDEN_MAC_VV
    | VEC_WIDEN_MAC_VX
)

VEC_EXT_VF2 = {"vzext.vf2", "vsext.vf2"}
VEC_EXT_VF4 = {"vzext.vf4", "vsext.vf4"}
VEC_EXT_OPS = VEC_EXT_VF2 | VEC_EXT_VF4

VEC_NARROW_WV = {"vnsrl.wv", "vnsra.wv", "vnclipu.wv", "vnclip.wv"}
VEC_NARROW_WX = {"vnsrl.wx", "vnsra.wx", "vnclipu.wx", "vnclip.wx"}
VEC_NARROW_WI = {"vnsrl.wi", "vnsra.wi", "vnclipu.wi", "vnclip.wi"}

VEC_CARRY_BORROW_DATA = {
    "vadc.vvm",
    "vsbc.vvm",
    "vadc.vxm",
    "vsbc.vxm",
    "vadc.vim",
}
VEC_CARRY_BORROW_MASK = {
    "vmadc.vvm",
    "vmadc.vv",
    "vmsbc.vvm",
    "vmsbc.vv",
    "vmadc.vxm",
    "vmadc.vx",
    "vmsbc.vxm",
    "vmsbc.vx",
    "vmadc.vim",
    "vmadc.vi",
}

VEC_MERGE_OPS = {"vmerge.vvm", "vmerge.vxm", "vmerge.vim"}

VEC_COMPARE_VV = {
    "vmseq.vv",
    "vmsne.vv",
    "vmsltu.vv",
    "vmslt.vv",
    "vmsleu.vv",
    "vmsle.vv",
}
VEC_COMPARE_VX = {
    "vmseq.vx",
    "vmsne.vx",
    "vmsltu.vx",
    "vmslt.vx",
    "vmsleu.vx",
    "vmsle.vx",
    "vmsgtu.vx",
    "vmsgt.vx",
}
VEC_COMPARE_VI = {
    "vmseq.vi",
    "vmsne.vi",
    "vmsleu.vi",
    "vmsle.vi",
    "vmsgtu.vi",
    "vmsgt.vi",
}

VEC_REDUCE_OPS = {
    "vredsum.vs",
    "vredand.vs",
    "vredor.vs",
    "vredxor.vs",
    "vredminu.vs",
    "vredmin.vs",
    "vredmaxu.vs",
    "vredmax.vs",
    "vwredsumu.vs",
    "vwredsum.vs",
    "vfredusum.vs",
    "vfredosum.vs",
    "vfredmin.vs",
    "vfredmax.vs",
}

VEC_MASK_LOGICAL = {
    "vmandn.mm",
    "vmand.mm",
    "vmor.mm",
    "vmxor.mm",
    "vmorn.mm",
    "vmnand.mm",
    "vmnor.mm",
    "vmxnor.mm",
}
VEC_MASK_SCALAR = {"vcpop.m", "vfirst.m"}
VEC_MASK_UNARY = {"vmsbf.m", "vmsof.m", "vmsif.m"}
VEC_MASK_IDX = {"viota.m", "vid.v"}
VEC_MASK_OPS = (
    VEC_MASK_LOGICAL | VEC_MASK_SCALAR | VEC_MASK_UNARY | VEC_MASK_IDX
)

VEC_MOVE_OPS = {
    "vmv.v.v",
    "vmv.v.x",
    "vmv.v.i",
    "vmv.x.s",
    "vmv.s.x",
    "vfmv.f.s",
    "vfmv.s.f",
    "vfmv.v.f",
}

VEC_PERMUTE_OPS = {
    "vslideup.vx",
    "vslideup.vi",
    "vslidedown.vx",
    "vslidedown.vi",
    "vslide1up.vx",
    "vslide1down.vx",
    "vfslide1up.vf",
    "vfslide1down.vf",
    "vrgather.vv",
    "vrgather.vx",
    "vrgather.vi",
    "vrgatherei16.vv",
    "vcompress.vm",
}

VEC_WHOLE_REG_MOVE = {"vmv1r.v", "vmv2r.v", "vmv4r.v", "vmv8r.v"}

VEC_FLOAT_VV = {
    "vfadd.vv",
    "vfsub.vv",
    "vfmin.vv",
    "vfmax.vv",
    "vfsgnj.vv",
    "vfsgnjn.vv",
    "vfsgnjx.vv",
    "vfdiv.vv",
    "vfmul.vv",
    "vfmadd.vv",
    "vfnmadd.vv",
    "vfmsub.vv",
    "vfnmsub.vv",
    "vfmacc.vv",
    "vfnmacc.vv",
    "vfmsac.vv",
    "vfnmsac.vv",
}
VEC_FLOAT_VF = {
    "vfadd.vf",
    "vfsub.vf",
    "vfrsub.vf",
    "vfmin.vf",
    "vfmax.vf",
    "vfsgnj.vf",
    "vfsgnjn.vf",
    "vfsgnjx.vf",
    "vfdiv.vf",
    "vfrdiv.vf",
    "vfmul.vf",
    "vfmadd.vf",
    "vfnmadd.vf",
    "vfmsub.vf",
    "vfnmsub.vf",
    "vfmacc.vf",
    "vfnmacc.vf",
    "vfmsac.vf",
    "vfnmsac.vf",
    "vfmerge.vfm",
}
VEC_FLOAT_FMA_VF = {
    "vfmadd.vf",
    "vfnmadd.vf",
    "vfmsub.vf",
    "vfnmsub.vf",
    "vfmacc.vf",
    "vfnmacc.vf",
    "vfmsac.vf",
    "vfnmsac.vf",
}
VEC_FLOAT_CMP_VV = {"vmfeq.vv", "vmfle.vv", "vmflt.vv", "vmfne.vv"}
VEC_FLOAT_CMP_VF = {
    "vmfeq.vf",
    "vmfle.vf",
    "vmflt.vf",
    "vmfne.vf",
    "vmfgt.vf",
    "vmfge.vf",
}
VEC_FLOAT_CMP_OPS = VEC_FLOAT_CMP_VV | VEC_FLOAT_CMP_VF
VEC_FLOAT_UNARY = {
    "vfsqrt.v",
    "vfrsqrt7.v",
    "vfrec7.v",
    "vfclass.v",
    "vfcvt.xu.f.v",
    "vfcvt.x.f.v",
    "vfcvt.f.xu.v",
    "vfcvt.f.x.v",
    "vfcvt.rtz.xu.f.v",
    "vfcvt.rtz.x.f.v",
}
VEC_FLOAT_WIDEN = {
    "vfwcvt.f.xu.v",
    "vfwcvt.f.x.v",
    "vfwcvtbf16.f.f.v",
    "vfwmaccbf16.vv",
    "vfwmaccbf16.vf",
}
VEC_FLOAT_NARROW = {
    "vfncvt.xu.f.w",
    "vfncvt.x.f.w",
    "vfncvt.rtz.xu.f.w",
    "vfncvt.rtz.x.f.w",
    "vfncvtbf16.f.f.w",
}

VEC_LOAD_UNIT = {
    "vle8.v",
    "vle16.v",
    "vle32.v",
    "vle8ff.v",
    "vle16ff.v",
    "vle32ff.v",
}
VEC_STORE_UNIT = {"vse8.v", "vse16.v", "vse32.v"}
VEC_LOAD_STRIDED = {"vlse8.v", "vlse16.v", "vlse32.v"}
VEC_STORE_STRIDED = {"vsse8.v", "vsse16.v", "vsse32.v"}
VEC_LOAD_INDEXED = {
    "vluxei8.v",
    "vluxei16.v",
    "vluxei32.v",
    "vloxei8.v",
    "vloxei16.v",
    "vloxei32.v",
}
VEC_STORE_INDEXED = {
    "vsuxei8.v",
    "vsuxei16.v",
    "vsuxei32.v",
    "vsoxei8.v",
    "vsoxei16.v",
    "vsoxei32.v",
}
VEC_LOAD_WHOLE = {
    "vl1r.v",
    "vl2r.v",
    "vl4r.v",
    "vl8r.v",
    "vl1re16.v",
    "vl2re16.v",
    "vl4re16.v",
    "vl8re16.v",
    "vl1re32.v",
    "vl2re32.v",
    "vl4re32.v",
    "vl8re32.v",
}
VEC_STORE_WHOLE = {"vs1r.v", "vs2r.v", "vs4r.v", "vs8r.v"}
VEC_LOAD_MASK = {"vlm.v"}
VEC_STORE_MASK = {"vsm.v"}

VEC_SEG_LOAD_UNIT = {
    f"vlseg{nf}e{eew}{ff}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
    for ff in ("", "ff")
}
VEC_SEG_STORE_UNIT = {
    f"vsseg{nf}e{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
}
VEC_SEG_LOAD_STRIDED = {
    f"vlsseg{nf}e{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
}
VEC_SEG_STORE_STRIDED = {
    f"vssseg{nf}e{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
}
VEC_SEG_LOAD_INDEXED = {
    f"vl{order}xseg{nf}ei{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
    for order in ("u", "o")
}
VEC_SEG_STORE_UNORDERED = {
    f"vsuxseg{nf}ei{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
}
VEC_SEG_STORE_ORDERED = {
    f"vsoxseg{nf}ei{eew}.v"
    for nf in range(2, 9)
    for eew in (8, 16, 32)
}
VEC_SEG_STORE_INDEXED = VEC_SEG_STORE_UNORDERED | VEC_SEG_STORE_ORDERED
VEC_SEG_LOAD_OPS = (
    VEC_SEG_LOAD_UNIT | VEC_SEG_LOAD_STRIDED | VEC_SEG_LOAD_INDEXED
)
VEC_SEG_STORE_OPS = (
    VEC_SEG_STORE_UNIT | VEC_SEG_STORE_STRIDED | VEC_SEG_STORE_INDEXED
)
VEC_SEG_MEM_OPS = VEC_SEG_LOAD_OPS | VEC_SEG_STORE_OPS

ALL_RVV_OPS = (
    VSET_OPS
    | VEC_INTEGER_VV
    | VEC_INTEGER_VX
    | VEC_INTEGER_VI
    | VEC_INT_MAC_VV
    | VEC_INT_MAC_VX
    | VEC_WIDEN_INT_OPS
    | VEC_EXT_OPS
    | VEC_NARROW_WV
    | VEC_NARROW_WX
    | VEC_NARROW_WI
    | VEC_CARRY_BORROW_DATA
    | VEC_CARRY_BORROW_MASK
    | VEC_MERGE_OPS
    | VEC_COMPARE_VV
    | VEC_COMPARE_VX
    | VEC_COMPARE_VI
    | VEC_REDUCE_OPS
    | VEC_MASK_OPS
    | VEC_MOVE_OPS
    | VEC_PERMUTE_OPS
    | VEC_WHOLE_REG_MOVE
    | VEC_FLOAT_VV
    | VEC_FLOAT_VF
    | VEC_FLOAT_CMP_OPS
    | VEC_FLOAT_UNARY
    | VEC_FLOAT_WIDEN
    | VEC_FLOAT_NARROW
    | VEC_LOAD_UNIT
    | VEC_STORE_UNIT
    | VEC_LOAD_STRIDED
    | VEC_STORE_STRIDED
    | VEC_LOAD_INDEXED
    | VEC_STORE_INDEXED
    | VEC_LOAD_WHOLE
    | VEC_STORE_WHOLE
    | VEC_LOAD_MASK
    | VEC_STORE_MASK
    | VEC_SEG_MEM_OPS
)

FLOAT_CONFIG_OPS = (
    VEC_FLOAT_VV
    | VEC_FLOAT_VF
    | VEC_FLOAT_CMP_OPS
    | VEC_FLOAT_UNARY
    | {
        "vfredusum.vs",
        "vfredosum.vs",
        "vfredmin.vs",
        "vfredmax.vs",
        "vfmv.f.s",
        "vfmv.s.f",
        "vfmv.v.f",
        "vfslide1up.vf",
        "vfslide1down.vf",
    }
)

OP_TO_CATEGORY: Dict[str, str] = {}
for _op in VEC_INTEGER_VV:
    OP_TO_CATEGORY[_op] = "int_vv"
for _op in VEC_INTEGER_VX:
    OP_TO_CATEGORY[_op] = "int_vx"
for _op in VEC_INTEGER_VI:
    OP_TO_CATEGORY[_op] = "int_vi"
for _op in (VEC_INT_MAC_VV | VEC_INT_MAC_VX):
    OP_TO_CATEGORY[_op] = "int_mac"
for _op in VEC_WIDEN_INT_OPS:
    OP_TO_CATEGORY[_op] = "widen_int"
for _op in VEC_EXT_OPS:
    OP_TO_CATEGORY[_op] = "int_ext"
for _op in (VEC_NARROW_WV | VEC_NARROW_WX | VEC_NARROW_WI):
    OP_TO_CATEGORY[_op] = "narrow"
for _op in VEC_CARRY_BORROW_DATA:
    OP_TO_CATEGORY[_op] = "carry_data"
for _op in VEC_CARRY_BORROW_MASK:
    OP_TO_CATEGORY[_op] = "carry_mask"
for _op in VEC_MERGE_OPS:
    OP_TO_CATEGORY[_op] = "merge"
for _op in (VEC_COMPARE_VV | VEC_COMPARE_VX | VEC_COMPARE_VI):
    OP_TO_CATEGORY[_op] = "compare"
for _op in VEC_REDUCE_OPS:
    OP_TO_CATEGORY[_op] = "reduce"
for _op in VEC_MASK_OPS:
    OP_TO_CATEGORY[_op] = "mask_op"
for _op in VEC_MOVE_OPS:
    OP_TO_CATEGORY[_op] = "move"
for _op in VEC_PERMUTE_OPS:
    OP_TO_CATEGORY[_op] = "permute"
for _op in VEC_WHOLE_REG_MOVE:
    OP_TO_CATEGORY[_op] = "whole_reg_move"
for _op in (VEC_FLOAT_VV | VEC_FLOAT_VF):
    OP_TO_CATEGORY[_op] = "float"
for _op in VEC_FLOAT_CMP_OPS:
    OP_TO_CATEGORY[_op] = "float_cmp"
for _op in VEC_FLOAT_UNARY:
    OP_TO_CATEGORY[_op] = "float_unary"
for _op in VEC_FLOAT_WIDEN:
    OP_TO_CATEGORY[_op] = "float_widen"
for _op in VEC_FLOAT_NARROW:
    OP_TO_CATEGORY[_op] = "float_narrow"
for _op in (VEC_LOAD_UNIT | VEC_STORE_UNIT):
    OP_TO_CATEGORY[_op] = "mem_unit"
for _op in (VEC_LOAD_STRIDED | VEC_STORE_STRIDED):
    OP_TO_CATEGORY[_op] = "mem_strided"
for _op in (VEC_LOAD_INDEXED | VEC_STORE_INDEXED):
    OP_TO_CATEGORY[_op] = "mem_indexed"
for _op in (VEC_LOAD_WHOLE | VEC_STORE_WHOLE):
    OP_TO_CATEGORY[_op] = "mem_whole"
for _op in (VEC_LOAD_MASK | VEC_STORE_MASK):
    OP_TO_CATEGORY[_op] = "mem_mask"
for _op in VEC_SEG_MEM_OPS:
    OP_TO_CATEGORY[_op] = "mem_segment"

_SEG_OP_RE = re.compile(r"seg(\d)e(?:i)?(\d+)")


def is_rvv_op(op: str) -> bool:
    """Checks if opcode belongs to the RVV 1.0 (zve32f) instruction set."""
    return op in ALL_RVV_OPS


def parse_seg_op(op: str) -> Tuple[int, int]:
    """Extracts (nf, eew) from a segment vector load/store mnemonic."""
    m = _SEG_OP_RE.search(op)
    if not m:
        raise ValueError(f"Not a segment memory opcode: {op}")
    return int(m.group(1)), int(m.group(2))


def extract_eew(op: str) -> int:
    """Extracts element width (EEW in bits) from vector load/store opcode."""
    if "8" in op:
        return SEW_8
    if "16" in op:
        return SEW_16
    return SEW_32


_extract_eew = extract_eew


def _ensure_config(
    vstate: VectorState,
    target_sew: int,
    max_lmul: float = MAX_LMUL,
    exact_lmul: Optional[float] = None,
    rng: Optional[random.Random] = None,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int]]:
    """Ensures legal vector config using a randomly selected GPR destination."""
    pool = get_gpr_pool(base_reg, avoid_gpr=avoid_gpr)
    rd = rng.choice(pool) if rng is not None else pool[0]
    cfg_lines = ensure_legal_config(
        vstate, target_sew, max_lmul=max_lmul, exact_lmul=exact_lmul, rd=rd
    )
    return cfg_lines, (rd if cfg_lines else None)


def _find_indexed_pairs(
    vd_pool: List[int],
    vs2_pool: List[int],
    vstate: VectorState,
    data_lmul: float,
    idx_emul: float,
    masked: bool,
) -> List[Tuple[int, int]]:
    """Finds candidate (vd, vs2) register pairs with non-overlapping spans."""
    vds = ([
        r for r in vd_pool
        if 0 not in vstate.get_reg_span(r, custom_lmul=data_lmul)
    ] if masked else vd_pool)
    vs2s = ([
        r for r in vs2_pool
        if 0 not in vstate.get_reg_span(r, custom_lmul=idx_emul)
    ] if masked else vs2_pool)
    return [(vd, vs2) for vd in vds for vs2 in vs2s if not (
        vstate.get_reg_span(vd, custom_lmul=data_lmul)
        & vstate.get_reg_span(vs2, custom_lmul=idx_emul)
    )]


def ensure_legal_config(
    vstate: VectorState,
    target_sew: int,
    max_lmul: float = MAX_LMUL,
    exact_lmul: Optional[float] = None,
    rd: int = 1,
) -> List[str]:
    """Ensures that (target_sew, vstate.lmul) is a legal configuration and lmul <= max_lmul."""
    lines = []
    if exact_lmul is not None:
        target_lmul = exact_lmul
    else:
        target_lmul = vstate.lmul
        if target_lmul > max_lmul:
            target_lmul = max_lmul

        min_lmul = (
            LMUL_ONE if target_sew == SEW_32 else
            (LMUL_HALF if target_sew == SEW_16 else LMUL_QUARTER)
        )
        if target_lmul < min_lmul:
            target_lmul = min_lmul

    if (vstate.sew != target_sew) or (vstate.lmul != target_lmul):
        vstate.sew = target_sew
        vstate.lmul = target_lmul
        vstate.vl = vstate.vlmax
        vstate.vta = 0
        vstate.vma = 0
        lmul_str = LMUL_TO_STR[target_lmul]
        lines.append(f"vsetvli  x{rd}, x0, e{target_sew}, {lmul_str}, tu, mu")
    return lines


def _bind_vset(
    op: str,
    vstate: VectorState,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vsetvli, vsetivli, or vsetvl configuration instructions."""
    pool = get_gpr_pool(base_reg, avoid_gpr=avoid_gpr)
    sew, lmul = rng.choice(LEGAL_CONFIGS)
    vstate.sew = sew
    vstate.lmul = lmul
    vlmax = vstate.vlmax
    vstate.vl = rng.randint(1, vlmax)
    vstate.vta = 0
    vstate.vma = 0

    lmul_str = LMUL_TO_STR[lmul]
    rd = rng.choice(pool)
    lines: List[str] = []
    if op == "vsetivli":
        uimm = rng.randint(1, min(UIMM5_MAX, vstate.vl))
        vstate.vl = uimm
        lines.append(f"vsetivli x{rd}, {uimm}, e{sew}, {lmul_str}, tu, mu")
    elif op == "vsetvl":
        rs1 = rng.choice(pool)
        rs2 = rng.choice([r for r in pool if r != rs1])
        vtype_imm = (SEW_TO_VTYPE_BITS[sew] << 3) | LMUL_TO_VTYPE_BITS[lmul]
        lines.append(f"addi     x{rs1}, x0, {vstate.vl}")
        lines.append(f"addi     x{rs2}, x0, {vtype_imm}")
        lines.append(f"vsetvl   x{rd}, x{rs1}, x{rs2}")
    else:
        rs1 = rng.choice(pool)
        lines.append(f"addi     x{rs1}, x0, {vstate.vl}")
        lines.append(f"vsetvli  x{rd}, x{rs1}, e{sew}, {lmul_str}, tu, mu")
    return lines, None, rd, None


def _bind_int_vv(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    mask_suffix: str,
    rng: random.Random,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector-vector integer arithmetic instructions."""
    vd = rng.choice(dest_pool)
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in valid_vregs) else
        rng.choice(valid_vregs)
    )
    vs1 = rng.choice(valid_vregs)
    return [f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}"], vd, None, None


def _bind_int_vx(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    mask_suffix: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector-scalar integer arithmetic instructions."""
    vd = rng.choice(dest_pool)
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in valid_vregs) else
        rng.choice(valid_vregs)
    )
    rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
    return [f"{op} v{vd}, v{vs2}, x{rs1}{mask_suffix}"], vd, None, None


def _bind_int_vi(
    op: str,
    vstate: VectorState,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    mask_suffix: str,
    rng: random.Random,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector-immediate integer arithmetic instructions."""
    vd = rng.choice(dest_pool)
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in valid_vregs) else
        rng.choice(valid_vregs)
    )
    if "sll" in op or "srl" in op or "sra" in op:
        imm = rng.randint(0, min(UIMM5_MAX, vstate.sew - 1))
    else:
        imm = rng.randint(SIMM5_MIN, SIMM5_MAX)
    return [f"{op} v{vd}, v{vs2}, {imm}{mask_suffix}"], vd, None, None


def _bind_int_mac(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    mask_suffix: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes same-width integer multiply-accumulate instructions."""
    vd = rng.choice(dest_pool)
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in valid_vregs) else
        rng.choice(valid_vregs)
    )
    if op in VEC_INT_MAC_VV:
        vs1 = rng.choice(valid_vregs)
        return [f"{op} v{vd}, v{vs1}, v{vs2}{mask_suffix}"], vd, None, None
    rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
    return [f"{op} v{vd}, x{rs1}, v{vs2}{mask_suffix}"], vd, None, None


def _bind_widen_int(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes widening integer arithmetic and multiply-accumulate instructions."""
    target_sew = min(SEW_16, vstate.sew)
    lines, cfg_rd = _ensure_config(
        vstate,
        target_sew,
        max_lmul=NARROW_MAX_LMUL,
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    dst_lmul = LMUL_TWO * vstate.lmul
    dst_valid_vregs = [
        r for r in vstate.get_valid_vregs(custom_lmul=dst_lmul)
        if r < VREG_INT_MAX
    ]
    if use_mask and any(0 not in vstate.get_reg_span(r, custom_lmul=dst_lmul)
                        for r in dst_valid_vregs):
        dst_valid_vregs = [
            r for r in dst_valid_vregs
            if 0 not in vstate.get_reg_span(r, custom_lmul=dst_lmul)
        ]
        mask_suffix = ", v0.t"
    else:
        mask_suffix = ""

    vd = rng.choice(dst_valid_vregs)
    vd_span = vstate.get_reg_span(vd, custom_lmul=dst_lmul)
    masked = bool(mask_suffix)
    vs2_lmul = (
        dst_lmul if op in (VEC_WIDEN_WV | VEC_WIDEN_WX) else vstate.lmul
    )
    vs2_candidates = [
        r for r in vstate.get_valid_vregs(custom_lmul=vs2_lmul)
        if not (vstate.get_reg_span(r, custom_lmul=vs2_lmul) & vd_span) and
        (not masked or 0 not in vstate.get_reg_span(r, custom_lmul=vs2_lmul))
    ]
    vs2 = rng.choice(vs2_candidates)
    vs2_span = vstate.get_reg_span(vs2, custom_lmul=vs2_lmul)
    vs1_forbidden = vd_span | (vs2_span if op in VEC_WIDEN_WV else set())
    vs1_candidates = [
        r for r in vstate.get_valid_vregs()
        if not (vstate.get_reg_span(r) & vs1_forbidden) and
        (not masked or 0 not in vstate.get_reg_span(r))
    ]

    if op in VEC_WIDEN_MAC_VV:
        vs1 = rng.choice(vs1_candidates)
        lines.append(f"{op} v{vd}, v{vs1}, v{vs2}{mask_suffix}")
    elif op in VEC_WIDEN_MAC_VX:
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, x{rs1}, v{vs2}{mask_suffix}")
    elif op in (VEC_WIDEN_VV | VEC_WIDEN_WV):
        vs1 = rng.choice(vs1_candidates)
        lines.append(f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}")
    else:
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, v{vs2}, x{rs1}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_int_ext(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes integer zero/sign-extension instructions (vzext, vsext)."""
    target_sew = SEW_32 if op in VEC_EXT_VF4 else max(SEW_16, vstate.sew)
    lines, cfg_rd = _ensure_config(
        vstate, target_sew, rng=rng, base_reg=base_reg, avoid_gpr=avoid_gpr
    )
    cur_valid_vregs = vstate.get_valid_vregs()
    vd_candidates = [r for r in cur_valid_vregs if r < VREG_INT_MAX]
    if use_mask and any(0 not in vstate.get_reg_span(r)
                        for r in vd_candidates):
        vd_candidates = [
            r for r in vd_candidates if 0 not in vstate.get_reg_span(r)
        ]
        mask_suffix = ", v0.t"
    else:
        mask_suffix = ""

    vd = rng.choice(vd_candidates)
    vd_span = vstate.get_reg_span(vd)
    masked = bool(mask_suffix)
    vs2_candidates = [
        r for r in cur_valid_vregs
        if not (vstate.get_reg_span(r)
                & vd_span) and (not masked or 0 not in vstate.get_reg_span(r))
    ]
    vs2 = rng.choice(vs2_candidates)
    lines.append(f"{op} v{vd}, v{vs2}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_narrow(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes narrowing vector instructions (WV, WX, WI)."""
    target_sew = min(SEW_16, vstate.sew)
    lines, cfg_rd = _ensure_config(
        vstate,
        target_sew,
        max_lmul=NARROW_MAX_LMUL,
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    src_lmul = LMUL_TWO * vstate.lmul
    src_valid_vregs = vstate.get_valid_vregs(custom_lmul=src_lmul)
    dst_valid_vregs = vstate.get_valid_vregs()

    vs2_pool = ([
        r for r in src_valid_vregs
        if 0 not in vstate.get_reg_span(r, custom_lmul=src_lmul)
    ] if use_mask else src_valid_vregs)
    vs2 = rng.choice(vs2_pool)
    vs2_span = vstate.get_reg_span(vs2, custom_lmul=src_lmul)
    vd_candidates = [
        r for r in dst_valid_vregs
        if r < VREG_INT_MAX and not (vstate.get_reg_span(r) & vs2_span) and
        (not use_mask or 0 not in vstate.get_reg_span(r))
    ]
    mask_suffix = ", v0.t" if use_mask else ""

    vd = rng.choice(vd_candidates)
    if op in VEC_NARROW_WV:
        vs1_candidates = [
            r for r in dst_valid_vregs
            if not (vstate.get_reg_span(r) & vs2_span) and
            (not use_mask or 0 not in vstate.get_reg_span(r))
        ]
        vs1 = rng.choice(vs1_candidates)
        lines.append(f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}")
    elif op in VEC_NARROW_WX:
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, v{vs2}, x{rs1}{mask_suffix}")
    else:
        imm = rng.randint(0, min(UIMM5_MAX, vstate.sew - 1))
        lines.append(f"{op} v{vd}, v{vs2}, {imm}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_carry_borrow_data(
    op: str,
    vstate: VectorState,
    valid_vregs: List[int],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes carry/borrow data instructions (vadc, vsbc with v0 mask)."""
    non_v0_vregs = [r for r in valid_vregs if 0 not in vstate.get_reg_span(r)]
    vd_pool = [r for r in non_v0_vregs if r < VREG_INT_MAX]
    vd = rng.choice(vd_pool)
    vs2 = rng.choice(non_v0_vregs)
    lines: List[str] = []
    if op.endswith(".vvm"):
        vs1 = rng.choice(non_v0_vregs)
        lines.append(f"{op} v{vd}, v{vs2}, v{vs1}, v0")
    elif op.endswith(".vxm"):
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, v{vs2}, x{rs1}, v0")
    else:
        imm = rng.randint(SIMM5_MIN, SIMM5_MAX)
        lines.append(f"{op} v{vd}, v{vs2}, {imm}, v0")
    return lines, vd, None, None


def _bind_carry_borrow_mask(
    op: str,
    vstate: VectorState,
    valid_vregs: List[int],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes carry/borrow mask-producing instructions (vmadc, vmsbc)."""
    use_v0_carry = op.endswith("m")
    vd_pool = [
        r for r in valid_vregs if r < VREG_INT_MAX and
        (not use_v0_carry or 0 not in vstate.get_reg_span(r))
    ]
    vd = rng.choice(vd_pool)
    src_pool = [
        r for r in valid_vregs
        if r != vd and (not use_v0_carry or 0 not in vstate.get_reg_span(r))
    ]
    vs2 = rng.choice(src_pool)

    if op.endswith((".vvm", ".vv")):
        vs1 = rng.choice(src_pool)
        src1_str = f"v{vs1}"
    elif op.endswith((".vxm", ".vx")):
        src1_str = f"x{rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))}"
    else:
        src1_str = f"{rng.randint(SIMM5_MIN, SIMM5_MAX)}"

    mask_arg = ", v0" if use_v0_carry else ""
    return [f"{op} v{vd}, v{vs2}, {src1_str}{mask_arg}"], vd, None, None


def _bind_merge(
    op: str,
    vstate: VectorState,
    valid_vregs: List[int],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector merge instructions (vmerge with v0 mask)."""
    non_v0_vregs = [r for r in valid_vregs if 0 not in vstate.get_reg_span(r)]
    vd_pool = [r for r in non_v0_vregs if r < VREG_INT_MAX]
    vd = rng.choice(vd_pool)
    vs2 = rng.choice(non_v0_vregs)
    lines: List[str] = []
    if op == "vmerge.vvm":
        vs1 = rng.choice(non_v0_vregs)
        lines.append(f"{op} v{vd}, v{vs2}, v{vs1}, v0")
    elif op == "vmerge.vxm":
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, v{vs2}, x{rs1}, v0")
    else:
        imm = rng.randint(SIMM5_MIN, SIMM5_MAX)
        lines.append(f"{op} v{vd}, v{vs2}, {imm}, v0")
    return lines, vd, None, None


def _bind_compare(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    mask_suffix: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector comparison instructions (vmseq, vmsne, etc.)."""
    vd = rng.choice(dest_pool)
    vs2 = rng.choice(valid_vregs)
    lines: List[str] = []
    if op in VEC_COMPARE_VV:
        vs1 = rng.choice(valid_vregs)
        lines.append(f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}")
    elif op in VEC_COMPARE_VX:
        rs1 = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        lines.append(f"{op} v{vd}, v{vs2}, x{rs1}{mask_suffix}")
    else:
        imm = rng.randint(SIMM5_MIN, SIMM5_MAX)
        lines.append(f"{op} v{vd}, v{vs2}, {imm}{mask_suffix}")
    return lines, vd, None, None


def _bind_reduce(
    op: str,
    vstate: VectorState,
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    use_mask: bool,
    mask_suffix: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector reduction instructions (vred*, vwred*, vfred*)."""
    lines: List[str] = []
    cfg_rd = None
    if op.startswith("vfred"):
        cfg_lines, cfg_rd = _ensure_config(
            vstate, SEW_32, rng=rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        )
        lines.extend(cfg_lines)
        float_valid_vregs = [
            r for r in vstate.get_valid_vregs() if r >= VREG_FLOAT_MIN
        ]
        vd = rng.choice(list(range(VREG_FLOAT_MIN, VREG_COUNT)))
        vs1 = rng.choice(list(range(VREG_FLOAT_MIN, VREG_COUNT)))
        vs2 = (
            prev_vrd if
            (prev_vrd is not None and prev_vrd in float_valid_vregs) else
            rng.choice(float_valid_vregs)
        )
        if op in ("vfredmin.vs", "vfredmax.vs"):
            lines.append(f"vfsub.vv v{vs2}, v{vs2}, v{vs2}")
            lines.append(f"vmv.s.x v{vs1}, x0")
    else:
        if op in ("vwredsumu.vs", "vwredsum.vs"):
            cfg_lines, cfg_rd = _ensure_config(
                vstate,
                min(SEW_16, vstate.sew),
                rng=rng,
                base_reg=base_reg,
                avoid_gpr=avoid_gpr,
            )
            lines.extend(cfg_lines)
        int_valid_vregs = [
            r for r in vstate.get_valid_vregs()
            if r < VREG_INT_MAX and (not use_mask or r != 0)
        ]
        vd_pool = (
            list(range(1, VREG_INT_MAX))
            if use_mask else list(range(0, VREG_INT_MAX))
        )
        vd = rng.choice(vd_pool)
        vs2 = (
            prev_vrd if (prev_vrd is not None and prev_vrd in int_valid_vregs)
            else rng.choice(int_valid_vregs)
        )
        vs2_span = (
            vstate.get_reg_span(vs2) if op in ("vwredsumu.vs",
                                               "vwredsum.vs") else set()
        )
        vs1_pool = [
            r for r in range(1 if use_mask else 0, VREG_INT_MAX)
            if r not in vs2_span
        ]
        vs1 = rng.choice(vs1_pool)
    lines.append(f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_mask_op(
    op: str,
    vstate: VectorState,
    dest_pool: List[int],
    use_mask: bool,
    mask_suffix: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes mask-register logical, population, unary, and index ops."""
    min_src_reg = 1 if use_mask else 0
    if op in VEC_MASK_LOGICAL:
        vd = rng.choice(range(VREG_INT_MAX))
        vs2 = rng.choice(range(VREG_INT_MAX))
        vs1 = rng.choice(range(VREG_INT_MAX))
        return [f"{op} v{vd}, v{vs2}, v{vs1}"], vd, None, None
    if op in VEC_MASK_SCALAR:
        rd = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
        vs2 = rng.choice(range(min_src_reg, VREG_INT_MAX))
        return [f"{op} x{rd}, v{vs2}{mask_suffix}"], None, rd, None
    if op in VEC_MASK_UNARY:
        vd_pool = list(range(min_src_reg, VREG_INT_MAX))
        vd = rng.choice(vd_pool)
        vs2 = rng.choice([
            r for r in range(min_src_reg, VREG_INT_MAX) if r != vd
        ])
        return [f"{op} v{vd}, v{vs2}{mask_suffix}"], vd, None, None
    if op == "viota.m":
        vd = rng.choice(dest_pool)
        vd_span = vstate.get_reg_span(vd)
        vs2 = rng.choice([
            r for r in range(min_src_reg, VREG_INT_MAX) if r not in vd_span
        ])
        return [f"viota.m v{vd}, v{vs2}{mask_suffix}"], vd, None, None
    vd = rng.choice(dest_pool)
    return [f"vid.v v{vd}{mask_suffix}"], vd, None, None


def _bind_move(
    op: str,
    valid_vregs: List[int],
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes scalar-vector and vector move instructions (vmv, vfmv)."""
    pool = get_gpr_pool(base_reg, avoid_gpr=avoid_gpr)
    fpr_pool = get_fpr_pool(avoid_fpr=avoid_fpr)
    int_pool = [r for r in valid_vregs if r < VREG_INT_MAX]
    float_pool = [r for r in valid_vregs if r >= VREG_FLOAT_MIN]
    vd_int = rng.choice(int_pool)

    move_handlers = {
        "vmv.v.v":
        lambda: (
            [f"vmv.v.v v{vd_int}, v{rng.choice(valid_vregs)}"],
            vd_int,
            None,
            None,
        ),
        "vmv.v.x":
        lambda: (
            [f"vmv.v.x v{vd_int}, x{rng.choice(pool)}"],
            vd_int,
            None,
            None,
        ),
        "vmv.v.i":
        lambda: (
            [f"vmv.v.i v{vd_int}, {rng.randint(SIMM5_MIN, SIMM5_MAX)}"],
            vd_int,
            None,
            None,
        ),
        "vmv.x.s":
        lambda: (
            lambda rd: (
                [f"vmv.x.s x{rd}, v{rng.choice(list(range(0, VREG_COUNT)))}"],
                None,
                rd,
                None,
            )
        )(rng.choice(pool)),
        "vmv.s.x":
        lambda: (
            lambda vd: (
                [f"vmv.s.x v{vd}, x{rng.choice(pool)}"],
                vd,
                None,
                None,
            )
        )(rng.choice(list(range(0, VREG_INT_MAX)))),
        "vfmv.f.s":
        lambda: (
            lambda frd: (
                [
                    f"vfmv.f.s f{frd}, v{rng.choice(list(range(VREG_FLOAT_MIN, VREG_COUNT)))}"
                ],
                None,
                None,
                frd,
            )
        )(rng.choice(fpr_pool)),
        "vfmv.s.f":
        lambda: (
            lambda vd, frs1: (
                [f"fmv.w.x f{frs1}, x0", f"vfmv.s.f v{vd}, f{frs1}"],
                vd,
                None,
                None,
            )
        )(
            rng.choice(list(range(VREG_FLOAT_MIN, VREG_COUNT))),
            rng.choice(fpr_pool),
        ),
        "vfmv.v.f":
        lambda: (
            lambda vd, frs1: (
                [f"fmv.w.x f{frs1}, x0", f"vfmv.v.f v{vd}, f{frs1}"],
                vd,
                None,
                None,
            )
        )(rng.choice(float_pool), rng.choice(fpr_pool)),
    }

    return move_handlers[op]()


def _bind_permute(
    op: str,
    vstate: VectorState,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes permutation instructions (vrgather, vslide*, vcompress)."""
    lines: List[str] = []
    cfg_rd = None
    cur_dest_pool = dest_pool
    cur_valid_vregs = valid_vregs
    mask_suffix = ", v0.t" if use_mask else ""

    if op == "vcompress.vm":
        cur_all_vregs = vstate.get_valid_vregs()
        vd = rng.choice([r for r in cur_all_vregs if r < VREG_INT_MAX])
        vd_span = vstate.get_reg_span(vd)
        vs1 = rng.choice([r for r in range(VREG_INT_MAX) if r not in vd_span])
        vs2 = rng.choice([
            r for r in cur_all_vregs
            if not (vstate.get_reg_span(r) & (vd_span | {vs1}))
        ])
        return [f"vcompress.vm v{vd}, v{vs2}, v{vs1}"], vd, None, None

    if op in ("vfslide1up.vf", "vfslide1down.vf"):
        float_pool = [r for r in cur_valid_vregs if r >= VREG_FLOAT_MIN]
        vd = rng.choice(float_pool)
        vd_span = vstate.get_reg_span(vd)
        vs2 = rng.choice([
            r for r in float_pool if not (vstate.get_reg_span(r) & vd_span)
        ])
        frs1 = rng.choice(get_fpr_pool(avoid_fpr=avoid_fpr))
        return (
            [
                f"fmv.w.x f{frs1}, x0",
                f"{op} v{vd}, v{vs2}, f{frs1}{mask_suffix}",
            ],
            vd,
            cfg_rd,
            None,
        )

    if op == "vrgatherei16.vv":
        cfg_lines, cfg_rd = _ensure_config(
            vstate, SEW_16, rng=rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        )
        lines.extend(cfg_lines)
        cur_valid_vregs = vstate.get_valid_vregs()
        cur_dest_pool = [r for r in cur_valid_vregs if r < VREG_INT_MAX]
        if use_mask and any(0 not in vstate.get_reg_span(r)
                            for r in cur_dest_pool):
            cur_dest_pool = [
                r for r in cur_dest_pool if 0 not in vstate.get_reg_span(r)
            ]
            mask_suffix = ", v0.t"
        else:
            mask_suffix = ""

    vd = rng.choice(cur_dest_pool)
    vd_span = vstate.get_reg_span(vd)
    masked = bool(mask_suffix)
    non_overlap_vregs = [
        r for r in cur_valid_vregs
        if not (vstate.get_reg_span(r)
                & vd_span) and (not masked or 0 not in vstate.get_reg_span(r))
    ]
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in non_overlap_vregs)
        else rng.choice(non_overlap_vregs)
    )

    if op.endswith(".vx"):
        second_op = f"x{rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))}"
    elif op.endswith(".vi"):
        second_op = f"{rng.randint(0, UIMM5_MAX)}"
    else:
        second_op = f"v{rng.choice(non_overlap_vregs)}"

    lines.append(f"{op} v{vd}, v{vs2}, {second_op}{mask_suffix}")

    return lines, vd, cfg_rd, None


def _bind_whole_reg_move(
    op: str,
    rng: random.Random,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes whole-register move instructions (vmv1r.v, vmv2r.v, etc.)."""
    n_regs = int(op[VMV_WHOLE_NREG_IDX])
    aligned_regs = list(range(0, VREG_INT_MAX, n_regs))
    vd = rng.choice(aligned_regs)
    vs2 = rng.choice(list(range(0, VREG_COUNT, n_regs)))
    return [f"{op} v{vd}, v{vs2}"], vd, None, None


def _bind_float(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    prev_vrd: Optional[int],
    mask_suffix: str,
    rng: random.Random,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector floating-point arithmetic instructions (vfadd, vfmul, etc.)."""
    float_pool = [r for r in valid_vregs if r >= VREG_FLOAT_MIN]
    vd = (
        rng.choice(dest_pool) if op in ("vfdiv.vv", "vfdiv.vf", "vfrdiv.vf")
        else rng.choice(float_pool)
    )
    vs2 = (
        prev_vrd if (prev_vrd is not None and prev_vrd in float_pool) else
        rng.choice(float_pool)
    )
    if op in VEC_FLOAT_VV:
        vs1 = rng.choice(float_pool)
        pre_lines: List[str] = []
        if op in ("vfmin.vv", "vfmax.vv"):
            pre_lines.append(f"vfsub.vv v{vs2}, v{vs2}, v{vs2}")
            if vs1 != vs2:
                pre_lines.append(f"vfsub.vv v{vs1}, v{vs1}, v{vs1}")
        return (
            pre_lines + [f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}"],
            vd,
            None,
            None,
        )
    frs1 = rng.choice(get_fpr_pool(avoid_fpr=avoid_fpr))
    pre_lines = [f"fmv.w.x f{frs1}, x0"]
    if op == "vfmerge.vfm":
        return (
            pre_lines + [f"vfmerge.vfm v{vd}, v{vs2}, f{frs1}, v0"],
            vd,
            None,
            None,
        )
    if op in VEC_FLOAT_FMA_VF:
        return (
            pre_lines + [f"{op} v{vd}, f{frs1}, v{vs2}{mask_suffix}"],
            vd,
            None,
            None,
        )
    if op in ("vfmin.vf", "vfmax.vf"):
        pre_lines.insert(0, f"vfsub.vv v{vs2}, v{vs2}, v{vs2}")
    return (
        pre_lines + [f"{op} v{vd}, v{vs2}, f{frs1}{mask_suffix}"],
        vd,
        None,
        None,
    )


def _bind_float_cmp(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    mask_suffix: str,
    rng: random.Random,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes vector floating-point comparison instructions (vmfeq, vmfle, etc.)."""
    float_pool = [r for r in valid_vregs if r >= VREG_FLOAT_MIN]
    vd = rng.choice(dest_pool)
    vs2 = rng.choice(float_pool)
    if op in VEC_FLOAT_CMP_VV:
        vs1 = rng.choice(float_pool)
        return [f"{op} v{vd}, v{vs2}, v{vs1}{mask_suffix}"], vd, None, None
    frs1 = rng.choice(get_fpr_pool(avoid_fpr=avoid_fpr))
    return (
        [
            f"fmv.w.x f{frs1}, x0",
            f"{op} v{vd}, v{vs2}, f{frs1}{mask_suffix}",
        ],
        vd,
        None,
        None,
    )


def _bind_float_unary(
    op: str,
    dest_pool: List[int],
    valid_vregs: List[int],
    mask_suffix: str,
    rng: random.Random,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes single-width floating-point unary and conversion instructions."""
    float_pool = [r for r in valid_vregs if r >= VREG_FLOAT_MIN]
    vd = rng.choice(float_pool) if op == "vfsqrt.v" else rng.choice(dest_pool)
    vs2 = (
        rng.choice(dest_pool)
        if op in ("vfcvt.f.xu.v", "vfcvt.f.x.v") else rng.choice(float_pool)
    )
    return [f"{op} v{vd}, v{vs2}{mask_suffix}"], vd, None, None


def _bind_float_widen(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes widening floating-point conversions and BF16 widening MACs."""
    lines = ["csrrwi x0, 0x002, 1", "csrrwi x0, 0x002, 0"]
    cfg_lines, cfg_rd = _ensure_config(
        vstate,
        SEW_16,
        max_lmul=NARROW_MAX_LMUL,
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    lines.extend(cfg_lines)
    dst_lmul = LMUL_TWO * vstate.lmul
    mask_suffix = ", v0.t" if use_mask else ""

    if op in ("vfwmaccbf16.vv", "vfwmaccbf16.vf"):
        vd_pool = [
            r for r in vstate.get_valid_vregs(custom_lmul=dst_lmul)
            if r >= VREG_FLOAT_MIN
        ]
        vd = rng.choice(vd_pool)
        vd_span = vstate.get_reg_span(vd, custom_lmul=dst_lmul)
        src_pool = [
            r for r in vstate.get_valid_vregs()
            if r >= VREG_FLOAT_MIN and not (vstate.get_reg_span(r) & vd_span)
        ]
        vs2 = rng.choice(src_pool)
        if op == "vfwmaccbf16.vv":
            vs1 = rng.choice(src_pool)
            lines.append(f"vfwmaccbf16.vv v{vd}, v{vs1}, v{vs2}{mask_suffix}")
        else:
            frs1 = rng.choice(get_fpr_pool(avoid_fpr=avoid_fpr))
            lines.append(f"fmv.h.x f{frs1}, x0")
            lines.append(f"vfwmaccbf16.vf v{vd}, f{frs1}, v{vs2}{mask_suffix}")
        return lines, vd, cfg_rd, None

    vd_pool = [
        r for r in vstate.get_valid_vregs(custom_lmul=dst_lmul)
        if r < VREG_INT_MAX
    ]
    if use_mask and any(0 not in vstate.get_reg_span(r, custom_lmul=dst_lmul)
                        for r in vd_pool):
        vd_pool = [
            r for r in vd_pool
            if 0 not in vstate.get_reg_span(r, custom_lmul=dst_lmul)
        ]
        mask_suffix = ", v0.t"
    else:
        mask_suffix = ""
    vd = rng.choice(vd_pool)
    vs2_pool = [r for r in vstate.get_valid_vregs() if r >= VREG_FLOAT_MIN]
    vs2 = rng.choice(vs2_pool)
    lines.append(f"{op} v{vd}, v{vs2}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_float_narrow(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes narrowing floating-point conversion instructions (vfncvt*)."""
    lines = ["csrrwi x0, 0x002, 1", "csrrwi x0, 0x002, 0"]
    cfg_lines, cfg_rd = _ensure_config(
        vstate,
        SEW_16,
        max_lmul=NARROW_MAX_LMUL,
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    lines.extend(cfg_lines)
    src_lmul = LMUL_TWO * vstate.lmul
    vs2_pool = [
        r for r in vstate.get_valid_vregs(custom_lmul=src_lmul)
        if r >= VREG_FLOAT_MIN
    ]
    vd_pool = [r for r in vstate.get_valid_vregs() if r < VREG_INT_MAX]
    if use_mask and any(0 not in vstate.get_reg_span(r) for r in vd_pool):
        vd_pool = [r for r in vd_pool if 0 not in vstate.get_reg_span(r)]
        mask_suffix = ", v0.t"
    else:
        mask_suffix = ""
    vd = rng.choice(vd_pool)
    vs2 = rng.choice(vs2_pool)
    lines.append(f"{op} v{vd}, v{vs2}{mask_suffix}")
    return lines, vd, cfg_rd, None


def _bind_mem_unit(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes unit-stride vector memory instructions (vle, vle*ff, vse)."""
    eew = _extract_eew(op)
    lines, cfg_rd = _ensure_config(
        vstate,
        vstate.sew,
        max_lmul=MAX_LMUL * (vstate.sew / eew),
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    emul = (eew / vstate.sew) * vstate.lmul
    valid_vregs = vstate.get_valid_vregs(custom_lmul=emul)
    mask_suffix = ", v0.t" if use_mask else ""
    new_vrd = None

    if op in VEC_LOAD_UNIT:
        dest_pool = [r for r in valid_vregs if r < VREG_INT_MAX]
        if use_mask and any(0 not in vstate.get_reg_span(r, custom_lmul=emul)
                            for r in dest_pool):
            dest_pool = [
                r for r in dest_pool
                if 0 not in vstate.get_reg_span(r, custom_lmul=emul)
            ]
            mask_suffix = ", v0.t"
        else:
            mask_suffix = ""
        vd = rng.choice(dest_pool)
        lines.append(f"{op} v{vd}, (x{base_reg}){mask_suffix}")
        new_vrd = vd
    else:
        vs3_pool = ([
            r for r in valid_vregs
            if 0 not in vstate.get_reg_span(r, custom_lmul=emul)
        ] if use_mask else valid_vregs)
        vs3 = rng.choice(vs3_pool)
        lines.append(f"{op} v{vs3}, (x{base_reg}){mask_suffix}")

    return lines, new_vrd, cfg_rd, None


def _bind_mem_strided(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes strided vector memory instructions (vlse, vsse)."""
    eew = _extract_eew(op)
    lines, cfg_rd = _ensure_config(
        vstate,
        vstate.sew,
        max_lmul=MAX_LMUL * (vstate.sew / eew),
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    emul = (eew / vstate.sew) * vstate.lmul
    valid_vregs = vstate.get_valid_vregs(custom_lmul=emul)
    mask_suffix = ", v0.t" if use_mask else ""
    stride_reg = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))
    new_vrd = None
    elem_bytes = eew // BITS_PER_BYTE

    if op in VEC_LOAD_STRIDED:
        dest_pool = [r for r in valid_vregs if r < VREG_INT_MAX]
        if use_mask and any(0 not in vstate.get_reg_span(r, custom_lmul=emul)
                            for r in dest_pool):
            dest_pool = [
                r for r in dest_pool
                if 0 not in vstate.get_reg_span(r, custom_lmul=emul)
            ]
            mask_suffix = ", v0.t"
        else:
            mask_suffix = ""
        vd = rng.choice(dest_pool)
        max_stride = (SCRATCH_SIZE - elem_bytes) // max(1, vstate.vl - 1)
        safe_strides = [s for s in STRIDE_CANDIDATES if s <= max_stride]
        stride = rng.choice(safe_strides if safe_strides else [0])
        lines.append(f"addi     x{stride_reg}, x0, {stride}")
        lines.append(f"{op} v{vd}, (x{base_reg}), x{stride_reg}{mask_suffix}")
        new_vrd = vd
    else:
        vs3_pool = ([
            r for r in valid_vregs
            if 0 not in vstate.get_reg_span(r, custom_lmul=emul)
        ] if use_mask else valid_vregs)
        vs3 = rng.choice(vs3_pool)
        max_stride = (SCRATCH_SIZE - elem_bytes) // max(1, vstate.vl - 1)
        safe_strides = [
            s for s in NONZERO_STRIDE_CANDIDATES
            if s >= elem_bytes and s <= max_stride
        ]
        stride = rng.choice(safe_strides if safe_strides else [elem_bytes])
        lines.append(f"addi     x{stride_reg}, x0, {stride}")
        lines.append(f"{op} v{vs3}, (x{base_reg}), x{stride_reg}{mask_suffix}")

    return lines, new_vrd, cfg_rd, None


def _bind_indexed_load(
    op: str,
    vd_pool: List[int],
    vs2_pool: List[int],
    vstate: VectorState,
    data_lmul: float,
    idx_emul: float,
    use_mask: bool,
    rng: random.Random,
) -> Tuple[int, int, str]:
    """Selects vd, vs2 and mask suffix for indexed vector load."""
    pairs = _find_indexed_pairs(
        vd_pool, vs2_pool, vstate, data_lmul, idx_emul, use_mask
    )
    mask_suffix = ", v0.t" if use_mask else ""
    vd, vs2 = rng.choice(pairs)
    return vd, vs2, mask_suffix


def _bind_indexed_store(
    op: str,
    data_valid_vregs: List[int],
    int_idx_vregs: List[int],
    vstate: VectorState,
    data_lmul: float,
    idx_emul: float,
    use_mask: bool,
    rng: random.Random,
) -> Tuple[int, int, str]:
    """Selects vs3, vs2 and mask suffix for indexed vector store."""
    vs2_pool = ([
        r for r in int_idx_vregs
        if 0 not in vstate.get_reg_span(r, custom_lmul=idx_emul)
    ] if use_mask else int_idx_vregs)
    vs2 = rng.choice(vs2_pool if vs2_pool else int_idx_vregs)
    vs2_span = vstate.get_reg_span(vs2, custom_lmul=idx_emul)
    base_vs3_pool = ([r for r in data_valid_vregs if r >= VREG_FLOAT_MIN]
                     if op.startswith("vsuxei") else data_valid_vregs)
    vs3_pool = [
        r for r in base_vs3_pool
        if not (vstate.get_reg_span(r, custom_lmul=data_lmul) & vs2_span) and (
            not use_mask
            or 0 not in vstate.get_reg_span(r, custom_lmul=data_lmul)
        )
    ]
    vs3 = rng.choice(vs3_pool)
    mask_suffix = ", v0.t" if use_mask else ""
    return vs3, vs2, mask_suffix


def _bind_mem_indexed(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes indexed vector memory instructions (vluxei, vloxei, vsuxei, vsoxei)."""
    idx_eew = int(op.split("ei")[1].split(".")[0])
    max_lmul = (
        INDEXED_LOAD_MAX_LMUL if
        (op in VEC_LOAD_INDEXED or op.startswith("vsuxei")) else MAX_LMUL
    )
    lines, cfg_rd = _ensure_config(
        vstate,
        idx_eew,
        max_lmul=max_lmul,
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    idx_emul = vstate.lmul
    same_vlmax_configs = [(s, l)
                          for (s, l) in LEGAL_CONFIGS
                          if s / l == idx_eew / idx_emul and l <= max_lmul]
    data_sew, data_lmul = rng.choice(same_vlmax_configs)
    data_valid_vregs = vstate.get_valid_vregs(custom_lmul=data_lmul)
    int_data_vregs = [r for r in data_valid_vregs if r < VREG_INT_MAX]
    int_idx_vregs = [
        r for r in vstate.get_valid_vregs(custom_lmul=idx_emul)
        if r < VREG_INT_MAX
    ]
    mask_val = INDEX_BYTE_MASK if idx_eew == SEW_8 else INDEX_HWORD_MASK
    mask_reg = rng.choice(get_gpr_pool(base_reg, avoid_gpr=avoid_gpr))

    if op in VEC_LOAD_INDEXED:
        vd, vs2, mask_suffix = _bind_indexed_load(
            op,
            int_data_vregs,
            int_idx_vregs,
            vstate,
            data_lmul,
            idx_emul,
            use_mask,
            rng,
        )
        lines.append(f"addi     x{mask_reg}, x0, {mask_val}")
        lines.append(f"vand.vx  v{vs2}, v{vs2}, x{mask_reg}")
        if (data_sew, data_lmul) != (idx_eew, idx_emul):
            vstate.sew = data_sew
            vstate.lmul = data_lmul
            lines.append(
                f"vsetvli  x0, x0, e{data_sew}, {LMUL_TO_STR[data_lmul]}, tu, mu"
            )
        lines.append(f"{op} v{vd}, (x{base_reg}), v{vs2}{mask_suffix}")
        return lines, vd, cfg_rd, None

    vs3, vs2, mask_suffix = _bind_indexed_store(
        op,
        data_valid_vregs,
        int_idx_vregs,
        vstate,
        data_lmul,
        idx_emul,
        use_mask,
        rng,
    )
    if op.startswith("vsuxei"):
        shift = (data_sew // BITS_PER_BYTE - 1).bit_length()
        lines.append(f"vid.v    v{vs2}")
        if shift > 0:
            lines.append(f"vsll.vi  v{vs2}, v{vs2}, {shift}")
    else:
        lines.append(f"addi     x{mask_reg}, x0, {mask_val}")
        lines.append(f"vand.vx  v{vs2}, v{vs2}, x{mask_reg}")
    if (data_sew, data_lmul) != (idx_eew, idx_emul):
        vstate.sew = data_sew
        vstate.lmul = data_lmul
        lines.append(
            f"vsetvli  x0, x0, e{data_sew}, {LMUL_TO_STR[data_lmul]}, tu, mu"
        )
    lines.append(f"{op} v{vs3}, (x{base_reg}), v{vs2}{mask_suffix}")
    return lines, None, cfg_rd, None


def _bind_mem_whole(
    op: str,
    vstate: VectorState,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes whole-register loads and stores (vl1r.v, vs1r.v, etc.)."""
    n_regs = int(op[VL_WHOLE_NREG_IDX])
    lines, cfg_rd = _ensure_config(
        vstate,
        SEW_8,
        exact_lmul=float(n_regs),
        rng=rng,
        base_reg=base_reg,
        avoid_gpr=avoid_gpr,
    )
    new_vrd = None

    if op in VEC_LOAD_WHOLE:
        aligned_regs = list(range(0, VREG_INT_MAX, n_regs))
        vd = rng.choice(aligned_regs)
        lines.append(f"{op} v{vd}, (x{base_reg})")
        new_vrd = vd
    else:
        aligned_regs = list(range(0, VREG_COUNT, n_regs))
        vs3 = rng.choice(aligned_regs)
        lines.append(f"{op} v{vs3}, (x{base_reg})")

    return lines, new_vrd, cfg_rd, None


def _bind_mem_mask(
    op: str,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes unit-stride mask load and store instructions (vlm.v, vsm.v)."""
    if op == "vlm.v":
        vd = rng.choice(range(VREG_INT_MAX))
        return [f"vlm.v v{vd}, (x{base_reg})"], vd, None, None
    vs3 = rng.choice(range(VREG_COUNT))
    return [f"vsm.v v{vs3}, (x{base_reg})"], None, None, None


def _bind_mem_segment(
    op: str,
    vstate: VectorState,
    use_mask: bool,
    rng: random.Random,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes unit-stride, strided, and indexed segment loads and stores."""
    nf, eew = parse_seg_op(op)
    max_seg_lmul = (
        LMUL_FOUR if nf == 2 else (LMUL_TWO if nf in (3, 4) else LMUL_ONE)
    )
    is_indexed = op in (VEC_SEG_LOAD_INDEXED | VEC_SEG_STORE_INDEXED)
    gpr_pool = get_gpr_pool(base_reg, avoid_gpr=avoid_gpr)
    if is_indexed:
        lines, cfg_rd = _ensure_config(
            vstate,
            eew,
            max_lmul=max_seg_lmul,
            rng=rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        )
        idx_eew = eew
        idx_emul_float = vstate.lmul
        same_vlmax_configs = [
            (s, l)
            for (s, l) in LEGAL_CONFIGS
            if s / l == idx_eew / idx_emul_float and l <= max_seg_lmul
        ]
        data_sew, data_lmul_float = rng.choice(same_vlmax_configs)
        emul = max(1, int(data_lmul_float))
        idx_emul = max(1, int(idx_emul_float))
        seg_bytes = nf * (data_sew // BITS_PER_BYTE)
    else:
        lines, cfg_rd = _ensure_config(
            vstate,
            vstate.sew,
            max_lmul=max_seg_lmul * (vstate.sew / eew),
            rng=rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        )
        idx_eew = eew
        idx_emul_float = vstate.lmul
        data_sew = vstate.sew
        data_lmul_float = vstate.lmul
        emul = max(1, int((eew / vstate.sew) * vstate.lmul))
        idx_emul = emul
        seg_bytes = nf * (eew // BITS_PER_BYTE)
    span = nf * emul

    if op in VEC_SEG_LOAD_OPS:
        vd_pool = list(range(0, VREG_INT_MAX - span + 1, emul))
        if use_mask and any(r > 0 for r in vd_pool):
            vd_pool = [r for r in vd_pool if r > 0]
            mask_suffix = ", v0.t"
        else:
            mask_suffix = ""
        vd = rng.choice(vd_pool)
        vd_span = set(range(vd, vd + span))
        if op in VEC_SEG_LOAD_UNIT:
            lines.append(f"{op} v{vd}, (x{base_reg}){mask_suffix}")
        elif op in VEC_SEG_LOAD_STRIDED:
            stride_reg = rng.choice(gpr_pool)
            max_stride = (SCRATCH_SIZE - seg_bytes) // max(1, vstate.vl - 1)
            stride = seg_bytes if seg_bytes <= max_stride else 0
            lines.append(f"addi     x{stride_reg}, x0, {stride}")
            lines.append(
                f"{op} v{vd}, (x{base_reg}), x{stride_reg}{mask_suffix}"
            )
        else:
            vs2_pool = [
                r for r in range(0, VREG_INT_MAX, idx_emul)
                if not (set(range(r, r + idx_emul))
                        & vd_span) and (not use_mask or r > 0)
            ]
            vs2 = rng.choice(vs2_pool)
            mask_reg = rng.choice(gpr_pool)
            lines.append(f"addi     x{mask_reg}, x0, {INDEX_BYTE_MASK}")
            lines.append(f"vand.vx  v{vs2}, v{vs2}, x{mask_reg}")
            if (data_sew, data_lmul_float) != (idx_eew, idx_emul_float):
                vstate.sew = data_sew
                vstate.lmul = data_lmul_float
                lines.append(
                    f"vsetvli  x0, x0, e{data_sew}, {LMUL_TO_STR[data_lmul_float]}, tu, mu"
                )
            lines.append(f"{op} v{vd}, (x{base_reg}), v{vs2}{mask_suffix}")
        return lines, vd, cfg_rd, None

    mask_suffix = ", v0.t" if use_mask else ""
    vs3_pool = list(range(VREG_FLOAT_MIN, VREG_COUNT - span + 1, emul))
    vs3 = rng.choice(vs3_pool)
    if op in VEC_SEG_STORE_UNIT:
        lines.append(f"{op} v{vs3}, (x{base_reg}){mask_suffix}")
    elif op in VEC_SEG_STORE_STRIDED:
        stride_reg = rng.choice(gpr_pool)
        max_stride = (SCRATCH_SIZE - seg_bytes) // max(1, vstate.vl - 1)
        stride = seg_bytes if seg_bytes <= max_stride else 0
        lines.append(f"addi     x{stride_reg}, x0, {stride}")
        lines.append(f"{op} v{vs3}, (x{base_reg}), x{stride_reg}{mask_suffix}")
    else:
        vs2_pool = [
            r for r in range(0, VREG_INT_MAX, idx_emul)
            if not use_mask or r > 0
        ]
        vs2 = rng.choice(vs2_pool)
        if op in VEC_SEG_STORE_UNORDERED:
            shift = (seg_bytes - 1).bit_length()
            lines.append(f"vid.v    v{vs2}")
            lines.append(f"vsll.vi  v{vs2}, v{vs2}, {shift}")
        else:
            mask_reg = rng.choice(gpr_pool)
            lines.append(f"addi     x{mask_reg}, x0, {INDEX_BYTE_MASK}")
            lines.append(f"vand.vx  v{vs2}, v{vs2}, x{mask_reg}")
        if (data_sew, data_lmul_float) != (idx_eew, idx_emul_float):
            vstate.sew = data_sew
            vstate.lmul = data_lmul_float
            lines.append(
                f"vsetvli  x0, x0, e{data_sew}, {LMUL_TO_STR[data_lmul_float]}, tu, mu"
            )
        lines.append(f"{op} v{vs3}, (x{base_reg}), v{vs2}{mask_suffix}")
    return lines, None, cfg_rd, None


def bind_rvv_instruction(
    op: str,
    vstate: VectorState,
    rng: random.Random,
    prev_vrd: Optional[int] = None,
    base_reg: int = DATA_BASE_REG,
    avoid_gpr: AvoidRegs = None,
    avoid_fpr: AvoidRegs = None,
) -> Tuple[List[str], Optional[int], Optional[int], Optional[int]]:
    """Synthesizes assembly lines for an RVV instruction, maintaining legality invariants.

    Returns (lines, new_vrd, new_rd, new_frd).
    """
    if op in VSET_OPS:
        return _bind_vset(
            op, vstate, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        )

    lines: List[str] = []
    config_rd: Optional[int] = None

    if op in FLOAT_CONFIG_OPS:
        lines.append("csrrwi x0, 0x002, 1")
        lines.append("csrrwi x0, 0x002, 0")
        cfg_lines, cfg_rd = _ensure_config(
            vstate,
            SEW_32,
            rng=rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        )
        lines.extend(cfg_lines)
        if cfg_rd is not None:
            config_rd = cfg_rd

    valid_vregs = vstate.get_valid_vregs()
    use_mask = (rng.random() < MASK_PROBABILITY) and (vstate.vma == 0)
    mask_suffix = ", v0.t" if use_mask else ""

    dest_pool = [r for r in valid_vregs if r < VREG_INT_MAX]
    src_pool = valid_vregs
    if use_mask:
        dest_pool = [r for r in dest_pool if 0 not in vstate.get_reg_span(r)]
        src_pool = [r for r in valid_vregs if 0 not in vstate.get_reg_span(r)]
        mask_suffix = ", v0.t"
    else:
        mask_suffix = ""

    category = OP_TO_CATEGORY[op]
    handlers = {
        "int_vv":
        lambda:
        _bind_int_vv(op, dest_pool, src_pool, prev_vrd, mask_suffix, rng),
        "int_vx":
        lambda: _bind_int_vx(
            op,
            dest_pool,
            src_pool,
            prev_vrd,
            mask_suffix,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "int_vi":
        lambda: _bind_int_vi(
            op, vstate, dest_pool, src_pool, prev_vrd, mask_suffix, rng
        ),
        "int_mac":
        lambda: _bind_int_mac(
            op,
            dest_pool,
            src_pool,
            prev_vrd,
            mask_suffix,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "widen_int":
        lambda: _bind_widen_int(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "int_ext":
        lambda: _bind_int_ext(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "narrow":
        lambda: _bind_narrow(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "carry_data":
        lambda: _bind_carry_borrow_data(
            op,
            vstate,
            valid_vregs,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "carry_mask":
        lambda: _bind_carry_borrow_mask(
            op,
            vstate,
            valid_vregs,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "merge":
        lambda: _bind_merge(
            op,
            vstate,
            valid_vregs,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "compare":
        lambda: _bind_compare(
            op,
            dest_pool,
            src_pool,
            mask_suffix,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "reduce":
        lambda: _bind_reduce(
            op,
            vstate,
            src_pool,
            prev_vrd,
            use_mask,
            mask_suffix,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "mask_op":
        lambda: _bind_mask_op(
            op,
            vstate,
            dest_pool,
            use_mask,
            mask_suffix,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
        ),
        "move":
        lambda: _bind_move(
            op,
            valid_vregs,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
            avoid_fpr=avoid_fpr,
        ),
        "permute":
        lambda: _bind_permute(
            op,
            vstate,
            dest_pool,
            src_pool,
            prev_vrd,
            use_mask,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
            avoid_fpr=avoid_fpr,
        ),
        "whole_reg_move":
        lambda: _bind_whole_reg_move(op, rng),
        "float":
        lambda: _bind_float(
            op,
            dest_pool,
            valid_vregs,
            prev_vrd,
            mask_suffix,
            rng,
            avoid_fpr=avoid_fpr,
        ),
        "float_cmp":
        lambda: _bind_float_cmp(
            op,
            dest_pool,
            valid_vregs,
            mask_suffix,
            rng,
            avoid_fpr=avoid_fpr,
        ),
        "float_unary":
        lambda:
        _bind_float_unary(op, dest_pool, valid_vregs, mask_suffix, rng),
        "float_widen":
        lambda: _bind_float_widen(
            op,
            vstate,
            use_mask,
            rng,
            base_reg=base_reg,
            avoid_gpr=avoid_gpr,
            avoid_fpr=avoid_fpr,
        ),
        "float_narrow":
        lambda: _bind_float_narrow(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "mem_unit":
        lambda: _bind_mem_unit(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "mem_strided":
        lambda: _bind_mem_strided(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "mem_indexed":
        lambda: _bind_mem_indexed(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "mem_whole":
        lambda: _bind_mem_whole(
            op, vstate, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
        "mem_mask":
        lambda: _bind_mem_mask(op, rng, base_reg=base_reg),
        "mem_segment":
        lambda: _bind_mem_segment(
            op, vstate, use_mask, rng, base_reg=base_reg, avoid_gpr=avoid_gpr
        ),
    }

    insn_lines, new_vrd, new_rd, new_frd = handlers[category]()
    lines.extend(insn_lines)

    if new_rd is None and config_rd is not None:
        new_rd = config_rd

    return lines, new_vrd, new_rd, new_frd
