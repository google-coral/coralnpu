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
"""Unit tests for RVV constraints and operand synthesizer."""

import random
import re
import unittest

from tests.isg.gen.rvv_constraints import (
    ALL_RVV_OPS,
    LEGAL_CONFIGS,
    STR_TO_LMUL,
    VEC_CARRY_BORROW_MASK,
    VEC_COMPARE_VI,
    VEC_COMPARE_VV,
    VEC_COMPARE_VX,
    VEC_FLOAT_VF,
    VEC_FLOAT_VV,
    VEC_LOAD_INDEXED,
    VEC_NARROW_WI,
    VEC_NARROW_WV,
    VEC_NARROW_WX,
    VEC_REDUCE_OPS,
    VEC_STORE_INDEXED,
    VEC_STORE_STRIDED,
    VEC_WHOLE_REG_MOVE,
    VectorState,
    bind_rvv_instruction,
    ensure_legal_config,
    is_rvv_op,
)

MASK_PRODUCING_OPS = (
    VEC_COMPARE_VV
    | VEC_COMPARE_VX
    | VEC_COMPARE_VI
    | VEC_CARRY_BORROW_MASK
)
NARROW_OPS = VEC_NARROW_WV | VEC_NARROW_WX | VEC_NARROW_WI


class RvvConstraintsTest(unittest.TestCase):

    def test_legal_configurations(self):
        """Verify that all legal configs satisfy SEW <= 32 * LMUL (ELEN=32)."""
        for sew, lmul in LEGAL_CONFIGS:
            self.assertLessEqual(sew, 32 * lmul)
            self.assertIn(sew, [8, 16, 32])
            self.assertIn(lmul, [0.25, 0.5, 1.0, 2.0, 4.0, 8.0])

    def test_all_rvv_ops_synthesis(self):
        """Verify that all 524 RVV ops can be synthesized without exception."""
        self.assertEqual(len(ALL_RVV_OPS), 524)
        rng = random.Random(42)
        vstate = VectorState()

        for op in ALL_RVV_OPS:
            self.assertTrue(is_rvv_op(op), f"{op} not recognized as RVV op")
            lines, new_vrd, new_rd, new_frd = bind_rvv_instruction(
                op, vstate, rng, prev_vrd=None
            )
            self.assertTrue(lines, f"No lines generated for {op}")

    def test_narrowing_non_overlap(self):
        """Verify that vd and vs2 register spans NEVER overlap for narrowing operations."""
        rng = random.Random(12345)
        for op in NARROW_OPS:
            for _ in range(50):
                vstate = VectorState(sew=16, lmul=2.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                asm = lines[-1]
                tokens = re.split(r"[\s,()]+", asm)
                vd = int(tokens[1][1:])
                vs2 = int(tokens[2][1:])
                dst_lmul = vstate.lmul
                src_lmul = 2.0 * vstate.lmul
                vd_span = set(range(vd, vd + max(1, int(dst_lmul))))
                vs2_span = set(range(vs2, vs2 + max(1, int(src_lmul))))
                self.assertFalse(
                    vd_span & vs2_span,
                    f"Narrowing {op} produced overlapping spans: vd={vd_span} vs2={vs2_span} in '{asm}'",
                )

    def test_ensure_legal_config(self):
        """Verify that ensure_legal_config properly adjusts invalid (SEW, LMUL) pairs."""
        vstate = VectorState(sew=8, lmul=0.25)
        lines = ensure_legal_config(vstate, 32)
        self.assertTrue(lines)
        self.assertEqual(vstate.sew, 32)
        self.assertGreaterEqual(vstate.lmul, 1.0)
        self.assertIn((vstate.sew, vstate.lmul), LEGAL_CONFIGS)

    def test_ensure_legal_config_sew16_boundary(self):
        """Verify that ensure_legal_config enforces minimum LMUL=0.5 for SEW=16."""
        vstate = VectorState(sew=8, lmul=0.25)
        lines = ensure_legal_config(vstate, 16)
        self.assertTrue(lines)
        self.assertEqual(vstate.sew, 16)
        self.assertGreaterEqual(vstate.lmul, 0.5)

    def test_ensure_legal_config_exact_lmul(self):
        """Verify exact LMUL enforcement in ensure_legal_config."""
        vstate = VectorState(sew=32, lmul=1.0)
        lines = ensure_legal_config(vstate, 8, exact_lmul=4.0)
        self.assertTrue(lines)
        self.assertEqual(vstate.sew, 8)
        self.assertEqual(vstate.lmul, 4.0)

    def test_masked_v0_non_overlap(self):
        """Verify that for standard masked data operations, vd never overlaps v0."""
        rng = random.Random(54321)
        for op in ["vadd.vv", "vsub.vx", "vand.vi", "vmul.vv"]:
            if op not in ALL_RVV_OPS:
                continue
            for _ in range(50):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                asm = lines[-1]
                if "v0.t" in asm:
                    tokens = re.split(r"[\s,()]+", asm)
                    vd = int(tokens[1][1:])
                    vd_span = set(range(vd, vd + max(1, int(vstate.lmul))))
                    self.assertNotIn(
                        0,
                        vd_span,
                        f"Masked {op} targeted v0: vd={vd_span} in '{asm}'",
                    )

    def test_indexed_load_non_overlap(self):
        """Verify that indexed loads never have vd overlapping vs2."""
        rng = random.Random(9999)
        for op in VEC_LOAD_INDEXED:
            idx_eew = int(op.split("ei")[1].split(".")[0])
            for _ in range(50):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                load_line = next(l for l in lines if l.startswith(op))
                tokens = re.split(r"[\s,()]+", load_line)
                vd = int(tokens[1][1:])
                vs2_token = next(
                    t for t in tokens[2:]
                    if t.startswith("v") and not t.endswith(".t")
                )
                vs2 = int(vs2_token[1:])
                idx_emul = (idx_eew / vstate.sew) * vstate.lmul
                vd_span = set(range(vd, vd + max(1, int(vstate.lmul))))
                vs2_span = set(range(vs2, vs2 + max(1, int(idx_emul))))
                self.assertFalse(
                    vd_span & vs2_span,
                    f"Indexed load {op} produced overlapping spans: vd={vd_span} vs2={vs2_span} in '{load_line}'",
                )

    def test_vsetivli_synthesis(self):
        """Verify vsetivli emission format, register operands, and immediate bounds."""
        rng = random.Random(101)
        vstate = VectorState(sew=32, lmul=1.0, vl=16)
        lines, _, new_rd, _ = bind_rvv_instruction("vsetivli", vstate, rng)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("vsetivli x"))
        tokens = re.split(r"[\s,]+", lines[0])
        self.assertIn("vsetivli", tokens[0])
        rd = int(tokens[1][1:])
        uimm = int(tokens[2])
        self.assertIn(rd, range(1, 31))
        self.assertIn(uimm, range(1, 32))
        self.assertEqual(vstate.vl, uimm)

    def test_vsetvli_synthesis(self):
        """Verify vsetvli emission format and GPR operands."""
        rng = random.Random(102)
        vstate = VectorState(sew=32, lmul=1.0, vl=4)
        lines, _, new_rd, _ = bind_rvv_instruction("vsetvli", vstate, rng)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("addi     x"))
        self.assertTrue(lines[1].startswith("vsetvli  x"))
        tokens = re.split(r"[\s,]+", lines[1])
        rd = int(tokens[1][1:])
        rs1 = int(tokens[2][1:])
        self.assertIn(rd, range(1, 31))
        self.assertIn(rs1, range(1, 31))

    def test_integer_vi_immediate_bounds(self):
        """Verify simm5 bounds [-16, 15] for integer VI instructions."""
        rng = random.Random(202)
        for _ in range(50):
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vadd.vi", vstate, rng)
            asm = lines[-1]
            tokens = re.split(r"[\s,()]+", asm)
            imm = int(tokens[3])
            self.assertGreaterEqual(imm, -16)
            self.assertLessEqual(imm, 15)

    def test_shift_vi_immediate_bounds(self):
        """Verify shift uimm bounds [0, sew - 1] for shift VI instructions."""
        rng = random.Random(203)
        for _ in range(50):
            vstate = VectorState(sew=16, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vsll.vi", vstate, rng)
            asm = lines[-1]
            tokens = re.split(r"[\s,()]+", asm)
            imm = int(tokens[3])
            self.assertGreaterEqual(imm, 0)
            self.assertLessEqual(imm, vstate.sew - 1)

    def test_vmerge_vxm_synthesis(self):
        """Verify vmerge.vxm syntax and v0 mask operand."""
        rng = random.Random(303)
        vstate = VectorState(sew=32, lmul=1.0)
        lines, _, _, _ = bind_rvv_instruction("vmerge.vxm", vstate, rng)
        asm = lines[-1]
        self.assertTrue(asm.startswith("vmerge.vxm"))
        tokens = re.split(r"[\s,]+", asm)
        self.assertEqual(tokens[4], "v0")
        vd = int(tokens[1][1:])
        self.assertIn(vd, range(1, 16))

    def test_vmerge_vim_immediate(self):
        """Verify vmerge.vim emits integer immediate and v0 mask."""
        rng = random.Random(304)
        vstate = VectorState(sew=32, lmul=1.0)
        lines, _, _, _ = bind_rvv_instruction("vmerge.vim", vstate, rng)
        asm = lines[-1]
        self.assertTrue(asm.startswith("vmerge.vim"))
        tokens = re.split(r"[\s,]+", asm)
        imm = int(tokens[3])
        self.assertGreaterEqual(imm, -16)
        self.assertLessEqual(imm, 15)
        self.assertEqual(tokens[4], "v0")

    def test_scalar_moves_int_and_float(self):
        """Verify integer and float scalar-vector moves pool segregation."""
        rng = random.Random(404)
        vstate = VectorState(sew=32, lmul=1.0)
        # vfmv.s.f: vd in v16..v31 (float pool), frs1 in f0..f31
        lines, _, _, _ = bind_rvv_instruction("vfmv.s.f", vstate, rng)
        asm = lines[-1]
        tokens = re.split(r"[\s,]+", asm)
        vd = int(tokens[1][1:])
        frs1 = int(tokens[2][1:])
        self.assertGreaterEqual(vd, 16)
        self.assertIn(frs1, range(0, 32))

        # vmv.s.x: vd in v0..v15 (int pool), rs1 in x1..x30
        lines, _, _, _ = bind_rvv_instruction("vmv.s.x", vstate, rng)
        asm = lines[-1]
        tokens = re.split(r"[\s,]+", asm)
        vd = int(tokens[1][1:])
        rs1 = int(tokens[2][1:])
        self.assertLess(vd, 16)
        self.assertIn(rs1, range(1, 31))

    def test_floating_point_pools(self):
        """Verify vector floating-point operations use vector registers >= 16."""
        rng = random.Random(505)
        for op in ["vfadd.vv", "vfsub.vv", "vfmul.vv"]:
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
            asm = lines[-1]
            tokens = re.split(r"[\s,()]+", asm)
            vd = int(tokens[1][1:])
            vs2 = int(tokens[2][1:])
            vs1 = int(tokens[3][1:])
            self.assertGreaterEqual(vd, 16)
            self.assertGreaterEqual(vs2, 16)
            self.assertGreaterEqual(vs1, 16)

    def test_floating_point_vf_pools(self):
        """Verify vector-scalar float ops use vector registers >= 16 and FPRs."""
        rng = random.Random(506)
        for op in ["vfadd.vf", "vfsub.vf", "vfmul.vf"]:
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
            asm = lines[-1]
            tokens = re.split(r"[\s,()]+", asm)
            vd = int(tokens[1][1:])
            vs2 = int(tokens[2][1:])
            self.assertGreaterEqual(vd, 16)
            self.assertGreaterEqual(vs2, 16)

    def test_strided_store_non_overlapping_stride(self):
        """Verify strided store non-overlapping stride >= elem_bytes."""
        rng = random.Random(606)
        for _ in range(30):
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vsse32.v", vstate, rng)
            addi_line = next(
                l for l in lines if "addi" in l and "(x31)" not in l
            )
            tokens = re.split(r"[\s,]+", addi_line)
            stride_val = int(tokens[3])
            self.assertGreaterEqual(stride_val, 4)

    def test_strided_store_varying_strides(self):
        """Verify strided store selects multiple valid stride widths."""
        rng = random.Random(607)
        observed_strides = set()
        for _ in range(40):
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vsse32.v", vstate, rng)
            addi_line = next(
                l for l in lines if "addi" in l and "(x31)" not in l
            )
            tokens = re.split(r"[\s,]+", addi_line)
            observed_strides.add(int(tokens[3]))
        self.assertTrue(any(s > 4 for s in observed_strides))

    def test_indexed_memory_masks(self):
        """Verify indexed memory mask value based on index EEW."""
        rng = random.Random(707)
        vstate = VectorState(sew=32, lmul=1.0)
        lines_8, _, _, _ = bind_rvv_instruction("vluxei8.v", vstate, rng)
        self.assertTrue(any("0x7C" in l for l in lines_8))

        lines_16, _, _, _ = bind_rvv_instruction("vluxei16.v", vstate, rng)
        self.assertTrue(any("0x7FC" in l for l in lines_16))

        lines_store_8, _, _, _ = bind_rvv_instruction("vsoxei8.v", vstate, rng)
        self.assertTrue(any("0x7C" in l for l in lines_store_8))

        lines_store_16, _, _, _ = bind_rvv_instruction(
            "vsoxei16.v", vstate, rng
        )
        self.assertTrue(any("0x7FC" in l for l in lines_store_16))

    def test_whole_register_move_alignment(self):
        """Verify whole-register move alignment and integer pool allocation."""
        rng = random.Random(808)
        vstate = VectorState(sew=32, lmul=1.0)
        lines, _, _, _ = bind_rvv_instruction("vmv2r.v", vstate, rng)
        asm = lines[-1]
        tokens = re.split(r"[\s,]+", asm)
        vd = int(tokens[1][1:])
        vs2 = int(tokens[2][1:])
        self.assertEqual(vd % 2, 0)
        self.assertEqual(vs2 % 2, 0)
        self.assertLess(vd, 16)

    def test_whole_register_load_eew_alignment(self):
        """Verify e8/e16/e32 whole-register load synthesis and vd alignment."""
        rng = random.Random(809)
        for n_regs in (1, 2, 4, 8):
            for suffix in ("r.v", "re16.v", "re32.v"):
                op = f"vl{n_regs}{suffix}"
                vstate = VectorState(sew=32, lmul=1.0)
                lines, new_vrd, _, _ = bind_rvv_instruction(op, vstate, rng)
                asm = lines[-1]
                tokens = re.split(r"[\s,()]+", asm)
                self.assertEqual(tokens[0], op)
                vd = int(tokens[1][1:])
                self.assertEqual(vd, new_vrd)
                self.assertEqual(vd % n_regs, 0)
                self.assertLess(vd, 16)

    def test_mask_producing_ops_destinations(self):
        """Verify mask producing ops allocate vd in integer pool."""
        rng = random.Random(901)
        for op in ["vmseq.vv", "vmsne.vx", "vmseq.vi"]:
            for _ in range(20):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_narrowing_destination_integer_pool(self):
        """Verify narrowing arithmetic allocates vd in integer pool."""
        rng = random.Random(902)
        for op in ["vnsrl.wv", "vnsra.wx"]:
            for _ in range(20):
                vstate = VectorState(sew=16, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_narrowing_shift_immediate_bounds(self):
        """Verify narrowing shift immediate is bounded by sew - 1."""
        rng = random.Random(903)
        for _ in range(30):
            vstate = VectorState(sew=16, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vnsrl.wi", vstate, rng)
            tokens = re.split(r"[\s,()]+", lines[-1])
            imm = int(tokens[3])
            self.assertLessEqual(imm, 15)
            self.assertGreaterEqual(imm, 0)

    def test_integer_vv_vx_destination_pool(self):
        """Verify integer arithmetic operations allocate vd in integer pool."""
        rng = random.Random(904)
        for op in ["vadd.vv", "vsub.vx", "vand.vv"]:
            for _ in range(25):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_permute_dest_pool(self):
        """Verify permute operations allocate vd in integer pool."""
        rng = random.Random(905)
        for op in ["vrgather.vv", "vrgatherei16.vv"]:
            for _ in range(20):
                vstate = VectorState(sew=16, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_ensure_legal_config_no_op_when_already_matching(self):
        """Verify ensure_legal_config returns empty list when already in legal config."""
        vstate = VectorState(sew=32, lmul=1.0)
        lines = ensure_legal_config(vstate, 32, max_lmul=8.0)
        self.assertEqual(lines, [])

    def test_integer_reduction_destination_pool(self):
        """Verify integer reductions allocate vd and vs2 in integer pool."""
        rng = random.Random(906)
        for op in ["vredsum.vs", "vredmin.vs", "vredand.vs"]:
            for _ in range(10):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                vs2 = int(tokens[2][1:])
                self.assertLess(vd, 16)
                self.assertLess(vs2, 16)

    def test_carry_borrow_destination_pool(self):
        """Verify carry/borrow instructions allocate vd in integer pool."""
        rng = random.Random(907)
        for op in ["vadc.vvm", "vmadc.vvm", "vsbc.vxm", "vmadc.vim"]:
            for _ in range(10):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_memory_load_destination_pool(self):
        """Verify unit-stride and strided vector loads allocate vd in integer pool."""
        rng = random.Random(908)
        for op in ["vle8.v", "vle16.v", "vle32.v", "vlse32.v"]:
            for _ in range(10):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                self.assertLess(vd, 16)

    def test_indexed_store_vs2_pool(self):
        """Verify indexed stores allocate vs2 in integer pool."""
        rng = random.Random(909)
        for op in ["vsoxei32.v", "vsoxei8.v"]:
            for _ in range(10):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vs2 = int(tokens[3][1:])
                self.assertLess(vs2, 16)

    def test_vrgatherei16_forces_sew16(self):
        """Verify vrgatherei16.vv forces SEW=16 while vrgather.vv retains SEW."""
        rng = random.Random(910)
        vstate = VectorState(sew=32, lmul=1.0)
        lines, _, _, _ = bind_rvv_instruction("vrgatherei16.vv", vstate, rng)
        self.assertEqual(vstate.sew, 16)
        self.assertTrue(any("e16" in l for l in lines))

        vstate_normal = VectorState(sew=32, lmul=1.0)
        lines_normal, _, _, _ = bind_rvv_instruction(
            "vrgather.vv", vstate_normal, rng
        )
        self.assertEqual(vstate_normal.sew, 32)
        self.assertFalse(any("e16" in l for l in lines_normal))

    def test_float_reduction_sources_and_destinations(self):
        """Verify float reductions allocate vd, vs1, vs2 in float pool."""
        rng = random.Random(912)
        for op in ["vfredusum.vs", "vfredmin.vs", "vfredmax.vs"]:
            for _ in range(10):
                vstate = VectorState(sew=32, lmul=1.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = re.split(r"[\s,()]+", lines[-1])
                vd = int(tokens[1][1:])
                vs2 = int(tokens[2][1:])
                vs1 = int(tokens[3][1:])
                self.assertGreaterEqual(vd, 16)
                self.assertGreaterEqual(vs2, 16)
                self.assertGreaterEqual(vs1, 16)

    def test_vector_move_vv_destination_pool(self):
        """Verify vmv.v.v allocates vd in integer pool."""
        rng = random.Random(913)
        for _ in range(15):
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vmv.v.v", vstate, rng)
            tokens = re.split(r"[\s,()]+", lines[-1])
            vd = int(tokens[1][1:])
            self.assertLess(vd, 16)

    def test_strided_store_large_vl_max_stride(self):
        """Verify strided store respects max_stride under large vl."""
        rng = random.Random(914)
        for _ in range(25):
            vstate = VectorState(sew=32, lmul=1.0, vl=257)
            lines, _, _, _ = bind_rvv_instruction("vsse32.v", vstate, rng)
            addi_line = next(
                l for l in lines if "addi" in l and "(x31)" not in l
            )
            tokens = re.split(r"[\s,]+", addi_line)
            stride_val = int(tokens[3])
            elem_bytes = 4
            self.assertLessEqual(
                stride_val * (vstate.vl - 1) + elem_bytes, 2048
            )

    def test_indexed_load_lmul8_fallback(self):
        """Verify indexed load under LMUL=8 synthesizes without error."""
        for s in range(30):
            rng = random.Random(s)
            vstate = VectorState(sew=8, lmul=8.0)
            lines, _, _, _ = bind_rvv_instruction("vluxei8.v", vstate, rng)
            self.assertTrue(lines)

    def test_strided_load_large_vl_max_stride(self):
        """Verify strided load respects max_stride under large vl."""
        rng = random.Random(915)
        for _ in range(25):
            vstate = VectorState(sew=32, lmul=1.0, vl=257)
            lines, _, _, _ = bind_rvv_instruction("vlse32.v", vstate, rng)
            addi_line = next(
                l for l in lines if "addi" in l and "(x31)" not in l
            )
            tokens = re.split(r"[\s,]+", addi_line)
            stride_val = int(tokens[3])
            elem_bytes = 4
            self.assertLessEqual(
                stride_val * (vstate.vl - 1) + elem_bytes, 2048
            )

    def test_mask_probability_distribution(self):
        """Verify unmasked instructions form the majority of emissions."""
        rng = random.Random(12345)
        unmasked = 0
        for _ in range(100):
            vstate = VectorState(sew=32, lmul=1.0)
            lines, _, _, _ = bind_rvv_instruction("vadd.vv", vstate, rng)
            if "v0.t" not in lines[-1]:
                unmasked += 1
        self.assertGreater(unmasked, 50)

    def test_carry_borrow_mask_lmul8_fallback(self):
        """Verify vmadc.vvm under LMUL=8 falls back to integer pool when vd_pool is empty."""
        for s in range(50):
            rng = random.Random(s)
            vstate = VectorState(sew=8, lmul=8.0)
            lines, _, _, _ = bind_rvv_instruction("vmadc.vvm", vstate, rng)
            tokens = re.split(r"[\s,()]+", lines[-1])
            vd = int(tokens[1][1:])
            self.assertLess(vd, 16)

    def test_vsetvl_synthesis(self):
        """Verify vsetvl emits two preceding addi instructions and valid GPRs."""
        rng = random.Random(103)
        vstate = VectorState(sew=32, lmul=1.0, vl=4)
        lines, _, new_rd, _ = bind_rvv_instruction("vsetvl", vstate, rng)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("addi     x"))
        self.assertTrue(lines[1].startswith("addi     x"))
        self.assertTrue(lines[2].startswith("vsetvl   x"))
        self.assertIn(new_rd, range(1, 31))

    def test_widen_and_segment_synthesis_validates(self):
        """Verify widening, extension, mask, float, and segment RVV ops pass validator."""
        from tests.isg.validate.validator import validate_assembly_lines

        rng = random.Random(2026)
        vstate = VectorState()
        payload = ["vsetvli  x1, x0, e32, m1, tu, mu"]
        for op in sorted(ALL_RVV_OPS):
            lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
            payload.extend(lines)
        wrapped = (["# === ISG RANDOMIZED PAYLOAD START ==="] + payload +
                   ["# === ISG RANDOMIZED PAYLOAD END ==="])
        validate_assembly_lines(wrapped)

    def test_unmasked_carry_borrow_mask_synthesis(self):
        """Verify unmasked vmadc/vmsbc forms omit v0 and enforce vd != vs2/vs1."""
        rng = random.Random(2027)
        for op in ["vmadc.vv", "vmadc.vx", "vmadc.vi", "vmsbc.vv", "vmsbc.vx"]:
            for _ in range(20):
                vstate = VectorState(sew=16, lmul=2.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                asm = lines[-1]
                tokens = re.split(r"[\s,]+", asm)
                self.assertEqual(tokens[0], op)
                self.assertEqual(len(tokens), 4)
                vd = int(tokens[1][1:])
                vs2 = int(tokens[2][1:])
                self.assertNotEqual(vd, vs2)
                if op.endswith(".vv"):
                    vs1 = int(tokens[3][1:])
                    self.assertNotEqual(vd, vs1)

    def test_cross_eew_unit_and_strided_memory_preserves_sew(self):
        """Verify unit-stride and strided loads/stores retain active SEW when EMUL <= 8."""
        rng = random.Random(2028)
        vstate = VectorState(sew=16, lmul=2.0)
        lines, _, _, _ = bind_rvv_instruction("vle32.v", vstate, rng)
        self.assertEqual(vstate.sew, 16)
        self.assertEqual(vstate.lmul, 2.0)
        tokens = re.split(r"[\s,()]+", lines[-1])
        vd = int(tokens[1][1:])
        self.assertEqual(vd % 4, 0)

    def test_masked_and_carry_ops_exclude_v0_sources(self):
        """Verify masked, carry-in, and merge ops never select v0 as a source or store operand."""
        rng = random.Random(2029)
        ops = [
            "vadd.vv",
            "vmadd.vv",
            "vwaddu.vv",
            "vwaddu.wv",
            "vzext.vf2",
            "vnclip.wv",
            "vadc.vvm",
            "vsbc.vxm",
            "vmadc.vvm",
            "vmerge.vvm",
            "vmseq.vv",
            "vredsum.vs",
            "vwredsum.vs",
            "vrgather.vv",
            "vrgatherei16.vv",
            "vse32.v",
            "vsse16.v",
            "vsoxei16.v",
        ]
        for op in ops:
            for _ in range(40):
                vstate = VectorState(sew=16, lmul=2.0)
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                asm = lines[-1]
                tokens = [t for t in re.split(r"[\s,()]+", asm) if t]
                if "v0.t" in tokens or op.endswith(
                    (".vvm", ".vxm", ".vim", ".vfm")):
                    for tok in tokens[1:-1]:
                        if tok.startswith("v") and not tok.endswith(".t"):
                            self.assertNotEqual(
                                tok,
                                "v0",
                                f"Masked {op} used v0 in '{asm}'",
                            )

    def test_wv_compress_and_vwredsum_source_non_overlap(self):
        """Verify .wv widening/narrowing, vwredsum, and vcompress.vm avoid vs1/vs2 overlap."""
        rng = random.Random(2030)
        for _ in range(40):
            vstate = VectorState(sew=16, lmul=2.0)
            for op in ("vnclip.wv", "vwaddu.wv"):
                lines, _, _, _ = bind_rvv_instruction(op, vstate, rng)
                tokens = [t for t in re.split(r"[\s,()]+", lines[-1]) if t]
                vs2 = int(tokens[2][1:])
                vs1 = int(tokens[3][1:])
                vs2_span = vstate.get_reg_span(
                    vs2, custom_lmul=2.0 * vstate.lmul
                )
                vs1_span = vstate.get_reg_span(vs1)
                self.assertFalse(vs2_span & vs1_span)

            lines, _, _, _ = bind_rvv_instruction("vwredsum.vs", vstate, rng)
            tokens = [t for t in re.split(r"[\s,()]+", lines[-1]) if t]
            vs2 = int(tokens[2][1:])
            vs1 = int(tokens[3][1:])
            self.assertNotIn(vs1, vstate.get_reg_span(vs2))

            lines, _, _, _ = bind_rvv_instruction("vcompress.vm", vstate, rng)
            tokens = [t for t in re.split(r"[\s,()]+", lines[-1]) if t]
            vd = int(tokens[1][1:])
            vs2 = int(tokens[2][1:])
            vs1 = int(tokens[3][1:])
            self.assertNotIn(
                vs1,
                vstate.get_reg_span(vd) | vstate.get_reg_span(vs2)
            )


if __name__ == "__main__":
    unittest.main()
