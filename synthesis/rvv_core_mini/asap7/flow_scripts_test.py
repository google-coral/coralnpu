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
"""Unit tests for ASAP7 OpenROAD flow and parallel synthesis scripts."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from synthesis.rvv_core_mini.asap7 import run_full_flow
from synthesis.rvv_core_mini.asap7 import run_parallel_synth

_FAKE_MAKE_VARS = {
    "SYNTH_LIB_FILES": "/pdk/asap7.lib",
    "SYNTH_DFF_LIB_FILE": "/pdk/asap7_dff.lib",
    "ABC_DRIVER_CELL": "BUFx2",
    "ABC_LOAD_IN_FF": "5.0",
    "ABC_AREA": "1",
    "TIEHI_CELL_AND_PORT": "TIEHI H",
    "TIELO_CELL_AND_PORT": "TIELO L",
    "MIN_BUF_CELL_AND_PORTS": "BUFx2 A Y",
    "ADDER_MAP_FILE": "/pdk/adder.v",
    "LATCH_MAP_FILE": "/pdk/latch.v",
    "CLKGATE_MAP_FILE": "/pdk/clkgate.v",
    "DONT_USE_CELLS": "BAD_CELL",
    "SYNTH_ARGS": "-flatten -noshare",
    "SYNTH_MEMORY_MAX_BITS": "65536",
}


class FlowScriptsTest(unittest.TestCase):
    """Tests checkpoint logic, atomic staging, CLI defaults, and env contracts."""

    def test_stage_final_checkpoints_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp)
            for fname in (
                    "2_4_floorplan_pdn.odb",
                    "3_5_place_dp.odb",
                    "4_1_cts.odb",
            ):
                (res / fname).touch()
            self.assertEqual(
                run_full_flow.detect_latest_checkpoint_stage(res).number, 1
            )
            for num in (3, 4, 5):
                self.assertFalse(
                    run_full_flow.check_required_checkpoint(
                        run_full_flow.STAGE_BY_NUM[num], res, dry_run=False
                    )
                )
            for odb, expected_stage in (
                ("1_synth.odb", 2),
                ("2_floorplan.odb", 3),
                ("3_place.odb", 4),
                ("4_cts.odb", 5),
                ("5_1_grt.odb", 6),
                ("5_2_route.odb", 7),
            ):
                (res / odb).touch()
                self.assertEqual(
                    run_full_flow.detect_latest_checkpoint_stage(res).number,
                    expected_stage,
                )
                self.assertTrue(
                    run_full_flow.check_required_checkpoint(
                        run_full_flow.STAGE_BY_NUM[expected_stage],
                        res,
                        dry_run=False,
                    )
                )

    def test_atomic_copy_replaces_and_cleans_temp_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "src.v", root / "dst.v"
            src.write_text("new", encoding="utf-8")
            dst.write_text("old", encoding="utf-8")
            run_parallel_synth._atomic_copy(src, dst)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new")
            dst_dir = root / "dst_dir"
            dst_dir.mkdir()
            with self.assertRaises(OSError):
                run_parallel_synth._atomic_copy(src, dst_dir)
            self.assertTrue(dst_dir.is_dir())
            self.assertEqual(list(root.glob(".*.tmp.*")), [])

    def test_parse_args_env_defaults(self) -> None:
        with mock.patch.dict(
                os.environ,
            {
                "WORK_HOME": "/env/work",
                "FLOW_VARIANT": "fast",
                "VARIANT": "fallback",
                "MAX_PARALLEL_JOBS": "8",
            },
                clear=True,
        ):
            args = run_parallel_synth.parse_args([], Path("/default/work"))
            self.assertEqual(args.work_home, "/env/work")
            self.assertEqual(args.variant, "fast")
            self.assertEqual(args.jobs, 8)
            args_cli = run_parallel_synth.parse_args([
                "-j", "4", "/cli/work", "custom"
            ], Path("/default/work"))
            self.assertEqual(
                (args_cli.work_home, args_cli.variant, args_cli.jobs),
                ("/cli/work", "custom", 4),
            )
        with mock.patch.dict(os.environ, {"VARIANT": "legacy"}, clear=True):
            args = run_parallel_synth.parse_args([], Path("/default/work"))
            self.assertEqual(args.variant, "legacy")

    def test_query_make_vars_raises_on_nonexistent_flow_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_flow = Path(tmp) / "no_such_flow_dir"
            with self.assertRaises(RuntimeError) as ctx:
                run_parallel_synth.query_make_vars(
                    missing_flow,
                    Path(tmp) / "config.mk", ("CLK_PERIOD_PS", )
                )
            self.assertIn(str(missing_flow), str(ctx.exception))

    def test_build_flow_config_env_precedence(self) -> None:
        fake_make = {
            **_FAKE_MAKE_VARS,
            "CLK_PERIOD_PS": "4500",
            "VERILOG_FILES": "",
            "SYNTH_WRAPPED_OPERATORS": "0",
        }
        args = run_full_flow.build_arg_parser().parse_args(["--dry-run"])
        caller_env = {
            "LIB_FILES": "/custom/fast.lib",
            "DFF_LIB_FILE": "/custom/fast_dff.lib",
            "CLK_PERIOD_PS": "",
        }
        with mock.patch.dict(os.environ, caller_env,
                             clear=True), (mock.patch.object(
                                 run_full_flow, "query_make_vars",
                                 return_value=fake_make)):
            cfg = run_full_flow.build_flow_config(
                Path("/script"), Path("/orfs"), args
            )
            self.assertEqual(cfg.clk_period_ps, 4500)
            self.assertFalse(cfg.explicit_clock_period)
            self.assertNotIn("LIB_FILES", cfg.synth_env)
            self.assertNotIn("DFF_LIB_FILE", cfg.synth_env)
            self.assertNotIn("SYNTH_WRAPPED_OPERATORS", cfg.synth_env)
            self.assertNotIn("SYNTH_WRAPPED_OPERATORS", os.environ)
            self.assertNotIn("VERILOG_FILES", os.environ)

    def test_build_synth_config_standalone_fallback_and_overrides(
        self
    ) -> None:
        with mock.patch.dict(os.environ, {"OPENROAD_FLOW_HOME": "/opt/orfs"},
                             clear=True), mock.patch.object(
                                 run_parallel_synth, "query_make_vars",
                                 return_value=_FAKE_MAKE_VARS) as mock_query:
            cfg = run_parallel_synth.build_synth_config(
                Path("/work"), "base", max_jobs=4
            )
            mock_query.assert_called_once()
            self.assertEqual(cfg.base_env["FLOW_HOME"], "/opt/orfs/flow")
            self.assertEqual(cfg.base_env["LIB_FILES"], "/pdk/asap7.lib")
            self.assertEqual(
                cfg.base_env["DFF_LIB_FILE"], "/pdk/asap7_dff.lib"
            )
            self.assertEqual(cfg.base_env["SYNTH_WRAPPED_OPERATORS"], "1")
            self.assertEqual(cfg.base_env["SYNTH_ARGS"], "-flatten -noshare")
            self.assertEqual(cfg.base_env["SYNTH_MEMORY_MAX_BITS"], "65536")

        override_env = {
            "SYNTH_WRAPPED_OPERATORS": "0",
            "SWAP_ARITH_OPERATORS": "0",
            "SYNTH_ARGS": "-custom",
            "SYNTH_MEMORY_MAX_BITS": "16384",
        }
        with mock.patch.dict(os.environ, override_env,
                             clear=True), (mock.patch.object(
                                 run_parallel_synth,
                                 "query_make_vars",
                                 return_value=_FAKE_MAKE_VARS,
                             )):
            cfg = run_parallel_synth.build_synth_config(
                Path("/work"), "base", max_jobs=4
            )
            self.assertEqual(cfg.base_env["SYNTH_WRAPPED_OPERATORS"], "0")
            self.assertEqual(cfg.base_env["SWAP_ARITH_OPERATORS"], "0")
            self.assertEqual(cfg.base_env["SYNTH_ARGS"], "-custom")
            self.assertEqual(cfg.base_env["SYNTH_MEMORY_MAX_BITS"], "16384")

    def test_record_build_metadata_writes_digest_and_respects_dry_run(
        self
    ) -> None:
        digest = "openroad/orfs@sha256:abcdef123456"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_kwargs = dict(
                script_dir=root,
                orfs_root=root,
                flow_home=root,
                scripts_dir=root,
                platform_dir=root,
                work_home=root,
                variant="base",
                platform="asap7",
                design="RvvCoreMiniAxi",
                results_dir=root / "res",
                log_dir=root,
                reports_dir=root,
                objects_dir=root,
                design_config=root / "config.mk",
                sdc_file=root / "c.sdc",
                verilog_files="",
                clk_period_ps=5000,
                explicit_clock_period=False,
                num_cores="1",
                routing_cores="1",
                yosys_exe="nonexistent_yosys_for_test",
                synth_only=False,
                dry_run=True,
                synth_env={},
            )
            with mock.patch.dict(os.environ, {"ORFS_IMAGE_DIGEST": digest},
                                 clear=True):
                meta = run_full_flow.record_build_metadata(
                    run_full_flow.FlowConfig(**cfg_kwargs)
                )
                self.assertEqual(meta["orfs_image_digest"], digest)
                self.assertFalse((root / "res" / "build_metadata.txt").exists()
                                 )

                cfg_kwargs["dry_run"] = False
                run_full_flow.record_build_metadata(
                    run_full_flow.FlowConfig(**cfg_kwargs)
                )
                content = (root / "res" /
                           "build_metadata.txt").read_text(encoding="utf-8")
                self.assertIn(f"orfs_image_digest={digest}\n", content)
                self.assertIn("clk_period_ps=5000\n", content)


if __name__ == "__main__":
    unittest.main()
