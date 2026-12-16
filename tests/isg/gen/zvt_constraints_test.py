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
"""Unit tests for Zvt architectural constraints, shadow tile model, and operand synthesis."""

import random
import unittest
from tests.isg.gen import zvt_constraints as zc
from tests.isg.gen.rvv_constraints import VectorState
from tests.isg.isa import zvt_encoding as zenc


class ZvtConstraintsTest(unittest.TestCase):

    def test_punning_offsets(self):
        shadow = zc.TileShadow(te=16)
        # Check that Zvt v0.5 punning offsets are bijective onto [0, 4096) for
        # each TEW and match Zvt v0.5 TEW=8/16 split-half tile layouts.
        for tew in [8, 16, 32]:
            elem_bytes = tew // 8
            seen_bytes = set()
            step = 16 // (16 if tew == 8 else (8 if tew == 16 else 4))
            for tile in range(0, 16, step):
                for r in range(16):
                    for c in range(16):
                        offset = shadow.punning_offset(tile, r, c, tew)
                        self.assertGreaterEqual(offset, 0)
                        self.assertLessEqual(offset + elem_bytes, 4096)
                        self.assertEqual(offset % elem_bytes, 0)
                        for b in range(offset, offset + elem_bytes):
                            self.assertNotIn(b, seen_bytes)
                            seen_bytes.add(b)
            self.assertEqual(len(seen_bytes), 4096)

        # Zvt v0.5 TEW=8: rows 0..7 map to minor rows {0,1} and rows 8..15 to
        # minor rows {2,3} within the same subtile (stride 8 bytes).
        self.assertEqual(shadow.punning_offset(0, 2, 0, 8), 64)
        self.assertEqual(shadow.punning_offset(0, 8, 0, 8), 8)
        self.assertEqual(shadow.punning_offset(0, 9, 3, 8), 15)

        # Zvt v0.5 TEW=16: rows 0..7 live in physical tile mt+0, rows 8..15 in
        # physical tile mt+1 (256-byte tile stride).
        self.assertEqual(shadow.punning_offset(0, 2, 0, 16), 64)
        self.assertEqual(shadow.punning_offset(0, 8, 0, 16), 256)
        self.assertEqual(shadow.punning_offset(0, 9, 1, 16), 256 + 6)

    def test_zvt05_forbids_sew8_mtwiden2(self):
        self.assertNotIn((zc.SEW_8, zc.MTWIDEN_2X), zc.MSETMTYPE_CHOICES)
        self.assertNotIn((zc.SEW_8, zc.MTWIDEN_2X),
                         zc._TEW_EPOCH_CHOICES[zc.TEW_16])
        for seed in range(30):
            mstate = zc.MatrixState()
            zc.open_matrix_epoch_for_op(
                "vtle16", mstate, VectorState(), random.Random(seed)
            )
            self.assertEqual((mstate.sew, mstate.mtwiden), (zc.SEW_16, 1))

    def test_matrix_state_transfer(self):
        mstate = zc.MatrixState()
        self.assertFalse(mstate.in_epoch)

        # Configure SEW8, mtwiden=3 (int8 matmul)
        mstate.apply_msetmtype(sew=8, mtwiden=3, altfmt=0, tk=4, tm=16)
        self.assertTrue(mstate.in_epoch)
        self.assertEqual(mstate.sew, 8)
        self.assertEqual(mstate.mtwiden, 3)
        self.assertEqual(mstate.lmul, 1.0)
        self.assertEqual(mstate.kmax, 4)
        self.assertEqual(mstate.tk, 4)
        self.assertEqual(mstate.tm, 16)
        self.assertEqual(mstate.tn, 0)

        # Clamping
        self.assertEqual(mstate.apply_msettn(20), 16)
        self.assertEqual(mstate.apply_msettm(30), 16)
        self.assertEqual(mstate.apply_msettk(8), 4)

        # Close epoch
        mstate.close_epoch()
        self.assertFalse(mstate.in_epoch)
        self.assertEqual(mstate.apply_msettm(10), 0)
        self.assertEqual(mstate.apply_msettk(10), 0)

    def test_tile_shadow_definedness_and_poisoning(self):
        shadow = zc.TileShadow(te=16)
        # Initially all undefined
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=0, count=16, tew=32)
        )

        # Zero tile 0 with tm=8, tn=8
        shadow.zero_tile(tile=0, tm=8, tn=8, tew=32)
        # Submatrix [0, 8) x [0, 8) defined
        self.assertTrue(shadow.is_row_readable(tile=0, row=0, count=8, tew=32))
        # Tail elements beyond tn=8 are poisoned (undefined)
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=0, count=16, tew=32)
        )
        # Tail rows beyond tm=8 are poisoned
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=10, count=4, tew=32)
        )

        # Full zero
        shadow.zero_tile(tile=0, tm=16, tn=16, tew=32)
        self.assertTrue(
            shadow.is_row_readable(tile=0, row=0, count=16, tew=32)
        )
        self.assertTrue(
            shadow.is_row_readable(tile=0, row=15, count=16, tew=32)
        )

        # Discard
        shadow.discard()
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=0, count=16, tew=32)
        )

    def test_synthesize_all_zvt_opcodes(self):
        rng = random.Random(42)
        mstate = zc.MatrixState()
        shadow = zc.TileShadow(te=16)
        vstate = VectorState()

        # Initialize shadow by zeroing all 4 TEW32 tiles
        for tile in [0, 4, 8, 12]:
            shadow.zero_tile(tile, 16, 16, tew=32)

        for op in sorted(zc.ALL_ZVT_OPS):
            lines, vrd, rd = zc.synthesize_zvt_instruction(
                op=op,
                mstate=mstate,
                tile_shadow=shadow,
                vstate=vstate,
                rng=rng,
            )
            self.assertGreater(len(lines), 0, f"No lines emitted for {op}")
            has_zvt_tag = any(
                f"# zvt: {op.split('.')[0]}" in line or f"# zvt: {op}" in line
                for line in lines
            )
            self.assertTrue(
                has_zvt_tag, f"Missing # zvt tag for {op} in {lines}"
            )

    def test_emit_li(self):
        self.assertEqual(zc.emit_li(10, 0), ["addi     x10, x0, 0"])
        self.assertEqual(zc.emit_li(10, 2047), ["addi     x10, x0, 2047"])
        self.assertEqual(zc.emit_li(10, -2048), ["addi     x10, x0, -2048"])
        self.assertEqual(zc.emit_li(10, 0x12345000), ["lui      x10, 0x12345"])
        res_large = zc.emit_li(10, 0x12345678)
        self.assertEqual(len(res_large), 2)
        self.assertTrue(res_large[0].startswith("lui"))
        self.assertTrue(res_large[1].startswith("addi"))
        res_boundary = zc.emit_li(10, 2048)
        self.assertEqual(
            res_boundary, ["lui      x10, 0x1", "addi     x10, x10, -2048"]
        )

    def test_ntiles_and_derive_lmul(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=8, mtwiden=1, altfmt=0, tk=1, tm=1)
        self.assertEqual(mstate.tew, 8)
        self.assertEqual(mstate.ntiles, 16)
        self.assertEqual(mstate.derive_lmul(), 1.0)
        self.assertEqual(mstate.get_valid_tiles(), list(range(16)))

        mstate.apply_msetmtype(sew=16, mtwiden=1, altfmt=0, tk=1, tm=1)
        self.assertEqual(mstate.tew, 16)
        self.assertEqual(mstate.ntiles, 8)
        self.assertEqual(mstate.derive_lmul(), 2.0)
        self.assertEqual(mstate.get_valid_tiles(), list(range(0, 16, 2)))

        mstate.apply_msetmtype(sew=32, mtwiden=1, altfmt=0, tk=1, tm=1)
        self.assertEqual(mstate.tew, 32)
        self.assertEqual(mstate.ntiles, 4)
        self.assertEqual(mstate.derive_lmul(), 4.0)
        self.assertEqual(mstate.get_valid_tiles(), [0, 4, 8, 12])

        mstate.apply_msetmtypei(sew=16, mtwiden=0)
        self.assertFalse(mstate.in_epoch)

    def test_tile_shadow_write_col_and_readable(self):
        shadow = zc.TileShadow(te=16)
        self.assertTrue(shadow.is_row_readable(tile=0, row=0, count=0, tew=16))
        self.assertTrue(shadow.is_col_readable(tile=0, col=0, count=0, tew=16))
        shadow.write_col(tile=0, col=2, tm=8, tew=16)
        self.assertTrue(shadow.is_col_readable(tile=0, col=2, count=8, tew=16))
        self.assertFalse(
            shadow.is_col_readable(tile=0, col=2, count=16, tew=16)
        )
        self.assertFalse(
            shadow.is_col_readable(tile=0, col=3, count=8, tew=16)
        )

        shadow.write_row(tile=0, row=3, tn=8, tew=16)
        self.assertTrue(shadow.is_row_readable(tile=0, row=3, count=8, tew=16))
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=3, count=16, tew=16)
        )
        self.assertFalse(
            shadow.is_row_readable(tile=0, row=4, count=8, tew=16)
        )

    def test_find_readable_tss_variations(self):
        shadow = zc.TileShadow(te=16)
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=32, mtwiden=1, altfmt=0, tk=1, tm=16)
        mstate.apply_msettn(0)
        self.assertIsNone(shadow.find_readable_tss(mstate, random.Random(1)))

        shadow.zero_tile(0, 16, 16, 32)
        info = shadow.find_readable_tss(mstate, random.Random(1))
        self.assertIsNotNone(info)

        mstate.apply_msettn(8)
        info2 = shadow.find_readable_tss(mstate, random.Random(2))
        self.assertIsNotNone(info2)

    def test_emit_safe_vtzero(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=32, mtwiden=1, altfmt=0, tk=1, tm=0)
        mstate.apply_msettn(0)
        vstate = VectorState()
        lines = zc.emit_safe_vtzero(0, mstate, vstate)
        self.assertGreater(len(lines), 1)
        self.assertEqual(mstate.tm, 16)
        self.assertEqual(mstate.tn, 16)
        self.assertEqual(vstate.vl, 16)

    def test_open_matrix_epoch_for_op_variants(self):
        ops = [
            "vtmmu.tvv", "vtfmm.tvv", "vtfmm.alt.tvv", "vtle8", "vtle16",
            "vtle32", "vtzero"
        ]
        for op in ops:
            mstate = zc.MatrixState()
            vstate = VectorState()
            lines = zc.open_matrix_epoch_for_op(
                op, mstate, vstate, random.Random(42)
            )
            self.assertTrue(mstate.in_epoch)
            self.assertGreater(len(lines), 0)

    def test_synthesize_epoch_reopening(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtypei(sew=32, mtwiden=1)
        shadow = zc.TileShadow(te=16)
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtmmu.tvv", mstate, shadow, VectorState(), random.Random(42)
        )
        self.assertEqual(mstate.sew, 8)
        self.assertEqual(mstate.mtwiden, 3)

        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.tvv", mstate, shadow, VectorState(), random.Random(42)
        )
        self.assertEqual(mstate.sew, 32)
        self.assertEqual(mstate.mtwiden, 1)

        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.alt.tvv", mstate, shadow, VectorState(), random.Random(42)
        )
        self.assertEqual(mstate.sew, 16)
        self.assertEqual(mstate.mtwiden, 2)

        lines1, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("vtfmm.tvv" in l for l in lines1))
        self.assertFalse(any("vtfmm.alt.tvv" in l for l in lines1))

        lines2, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.alt.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("vtfmm.alt.tvv" in l for l in lines2))

    def test_synthesize_epoch_already_matching_or_reopen(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=8, mtwiden=3, altfmt=0, tk=1, tm=16)
        mstate.apply_msettn(16)
        shadow = zc.TileShadow(te=16)
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtmmu.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertFalse(any("msetmtype" in l for l in lines))

        # Change sew to 16, now vtmmu.tvv MUST reopen epoch
        mstate.apply_msetmtype(sew=16, mtwiden=1, altfmt=0, tk=1, tm=16)
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtmmu.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("msetmtype" in l for l in lines))
        self.assertEqual(mstate.sew, 8)
        self.assertEqual(mstate.mtwiden, 3)

        # vtfmm.tvv already matching: sew=32, mtwiden=1, altfmt=0
        mstate.apply_msetmtype(sew=32, mtwiden=1, altfmt=0, tk=1, tm=16)
        lines_fmm, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertFalse(any("msetmtype" in l for l in lines_fmm))

        # vtfmm.tvv with altfmt=1 must reopen
        mstate.apply_msetmtype(sew=32, mtwiden=1, altfmt=1, tk=1, tm=16)
        lines_fmm2, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("msetmtype" in l for l in lines_fmm2))
        self.assertEqual(mstate.altfmt, 0)

        # vtfmm.alt.tvv already matching: sew=16, mtwiden=2, altfmt=1
        mstate.apply_msetmtype(sew=16, mtwiden=2, altfmt=1, tk=1, tm=16)
        lines_alt, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.alt.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertFalse(any("msetmtype" in l for l in lines_alt))

        # vtfmm.alt.tvv with altfmt=0 must reopen
        mstate.apply_msetmtype(sew=16, mtwiden=2, altfmt=0, tk=1, tm=16)
        lines_alt2, _, _ = zc.synthesize_zvt_instruction(
            "vtfmm.alt.tvv", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("msetmtype" in l for l in lines_alt2))
        self.assertEqual(mstate.altfmt, 1)

        # ZVT_MEM_OPS reopen when tew != eew
        mstate.apply_msetmtype(sew=16, mtwiden=1, altfmt=0, tk=1, tm=16)
        self.assertEqual(mstate.tew, 16)
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtle8", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("msetmtype" in l for l in lines))
        self.assertEqual(mstate.tew, 8)

    def test_synthesize_zero_tm_repair(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=8, mtwiden=1, altfmt=0, tk=1, tm=0)
        mstate.apply_msettn(16)
        self.assertEqual(mstate.tm, 0)
        shadow = zc.TileShadow(te=16)
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtzero", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertTrue(any("msettm" in l for l in lines))
        self.assertEqual(mstate.tm, 16)

        # When tm is already non-zero, vtzero does not emit msettm
        lines2, _, _ = zc.synthesize_zvt_instruction(
            "vtzero", mstate, shadow, VectorState(), random.Random(1)
        )
        self.assertFalse(any("msettm" in l for l in lines2))

    def test_punning_offset_tew_64(self):
        shadow = zc.TileShadow(te=16)
        self.assertEqual(shadow.punning_offset(0, 0, 0, 8), 0)
        self.assertEqual(shadow.punning_offset(0, 0, 0, 16), 0)
        self.assertEqual(shadow.punning_offset(0, 0, 0, 32), 0)
        self.assertEqual(shadow.punning_offset(0, 0, 0, 64), 0)
        with self.assertRaises(ValueError):
            shadow.punning_offset(0, 0, 0, 128)

    def test_synthesize_tn_zero_repair(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=8, mtwiden=1, altfmt=0, tk=1, tm=16)
        mstate.tn = 0
        shadow = zc.TileShadow(te=16)
        vstate = VectorState()
        lines, _, _ = zc.synthesize_zvt_instruction(
            "vtmv.t.v", mstate, shadow, vstate, random.Random(1)
        )
        self.assertTrue(any("msettn" in l for l in lines))
        self.assertEqual(mstate.tn, 16)
        self.assertEqual(vstate.vl, 16)

    def test_synthesize_vtmv_v_t_tn_clamp(self):
        mstate = zc.MatrixState()
        mstate.apply_msetmtype(sew=8, mtwiden=1, altfmt=0, tk=1, tm=16)
        mstate.apply_msettn(8)
        shadow = zc.TileShadow(te=16)
        shadow.zero_tile(0, 16, 16, 8)
        vstate = VectorState()
        lines, vrd, _ = zc.synthesize_zvt_instruction(
            "vtmv.v.t", mstate, shadow, vstate, random.Random(1)
        )
        self.assertTrue(any("msettn" in l for l in lines))
        self.assertEqual(mstate.tn, 16)
        self.assertIsNotNone(vrd)

        lines2, _, _ = zc.synthesize_zvt_instruction(
            "vtmv.v.t", mstate, shadow, vstate, random.Random(1)
        )
        self.assertFalse(any("msettn" in l for l in lines2))
        for pattern_expected in (zc.zenc.TSS_PATTERN_ROW,
                                 zc.zenc.TSS_PATTERN_COL):
            found = False
            for seed in range(100):
                rng = random.Random(seed)
                _ = rng.choice(range(16))
                pat = rng.choice([
                    zc.zenc.TSS_PATTERN_ROW, zc.zenc.TSS_PATTERN_COL
                ])
                if pat == pattern_expected:
                    found = True
                    mstate = zc.MatrixState()
                    mstate.apply_msetmtype(
                        sew=8, mtwiden=1, altfmt=0, tk=1, tm=16
                    )
                    mstate.apply_msettn(16)
                    shadow = zc.TileShadow(te=16)
                    zc.synthesize_zvt_instruction(
                        "vtmv.t.v", mstate, shadow, VectorState(),
                        random.Random(seed)
                    )
                    any_row = any(
                        shadow.is_row_readable(tile, r, 16, 8)
                        for tile in range(16)
                        for r in range(16)
                    )
                    any_col = any(
                        shadow.is_col_readable(tile, c, 16, 8)
                        for tile in range(16)
                        for c in range(16)
                    )
                    if pattern_expected == zc.zenc.TSS_PATTERN_ROW:
                        self.assertTrue(any_row)
                        self.assertFalse(any_col)
                    else:
                        self.assertTrue(any_col)
                        self.assertFalse(any_row)
                    break
            self.assertTrue(found)

    def test_widened_epoch_choices_for_mem_and_vtzero(self):
        observed_32 = set()
        for seed in range(30):
            mstate = zc.MatrixState()
            zc.open_matrix_epoch_for_op(
                "vtle32", mstate, VectorState(), random.Random(seed)
            )
            self.assertEqual(mstate.tew, 32)
            observed_32.add((mstate.sew, mstate.mtwiden))
        self.assertGreater(len(observed_32), 1)
        self.assertIn((16, 2), observed_32)


if __name__ == "__main__":
    unittest.main()
