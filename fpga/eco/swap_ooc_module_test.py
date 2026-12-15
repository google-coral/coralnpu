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
"""Unit tests for fpga/eco/swap_ooc_module.py."""

import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from fpga.eco import swap_ooc_module

SAMPLE_CHISEL_SV = """\
package bus_pkg;
  typedef logic [31:0] word_t;
endpackage : bus_pkg

module UnrelatedHeavyVme(
  input logic clock,
  output logic done
);
  assign done = clock;
endmodule

module LeafQueue #(
  parameter type T = logic [31:0],
  parameter int WIDTH = 32
) (
  input  logic             clock,
  input  logic [WIDTH-1:0] enq_bits,
  output logic [WIDTH-1:0] deq_bits
);
  // Comment mentioning module FakeMod( or UnrelatedHeavyVme u_fake (
  always_ff @(posedge clock) begin
    deq_bits <= enq_bits;
  end
endmodule

(* keep_hierarchy = "yes" *) module MidSlot(
  input  logic        clock,
  input  logic [31:0] in_data,
  output logic [31:0] out_data
);
  /* Block comment with fake instantiation:
     UnrelatedHeavyVme u_ignored (.clock(clock), .done());
  */
  localparam string MSG = "UnrelatedHeavyVme fake_in_string (";
  LeafQueue#(.T (logic [32-1:0]), .WIDTH(32)) u_q(
    .clock   (clock),
    .enq_bits(in_data),
    .deq_bits(out_data)
  );
endmodule

module LsuV3(
  input  logic        clock,
  input  logic [31:0] req,
  output logic [31:0] resp
);
  MidSlot slot (
    .clock   (clock),
    .in_data (req),
    .out_data(resp)
  );
endmodule

module LsuV3_Verification_Assert(
  input logic clock
);
endmodule

module CoralNPUChiselSubsystem(
  input  logic        clock,
  input  logic [31:0] req,
  output logic [31:0] resp,
  output logic        vme_done
);
  LsuV3 lsu (.clock(clock), .req(req), .resp(resp));
  UnrelatedHeavyVme vme (.clock(clock), .done(vme_done));
endmodule
"""


class SwapOocModuleTest(unittest.TestCase):

    def test_extract_transitive_sv_keeps_reachable_modules_and_packages(self):
        extracted, mod_names = swap_ooc_module.extract_transitive_sv([
            SAMPLE_CHISEL_SV
        ], "LsuV3")
        self.assertEqual(mod_names, ["LeafQueue", "MidSlot", "LsuV3"])
        self.assertIn("package bus_pkg;", extracted)
        self.assertIn("module LeafQueue", extracted)
        self.assertIn("module MidSlot", extracted)
        self.assertIn("module LsuV3", extracted)
        self.assertNotIn("module UnrelatedHeavyVme", extracted)
        self.assertNotIn("module CoralNPUChiselSubsystem", extracted)
        self.assertNotIn("LsuV3_Verification_Assert", extracted)

    def test_extract_transitive_sv_raises_on_missing_module(self):
        with self.assertRaisesRegex(ValueError, "NoSuchModule"):
            swap_ooc_module.extract_transitive_sv([SAMPLE_CHISEL_SV],
                                                  "NoSuchModule")

    def test_dry_run_writes_extracted_sv_and_vivado_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            out_bin = tmp_dir / "eco.bin"
            work_dir = tmp_dir / "work"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)

            rc = swap_ooc_module.main([
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--sv",
                str(sv),
                "--out-bin",
                str(out_bin),
                "--work-dir",
                str(work_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue((work_dir / "LsuV3_extracted.sv").is_file())
            cfg_text = (work_dir / "eco_swap_config.tcl").read_text()
            self.assertIn("set ::ECO_MODULE {LsuV3}", cfg_text)
            self.assertIn("LsuV3_ooc.edf}", cfg_text)
            self.assertIn("set ::ECO_PBLOCK {}", cfg_text)
            self.assertIn(
                "set ::ECO_PLACE_DIRECTIVE {RuntimeOptimized}", cfg_text
            )
            self.assertIn(
                "set ::ECO_ROUTE_DIRECTIVE {RuntimeOptimized}", cfg_text
            )
            self.assertIn("ZVT_ON=1", cfg_text)

    def test_dry_run_supports_pblock_and_directive_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "shell.dcp"
            sv = tmp_dir / "subsystem.sv"
            out_bin = tmp_dir / "eco.bin"
            work_dir = tmp_dir / "work"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)

            rc = swap_ooc_module.main([
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--sv",
                str(sv),
                "--pblock",
                "CLOCKREGION_X0Y12:CLOCKREGION_X7Y15",
                "--directive",
                "Quick",
                "--route-directive",
                "RuntimeOptimized",
                "--out-bin",
                str(out_bin),
                "--work-dir",
                str(work_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            cfg_text = (work_dir / "eco_swap_config.tcl").read_text()
            self.assertIn(
                "set ::ECO_PBLOCK {CLOCKREGION_X0Y12:CLOCKREGION_X7Y15}",
                cfg_text,
            )
            self.assertIn("set ::ECO_PLACE_DIRECTIVE {Quick}", cfg_text)
            self.assertIn(
                "set ::ECO_ROUTE_DIRECTIVE {RuntimeOptimized}", cfg_text
            )

    def test_tcl_quote_handles_special_chars_and_braces(self):
        self.assertEqual(swap_ooc_module._tcl_quote(""), "{}")
        self.assertEqual(swap_ooc_module._tcl_quote("LsuV3"), "{LsuV3}")
        self.assertEqual(swap_ooc_module._tcl_quote("Foo$Bar"), "{Foo$Bar}")
        self.assertEqual(
            swap_ooc_module._tcl_quote("}; exec echo pwn; #"),
            '"}; exec echo pwn; #"',
        )
        self.assertEqual(
            swap_ooc_module._tcl_quote('a{b}$c[d]"e\\'),
            '"a{b}\\$c\\[d\\]\\"e\\\\"',
        )
        self.assertEqual(
            swap_ooc_module._tcl_quote("line1\nline2"),
            '"line1\\nline2"',
        )

    def test_shell_only_mode_does_not_require_sv(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            shell = tmp_dir / "shell.dcp"
            work_dir = tmp_dir / "work"
            dcp.write_bytes(b"dummy")

            rc = swap_ooc_module.main([
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--save-shell",
                str(shell),
                "--work-dir",
                str(work_dir),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            self.assertFalse((work_dir / "LsuV3_extracted.sv").exists())
            cfg_text = (work_dir / "eco_swap_config.tcl").read_text()
            self.assertIn("set ::ECO_SV_FILES [list ]", cfg_text)
            self.assertIn("set ::ECO_OUT_DCP {}", cfg_text)
            self.assertIn("set ::ECO_OUT_BIN {}", cfg_text)
            self.assertIn("shell.dcp}", cfg_text)

    def test_main_validates_inputs_fail_fast(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            mmi = tmp_dir / "memories.mmi"
            elf = tmp_dir / "cal.elf"
            out_bin = tmp_dir / "eco.bin"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)
            mmi.write_text("<MemInfo/>")
            elf.write_bytes(b"elf")

            # Missing --sv when --out-bin is requested.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--out-bin",
                    str(out_bin),
                    "--dry-run",
                ]),
                1,
            )

            # Missing --mmi file.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--mmi",
                    str(tmp_dir / "missing.mmi"),
                    "--elf",
                    str(elf),
                    "--out-bin",
                    str(out_bin),
                    "--dry-run",
                ]),
                1,
            )

            # Missing --elf file.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--mmi",
                    str(mmi),
                    "--elf",
                    str(tmp_dir / "missing.elf"),
                    "--out-bin",
                    str(out_bin),
                    "--dry-run",
                ]),
                1,
            )

            # Missing --include-dir directory.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--include-dir",
                    str(tmp_dir / "no_such_dir"),
                    "--out-bin",
                    str(out_bin),
                    "--dry-run",
                ]),
                1,
            )

            # No outputs specified.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--dry-run",
                ]),
                1,
            )

            # --out-bin ending in .bit collides with sibling .bit output.
            self.assertEqual(
                swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--out-bin",
                    str(tmp_dir / "eco.bit"),
                    "--dry-run",
                ]),
                1,
            )

    def test_extract_handles_single_line_modules_and_multiline_attributes(
        self
    ):
        sv_text = """\
module Stub(); endmodule

(* keep_hierarchy = "yes" *)
module Child(input logic a, output logic b);
  assign b = a;
endmodule

module TopMod(input logic a, output logic b);
  Child u_c (.a(a), .b(b));
endmodule
"""
        extracted, mod_names = swap_ooc_module.extract_transitive_sv([sv_text],
                                                                     "TopMod")
        self.assertEqual(mod_names, ["Child", "TopMod"])
        self.assertIn('(* keep_hierarchy = "yes" *)\nmodule Child', extracted)
        self.assertNotIn("module Stub", extracted)

    def test_extract_warns_on_duplicate_modules_and_toplevel_directives(self):
        sv1 = """\
`include "defs.svh"
`define DATA_WIDTH 32
typedef logic [31:0] custom_word_t;
interface simple_if; endinterface
`ifndef FILE_GUARD_SV
`define FILE_GUARD_SV
module Leaf(input logic a); endmodule
module TopMod(input logic a); Leaf u(.a(a)); endmodule
`endif
"""
        sv2 = "module Leaf(input logic a); endmodule\n"
        stderr_buf = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf):
            _, mod_names = swap_ooc_module.extract_transitive_sv([sv1, sv2],
                                                                 "TopMod")
        self.assertEqual(mod_names, ["TopMod", "Leaf"])
        warnings = stderr_buf.getvalue()
        self.assertIn("Duplicate module definition 'Leaf'", warnings)
        self.assertIn(
            "file-level `define, `include, interface, typedef", warnings
        )
        self.assertIn("--no-extract", warnings)

    def test_extract_preserves_embedded_circt_headers_and_file_imports(self):
        circt_sv = """\
// Generated by CIRCT
`ifndef RANDOMIZE
  `define RANDOMIZE
`endif

module SCore(input logic clock, output logic out);
  fpnew_fma u_fma (.clock(clock), .y(out));
  control_mvp u_ctrl (.clock(clock));
endmodule

module UnrelatedMod(input logic clock);
endmodule

// ----- 8< ----- FILE "./registers.svh" ----- 8< -----
`ifndef COMMON_CELLS_REGISTERS_SVH_
`define COMMON_CELLS_REGISTERS_SVH_
`define FFL(q, d, clk) always_ff @(posedge clk) q <= d;
`endif

// ----- 8< ----- FILE "./rvv_backend_define.svh" ----- 8< -----
`ifndef RVV_DEFINE_SVH
`define RVV_DEFINE_SVH
`define VLEN 128
`endif

// ----- 8< ----- FILE "./rvv_backend.svh" ----- 8< -----
`ifndef RVV_BACKEND_SVH
`define RVV_BACKEND_SVH
`ifndef RVV_DEFINE_SVH
`include "rvv_backend_define.svh"
`endif
typedef enum logic [2:0] { SEW8 = 0 } RVVSEW;
`endif
`ifndef SYNTHESIS // Added by ChiselEmitter Verification Wrapper

// ----- 8< ----- FILE "verification/assert/test_assert.svh" ----- 8< -----
`define SHOULD_NOT_APPEAR 1
`endif // Added by ChiselEmitter Verification Wrapper

// ----- 8< ----- FILE "./defs_div_sqrt_mvp.sv" ----- 8< -----
package defs_div_sqrt_mvp;
  localparam int C_RM = 3;
endpackage

// ----- 8< ----- FILE "./fpnew_fma.sv" ----- 8< -----
module fpnew_fma(input logic clock, output logic y);
  `FFL(y, 1'b1, clock)
endmodule

// ----- 8< ----- FILE "./control_mvp.sv" ----- 8< -----
import defs_div_sqrt_mvp::*;
module control_mvp(input logic clock);
endmodule

// ----- 8< ----- FILE "./unused_user.sv" ----- 8< -----
import unused_pkg::*;
`ifndef UNUSED_GUARD_SV
`define UNUSED_GUARD_SV
`ifndef RVV_BACKEND_SVH
`include "rvv_backend.svh"
`endif
module UnusedUser(input logic clock);
endmodule
`endif
"""
        stderr_buf = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf):
            extracted, mod_names = swap_ooc_module.extract_transitive_sv([
                circt_sv
            ], "SCore")
        self.assertEqual(stderr_buf.getvalue(), "")
        self.assertEqual(mod_names, ["SCore", "fpnew_fma", "control_mvp"])
        self.assertIn("`define FFL(q, d, clk)", extracted)
        self.assertIn(
            "typedef enum logic [2:0] { SEW8 = 0 } RVVSEW;", extracted
        )
        self.assertIn("package defs_div_sqrt_mvp;", extracted)
        self.assertIn("import defs_div_sqrt_mvp::*;", extracted)
        self.assertNotIn("SHOULD_NOT_APPEAR", extracted)
        self.assertNotIn("ChiselEmitter Verification Wrapper", extracted)
        self.assertNotIn("unused_pkg", extracted)
        self.assertNotIn("UnrelatedMod", extracted)
        # Headers and packages precede file-scope imports, which precede modules.
        self.assertLess(
            extracted.index("`define FFL"),
            extracted.index("package defs_div_sqrt_mvp;"),
        )
        self.assertLess(
            extracted.index("package defs_div_sqrt_mvp;"),
            extracted.index("import defs_div_sqrt_mvp::*;"),
        )
        self.assertLess(
            extracted.index("import defs_div_sqrt_mvp::*;"),
            extracted.index("module control_mvp"),
        )

    def test_dry_run_no_extract_presets_defines_cell_and_ddr_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            inc_dir = tmp_dir / "inc"
            mmi = tmp_dir / "memories.mmi"
            elf = tmp_dir / "calibration_ddr.elf"
            out_dcp = tmp_dir / "eco.dcp"
            out_bin = tmp_dir / "eco.bin"
            work_vec = tmp_dir / "work_vec"
            work_none = tmp_dir / "work_none"
            inc_dir.mkdir()
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)
            mmi.write_text("<MemInfo/>")
            elf.write_bytes(b"elf")

            rc = swap_ooc_module.main([
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--cell",
                "top/u_lsu",
                "--sv",
                str(sv),
                "--include-dir",
                str(inc_dir),
                "--preset",
                "vector",
                "--define",
                "FOO=1",
                "--define",
                "ZVE32F_ON=1",
                "--define",
                "FOO=1",
                "--no-extract",
                "--mmi",
                str(mmi),
                "--elf",
                str(elf),
                "--out-dcp",
                str(out_dcp),
                "--out-bin",
                str(out_bin),
                "--work-dir",
                str(work_vec),
                "--dry-run",
            ])
            self.assertEqual(rc, 0)
            self.assertFalse((work_vec / "LsuV3_extracted.sv").exists())
            cfg_text = (work_vec / "eco_swap_config.tcl").read_text()
            self.assertIn("set ::ECO_CELL {top/u_lsu}", cfg_text)
            self.assertIn(f"{{{sv.resolve()}}}", cfg_text)
            self.assertIn(f"{{{inc_dir.resolve()}}}", cfg_text)
            self.assertIn(f"set ::ECO_MMI {{{mmi.resolve()}}}", cfg_text)
            self.assertIn(f"set ::ECO_ELF {{{elf.resolve()}}}", cfg_text)
            self.assertIn(
                f"set ::ECO_OUT_DCP {{{out_dcp.resolve()}}}", cfg_text
            )
            self.assertIn(
                f"set ::ECO_OUT_BIN {{{out_bin.resolve()}}}", cfg_text
            )
            self.assertEqual(cfg_text.count("{FOO=1}"), 1)
            self.assertEqual(cfg_text.count("{ZVE32F_ON=1}"), 1)
            self.assertNotIn("ZVT_ON=1", cfg_text)

            rc_none = swap_ooc_module.main([
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--sv",
                str(sv),
                "--preset",
                "none",
                "--out-dcp",
                str(out_dcp),
                "--work-dir",
                str(work_none),
                "--dry-run",
            ])
            self.assertEqual(rc_none, 0)
            cfg_none = (work_none / "eco_swap_config.tcl").read_text()
            self.assertIn("set ::ECO_DEFINES [list ]", cfg_none)

    def test_main_resolves_relative_paths_against_build_working_directory(
        self
    ):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "postroute.dcp").write_bytes(b"dummy")
            (tmp_dir / "subsystem.sv").write_text(SAMPLE_CHISEL_SV)

            with mock.patch.dict(os.environ,
                                 {"BUILD_WORKING_DIRECTORY": str(tmp_dir)}):
                rc = swap_ooc_module.main([
                    "--checkpoint",
                    "postroute.dcp",
                    "--module",
                    "LsuV3",
                    "--sv",
                    "subsystem.sv",
                    "--out-bin",
                    "eco.bin",
                    "--work-dir",
                    "work",
                    "--dry-run",
                ])
            self.assertEqual(rc, 0)
            cfg_text = (tmp_dir / "work" / "eco_swap_config.tcl").read_text()
            self.assertIn(
                f"set ::ECO_CHECKPOINT {{{(tmp_dir / 'postroute.dcp').resolve()}}}",
                cfg_text,
            )
            self.assertIn(
                f"set ::ECO_OUT_BIN {{{(tmp_dir / 'eco.bin').resolve()}}}",
                cfg_text,
            )

    def test_dry_run_without_work_dir_reports_temp_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            out_bin = tmp_dir / "eco.bin"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)

            stdout_buf = io.StringIO()
            with mock.patch("sys.stdout", stdout_buf):
                rc = swap_ooc_module.main([
                    "--checkpoint",
                    str(dcp),
                    "--module",
                    "LsuV3",
                    "--sv",
                    str(sv),
                    "--out-bin",
                    str(out_bin),
                    "--dry-run",
                ])
            self.assertEqual(rc, 0)
            output = stdout_buf.getvalue()
            self.assertIn("cleaned up", output)
            self.assertIn("--work-dir", output)
            self.assertNotIn("Config written to:", output)

    def test_vivado_execution_invokes_subprocess_and_propagates_returncode(
        self
    ):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            out_bin = tmp_dir / "eco.bin"
            work_dir = tmp_dir / "work"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)

            argv = [
                "--checkpoint",
                str(dcp),
                "--module",
                "LsuV3",
                "--sv",
                str(sv),
                "--out-bin",
                str(out_bin),
                "--work-dir",
                str(work_dir),
                "--vivado-bin",
                "vivado",
            ]
            expected_driver = (
                Path(swap_ooc_module.__file__).resolve().parent /
                "swap_ooc_module.tcl"
            )
            expected_cmd = [
                "vivado",
                "-mode",
                "batch",
                "-nojournal",
                "-nolog",
                "-notrace",
                "-source",
                str(expected_driver),
                "-tclargs",
                str(work_dir / "eco_swap_config.tcl"),
            ]

            with mock.patch(
                    "shutil.which",
                    return_value="/opt/vivado/bin/vivado") as mock_which:
                with mock.patch(
                        "subprocess.run",
                        return_value=subprocess.CompletedProcess(expected_cmd,
                                                                 returncode=0),
                ) as mock_run:
                    rc = swap_ooc_module.main(argv)

            self.assertEqual(rc, 0)
            mock_which.assert_called_once_with("vivado")
            mock_run.assert_called_once_with(
                expected_cmd, cwd=work_dir, check=False
            )

            with mock.patch("shutil.which",
                            return_value="/opt/vivado/bin/vivado"):
                with mock.patch(
                        "subprocess.run",
                        return_value=subprocess.CompletedProcess(
                            expected_cmd, returncode=42),
                ):
                    rc_fail = swap_ooc_module.main(argv)
            self.assertEqual(rc_fail, 42)

    def test_vivado_execution_fails_when_vivado_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dcp = tmp_dir / "postroute.dcp"
            sv = tmp_dir / "subsystem.sv"
            out_bin = tmp_dir / "eco.bin"
            dcp.write_bytes(b"dummy")
            sv.write_text(SAMPLE_CHISEL_SV)

            stderr_buf = io.StringIO()
            with mock.patch("shutil.which", return_value=None):
                with mock.patch("subprocess.run") as mock_run:
                    with mock.patch("sys.stderr", stderr_buf):
                        rc = swap_ooc_module.main([
                            "--checkpoint",
                            str(dcp),
                            "--module",
                            "LsuV3",
                            "--sv",
                            str(sv),
                            "--out-bin",
                            str(out_bin),
                            "--vivado-bin",
                            "missing_vivado_binary",
                        ])
            self.assertEqual(rc, 1)
            self.assertIn("Vivado executable not found", stderr_buf.getvalue())
            mock_run.assert_not_called()

    def test_tcl_driver_auto_detects_managed_ddr4_bd(self):
        tcl_path = (
            Path(swap_ooc_module.__file__).resolve().parent /
            "swap_ooc_module.tcl"
        )
        tcl_text = tcl_path.read_text()
        self.assertIn("is_managed_ddr4_bd", tcl_text)
        self.assertIn("*u_ddr4_subsys*/*microblaze_I*", tcl_text)


if __name__ == "__main__":
    unittest.main()
