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
"""Unit tests for cocotb_wrapper and VCS model wrapper isolation."""

from __future__ import annotations

import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from bazel_tools.tools.python.runfiles import runfiles
import rules.cocotb_wrapper as cw


class CocotbWrapperTest(unittest.TestCase):

    def test_manifest_based_external_repo_vpi_and_sitecustomize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            libs_dir = root / "real_cocotb" / "libs"
            libs_dir.mkdir(parents=True)
            vcs_so = libs_dir / "libcocotbvpi_vcs.so"
            gpi_so = libs_dir / "libgpi.so"
            vcs_so.write_bytes(b"\x7fELF")
            gpi_so.write_bytes(b"\x7fELF")

            site_file = root / "real_fix" / "sitecustomize.py"
            site_file.parent.mkdir(parents=True)
            site_file.write_text("# fix\n", encoding="utf-8")

            simv_file = root / "real_netlist" / "simv"
            simv_file.parent.mkdir(parents=True)
            simv_file.write_bytes(b"#!/bin/sh\n")

            # Simulate a ManifestBased runfiles file from an external
            # local_repository where directories are absent from MANIFEST and
            # _repo_mapping has no root-module entry for coralnpu_pip_deps_cocotb.
            manifest = root / "MANIFEST"
            manifest.write_text(
                "\n".join([
                    (
                        "+coralnpu_deps_ext+coralnpu_pip_deps_cocotb/"
                        f"cocotb/libs/libcocotbvpi_vcs.so {vcs_so}"
                    ),
                    (
                        "_main/third_party/python_runfiles_fix/"
                        f"sitecustomize.py {site_file}"
                    ),
                    (
                        "+local_repository+netlist_test/"
                        f"netlist_build/simv {simv_file}"
                    ),
                ]) + "\n",
                encoding="utf-8",
            )
            r = runfiles.CreateManifestBased(str(manifest))
            ext_ws = "+local_repository+netlist_test"

            resolved_libs = cw.resolve_cocotb_libs_dir(
                r, ext_ws, "vcs", include_imported_packages=False
            )
            self.assertEqual(resolved_libs, str(libs_dir))

            build_dir = root / "sim_build"
            cw._symlink_shared_libs(resolved_libs, str(build_dir))
            self.assertTrue((build_dir / "libcocotbvpi_vcs.so").is_symlink())
            self.assertTrue((build_dir / "libgpi.so").is_symlink())

            resolved_fix = cw.resolve_sitecustomize_dir(r, ext_ws)
            self.assertEqual(resolved_fix, str(site_file.parent))

            resolved_model = cw.resolve_model_path(
                r, "../+local_repository+netlist_test/netlist_build/simv",
                ext_ws
            )
            self.assertEqual(resolved_model, str(simv_file))

    def test_directory_based_skips_nonexistent_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rf_root = Path(tmp) / "test.runfiles"
            libs_dir = (
                rf_root / "+coralnpu_deps_ext+coralnpu_pip_deps_cocotb" /
                "cocotb" / "libs"
            )
            libs_dir.mkdir(parents=True)
            (libs_dir / "libcocotbvpi_vcs.so").write_bytes(b"\x7fELF")

            site_dir = rf_root / "_main" / "third_party" / "python_runfiles_fix"
            site_dir.mkdir(parents=True)
            (site_dir / "sitecustomize.py").write_text(
                "# fix\n", encoding="utf-8"
            )

            model_file = rf_root / "_main" / "tests" / "simv"
            model_file.parent.mkdir(parents=True)
            model_file.write_bytes(b"#!/bin/sh\n")

            # DirectoryBased.Rlocation returns non-existent paths rather than
            # None; helpers must verify existence before accepting a candidate.
            r = runfiles.CreateDirectoryBased(str(rf_root))
            ext_ws = "+local_repository+netlist_test"

            self.assertEqual(
                cw.resolve_cocotb_libs_dir(
                    r, ext_ws, "vcs", include_imported_packages=False
                ),
                str(libs_dir),
            )
            self.assertEqual(
                cw.resolve_sitecustomize_dir(r, ext_ws), str(site_dir)
            )
            self.assertEqual(
                cw.resolve_model_path(r, "tests/simv", ext_ws),
                str(model_file)
            )

    def test_execroot_model_path_resolution_without_runfiles_entry(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            execroot = Path(tmp).resolve()
            manifest = execroot / "MANIFEST"
            manifest.write_text("", encoding="utf-8")
            rf_dir = execroot / "runner.runfiles"
            rf_dir.mkdir()

            manifest_rf = runfiles.CreateManifestBased(str(manifest))
            dir_rf = runfiles.CreateDirectoryBased(str(rf_dir))

            cases = [
                (
                    "coralnpu_hw",
                    "bazel-out/k8-fastbuild/bin/tests/cocotb/vme_test/"
                    "model_vcs_build/simv",
                ),
                (
                    "+local_repository+netlist_test",
                    "bazel-out/k8-fastbuild/bin/external/"
                    "+local_repository+netlist_test/model_vcs_build/simv",
                ),
            ]

            for _, rel_simv in cases:
                simv_path = execroot / rel_simv
                simv_path.parent.mkdir(parents=True, exist_ok=True)
                simv_path.write_text("#!/bin/sh\n", encoding="utf-8")
                daidir = simv_path.parent / "simv.daidir"
                daidir.mkdir()
                (daidir / "info").write_text("ok", encoding="utf-8")
                vdb = simv_path.parent / "simv.vdb"
                vdb.mkdir()
                (vdb / "snps_info").write_text("cov", encoding="utf-8")

            old_cwd = os.getcwd()
            try:
                os.chdir(execroot)
                for main_ws, rel_simv in cases:
                    expected = str((execroot / rel_simv).resolve())
                    for r in (manifest_rf, dir_rf, None):
                        resolved = cw.resolve_model_path(r, rel_simv, main_ws)
                        self.assertEqual(resolved, expected)
                        self.assertTrue(os.path.isdir(resolved + ".daidir"))
                        self.assertTrue(os.path.isdir(resolved + ".vdb"))

                # Verify end-to-end staging in cocotb_wrapper when an
                # execroot-relative external-repo model path is passed without
                # being present in runfiles.
                ext_ws, ext_rel_simv = cases[1]
                staged = {}

                class _StagingInspectRunner:

                    def test(self, **kwargs):
                        bdir = Path(kwargs["build_dir"])
                        staged["simv_is_symlink"] = (bdir /
                                                     "simv").is_symlink()
                        staged["simv_target"] = os.readlink(bdir / "simv")
                        staged["daidir_info"] = (
                            bdir / "simv.daidir" / "info"
                        ).read_text(encoding="utf-8")
                        staged["vdb_info"] = (bdir / "simv.vdb" /
                                              "snps_info").read_text(
                                                  encoding="utf-8"
                                              )
                        return str(execroot / "results.xml")

                argv = [
                    "cocotb_wrapper.py",
                    "--sim",
                    "vcs",
                    "--model",
                    ext_rel_simv,
                    "--main_workspace",
                    ext_ws,
                    "--hdl_toplevel",
                    "VmeCoreMiniAxi",
                    "--hdl_toplevel_lang",
                    "verilog",
                ]
                with (
                        mock.patch.dict(
                            os.environ,
                            {"CORALFLOW_RTL_COVERAGE": "off"},
                            clear=False,
                        ),
                        mock.patch.object(sys, "argv", argv),
                        mock.patch(
                            "cocotb_tools.runner.get_runner",
                            return_value=_StagingInspectRunner(),
                        ),
                        mock.patch(
                            "cocotb_tools.check_results.get_results",
                            return_value=(1, 0),
                        ),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        runpy.run_path(cw.__file__, run_name="__main__")
                    self.assertEqual(cm.exception.code, 0)

                self.assertTrue(staged["simv_is_symlink"])
                self.assertEqual(
                    staged["simv_target"],
                    str((execroot / ext_rel_simv).resolve()),
                )
                self.assertEqual(staged["daidir_info"], "ok")
                self.assertEqual(staged["vdb_info"], "cov")
            finally:
                os.chdir(old_cwd)

    def test_vcs_model_wrapper_concurrent_invocations_isolated(self) -> None:
        r = runfiles.Create()
        tpl_path = None
        for cand in (
                "_main/rules/vcs_model_wrapper.sh.template",
                "coralnpu_hw/rules/vcs_model_wrapper.sh.template",
                "rules/vcs_model_wrapper.sh.template",
        ):
            resolved = r.Rlocation(cand, source_repo="") if r else None
            if resolved and os.path.isfile(resolved):
                tpl_path = resolved
                break
        self.assertIsNotNone(tpl_path)
        tpl_text = Path(tpl_path).read_text(encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            execroot = Path(tmp)
            vcs_libs = execroot / "vcs_libs"
            vcs_libs.mkdir()
            (vcs_libs / "libcocotbvpi_vcs.so").write_bytes(b"\x7fELF")

            fake_bin = execroot / "fake_bin"
            fake_bin.mkdir()
            fake_vcs = fake_bin / "vcs"
            fake_vcs.write_text(
                "#!/bin/bash\n"
                "set -e\n"
                "mkdir -p csrc simv.daidir simv.vdb\n"
                "echo \"$$:$PWD\" > csrc/owner.txt\n"
                "sleep 0.4\n"
                "test -f csrc/owner.txt\n"
                "test \"$(cat csrc/owner.txt)\" = \"$$:$PWD\"\n"
                "echo '#!/bin/sh' > simv\n"
                "chmod +x simv\n"
                "echo ok > simv.daidir/info\n"
                "echo ok > simv.vdb/info\n",
                encoding="utf-8",
            )
            fake_vcs.chmod(fake_vcs.stat().st_mode | stat.S_IXUSR)

            scripts = []
            for idx in ("a", "b"):
                out_dir = execroot / f"out_{idx}"
                out_dir.mkdir()
                rendered = tpl_text
                for k, v in {
                        "%{OUTDIR_NAME}%": "core_mini_axi_vcs_model_vcs_build",
                        "%{VCS_OPTS}%": "",
                        "%{LOAD_ARG}%": "",
                        "%{BUILD_ARGS}%": "",
                        "%{INCLUDES}%": "",
                        "%{DEFINES}%": "",
                        "%{PARAMETERS}%": "",
                        "%{HDL_TOPLEVEL}%": "CoreMiniAxi",
                        "%{SOURCES}%": "",
                        "%{OUTPUT_SIMV}%": f"out_{idx}/simv",
                        "%{OUTPUT_DAIDIR}%": f"out_{idx}/simv.daidir",
                        "%{OUTPUT_VDB}%": f"out_{idx}/simv.vdb",
                        "%{VCS_LIB_DIR}%": "vcs_libs",
                }.items():
                    rendered = rendered.replace(k, v)
                sh_path = execroot / f"compile_{idx}.sh"
                sh_path.write_text(rendered, encoding="utf-8")
                scripts.append(sh_path)

            env = dict(os.environ)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            p1 = subprocess.Popen(
                ["bash", str(scripts[0])],
                cwd=str(execroot),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(0.12)
            p2 = subprocess.Popen(
                ["bash", str(scripts[1])],
                cwd=str(execroot),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            out1, err1 = p1.communicate(timeout=15)
            out2, err2 = p2.communicate(timeout=15)
            self.assertEqual(p1.returncode, 0, f"p1 failed: {out1}\n{err1}")
            self.assertEqual(p2.returncode, 0, f"p2 failed: {out2}\n{err2}")
            self.assertTrue((execroot / "out_a" / "simv").is_file())
            self.assertTrue((execroot / "out_b" / "simv").is_file())
            leftovers = list(execroot.glob("*_tmp*"))
            self.assertEqual(leftovers, [])

    def test_cocotb_wrapper_skips_empty_legacy_vdb_when_coverage_off(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_dir = root / "model_build"
            model_dir.mkdir()
            simv = model_dir / "simv"
            simv.write_text("#!/bin/sh\n", encoding="utf-8")
            (model_dir / "simv.daidir").mkdir()
            (model_dir / "simv.daidir" / "info").write_text(
                "ok", encoding="utf-8"
            )
            vdb_src = model_dir / "simv.vdb"
            vdb_src.mkdir()

            class _FakeRunner:

                def test(self, **_kwargs):
                    return str(root / "results.xml")

            for populate, should_exist in ((False, False), (True, True)):
                if populate:
                    (vdb_src / "snps_info").write_text("cov", encoding="utf-8")
                out_dir = root / f"undeclared_{populate}"
                out_dir.mkdir()
                work_cwd = root / f"cwd_{populate}"
                work_cwd.mkdir()

                env_updates = {
                    "CORALFLOW_RTL_COVERAGE": "off",
                    "TEST_UNDECLARED_OUTPUTS_DIR": str(out_dir),
                }
                argv = [
                    "cocotb_wrapper.py",
                    "--sim",
                    "vcs",
                    "--model",
                    str(simv),
                    "--hdl_toplevel",
                    "CoreMiniAxi",
                    "--hdl_toplevel_lang",
                    "verilog",
                ]
                old_cwd = os.getcwd()
                try:
                    os.chdir(work_cwd)
                    with (
                            mock.patch.dict(os.environ, env_updates,
                                            clear=False),
                            mock.patch.object(sys, "argv", argv),
                            mock.patch(
                                "cocotb_tools.runner.get_runner",
                                return_value=_FakeRunner(),
                            ),
                            mock.patch(
                                "cocotb_tools.check_results.get_results",
                                return_value=(1, 0),
                            ),
                    ):
                        with self.assertRaises(SystemExit) as cm:
                            runpy.run_path(cw.__file__, run_name="__main__")
                        self.assertEqual(cm.exception.code, 0)
                finally:
                    os.chdir(old_cwd)
                self.assertEqual((out_dir / "simv.vdb").exists(), should_exist)

    def test_copy_writable_tree_readonly_dst_exec_bit_and_symlinks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            (src / "sub").mkdir(parents=True)
            exe_file = src / "sub" / "helper.sh"
            exe_file.write_text("#!/bin/sh\n", encoding="utf-8")
            exe_file.chmod(0o555)
            data_file = src / "sub" / "info"
            data_file.write_text("new", encoding="utf-8")
            data_file.chmod(0o444)
            os.symlink("/nonexistent/dangling", src / "dangling")

            (dst / "sub").mkdir(parents=True)
            old_info = dst / "sub" / "info"
            old_info.write_text("old", encoding="utf-8")
            old_info.chmod(0o444)
            (dst / "sub").chmod(0o555)
            dst.chmod(0o555)

            try:
                cw._copy_writable_tree(str(src), str(dst))
                self.assertEqual((dst / "sub" /
                                  "info").read_text(encoding="utf-8"), "new")
                self.assertTrue(
                    bool((dst / "sub" / "helper.sh").stat().st_mode
                         & stat.S_IXUSR)
                )
                self.assertTrue(
                    bool((dst / "sub" / "helper.sh").stat().st_mode
                         & stat.S_IWUSR)
                )
                self.assertTrue((dst / "dangling").is_symlink())
            finally:
                for p in (dst, dst / "sub", dst / "sub" / "info",
                          dst / "sub" / "helper.sh"):
                    if p.exists() and not p.is_symlink():
                        p.chmod(0o755 if p.is_dir() else 0o644)

    def test_vcs_coverage_copies_vdb_once_and_fails_fast_if_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_dir = root / "model_build"
            model_dir.mkdir()
            simv = model_dir / "simv"
            simv.write_text("#!/bin/sh\n", encoding="utf-8")
            (model_dir / "simv.daidir").mkdir()
            (model_dir / "simv.daidir" / "info").write_text(
                "ok", encoding="utf-8"
            )

            class _FakeRunner:

                def __init__(self):
                    self.called = False
                    self.last_kwargs = None

                def test(self, **kwargs):
                    self.called = True
                    self.last_kwargs = kwargs
                    return str(root / "results.xml")

            argv = [
                "cocotb_wrapper.py",
                "--sim",
                "vcs",
                "--model",
                str(simv),
                "--hdl_toplevel",
                "CoreMiniAxi",
                "--hdl_toplevel_lang",
                "verilog",
            ]

            # 1. Missing compile-time simv.vdb must fail fast without running.
            out_missing = root / "undeclared_missing"
            out_missing.mkdir()
            cwd_missing = root / "cwd_missing"
            cwd_missing.mkdir()
            runner_missing = _FakeRunner()
            old_cwd = os.getcwd()
            try:
                os.chdir(cwd_missing)
                with (
                        mock.patch.dict(
                            os.environ,
                            {
                                "CORALFLOW_RTL_COVERAGE": "line",
                                "TEST_UNDECLARED_OUTPUTS_DIR":
                                str(out_missing),
                            },
                            clear=False,
                        ),
                        mock.patch.object(sys, "argv", argv),
                        mock.patch(
                            "cocotb_tools.runner.get_runner",
                            return_value=runner_missing,
                        ),
                        mock.patch(
                            "cocotb_tools.check_results.get_results",
                            return_value=(1, 0),
                        ),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        runpy.run_path(cw.__file__, run_name="__main__")
                    self.assertNotEqual(cm.exception.code, 0)
            finally:
                os.chdir(old_cwd)
            self.assertFalse(runner_missing.called)

            # 2. Valid compile-time simv.vdb is copied only to cov.vdb, not
            # redundantly into build_dir/simv.vdb.
            vdb_src = model_dir / "simv.vdb"
            (vdb_src / "snps").mkdir(parents=True)
            (vdb_src / "snps" / "shape.db").write_text("s", encoding="utf-8")
            out_ok = root / "undeclared_ok"
            out_ok.mkdir()
            cwd_ok = root / "cwd_ok"
            cwd_ok.mkdir()
            runner_ok = _FakeRunner()
            vdb_exists_in_build_dir = []

            class _InspectingRunner(_FakeRunner):

                def test(self, **kwargs):
                    vdb_exists_in_build_dir.append(
                        os.path.exists(
                            os.path.join(kwargs["build_dir"], "simv.vdb")
                        )
                    )
                    return super().test(**kwargs)

            runner_ok = _InspectingRunner()
            try:
                os.chdir(cwd_ok)
                with (
                        mock.patch.dict(
                            os.environ,
                            {
                                "CORALFLOW_RTL_COVERAGE": "line",
                                "TEST_UNDECLARED_OUTPUTS_DIR": str(out_ok),
                            },
                            clear=False,
                        ),
                        mock.patch.object(sys, "argv", argv),
                        mock.patch(
                            "cocotb_tools.runner.get_runner",
                            return_value=runner_ok,
                        ),
                        mock.patch(
                            "cocotb_tools.check_results.get_results",
                            return_value=(1, 0),
                        ),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        runpy.run_path(cw.__file__, run_name="__main__")
                    self.assertEqual(cm.exception.code, 0)
            finally:
                os.chdir(old_cwd)
            self.assertTrue(runner_ok.called)
            self.assertEqual(vdb_exists_in_build_dir, [False])
            self.assertTrue((out_ok / "cov.vdb" / "snps" / "shape.db").exists()
                            )


if __name__ == "__main__":
    unittest.main()
