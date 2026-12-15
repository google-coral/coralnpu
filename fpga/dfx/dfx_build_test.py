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
"""Unit tests for fpga/dfx/dfx_build.py and DFX Tcl drivers."""

from pathlib import Path
import tempfile
import unittest

from fpga.dfx import dfx_build

SAMPLE_SV = """\
module LeafCore(input logic clk, output logic y);
  assign y = clk;
endmodule

module rvv_coreTlul(input logic clk, output logic y);
  LeafCore u_leaf (.clk(clk), .y(y));
endmodule
"""


class DfxBuildTest(unittest.TestCase):

    def test_shell_dry_run_writes_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fs_dir = tmp_dir / "synth-vivado"
            out_dir = tmp_dir / "dfx_out"
            fs_dir.mkdir()

            rc = dfx_build.main([
                "shell",
                "--fusesoc-dir",
                str(fs_dir),
                "--out-dir",
                str(out_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            cfg = (out_dir / "dfx_shell_config.tcl").read_text()
            self.assertIn(
                "set ::DFX_RP_CELL {i_coralnpu_soc/i_chisel_subsystem/rvv_core}",
                cfg,
            )
            self.assertIn("set ::DFX_PROFILE {fast}", cfg)

    def test_iter_dry_run_extracts_rp_and_writes_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            shell_dir = tmp_dir / "shell"
            out_dir = tmp_dir / "iter"
            sv = tmp_dir / "subsys.sv"
            shell_dir.mkdir()
            sv.write_text(SAMPLE_SV)

            rc = dfx_build.main([
                "iter",
                "--shell-dir",
                str(shell_dir),
                "--out-dir",
                str(out_dir),
                "--sv",
                str(sv),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "rvv_coreTlul_extracted.sv").is_file())
            cfg = (out_dir / "dfx_iter_config.tcl").read_text()
            self.assertIn("abstract_shell.dcp}", cfg)
            self.assertIn("static_locked.dcp}", cfg)
            self.assertIn("set ::DFX_RP_MODULE {rvv_coreTlul}", cfg)

    def test_tcl_drivers_enforce_pr_flow_corridor_and_hold_gate(self):
        dfx_dir = Path(dfx_build.__file__).resolve().parent
        shell_tcl = (dfx_dir / "build_dfx_static_shell.tcl").read_text()
        iter_tcl = (dfx_dir / "build_dfx_rp_iter.tcl").read_text()

        self.assertIn("set_property PR_FLOW 1", shell_tcl)
        self.assertIn("HD.RECONFIGURABLE true", shell_tcl)
        self.assertIn("CONFIG_SITE_X0Y1", shell_tcl)
        self.assertIn("write_abstract_shell", shell_tcl)
        self.assertIn("phys_opt_design -hold_fix", shell_tcl)

        self.assertIn("pr_verify", iter_tcl)
        self.assertIn("phys_opt_design -hold_fix", iter_tcl)
        self.assertIn("SelectMAP-16 .bin byte size matches shell", iter_tcl)


if __name__ == "__main__":
    unittest.main()
