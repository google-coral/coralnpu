# Copyright 2023 Antmicro
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import argparse
import cocotb_tools
import json
import os
import re
import shutil
import stat
from bazel_tools.tools.python.runfiles import runfiles
import sys
import tempfile
from cocotb_tools.runner import get_runner
from cocotb_tools.check_results import get_results


def _vcs_cm_arg(cov_mode):
    # Keep in sync with vcs_coverage_cm_arg in rules/coverage.bzl and
    # _vcs_cm_arg in coralnpu_test_utils/sim_backends/uvm_test_fixture.py.
    if cov_mode == "line":
        return "line"
    if cov_mode == "toggle":
        return "tgl"
    if cov_mode == "all":
        return "line+cond+tgl+fsm+branch+assert"
    return ""


def _prod_toplevel_for(hdl_toplevel):
    if not hdl_toplevel:
        return ""
    if hdl_toplevel.startswith("VmeCoreMini"):
        return "VmeCoreMiniAxi"
    if hdl_toplevel.startswith("RvvCoreMini"):
        return "RvvCoreMiniAxi"
    if hdl_toplevel.startswith("CoreMini"):
        return "CoreMiniAxi"
    return hdl_toplevel


def _make_tree_writable(root_dir):
    if not os.path.exists(root_dir) or os.path.islink(root_dir):
        return
    st = os.lstat(root_dir)
    if stat.S_ISDIR(st.st_mode):
        os.chmod(root_dir, st.st_mode | stat.S_IRWXU)
    else:
        os.chmod(root_dir, st.st_mode | stat.S_IWUSR)
        return
    for root, dirs, files in os.walk(root_dir):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                os.chmod(p, os.lstat(p).st_mode | stat.S_IRWXU)
        for f in files:
            p = os.path.join(root, f)
            if not os.path.islink(p):
                os.chmod(p, os.lstat(p).st_mode | stat.S_IWUSR)


def _copy_writable_tree(src_dir, dst_dir):
    if os.path.exists(dst_dir):
        _make_tree_writable(dst_dir)
    shutil.copytree(src_dir, dst_dir, symlinks=True, dirs_exist_ok=True)
    _make_tree_writable(dst_dir)


def _is_valid_static_vdb(path):
    snps_dir = os.path.join(path, "snps")
    if not os.path.isdir(snps_dir):
        return False
    with os.scandir(snps_dir) as it:
        return any(it)


def _rlocation_existing(r, relpath, check_fn):
    if not r or not relpath:
        return None
    for src_repo in ("", None):
        try:
            resolved = (
                r.Rlocation(relpath) if src_repo is None else
                r.Rlocation(relpath, source_repo=src_repo)
            )
        except ValueError:
            resolved = None
        if resolved and check_fn(resolved):
            return resolved
    return None


def resolve_model_path(r, model_arg, main_ws):
    if not model_arg:
        return None
    if model_arg.startswith("../"):
        candidates = [model_arg[3:]]
    else:
        candidates = [
            f"{main_ws}/{model_arg}",
            f"_main/{model_arg}",
            f"coralnpu_hw/{model_arg}",
            model_arg,
        ]
    for cand in candidates:
        resolved = _rlocation_existing(r, cand, os.path.exists)
        if resolved:
            return resolved
    if os.path.exists(model_arg):
        return os.path.abspath(model_arg)
    return None


def resolve_cocotb_libs_dir(r, main_ws, sim, include_imported_packages=True):
    vpi_lib_name = (
        "libcocotbvpi_vcs.so" if sim == "vcs" else "libcocotbvpi_verilator.so"
    )
    candidate_dirs = []

    if include_imported_packages:
        try:
            import cocotb
            cocotb_file = getattr(cocotb, "__file__", None)
            if cocotb_file:
                for base in (
                        os.path.dirname(os.path.abspath(cocotb_file)),
                        os.path.dirname(os.path.realpath(cocotb_file)),
                ):
                    candidate_dirs.append(os.path.join(base, "libs"))
        except ImportError:
            pass

        tools_file = getattr(cocotb_tools, "__file__", None)
        if tools_file:
            for site_pkgs in (
                    os.path.dirname(os.path.dirname(os.path.abspath(tools_file)
                                                    )),
                    os.path.dirname(os.path.dirname(
                        os.path.realpath(tools_file))),
            ):
                candidate_dirs.append(
                    os.path.join(site_pkgs, "cocotb", "libs")
                )

    if r:
        file_relpaths = [
            f"coralnpu_pip_deps_cocotb/cocotb/libs/{vpi_lib_name}",
            f"+coralnpu_deps_ext+coralnpu_pip_deps_cocotb/cocotb/libs/{vpi_lib_name}",
            f"{main_ws}/external/coralnpu_pip_deps_cocotb/cocotb/libs/{vpi_lib_name}",
            f"external/coralnpu_pip_deps_cocotb/cocotb/libs/{vpi_lib_name}",
        ]
        for rel in file_relpaths:
            resolved_so = _rlocation_existing(r, rel, os.path.isfile)
            if resolved_so:
                candidate_dirs.append(os.path.dirname(resolved_so))
                candidate_dirs.append(
                    os.path.dirname(os.path.realpath(resolved_so))
                )

        dir_relpaths = [
            "coralnpu_pip_deps_cocotb/cocotb/libs",
            "+coralnpu_deps_ext+coralnpu_pip_deps_cocotb/cocotb/libs",
            f"{main_ws}/external/coralnpu_pip_deps_cocotb/cocotb/libs",
            "external/coralnpu_pip_deps_cocotb/cocotb/libs",
        ]
        for rel in dir_relpaths:
            resolved_dir = _rlocation_existing(r, rel, os.path.isdir)
            if resolved_dir:
                candidate_dirs.append(resolved_dir)

    for lib_dir in candidate_dirs:
        if os.path.isfile(os.path.join(lib_dir, vpi_lib_name)):
            return lib_dir
    for lib_dir in candidate_dirs:
        if os.path.isdir(lib_dir):
            return lib_dir
    return None


def _symlink_shared_libs(src_dir, dst_dir):
    os.makedirs(dst_dir, exist_ok=True)
    for lib_entry in os.listdir(src_dir):
        if lib_entry.endswith(".so"):
            src_so = os.path.join(src_dir, lib_entry)
            dst_so = os.path.join(dst_dir, lib_entry)
            if os.path.lexists(dst_so):
                os.remove(dst_so)
            os.symlink(src_so, dst_so)


def resolve_sitecustomize_dir(r, main_ws):
    if not r:
        return None
    candidates = [
        f"{main_ws}/third_party/python_runfiles_fix/sitecustomize.py",
        "_main/third_party/python_runfiles_fix/sitecustomize.py",
        "coralnpu_hw/third_party/python_runfiles_fix/sitecustomize.py",
        "third_party/python_runfiles_fix/sitecustomize.py",
    ]
    for cand in candidates:
        resolved = _rlocation_existing(r, cand, os.path.isfile)
        if resolved:
            return os.path.dirname(resolved)
    return None


cocotb_build_flags = [
    "hdl_library",
    "verilog_sources",
    "vhdl_sources",
    "includes",
    "defines",
    "parameters",
    "build_args",
    "hdl_toplevel",
    "always",
    "build_dir",
    "verbose",
    "waves",
]

cocotb_test_flags = [
    "test_module",
    "hdl_toplevel",
    "hdl_toplevel_library",
    "hdl_toplevel_lang",
    "gpi_interfaces",
    "testcase",
    "seed",
    "test_args",
    "plusargs",
    "extra_env",
    "waves",
    "gui",
    "parameters",
    "build_dir",
    "test_dir",
    "results_xml",
    "verbose",
]


def filter_args(kwargs, keys):
    return {k: v for (k, v) in kwargs.items() if k in keys}


def cocotb_argument_parser():

    class ParseDict(argparse.Action):

        def __call__(self, parser, namespace, values, option_string=None):
            d = getattr(namespace, self.dest, None)
            if not isinstance(d, dict):
                d = dict()
                setattr(namespace, self.dest, d)
            for val in values:
                for item in val.split(" "):
                    if "=" in item:
                        key, value = item.split("=", 1)
                        d[key] = value

    parser = argparse.ArgumentParser(
        description="Runs the Cocotb framework from Bazel"
    )

    parser.add_argument("--sim", default="icarus", help="Default simulator")
    parser.add_argument(
        "--hdl_library",
        default="top",
        help="The library name to compile into"
    )
    parser.add_argument(
        "--verilog_sources",
        nargs="*",
        default=[],
        help="Verilog source files to build"
    )
    parser.add_argument(
        "--vhdl_sources",
        nargs="*",
        default=[],
        help="VHDL source files to build"
    )
    parser.add_argument(
        "--includes",
        nargs="*",
        default=[],
        help="Verilog include directories"
    )
    parser.add_argument(
        "--defines",
        nargs="*",
        default={},
        action=ParseDict,
        help="Defines to set"
    )
    parser.add_argument(
        "--parameters",
        nargs="*",
        default={},
        action=ParseDict,
        help="Verilog parameters or VHDL generics",
    )
    parser.add_argument(
        "--build_args",
        nargs="*",
        default=[],
        help="Extra build arguments for the simulator",
    )
    parser.add_argument(
        "--test_args",
        nargs="*",
        default=[],
        help="Extra test arguments for the simulator",
    )
    parser.add_argument(
        "--hdl_toplevel", default=None, help="Name of the HDL toplevel module"
    )
    parser.add_argument(
        "--always",
        default=False,
        action="store_true",
        help="Name of the HDL toplevel module",
    )
    parser.add_argument(
        "--build_dir",
        default="sim_build",
        help="Directory to run the build step in"
    )
    parser.add_argument(
        "--verbose",
        default=False,
        action="store_true",
        help="Enable verbose messages"
    )
    parser.add_argument(
        "--test_module",
        nargs="*",
        default=[],
        help="Name(s) of the Python module(s) containing the tests to run",
    )
    parser.add_argument(
        "--hdl_toplevel_library",
        help="The library name for HDL toplevel module"
    )
    parser.add_argument(
        "--hdl_toplevel_lang",
        default=None,
        help="Language of the HDL toplevel module"
    )
    parser.add_argument(
        "--gpi_interfaces",
        default=None,
        help=
        "List of GPI interfaces to use, with the first one being the entry point",
    )
    parser.add_argument(
        "--testcase",
        default=None,
        help="Name(s) of a specific testcase(s) to run"
    )
    parser.add_argument(
        "--seed", default=None, help="A specific random seed to use"
    )
    parser.add_argument(
        "--plusargs", default=[], help="'plusargs' to set for the simulator"
    )
    parser.add_argument(
        "--extra_env",
        nargs="*",
        default={},
        action=ParseDict,
        help="Extra environment variables to set",
    )
    parser.add_argument(
        "--waves",
        action="store_true",
        default=None,
        help="Record signal traces"
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        default=None,
        help="Record signal traces"
    )
    parser.add_argument(
        "--test_dir", default=None, help="Directory to run the build step in"
    )
    parser.add_argument(
        "--results_xml",
        default="results.xml",
        help="Name of xUnit XML file to store test results in",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Verilated model binary",
    )
    parser.add_argument(
        "--main_workspace",
        default=None,
        help="Main workspace name of the build",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help="Maximum parallel build jobs for the runner",
    )

    return parser


if __name__ == "__main__":
    shard_status_file = os.environ.get("TEST_SHARD_STATUS_FILE", "").strip()
    if shard_status_file:
        parent = os.path.dirname(shard_status_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(shard_status_file, "a", encoding="utf-8"):
            pass

    waves_env = os.environ.get("WAVES", "").lower()
    if waves_env in ["0", "false", "no", "off"]:
        os.environ.pop("WAVES", None)

    parser = cocotb_argument_parser()
    args = parser.parse_args()

    build_flags = filter_args(vars(args), cocotb_build_flags)
    test_flags = filter_args(vars(args), cocotb_test_flags)

    build_args = []
    for build_arg in build_flags['build_args']:
        build_args += build_arg.split(" ")
    build_flags['build_args'] = build_args
    build_flags['always'] = True

    test_args = []
    for test_arg in test_flags['test_args']:
        test_args += test_arg.split(" ")
    test_flags['test_args'] = test_args

    if args.jobs:
        jobs = args.jobs
    else:
        try:
            jobs = len(os.sched_getaffinity(0))
        except (AttributeError, NotImplementedError):
            jobs = os.cpu_count() or 4
    cocotb_tools.runner.MAX_PARALLEL_BUILD_JOBS = max(1, jobs)
    runner = get_runner(args.sim)

    cov_mode = os.environ.get("CORALFLOW_RTL_COVERAGE", "off").strip() or "off"
    undeclared_out_dir = os.environ.get("TEST_UNDECLARED_OUTPUTS_DIR",
                                        "").strip()
    shard_idx = os.environ.get("TEST_SHARD_INDEX", "").strip()
    shard_suffix = f"_shard_{shard_idx}" if shard_idx else ""
    cov_artifact_name = None
    cov_artifact_path = None
    created_vcs_build_dir = None

    if args.sim == "vcs" and args.model:
        main_ws = args.main_workspace or "coralnpu_hw"
        r = runfiles.Create()
        runfiles_path = resolve_model_path(r, args.model, main_ws)

        if not runfiles_path or not os.path.exists(runfiles_path):
            print(
                f"Error: Could not find VCS model in runfiles: {args.model}",
                file=sys.stderr
            )
            sys.exit(1)

        real_model_path = os.path.realpath(runfiles_path)
        daidir_path = runfiles_path + ".daidir"
        if not os.path.exists(daidir_path):
            daidir_path = real_model_path + ".daidir"

        build_dir = build_flags.get('build_dir', 'sim_build')
        if build_dir == 'sim_build':
            # Allocate a unique 1-level subdirectory beneath CWD so '../'
            # relative imports and flags keep resolving to the execution root
            # while concurrent local shards or split-run actions never collide.
            created_vcs_build_dir = tempfile.mkdtemp(
                prefix="sim_build_", dir=os.getcwd()
            )
            build_dir = created_vcs_build_dir
            build_flags['build_dir'] = build_dir
            test_flags['build_dir'] = build_dir
        else:
            os.makedirs(build_dir, exist_ok=True)

        dest_simv = os.path.join(build_dir, 'simv')
        dest_daidir = os.path.join(build_dir, 'simv.daidir')
        dest_vdb = os.path.join(build_dir, 'simv.vdb')

        if os.path.lexists(dest_simv):
            os.remove(dest_simv)
        if os.path.lexists(dest_daidir):
            if os.path.islink(dest_daidir):
                os.remove(dest_daidir)
            else:
                shutil.rmtree(dest_daidir)
        if os.path.lexists(dest_vdb):
            if os.path.islink(dest_vdb):
                os.remove(dest_vdb)
            else:
                shutil.rmtree(dest_vdb)

        os.symlink(runfiles_path, dest_simv)
        if os.path.exists(daidir_path):
            _copy_writable_tree(daidir_path, dest_daidir)
        else:
            print(
                f"Warning: daidir not found at {daidir_path}", file=sys.stderr
            )

        test_flags['test_args'] = test_flags.get('test_args', [])
        cm_arg = _vcs_cm_arg(cov_mode)
        has_explicit_cm_dir = any(
            arg.startswith("-cm_dir") for arg in test_flags['test_args']
        )
        use_undeclared_vdb = bool(
            cm_arg and undeclared_out_dir and not has_explicit_cm_dir
        )

        vdb_candidates = [runfiles_path + ".vdb"]
        real_vdb = real_model_path + ".vdb"
        if real_vdb not in vdb_candidates:
            vdb_candidates.append(real_vdb)

        if use_undeclared_vdb:
            vdb_path = next(
                (c for c in vdb_candidates if _is_valid_static_vdb(c)), None
            )
            if not vdb_path:
                print(
                    "Error: Missing compile-time VCS coverage database "
                    f"(checked {', '.join(vdb_candidates)}; expected non-empty "
                    "snps/ directory). Build with --//rules:rtl_coverage=... "
                    "instead of setting CORALFLOW_RTL_COVERAGE alone.",
                    file=sys.stderr,
                )
                if created_vcs_build_dir:
                    shutil.rmtree(created_vcs_build_dir, ignore_errors=True)
                sys.exit(1)
        else:
            vdb_path = next((c for c in vdb_candidates if os.path.exists(c)),
                            "")
            if vdb_path:
                _copy_writable_tree(vdb_path, dest_vdb)

        print(f"Using pre-compiled VCS model from {runfiles_path}")

        vcs_lib_dir = resolve_cocotb_libs_dir(r, main_ws, "vcs")
        if not vcs_lib_dir or not os.path.isfile(os.path.join(
                vcs_lib_dir, "libcocotbvpi_vcs.so")):
            print(
                "Error: Could not locate cocotb VPI libraries (libcocotbvpi_vcs.so)",
                file=sys.stderr
            )
            sys.exit(1)

        _symlink_shared_libs(vcs_lib_dir, build_dir)
        test_dir = test_flags.get('test_dir')
        if test_dir and os.path.abspath(test_dir) != os.path.abspath(build_dir
                                                                     ):
            _symlink_shared_libs(vcs_lib_dir, test_dir)

        cur_ld = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ['LD_LIBRARY_PATH'] = "{}:{}".format(
            vcs_lib_dir, cur_ld
        ) if cur_ld else vcs_lib_dir
        if 'extra_env' not in test_flags or not isinstance(
                test_flags['extra_env'], dict):
            test_flags['extra_env'] = {}
        test_flags['extra_env']['LD_LIBRARY_PATH'] = os.environ[
            'LD_LIBRARY_PATH']

        if cm_arg and undeclared_out_dir:
            if "-cm" not in test_flags['test_args']:
                test_flags['test_args'].extend(["-cm", cm_arg])
            if not has_explicit_cm_dir:
                os.makedirs(undeclared_out_dir, exist_ok=True)
                cov_artifact_name = f"cov{shard_suffix}.vdb"
                cov_artifact_path = os.path.join(
                    os.path.abspath(undeclared_out_dir), cov_artifact_name
                )
                _copy_writable_tree(vdb_path, cov_artifact_path)
                test_flags['test_args'].extend(["-cm_dir", cov_artifact_path])
            if "-cm_name" not in test_flags['test_args']:
                raw_target = os.environ.get(
                    "CORALFLOW_TEST_LABEL",
                    os.environ.get("TEST_TARGET", "cocotb_vcs"),
                )
                clean_name = re.sub(r"[^A-Za-z0-9_]+", "_",
                                    raw_target).strip("_")
                test_flags['test_args'].extend([
                    "-cm_name", f"{clean_name}{shard_suffix}"
                ])
        else:
            if not any(arg.startswith("-cm_dir")
                       for arg in test_flags['test_args']):
                test_flags['test_args'].extend([
                    "-cm_dir", os.path.abspath(build_dir)
                ])
            if shard_idx and "-cm_name" not in test_flags['test_args']:
                test_flags['test_args'].extend([
                    "-cm_name", f"shard_{shard_idx}"
                ])

    elif args.sim == "verilator" and args.model:
        main_ws = args.main_workspace or "coralnpu_hw"
        r = runfiles.Create()
        resolved_model = resolve_model_path(r, args.model, main_ws)

        if not resolved_model or not os.path.exists(resolved_model):
            print(
                f"Error: Could not find Verilator model in runfiles: {args.model}",
                file=sys.stderr
            )
            sys.exit(1)

        sim_build = os.path.dirname(resolved_model)
        test_flags['build_dir'] = sim_build
        test_tmpdir = os.environ.get("TEST_TMPDIR", "").strip()
        if not test_flags.get('test_dir') and test_tmpdir:
            test_flags['test_dir'] = tempfile.mkdtemp(
                prefix="cocotb_test_", dir=test_tmpdir
            )

        verilator_lib_dir = resolve_cocotb_libs_dir(r, main_ws, "verilator")
        if verilator_lib_dir:
            cur_ld = os.environ.get("LD_LIBRARY_PATH", "")
            os.environ['LD_LIBRARY_PATH'] = (
                f"{verilator_lib_dir}:{cur_ld}"
                if cur_ld else verilator_lib_dir
            )
            if 'extra_env' not in test_flags or not isinstance(
                    test_flags['extra_env'], dict):
                test_flags['extra_env'] = {}
            test_flags['extra_env']['LD_LIBRARY_PATH'] = os.environ[
                'LD_LIBRARY_PATH']

        if cov_mode != "off" and undeclared_out_dir:
            os.makedirs(undeclared_out_dir, exist_ok=True)
            cov_artifact_name = f"coverage{shard_suffix}.dat"
            cov_artifact_path = os.path.join(
                os.path.abspath(undeclared_out_dir), cov_artifact_name
            )
            test_flags['test_args'] = test_flags.get('test_args', [])
            if not any(arg.startswith("+verilator+coverage+file+")
                       for arg in test_flags['test_args']):
                test_flags['test_args'].append(
                    f"+verilator+coverage+file+{cov_artifact_path}"
                )
    else:
        runner.build(**build_flags)

    # Inject python runfiles fix to PYTHONPATH for all simulator runs.
    #
    # CAVEAT: cocotb_tools.runner overrides the child process PYTHONPATH using the
    # parent's sys.path (self.env["PYTHONPATH"] = os.pathsep.join(sys.path)).
    # Therefore, modifying os.environ["PYTHONPATH"] alone is insufficient as it
    # gets overwritten. We must explicitly update sys.path to ensure the directory
    # is propagated to the simulator VM.
    main_ws = args.main_workspace or "coralnpu_hw"
    r = runfiles.Create()
    runfiles_fix_dir = resolve_sitecustomize_dir(r, main_ws)
    if runfiles_fix_dir:
        sys.path.insert(0, runfiles_fix_dir)
        os.environ["PYTHONPATH"] = os.pathsep.join([
            runfiles_fix_dir,
            os.environ.get("PYTHONPATH", "")
        ])

    if 'extra_env' in test_flags and isinstance(test_flags['extra_env'], dict):
        extra_env = test_flags['extra_env']
        if 'COCOTB_TEST_FILTER' in extra_env:
            val = extra_env['COCOTB_TEST_FILTER']
            if val == '$TESTBRIDGE_TEST_ONLY':
                tb_filter = os.environ.get('TESTBRIDGE_TEST_ONLY', '')
                if tb_filter:
                    extra_env['COCOTB_TEST_FILTER'] = tb_filter
                else:
                    del extra_env['COCOTB_TEST_FILTER']
            elif not val:
                del extra_env['COCOTB_TEST_FILTER']

        if test_flags.get('testcase'):
            extra_env.pop('COCOTB_TEST_FILTER', None)
            os.environ.pop('COCOTB_TEST_FILTER', None)

    num_tests = 0
    num_failed = 1
    try:
        results_xml = runner.test(**test_flags)
        (num_tests, num_failed) = get_results(results_xml)
    finally:
        if (cov_mode != "off" and undeclared_out_dir and cov_artifact_path
                and os.path.exists(cov_artifact_path)):
            hdl_top = os.environ.get(
                "CORALFLOW_HDL_TOPLEVEL", args.hdl_toplevel or ""
            )
            meta = {
                "schema_version":
                1,
                "test_target":
                os.environ.get(
                    "CORALFLOW_TEST_LABEL", os.environ.get("TEST_TARGET", "")
                ),
                "backend":
                args.sim,
                "simulator":
                args.sim,
                "model_label":
                os.environ.get("CORALFLOW_MODEL_LABEL", hdl_top),
                "hdl_toplevel":
                hdl_top,
                "dut_scope":
                hdl_top,
                "prod_toplevel":
                _prod_toplevel_for(hdl_top),
                "coverage_mode":
                cov_mode,
                "artifact":
                cov_artifact_name,
                "shard_index":
                int(shard_idx) if shard_idx.isdigit() else None,
            }
            meta_path = os.path.join(
                undeclared_out_dir, f"coverage_meta{shard_suffix}.json"
            )
            with open(meta_path, "w", encoding="utf-8") as meta_fp:
                json.dump(meta, meta_fp, indent=2)
                meta_fp.write("\n")
        elif (args.sim == "vcs" and cov_mode == "off" and undeclared_out_dir
              and created_vcs_build_dir):
            legacy_vdb = os.path.join(created_vcs_build_dir, "simv.vdb")
            has_vdb_entries = False
            if os.path.isdir(legacy_vdb):
                with os.scandir(legacy_vdb) as vdb_iter:
                    has_vdb_entries = any(vdb_iter)
            if has_vdb_entries:
                os.makedirs(undeclared_out_dir, exist_ok=True)
                shutil.copytree(
                    legacy_vdb,
                    os.path.join(undeclared_out_dir, "simv.vdb"),
                    dirs_exist_ok=True,
                )
        if created_vcs_build_dir:
            shutil.rmtree(created_vcs_build_dir, ignore_errors=True)

    sys.exit(1 if (num_failed > 0 or num_tests == 0) else 0)
