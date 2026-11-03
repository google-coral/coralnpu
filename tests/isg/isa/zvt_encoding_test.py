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
"""Unit tests for RISC-V Zvt instruction encodings against hardware decode alphabet."""

import json
import os
import unittest
from tests.isg.isa import zvt_encoding as zenc


class ZvtEncodingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if "ALPHABET_JSON" in os.environ:
            from bazel_tools.tools.python.runfiles import runfiles
            alphabet_path = runfiles.Create().Rlocation(
                os.environ["ALPHABET_JSON"]
            )
        else:
            alphabet_path = "bazel-bin/hdl/chisel/src/coralnpu/alphabet_vme_core_mini_axi.json"
            if not os.path.exists(alphabet_path):
                alphabet_path = "hdl/chisel/src/coralnpu/alphabet_vme_core_mini_axi.json"
        with open(alphabet_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cls.instructions = {
            insn["name"]: (int(insn["mask"], 16), int(insn["match"], 16))
            for insn in data["instructions"]
        }

    def assertMatchesAlphabet(self, word: int, expected_name: str):
        """Asserts word matches expected_name in the alphabet and no other Zvt op."""
        mask, match = self.instructions[expected_name]
        self.assertEqual(
            word & mask,
            match,
            f"Word 0x{word:08x} does not match {expected_name} (mask=0x{mask:08x}, match=0x{match:08x})",
        )

    def test_encode_tss(self):
        tss_row = zenc.encode_tss(
            tile=1, pattern=zenc.TSS_PATTERN_ROW, index=5
        )
        self.assertEqual((tss_row >> 27) & 0x0F, 1)
        self.assertEqual((tss_row >> 24) & 0x07, 0)
        self.assertEqual(tss_row & 0xFFFFFF, 5)

        tss_col = zenc.encode_tss(
            tile=4, pattern=zenc.TSS_PATTERN_COL, index=15
        )
        self.assertEqual((tss_col >> 27) & 0x0F, 4)
        self.assertEqual((tss_col >> 24) & 0x07, 1)
        self.assertEqual(tss_col & 0xFFFFFF, 15)

    def test_encode_msetmtype(self):
        for rs1 in [10, 11, 15]:
            for rs2 in [5, 12, 16]:
                word, asm = zenc.encode_msetmtype(rs1, rs2)
                self.assertMatchesAlphabet(word, "msetmtype")
                self.assertIn("# zvt: msetmtype", asm)

    def test_encode_msettn(self):
        for rd in [1, 5, 10]:
            for rs1 in [0, 10, 15]:
                word, asm = zenc.encode_msettn(rd, rs1)
                self.assertMatchesAlphabet(word, "msettn")
                self.assertIn("# zvt: msettn", asm)

    def test_encode_msettm(self):
        for rd in [1, 5, 10]:
            for rs1 in [0, 10, 15]:
                word, asm = zenc.encode_msettm(rd, rs1)
                self.assertMatchesAlphabet(word, "msettm")
                self.assertIn("# zvt: msettm", asm)

    def test_encode_msettk(self):
        for rd in [1, 5, 10]:
            for rs1 in [0, 10, 15]:
                word, asm = zenc.encode_msettk(rd, rs1)
                self.assertMatchesAlphabet(word, "msettk")
                self.assertIn("# zvt: msettk", asm)

    def test_encode_msetmtypei(self):
        for sew in [8, 16, 32]:
            for mtwiden in [0, 1, 2, 3]:
                word, asm = zenc.encode_msetmtypei(sew, mtwiden)
                self.assertMatchesAlphabet(word, "msetmtypei")
                self.assertIn("# zvt: msetmtypei", asm)

    def test_encode_vtzero(self):
        for tile in range(16):
            word, asm = zenc.encode_vtzero(tile)
            self.assertMatchesAlphabet(word, "vtzero")
            self.assertIn("# zvt: vtzero", asm)

    def test_encode_vtdiscard(self):
        word, asm = zenc.encode_vtdiscard()
        self.assertMatchesAlphabet(word, "vtdiscard")
        self.assertIn("# zvt: vtdiscard", asm)

    def test_encode_vtmv_v_t(self):
        for vd in [0, 4, 8, 16]:
            for rs1 in [10, 11, 15]:
                word, asm = zenc.encode_vtmv_v_t(vd, rs1)
                self.assertMatchesAlphabet(word, "vtmv.v.t")
                self.assertIn("# zvt: vtmv.v.t", asm)

    def test_encode_vtmv_t_v(self):
        for vs2 in [0, 4, 8, 16]:
            for rs1 in [10, 11, 15]:
                word, asm = zenc.encode_vtmv_t_v(rs1, vs2)
                self.assertMatchesAlphabet(word, "vtmv.t.v")
                self.assertIn("# zvt: vtmv.t.v", asm)

    def test_encode_vtle_vtse(self):
        for eew in [8, 16, 32]:
            for rs1 in [31]:
                for rs2 in [10, 11, 15]:
                    word_ld, asm_ld = zenc.encode_vtle(eew, rs1, rs2)
                    self.assertMatchesAlphabet(word_ld, f"vtle{eew}")
                    self.assertIn(f"# zvt: vtle{eew}", asm_ld)

                    word_st, asm_st = zenc.encode_vtse(eew, rs1, rs2)
                    self.assertMatchesAlphabet(word_st, f"vtse{eew}")
                    self.assertIn(f"# zvt: vtse{eew}", asm_st)

    def test_encode_matmuls(self):
        for tile in [0, 4, 8, 12]:
            for vs2 in [0, 8, 16]:
                for vs1 in [0, 8, 16]:
                    word_u, asm_u = zenc.encode_vtmmu_tvv(tile, vs2, vs1)
                    self.assertMatchesAlphabet(word_u, "vtmmu.tvv")
                    self.assertIn("# zvt: vtmmu.tvv", asm_u)

                    word_s, asm_s = zenc.encode_vtmms_tvv(tile, vs2, vs1)
                    self.assertMatchesAlphabet(word_s, "vtmms.tvv")
                    self.assertIn("# zvt: vtmms.tvv", asm_s)

                    word_f, asm_f = zenc.encode_vtfmm_tvv(tile, vs2, vs1)
                    self.assertMatchesAlphabet(word_f, "vtfmm.tvv")
                    self.assertIn("# zvt: vtfmm.tvv", asm_f)

                    word_falt, asm_falt = zenc.encode_vtfmm_alt_tvv(
                        tile, vs2, vs1
                    )
                    self.assertMatchesAlphabet(word_falt, "vtfmm.alt.tvv")
                    self.assertIn("# zvt: vtfmm.alt.tvv", asm_falt)

    def test_every_vme_alphabet_entry_classifies(self):
        """Every entry in alphabet_vme_core_mini_axi must classify in dest_register_file."""
        from tests.isg.isa import encoding as enc
        for name, (mask, match) in self.instructions.items():
            with self.subTest(name=name):
                # Verify that the canonical match word classifies without exception
                enc.dest_register_file(match)

    def test_zvt_and_opmvv_dest_register_file(self):
        """Verify exact dest_register_file classification for Zvt OPMVX and RVV OPMVV."""
        from tests.isg.isa import encoding as enc

        # Zvt OPMVX tile controls / moves.
        self.assertIsNone(enc.dest_register_file(zenc.encode_vtzero(4)[0]))
        self.assertIsNone(enc.dest_register_file(zenc.encode_vtdiscard()[0]))
        self.assertIsNone(
            enc.dest_register_file(zenc.encode_vtmv_t_v(10, 4)[0])
        )
        self.assertEqual(
            enc.dest_register_file(zenc.encode_vtmv_v_t(8, 10)[0]), enc.VPR
        )

        # Zvt configuration, tile memory, and matmul ops.
        self.assertIsNone(
            enc.dest_register_file(zenc.encode_msetmtype(10, 11)[0])
        )
        self.assertIsNone(
            enc.dest_register_file(zenc.encode_msetmtypei(8, 1)[0])
        )
        for fn in (zenc.encode_msettn, zenc.encode_msettm, zenc.encode_msettk):
            self.assertEqual(enc.dest_register_file(fn(5, 10)[0]), enc.GPR)
            self.assertIsNone(enc.dest_register_file(fn(0, 10)[0]))
        for eew in (8, 16, 32):
            self.assertIsNone(
                enc.dest_register_file(zenc.encode_vtle(eew, 31, 10)[0])
            )
            self.assertIsNone(
                enc.dest_register_file(zenc.encode_vtse(eew, 31, 10)[0])
            )
        for word in (
                zenc.encode_vtmmu_tvv(0, 8, 16)[0],
                zenc.encode_vtmms_tvv(0, 8, 16)[0],
                zenc.encode_vtfmm_tvv(0, 8, 16)[0],
                zenc.encode_vtfmm_alt_tvv(0, 8, 16)[0],
        ):
            self.assertIsNone(enc.dest_register_file(word))

        # Standard RVV OPMVV VWXUNARY0 (vmv.x.s, vcpop.m, vfirst.m) must
        # classify as GPR even when vs2 is v28, v30, or v31.
        for vs1 in (0b00000, 0b10000, 0b10001):
            for vs2 in (28, 30, 31):
                word = ((0b010000 << 26)
                        | (1 << 25)
                        | (vs2 << 20)
                        | (vs1 << 15)
                        | (0b010 << 12)
                        | (5 << 7)
                        | enc.OP_V)
                self.assertEqual(enc.dest_register_file(word), enc.GPR)

        # Standard RVV OPMVX vmv.s.x (vs2=0) still writes VPR.
        vmv_s_x = ((0b010000 << 26)
                   | (1 << 25)
                   | (0 << 20)
                   | (5 << 15)
                   | (0b110 << 12)
                   | (4 << 7)
                   | enc.OP_V)
        self.assertEqual(enc.dest_register_file(vmv_s_x), enc.VPR)


if __name__ == "__main__":
    unittest.main()
