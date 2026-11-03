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
"""Unit tests for ISG invariant validator."""

import unittest

from tests.isg.validate.validator import (
    InvariantViolationError,
    extract_payload_lines,
    validate_assembly_lines,
)


class ValidatorTest(unittest.TestCase):

    def _wrap_payload(self, instructions):
        return (["# === ISG RANDOMIZED PAYLOAD START ==="] + instructions +
                ["# === ISG RANDOMIZED PAYLOAD END ==="])

    def test_valid_stream(self):
        valid_lines = self._wrap_payload([
            "addi x1, x2, 100",
            "sw x5, 64(x31)",
            "lw x10, 128(x31)",
            "beq x4, x4, . + 4",
            "jal x6, . + 4",
            "auipc x7, 0",
            "jalr x8, 8(x7)",
            "csrr x12, 0x340",
        ])
        validate_assembly_lines(valid_lines)

    def test_x31_destination_rejected(self):
        invalid_lines = self._wrap_payload(["addi x31, x2, 100"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_unpinned_load_base_rejected(self):
        invalid_lines = self._wrap_payload(["lw x5, 64(x10)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_out_of_bounds_store_rejected(self):
        invalid_lines = self._wrap_payload(["sw x5, 2048(x31)"]
                                           )  # max for 4-byte is 2044
        with self.assertRaisesRegex(InvariantViolationError,
                                    r"out of bounds \[0, 2044\]"):
            validate_assembly_lines(invalid_lines)

    def test_non_reflexive_branch_rejected(self):
        invalid_lines = self._wrap_payload(["beq x1, x2, . + 4"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_jalr_through_x0_rejected(self):
        # auipc x0, 0 / jalr 8(x0) would jump to absolute address 8.
        invalid_lines = self._wrap_payload(["auipc x0, 0", "jalr x8, 8(x0)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_non_stimulus_word_rejected(self):
        for insn in [".word 0xdeadbeef", ".word 0x00000013", ".word"]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(
                        self._wrap_payload([insn]), traps_enabled=True
                    )

    def test_unpaired_jalr_rejected(self):
        invalid_lines = self._wrap_payload(["jalr x8, 8(x7)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_unauthorized_csr_write_rejected(self):
        invalid_lines = self._wrap_payload(["csrw 0x300, x1"])  # mstatus write
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_csr_zero_immediate_pseudo_ops_do_not_write(self):
        # misa (0x301) is readable but not writable.
        # csrci/csrsi with immediate 0 are pure reads and must be accepted.
        valid_lines = self._wrap_payload(["csrci 0x301, 0", "csrsi 0x301, 0"])
        validate_assembly_lines(valid_lines)

    def test_csrr_read_only_csr_allowed(self):
        # misa (0x301) is readable but not writable.
        # csrr is a pure read and must be accepted.
        valid_lines = self._wrap_payload(["csrr x1, 0x301"])
        validate_assembly_lines(valid_lines)

    def test_forbidden_opcode_rejected(self):
        for forbidden in ["mret", "wfi", "ebreak", "mpause"]:
            invalid_lines = self._wrap_payload([forbidden])
            with self.assertRaises(InvariantViolationError):
                validate_assembly_lines(invalid_lines)

    def test_trap_instructions_allowed_when_traps_enabled(self):
        lines = self._wrap_payload([
            "addi x1, x2, 10",
            "ecall",
            ".word 0x0000007b",
            "addi x3, x4, 20",
        ])
        validate_assembly_lines(lines, traps_enabled=True)

    def test_trap_instructions_rejected_when_traps_disabled(self):
        lines = self._wrap_payload(["ecall"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(lines, traps_enabled=False)

    def test_mscratch_pseudo_write_rejected_when_traps_enabled(self):
        # mscratch (0x340) cannot be written in payload when traps are enabled
        lines = self._wrap_payload(["csrw 0x340, x1"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(lines, traps_enabled=True)

    def test_valid_float_stream(self):
        valid_lines = self._wrap_payload([
            "flw f0, 64(x31)",
            "fsw f1, 128(x31)",
            "fadd.s f2, f0, f1, rne",
            "fmadd.s f3, f0, f1, f2, rmm",
            "fcvt.w.s x5, f3, rtz",
            "fmv.x.w x6, f0",
            "fmv.w.x f4, x6",
        ])
        validate_assembly_lines(valid_lines)

    def test_dynamic_rounding_rejected(self):
        invalid_lines = self._wrap_payload(["fmadd.s f3, f0, f1, f2, dyn"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_zfbfmin_ops_validated(self):
        valid_lines = self._wrap_payload([
            "flh f0, 64(x31)",
            "fsh f1, 128(x31)",
            "fcvt.s.bf16 f5, f4",
            "fcvt.bf16.s f6, f5, rne",
            "fmv.x.h x7, f6",
            "fmv.h.x f7, x7",
        ])
        validate_assembly_lines(valid_lines)

        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(self._wrap_payload(["fcvt.bf16.s f6, f5"]))
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(
                self._wrap_payload(["fcvt.bf16.s f6, f5, dyn"])
            )

    def test_branch_target_must_be_exactly_plus_4(self):
        for insn in ["beq x4, x4, . + 40", "bne x4, x4, . + 8",
                     "jal x1, . + 44"]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(self._wrap_payload([insn]))

    def test_trap_stimuli_rejected_without_traps(self):
        for insn in ["ecall", ".word 0x0000007b"]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(self._wrap_payload([insn]))
                validate_assembly_lines(
                    self._wrap_payload([insn]), traps_enabled=True
                )

    def test_fp_csr_writes_allowed(self):
        valid_lines = self._wrap_payload([
            "csrrw x0, 0x001, x5",  # fflags, write-only
            "csrrw x7, 0x002, x5",  # frm, old value observable
            "csrrwi x0, 0x003, 17",  # fcsr, write-only
            "csrrsi x9, 0x002, 3",
            "csrrci x11, 0x002, 1",
            "csrrs x10, 0x002, x0",  # frm pure read
            "csrrw x0, 0x009, x5",  # vxsat, overwrite-only
            "csrrw x7, 0x00a, x5",  # vxrm, read-write
            "csrrs x8, 0x008, x0",  # vstart pure read
            "csrrs x8, 0xc20, x0",  # vl pure read
            "csrrs x8, 0xc21, x0",  # vtype pure read
            "csrrs x8, 0xc22, x0",  # vlenb pure read
            "csrrs x8, 0xc23, x0",  # mtype pure read
        ])
        validate_assembly_lines(valid_lines)
        validate_assembly_lines(valid_lines, traps_enabled=True)

    def test_flag_csr_set_clear_rejected(self):
        # Set/clear folds the diverging accrued flags into the written value.
        for insn in [
                "csrrc x0, 0x003, x7",
                "csrrs x0, 0x001, x7",
                "csrrci x0, 0x001, 1",
                "csrrsi x0, 0x003, 4",
                "csrs fflags, x7",
                "csrrs x0, 0x009, x7",
                "csrrci x0, 0x009, 1",
        ]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(self._wrap_payload([insn]))

    def test_unsafe_csr_read_rejected(self):
        for insn in [
                "csrrw x7, 0x001, x5",  # observes old fflags
                "csrrs x7, 0x003, x0",  # reads fcsr
                "csrrw x7, 0x009, x5",  # observes old vxsat
                "csrrs x7, 0x343, x0",  # reads mtval
                "csrr x7, fflags",
        ]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(self._wrap_payload([insn]))

    def test_unauthorized_csr_immediate_write_rejected(self):
        invalid_lines = self._wrap_payload(["csrrsi x0, 0x300, 8"])  # mstatus
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_csrwi_zero_immediate_always_writes(self):
        lines = self._wrap_payload(["csrwi 0x300, 0"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(lines)

    def test_extract_payload_lines_ignores_labels_and_blank_lines(self):
        raw = self._wrap_payload([
            "",
            "   ",
            "some_label:",
            "addi x1, x2, 100",
            "# just a comment",
            ".balign 4",
            ".word 0x00000013",
        ])
        extracted = extract_payload_lines(raw)
        self.assertEqual(extracted, ["addi x1, x2, 100", ".word 0x00000013"])

    def test_mscratch_write_rejected_when_traps_enabled(self):
        lines = self._wrap_payload(["csrrw x5, 0x340, x6"])
        validate_assembly_lines(lines)
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(lines, traps_enabled=True)

    def test_flw_unpinned_base_rejected(self):
        invalid_lines = self._wrap_payload(["flw f0, 64(x10)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_fsw_unpinned_base_rejected(self):
        invalid_lines = self._wrap_payload(["fsw f1, 64(x10)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_flw_out_of_bounds_rejected(self):
        invalid_lines = self._wrap_payload(["flw f0, 2048(x31)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_fsw_out_of_bounds_rejected(self):
        invalid_lines = self._wrap_payload(["fsw f1, 2048(x31)"])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_f31_destination_allowed(self):
        valid_lines = self._wrap_payload([
            "flw f31, 0(x31)",
            "fadd.s f31, f0, f1, rne",
        ])
        validate_assembly_lines(valid_lines)

    def test_omitted_rounding_mode_rejected(self):
        # The assembler encodes an omitted rm as dyn.
        for insn in [
                "fadd.s f2, f0, f1",
                "fmadd.s f3, f0, f1, f2",
                "fsqrt.s f1, f2",
                "fcvt.w.s x5, f3",
                "fcvt.s.wu f4, x6",
        ]:
            with self.subTest(insn=insn):
                with self.assertRaises(InvariantViolationError):
                    validate_assembly_lines(self._wrap_payload([insn]))

    def test_rounding_mode_not_required_without_rm_field(self):
        validate_assembly_lines(
            self._wrap_payload([
                "fsgnj.s f1, f2, f3",
                "fmin.s f1, f2, f3",
                "feq.s x5, f1, f2",
                "fmv.x.w x6, f0",
            ])
        )

    def test_malformed_operands_raise_violation(self):
        for insn in [
                "lw x5, %lo(sym)(x31)",
                "lw x5",
                "jalr x1, x2, 8",
                "beq x4",
        ]:
            with self.subTest(insn=insn):
                with self.assertRaisesRegex(InvariantViolationError, "Line 0"):
                    validate_assembly_lines(self._wrap_payload([insn]))

    def test_new_shaping_modes_validate(self):
        from tests.isg.gen.program import generate_isg_assembly
        alphabet = [
            "add", "sub", "mul", "div", "lw", "sw", "flw", "fsw", "fadd.s",
            "fdiv.s", "fmv.x.w", "fmv.w.x", "fcvt.w.s", "beq", "bne", "jal",
            "jalr", "csrrw"
        ]
        alphabet_csrs = [0x300, 0x340, 0x341, 0x342, 0x343, 0x344]
        for mode in ["writeback_contention", "lsu_stlf", "rob_saturation",
                     "fetch_reorder"]:
            lines = generate_isg_assembly(
                alphabet_ops=alphabet,
                alphabet_csrs=alphabet_csrs,
                shaping=mode,
                length=64,
                seed="20260922_validator_test",
            )
            validate_assembly_lines(lines, traps_enabled=False)

    def test_csr_pseudo_ops_permissions(self):
        # csrw is an overwrite (allowed on fflags, but not on non-writable CSRs)
        validate_assembly_lines(self._wrap_payload(["csrw fflags, x1"]))
        # csrc and csrs are set/clear forms (forbidden on fflags/fcsr)
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(self._wrap_payload(["csrc fflags, x1"]))
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(self._wrap_payload(["csrs fflags, x1"]))
        # mscratch write allowed only when traps are disabled
        validate_assembly_lines(
            self._wrap_payload(["csrw mscratch, x1"]), traps_enabled=False
        )
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(
                self._wrap_payload(["csrw mscratch, x1"]), traps_enabled=True
            )

    def test_valid_vector_instructions(self):
        valid_lines = self._wrap_payload([
            "vsetvli x5, x0, e32, m2, tu, mu",
            "vadd.vv v4, v2, v0",
            "vle32.v v8, (x31)",
            "vse32.v v8, (x31)",
            "vsetvli x0, x0, e16, m1, tu, mu",
            "vnsrl.wv v3, v4, v1",
            "vmv.x.s x10, v2",
        ])
        validate_assembly_lines(valid_lines)

    def test_vector_vset_without_tumu_rejected(self):
        invalid_lines = self._wrap_payload([
            "vsetvli x5, x0, e32, m1, ta, ma",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_illegal_sew_lmul_rejected(self):
        # SEW=32, LMUL=mf8 is illegal (32 > 128 * 0.125 = 16)
        invalid_lines = self._wrap_payload([
            "vsetvli x5, x0, e32, mf8, tu, mu",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_misaligned_register_rejected(self):
        # Under LMUL=2, register v3 is misaligned
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e32, m2, tu, mu",
            "vadd.vv v3, v0, v2",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_narrowing_overlap_rejected(self):
        # Under LMUL=2, vs2=v4 occupies {v4, v5}. vd=v4 or v5 is an illegal overlap
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e16, m2, tu, mu",
            "vnsrl.wv v4, v4, v0",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_masked_v0_rejected(self):
        # Masked data op cannot write to v0 or read v0 as a source operand
        for bad_insn in (
                "vadd.vv v0, v2, v4, v0.t",
                "vmadd.vv v11, v28, v0, v0.t",
                "vadc.vvm v4, v0, v2, v0",
                "vse32.v v0, (x31), v0.t",
        ):
            invalid_lines = self._wrap_payload([
                "vsetvli x0, x0, e32, m1, tu, mu",
                bad_insn,
            ])
            with self.assertRaises(InvariantViolationError):
                validate_assembly_lines(invalid_lines)

    def test_vector_wv_compress_and_vwredsum_overlap_rejected(self):
        for bad_insn in (
                "vnclip.wv v2, v4, v5",
                "vwaddu.wv v2, v4, v5",
                "vwredsum.vs v2, v4, v5",
                "vcompress.vm v2, v4, v5",
        ):
            invalid_lines = self._wrap_payload([
                "vsetvli x0, x0, e16, m2, tu, mu",
                bad_insn,
            ])
            with self.assertRaises(InvariantViolationError):
                validate_assembly_lines(invalid_lines)

    def test_vector_indexed_load_overlap_rejected(self):
        # Indexed load vd cannot overlap vs2
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e32, m1, tu, mu",
            "vluxei32.v v4, (x31), v4",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_load_unpinned_base_rejected(self):
        # Vector load base must be x31
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e32, m1, tu, mu",
            "vle32.v v4, (x10)",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_x31_destination_rejected(self):
        # vsetvli destination cannot be x31
        invalid_lines = self._wrap_payload([
            "vsetvli x31, x0, e32, m1, tu, mu",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_gather_slide_overlap_rejected(self):
        # Gather/slide vd cannot overlap vs2 under LMUL=2
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e32, m2, tu, mu",
            "vslideup.vi v2, v2, 1",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_reduction_misaligned_vs2_rejected(self):
        # Under LMUL=2, reduction vs2 must be aligned to LMUL (vs2=v3 is misaligned)
        invalid_lines = self._wrap_payload([
            "vsetvli x0, x0, e32, m2, tu, mu",
            "vredsum.vs v0, v3, v1",
        ])
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(invalid_lines)

    def test_vector_vsetvl_and_widening_segment_validation(self):
        valid_lines = self._wrap_payload([
            "addi x1, x0, 4",
            "addi x2, x0, 8",
            "vsetvl x3, x1, x2",
            "vwadd.vv v4, v2, v6",
            "vlseg2e16.v v8, (x31)",
            "viota.m v12, v0",
            "vcompress.vm v14, v16, v1",
        ])
        validate_assembly_lines(valid_lines)

        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(
                self._wrap_payload([
                    "addi x1, x0, 4",
                    "addi x2, x0, 0xc0",
                    "vsetvl x3, x1, x2",
                ])
            )
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(
                self._wrap_payload([
                    "vsetvli x0, x0, e16, m1, tu, mu",
                    "vwadd.vv v2, v2, v4",
                ])
            )
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(
                self._wrap_payload([
                    "vsetvli x0, x0, e16, m2, tu, mu",
                    "vluxseg2ei16.v v4, (x31), v6",
                ])
            )

    def test_custom_base_reg_validated_and_x31_allowed(self):
        lines = [
            ".set isg_base_reg, 10",
            "# === ISG RANDOMIZED PAYLOAD START ===",
            "addi x31, x2, 100",
            "sw x31, 64(x10)",
            "lw x5, 128(x10)",
            "# === ISG RANDOMIZED PAYLOAD END ===",
        ]
        validate_assembly_lines(lines)

        bad_dest = [
            ".set isg_base_reg, 10",
            "# === ISG RANDOMIZED PAYLOAD START ===",
            "addi x10, x2, 100",
            "# === ISG RANDOMIZED PAYLOAD END ===",
        ]
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(bad_dest)

        bad_mem = [
            ".set isg_base_reg, 10",
            "# === ISG RANDOMIZED PAYLOAD START ===",
            "lw x5, 64(x31)",
            "# === ISG RANDOMIZED PAYLOAD END ===",
        ]
        with self.assertRaises(InvariantViolationError):
            validate_assembly_lines(bad_mem)

    def test_cli_quiet_by_default_and_verbose_flag(self):
        import io
        import os
        import sys
        import tempfile
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from tests.isg.validate import validator

        asm_lines = self._wrap_payload(["addi x1, x2, 100"])
        with tempfile.NamedTemporaryFile(mode="w", suffix=".S", delete=False,
                                         encoding="utf-8") as tmp:
            tmp.write("\n".join(asm_lines) + "\n")
            tmp_path = tmp.name

        try:
            quiet_buf = io.StringIO()
            with patch.dict(os.environ, {"ISG_VERBOSE": ""}, clear=False), \
                 patch.object(sys, "argv", ["validator", "--assembly", tmp_path]), \
                 redirect_stdout(quiet_buf):
                validator.main()
            self.assertEqual(quiet_buf.getvalue(), "")

            verbose_buf = io.StringIO()
            with patch.dict(os.environ, {"ISG_VERBOSE": ""}, clear=False), \
                 patch.object(
                     sys,
                     "argv",
                     ["validator", "--assembly", tmp_path, "--verbose"],
                 ), \
                 redirect_stdout(verbose_buf):
                validator.main()
            self.assertIn("Validation PASSED for", verbose_buf.getvalue())
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)


if __name__ == "__main__":
    unittest.main()
