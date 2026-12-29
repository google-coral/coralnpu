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
"""Unit tests for fpga/ooc/ooc_build_manager.py."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from fpga.ooc import ooc_build_manager

SAMPLE_SV = """\
package shared_pkg;
  localparam int W = 32;
endpackage

module LeafAlu #(
  parameter int WIDTH = 32
) (
  input  logic             clock,
  input  logic [WIDTH-1:0] a,
  output logic [WIDTH-1:0] y
);
  always_ff @(posedge clock) y <= a + 1'b1;
endmodule

module SCore(
  input  logic        clock,
  input  logic [31:0] in_val,
  output logic [31:0] out_val
);
  LeafAlu #(.WIDTH(32)) u_alu (.clock(clock), .a(in_val), .y(out_val));
endmodule

(* keep_hierarchy = "yes" *)
module RvvCore(
  input  logic         clock,
  input  logic [127:0] v_in,
  output logic [127:0] v_out
);
  assign v_out = v_in;
endmodule

module CoralNPUChiselSubsystem(
  input  logic         clock,
  input  logic [31:0]  s_in,
  output logic [31:0]  s_out,
  input  logic [127:0] v_in,
  output logic [127:0] v_out
);
  SCore   u_s (.clock(clock), .in_val(s_in), .out_val(s_out));
  RvvCore u_v (.clock(clock), .v_in(v_in), .v_out(v_out));
endmodule
"""


class OocBuildManagerTest(unittest.TestCase):

    def test_extract_blackbox_stub_preserves_ports_and_strips_body(self):
        stub = ooc_build_manager.extract_blackbox_stub(SAMPLE_SV, "RvvCore")
        self.assertTrue(stub.startswith("(* black_box *)\nmodule RvvCore("))
        self.assertIn("input  logic [127:0] v_in", stub)
        self.assertIn("endmodule : RvvCore", stub)
        self.assertNotIn("assign v_out", stub)

    def test_dry_run_auto_detects_recommended_blocks_and_writes_artifacts(
        self
    ):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sv = tmp_dir / "subsys.sv"
            out_dir = tmp_dir / "out"
            cache_dir = tmp_dir / "cache"
            sv.write_text(SAMPLE_SV)

            rc = ooc_build_manager.main([
                "--sv",
                str(sv),
                "--out-dir",
                str(out_dir),
                "--cache-dir",
                str(cache_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)

            manifest = json.loads((out_dir / "ooc_manifest.json").read_text())
            block_names = [b["module"] for b in manifest["blocks"]]
            self.assertEqual(block_names, ["RvvCore", "SCore"])
            self.assertTrue((out_dir / "RvvCore_bb.sv").is_file())
            self.assertTrue((out_dir / "SCore_bb.sv").is_file())
            link_tcl = (out_dir / "link_ooc_blocks.tcl").read_text()
            self.assertIn("read_checkpoint -cell $_c", link_tcl)
            # Tcl runs unescaped brackets as commands
            self.assertIn(r"INFO: \[OOCLink\]", link_tcl)
            self.assertIn("RvvCore", link_tcl)
            self.assertIn("SCore", link_tcl)

    def test_cache_hit_and_invalidation_on_rtl_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sv = tmp_dir / "subsys.sv"
            out_dir = tmp_dir / "out"
            cache_dir = tmp_dir / "cache"
            sv.write_text(SAMPLE_SV)

            invocations: list[list[str]] = []

            def fake_run(cmd, cwd, stdout, stderr, check):
                invocations.append(cmd)
                # Parse target DCP path from the generated synth_*.tcl script.
                tcl_path = Path(cmd[-1])
                tcl_text = tcl_path.read_text()
                for line in tcl_text.splitlines():
                    if line.startswith("file rename -force "):
                        dcp_str = line.split("{")[-1].rstrip("}")
                        Path(dcp_str).write_bytes(b"fake-dcp")
                return subprocess.CompletedProcess(cmd, returncode=0)

            argv = [
                "--sv",
                str(sv),
                "--block",
                "SCore",
                "--block",
                "RvvCore",
                "--out-dir",
                str(out_dir),
                "--cache-dir",
                str(cache_dir),
                "--jobs",
                "2",
                "--vivado-bin",
                "vivado",
            ]

            with mock.patch("shutil.which", return_value="/opt/vivado"), \
                 mock.patch.object(
                     ooc_build_manager,
                     "detect_vivado_version",
                     return_value="Vivado v2024.2",
                 ), \
                 mock.patch("subprocess.run", side_effect=fake_run):
                # 1st run: 2 cache misses -> 2 Vivado builds.
                self.assertEqual(ooc_build_manager.main(argv), 0)
                self.assertEqual(len(invocations), 2)
                m1 = json.loads((out_dir / "ooc_manifest.json").read_text())
                self.assertFalse(m1["blocks"][0]["cache_hit"])
                self.assertFalse(m1["blocks"][1]["cache_hit"])

                # 2nd run unchanged: 2 cache hits -> 0 Vivado builds!
                self.assertEqual(ooc_build_manager.main(argv), 0)
                self.assertEqual(len(invocations), 2)
                m2 = json.loads((out_dir / "ooc_manifest.json").read_text())
                self.assertTrue(m2["blocks"][0]["cache_hit"])
                self.assertTrue(m2["blocks"][1]["cache_hit"])

                # 3rd run: edit only SCore (LeafAlu); RvvCore stays a cache hit!
                sv.write_text(SAMPLE_SV.replace("a + 1'b1", "a + 2'd2"))
                self.assertEqual(ooc_build_manager.main(argv), 0)
                self.assertEqual(len(invocations), 3)
                m3 = json.loads((out_dir / "ooc_manifest.json").read_text())
                by_mod = {b["module"]: b for b in m3["blocks"]}
                self.assertFalse(by_mod["SCore"]["cache_hit"])
                self.assertTrue(by_mod["RvvCore"]["cache_hit"])
                self.assertNotEqual(
                    m2["blocks"][0]["cache_key"], by_mod["SCore"]["cache_key"]
                )

    def test_clock_constraint_has_no_control_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sv = tmp_dir / "subsys.sv"
            cache_dir = tmp_dir / "cache"
            sv.write_text(SAMPLE_SV)

            rc = ooc_build_manager.main([
                "--sv",
                str(sv),
                "--block",
                "SCore",
                "--out-dir",
                str(tmp_dir / "out"),
                "--cache-dir",
                str(cache_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            xdc = next(cache_dir.glob("work_SCore_*/SCore_ooc.xdc")
                       ).read_text()
            self.assertIn("[get_ports -quiet {clock clk ", xdc)
            self.assertNotRegex(xdc, r"(?m)^\s*(foreach|if|set)\b")

    def test_fails_when_requested_block_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sv = tmp_dir / "subsys.sv"
            sv.write_text(SAMPLE_SV)
            rc = ooc_build_manager.main([
                "--sv",
                str(sv),
                "--block",
                "NonExistentBlock",
                "--out-dir",
                str(tmp_dir / "out"),
                "--cache-dir",
                str(tmp_dir / "cache"),
                "--dry-run",
            ])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
