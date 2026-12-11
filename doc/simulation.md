# Simulation

## VCS Support

CoralNPU supports using VCS simulator. To enable VCS support, the following
environment variables need to be set:

```bash
export VCS_HOME=${PATH_TO_YOUR_VCS_HOME}
export LM_LICENSE_FILE=${YOUR_LICENSE_FILE}
```

`LD_LIBRARY_PATH` and `PATH` should also be updated.

```bash
export LD_LIBRARY_PATH="${VCS_HOME}"/linux64/lib
export PATH=$PATH:${VCS_HOME}/bin/
```

A VCS simulation can defined with the `vcs_testbench_test` rule. For example
use in a BUILD file:

```starlark
load("//rules:vcs.bzl", "vcs_testbench_test")

vcs_testbench_test(
    name = "foobar_tb",
    srcs = ["Foobar_tb.sv"],
    module = "Foobar_tb",
    deps = ":foobar",
)
```

By default, we disable VCS within bazel. Invoke
`bazel {build,run,test} --config=vcs` to enable VCS support.

### Troubleshooting

#### CCACHE and VCS (Read-only filesystem error)

If you encounter an error like `ccache: error: Failed to create temporary file ... Read-only file system` during a VCS simulation, it is because `ccache` is attempting to write to your home directory from within the Bazel sandbox.

**Fix:** Prepend `CCACHE_DISABLE=1` to your command:

```bash
bazel --action_env=CCACHE_DISABLE=1 test --config=vcs //...
```

## RTL Code Coverage

CoralNPU supports opt-in RTL code coverage instrumentation and artifact capture across Verilator Cocotb (`_verilator`), regular Synopsys VCS Cocotb (`_vcs`), and UVM co-simulation (`_uvm` on Verilator or VCS) targets. Split VCS targets (`vcs_simulation_split_test`, used for gate-level and netlist flows) compile cleanly under `--config=vcs_cov`, without capturing runtime `.vdb` artifacts or `coverage_meta.json`. Coverage defaults to `off` and adds zero compile or runtime overhead unless enabled.

### Enabling Coverage

Set the `//rules:rtl_coverage` build flag (`off`, `line`, `toggle`, or `all`), or use one of the `.bazelrc` presets:

| Preset | Equivalent Flags |
| :--- | :--- |
| `--config=rtl_cov` | `--//rules:rtl_coverage=all` |
| `--config=rtl_cov_fast` | `--//rules:rtl_coverage=line` |
| `--config=vcs_cov` | `--config=vcs --//rules:rtl_coverage=all` |

Each mode maps to simulator instrumentation flags:

| Mode | Verilator Flags | Synopsys VCS `-cm` Argument |
| :--- | :--- | :--- |
| `off` | *(none)* | *(disabled)* |
| `line` | `--coverage-line` | `line` |
| `toggle` | `--coverage-toggle --coverage-max-width 256 -Wno-UNOPTFLAT` | `tgl` |
| `all` | `--coverage --coverage-max-width 256 -Wno-UNOPTFLAT` | `line+cond+tgl+fsm+branch+assert` |

Coverage builds also apply default scope waivers and source locators automatically:

- **Verilator waivers**: Passes [`rules/coverage_waivers.vlt`](../rules/coverage_waivers.vlt) to exclude UVM library, testbench, and RVVI files.
- **VCS hierarchy waivers**: Passes [`rules/vcs_coverage_hier.cfg`](../rules/vcs_coverage_hier.cfg) via `-cm_hier` to exclude verification-only modules, debug ports, RVVI shadow state, and behavioral SRAM arrays.
- **Chisel `.scala` locators and coverage pragmas**: Passes `--emit-source-locators` and `--emit-coverage-pragmas` to `ChiselEmitter` on non-`prod` Verilog targets, embedding `// @[File.scala:line:col]` comments in generated SystemVerilog for source mapping and wrapping verification layers and `RvviTrace*` modules in `coverage_off`/`coverage_on` pragmas.
- **UVM co-simulation**: Uses Verilator by default, or Synopsys VCS when combined with `--config=vcs_cov --define=uvm_simulator=vcs`. If one test invokes multiple UVM runs, `UvmTestFixture` merges Verilator `.dat` parts into a single `.dat` file per shard and appends VCS runs into one `.vdb` directory per shard using distinct `-cm_name` entries.
- **Top-level tag filtering**: Every `coralflow_test` RTL and UVM target carries an `hdl_toplevel:<TopLevel>` Bazel tag (such as `hdl_toplevel:CoreMiniAxi`, `hdl_toplevel:RvvCoreMiniAxi`, `hdl_toplevel:VmeCoreMiniAxi`, or `hdl_toplevel:VmeCoreMiniICacheAxi`) so you can select targets for a single RTL elaboration with `--test_tag_filters`. No-ITCM targets (such as `VmeCoreMiniICacheAxi`) also carry the `noitcm` tag and automatically relink test binaries against `coralnpu_noitcm.ld.tpl`.

```bash
# Run a Verilator target with line coverage:
bazel test --config=rtl_cov_fast //tests/cocotb:core_mini_axi_sim_cocotb_verilator

# Run a Synopsys VCS target with full coverage:
bazel test --config=vcs_cov //tests/cocotb:core_mini_axi_debug_cocotb_vcs

# Run all Verilator CoralFlow tests targeting RvvCoreMiniAxi:
bazel test --config=rtl_cov_fast \
  --test_tag_filters=verilator,hdl_toplevel:RvvCoreMiniAxi \
  //tests/...

# Run all Verilator no-ITCM / I-Cache CoralFlow tests:
bazel test --test_tag_filters=noitcm,-vcs,-axi_sweep //tests/...
```

### Locating Raw Coverage Artifacts

Both `rules/cocotb_wrapper.py` and `UvmTestFixture` write raw simulator coverage outputs and a JSON metadata sidecar into Bazel's `TEST_UNDECLARED_OUTPUTS_DIR`. After `bazel test` completes, locate artifacts under `bazel-testlogs/<package>/<target>/`:

- **Unsharded target** (or `--test_sharding_strategy=disabled`):
  - `test.outputs/coverage.dat` (Verilator `SystemC::Coverage-3` format) or `test.outputs/cov.vdb/` (Synopsys VCS database)
  - `test.outputs/coverage_meta.json`
- **Sharded target** (`shard_count > 1`):
  - `shard_<1..N>_of_<N>/test.outputs/coverage_shard_<0..N-1>.dat` (Verilator) or `shard_<1..N>_of_<N>/test.outputs/cov_shard_<0..N-1>.vdb/` (VCS)
  - `shard_<1..N>_of_<N>/test.outputs/coverage_meta_shard_<0..N-1>.json`

Bazel numbers shard directories starting at `1` (`shard_1_of_8`), whereas `TEST_SHARD_INDEX` and artifact filenames start at `0` (`coverage_shard_0.dat`).

For automated or external pipelines:

- **Zipped undeclared outputs**: If your build sets `--zip_undeclared_test_outputs`, Bazel archives the same files inside `test.outputs/outputs.zip` instead of leaving them unpacked in `test.outputs/`.
- **Reliable output discovery**: Pass `--build_event_json_file=<path>` to `bazel test` and read `testResult.testActionOutput` URIs to locate every shard's `test.outputs` directory or `outputs.zip`, including under transitioned output roots (`bazel-out/<config>-ST-<hash>/testlogs`).
- **Cached runs**: Bazel reuses prior `test.outputs` on cache hits. Pass `--nocache_test_results` to force re-execution.

### Sidecar Metadata Schema (`coverage_meta.json`)

Every emitted coverage artifact includes a sibling `coverage_meta.json` (or `coverage_meta_shard_<K>.json`) file describing the test and simulation model:

```json
{
  "schema_version": 1,
  "test_target": "//tests/cocotb:core_mini_axi_sim_cocotb_verilator",
  "backend": "verilator",
  "simulator": "verilator",
  "model_label": "//tests/cocotb:core_mini_axi_model",
  "hdl_toplevel": "CoreMiniAxi",
  "dut_scope": "CoreMiniAxi",
  "prod_toplevel": "CoreMiniAxi",
  "coverage_mode": "line",
  "artifact": "coverage_shard_0.dat",
  "shard_index": 0
}
```

| Field | Description |
| :--- | :--- |
| `schema_version` | Integer schema version (`1`). |
| `test_target` | Bazel label of the executed test target. |
| `backend` | Test runner backend (`"verilator"`, `"vcs"`, or `"uvm"`). |
| `simulator` | Underlying RTL simulator (`"verilator"` or `"vcs"`). |
| `model_label` | Bazel label of the compiled RTL model. |
| `hdl_toplevel` | Simulated SystemVerilog top module name. |
| `declared_toplevel` | *(UVM only)* Declared CoralFlow top-level name (`CORALFLOW_DECLARED_TOPLEVEL`), defaulting to `prod_toplevel`. |
| `dut_scope` | Hierarchy prefix of the DUT (`hdl_toplevel` for Cocotb; `"coralnpu_tb_top.u_dut"` for UVM). |
| `prod_toplevel` | Production RTL top-level module name (`CoreMiniAxi`, `RvvCoreMiniAxi`, `VmeCoreMiniAxi`, or `VmeCoreMiniICacheAxi`). |
| `coverage_mode` | Active `//rules:rtl_coverage` value (`"line"`, `"toggle"`, or `"all"`). |
| `artifact` | Relative filename of the sibling `.dat` file or `.vdb` directory. |
| `shard_index` | Zero-based integer shard index, or `null` for unsharded targets. |

When writing a custom downstream pipeline, follow three invariants:

1. **Partition by `(simulator, model_label)` before merging**: Different RTL elaborations (`CoreMiniAxi`, `RvvCoreMiniAxi`, `VmeCoreMiniAxi`, `VmeCoreMiniICacheAxi`) generate distinct SystemVerilog line numbers and hierarchies. Never merge artifacts across different models.
2. **Scope UVM reports to `dut_scope`**: Filter UVM coverage metrics to `coralnpu_tb_top.u_dut` so testbench modules outside the DUT do not skew totals.
3. **Normalize Verilator sandbox paths**: Raw `.dat` files record Bazel sandbox paths (`.../execroot/_main/bazel-out/...` or `.../execroot/_main/<repo-path>`). Strip the `.../execroot/_main/` prefix before merging artifacts across machines or running source-annotated reports (`--annotate` or `genhtml`).

### Consuming Raw Artifacts Directly

#### Verilator (`verilator_coverage`)

Use the Bazel-built `@verilator//:verilator_coverage` binary to merge `.dat` files and export LCOV `.info` data. Prefix paths with `"$PWD"` because `bazel run` executes inside the runfiles directory:

```bash
# Merge all shards into a combined .dat file and an LCOV .info file:
bazel run @verilator//:verilator_coverage -- \
  --write /tmp/merged.dat \
  --write-info /tmp/coverage.info \
  "$PWD"/bazel-testlogs/tests/cocotb/core_mini_axi_sim_cocotb_verilator/shard_*_of_*/test.outputs/coverage_shard_*.dat
```

For an unsharded target, pass `"$PWD"/bazel-testlogs/<package>/<target>/test.outputs/coverage.dat`.

#### Synopsys VCS (`urg`)

Use Synopsys `urg` (from `${VCS_HOME}/bin`) with one `-dir` argument per `.vdb` directory to merge shards and generate text and HTML reports:

```bash
VDB_ARGS=()
for d in bazel-testlogs/tests/cocotb/core_mini_axi_debug_cocotb_vcs/shard_*_of_*/test.outputs/cov_shard_*.vdb; do
  VDB_ARGS+=(-dir "$d")
done

urg -full64 "${VDB_ARGS[@]}" \
  -dbname /tmp/merged.vdb \
  -report /tmp/urg_report \
  -format both \
  -show ratios
```

For an unsharded target, pass `-dir bazel-testlogs/<package>/<target>/test.outputs/cov.vdb`.
