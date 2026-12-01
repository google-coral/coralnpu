#!/usr/bin/env python3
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
"""Unit tests for rules/chisel_determinism_test.py."""

import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
import zipfile

from rules import chisel_determinism_test as cdt


def _write_zip(
    path: Path, entries: dict[str, bytes], extra: bytes = b""
) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 2, 0, 0, 0))
            info.extra = extra
            zf.writestr(info, data)


class ChiselDeterminismTestUnitTest(unittest.TestCase):

    def test_identical_outputs_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d1, d2 = root / "r1", root / "r2"
            d1.mkdir()
            d2.mkdir()
            sv = "module Foo(input a);\nendmodule\n"
            (d1 / "Foo.sv").write_text(sv, encoding="utf-8")
            (d2 / "Foo.sv").write_text(sv, encoding="utf-8")
            _write_zip(d1 / "Foo.zip", {"Foo.sv": sv.encode("utf-8")})
            _write_zip(d2 / "Foo.zip", {"Foo.sv": sv.encode("utf-8")})

            errors = cdt.compare_outputs(
                {
                    "baseline": d1,
                    "hashcode_0": d2
                },
                ["Foo.sv", "Foo.zip"],
            )
            self.assertEqual(errors, [])

    def test_sv_mismatch_reports_changed_module(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d1, d2 = root / "r1", root / "r2"
            d1.mkdir()
            d2.mkdir()
            (d1 / "Top.sv").write_text(
                "module A; endmodule\nmodule B;\n  wire x = a | b;\nendmodule\n",
                encoding="utf-8",
            )
            (d2 / "Top.sv").write_text(
                "module A; endmodule\nmodule B;\n  wire x = b | a;\nendmodule\n",
                encoding="utf-8",
            )
            errors = cdt.compare_outputs(
                {
                    "baseline": d1,
                    "hashcode_3_seq": d2
                },
                ["Top.sv"],
            )
            self.assertEqual(len(errors), 1)
            self.assertIn("module B", errors[0])
            self.assertNotIn("module A", errors[0])

    def test_zip_ut_extra_field_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d1, d2 = root / "r1", root / "r2"
            d1.mkdir()
            d2.mkdir()
            # 0x5455 ('UT'), length 5, flags 0x01, 4-byte timestamp.
            ut_extra = b"UT" + struct.pack("<HBI", 5, 1, 315532800)
            _write_zip(d1 / "Foo.zip", {"Foo.sv": b"x"}, extra=ut_extra)
            _write_zip(d2 / "Foo.zip", {"Foo.sv": b"x"}, extra=ut_extra)

            errors = cdt.compare_outputs(
                {
                    "baseline": d1,
                    "hashcode_0": d2
                },
                ["Foo.zip"],
            )
            self.assertTrue(
                any("0x5455 (UT)" in e for e in errors),
                f"Expected UT extra field error, got: {errors}",
            )

    def test_missing_output_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d1, d2 = root / "r1", root / "r2"
            d1.mkdir()
            d2.mkdir()
            (d1 / "Foo.sv").write_text(
                "module Foo; endmodule\n", encoding="utf-8"
            )

            errors = cdt.compare_outputs(
                {
                    "baseline": d1,
                    "hashcode_0": d2
                },
                ["Foo.sv"],
            )
            self.assertEqual(len(errors), 1)
            self.assertIn("Missing expected output", errors[0])

    def test_standalone_tempdir_cleaned_up_when_test_tmpdir_unset(
        self
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_gen = root / "fake_gen.sh"
            fake_gen.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            fake_gen.chmod(0o755)
            fake_firtool = root / "firtool"
            fake_firtool.write_text("", encoding="utf-8")

            created: list[Path] = []
            orig_mkdtemp = tempfile.mkdtemp

            def _tracking_mkdtemp(*args, **kwargs) -> str:
                p = orig_mkdtemp(*args, **kwargs)
                created.append(Path(p))
                return p

            env_without_test_tmpdir = {
                k: v
                for k, v in os.environ.items()
                if k != "TEST_TMPDIR"
            }
            with mock.patch.dict(os.environ, env_without_test_tmpdir, clear=True), \
                 mock.patch.object(tempfile, "mkdtemp", side_effect=_tracking_mkdtemp):
                errors = cdt.run_determinism_check(
                    gen_binary=fake_gen,
                    firtool_bin=fake_firtool,
                    expected_outs=["Foo.sv"],
                    gen_flags=[],
                    perturbations=(cdt.Perturbation(name="baseline"), ),
                )
            self.assertEqual(len(errors), 1)
            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())


if __name__ == "__main__":
    unittest.main()
