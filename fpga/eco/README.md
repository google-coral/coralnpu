# FPGA Out-of-Context (OOC) Module Swapping

This directory provides tooling to preserve selected Verilog module boundaries
during a baseline Nexus Vivado build and hot-swap updated RTL implementations
into the resulting post-route checkpoint without rerunning full-chip synthesis
and placement.

For a concrete, end-to-end walkthrough of doubling the `LsuV3` reservation
station from 4 to 8 entries, see
[PLAYBOOK_LSUV3_RS.md](PLAYBOOK_LSUV3_RS.md).

## When to Use This Flow

A full CoralNPU Nexus (`xcvu13p`, 4-SLR) bitstream build takes roughly 9 to 10
hours. Canonical CI builds leave `--//fpga:ooc_modules` empty so Vivado
optimizes freely across all module boundaries.

When iterating on a specific module (such as `LsuV3`, `SCore`, or an AXI
peripheral), build one boundary-preserved baseline checkpoint at the start of
your work, then reuse that checkpoint across subsequent Chisel or SystemVerilog
edits. Each swap resynthesizes only the changed module and incrementally
places and routes the delta into the locked static chip.

## How It Works

1. **Baseline boundary preservation (`--//fpga:ooc_modules`)**:
   `fpga/eco/ooc_config.bzl` generates `vivado_ooc_modules.tcl` from the
   `--//fpga:ooc_modules` Bazel build setting. During project setup,
   `fpga/vivado_setup_hooks.tcl` injects `(* dont_touch = "yes" *)` onto each
   listed module in `sources_1` and aborts early if a requested module name does
   not exist. Vivado preserves the exact RTL port signature through synthesis,
   optimization, placement, and routing, then exports `chip_nexus_postroute.dcp`
   and `memories.mmi` in the `checkpoint` Bazel output group.
2. **Transitive extraction and OOC synthesis (Phase 1)**:
   `swap_ooc_module.py` scans the regenerated SystemVerilog files and extracts
   the target module, its transitive submodules, required packages, embedded
   `.svh`/`.vh` header sections, and file-scope `import` statements (skipping
   `verification/` sections and `_Verification_Assert` modules).
   `swap_ooc_module.tcl` runs `synth_design -mode out_of_context`, remaps wide
   `MUXF7`/`MUXF8` mux trees into LUTs via `opt_design -muxf_remap` (matching
   `fpga/vivado_pre_opt_hooks.tcl`), and exports an EDIF netlist
   (`<module>_ooc.edf`).
3. **Placement-locked shell carving and EDIF stitch (Phase 2)**:
   On a fresh post-route checkpoint, `swap_ooc_module.tcl` clears `DONT_TOUCH`
   on the target cell, carves a black box (`update_design -black_box`),
   unroutes non-power/ground boundary nets and residual partial or antenna
   stubs while keeping static `POWER`/`GROUND` nets routed, locks static cell
   placement (`lock_design -level placement`), and configures `pblock_eco_swap`.
   It then stitches `<module>_ooc.edf` via `update_design -from_file`, which
   avoids full-chip XDC re-parsing.
4. **Incremental place, clock rebuild, route, and bitstream (Phases 3–4)**:
   `swap_ooc_module.tcl` runs incremental `place_design`, rebuilds UltraScale+
   global clock gap trees (`update_clock_routing`), runs incremental
   `route_design`, verifies zero routing errors or conflicts, writes `.bit`,
   stitches the DDR4 MicroBlaze calibration ELF with `updatemem` when `--mmi`
   and `--elf` are present, and emits a SelectMAP `.bin` via `write_cfgmem`.

## Quick Start

### 1. Build a Boundary-Preserved Baseline Checkpoint

```bash
bazel build //fpga:build_chip_nexus_bitstream \
  --//fpga:ooc_modules=LsuV3 \
  --output_groups=all,bitstream,checkpoint,reports
```

Copy the exported artifacts out of `bazel-bin/` before editing RTL so later
Bazel builds do not overwrite your baseline:

```bash
mkdir -p /tmp/coralnpu_ooc_baseline
cp -a bazel-bin/fpga/build.build_chip_nexus_bitstream_matrix/exported/* \
  /tmp/coralnpu_ooc_baseline/
```

### 2. Re-emit RTL and Run the First Swap

After modifying Chisel or SystemVerilog (while keeping the isolated module's
top-level port signature unchanged), regenerate the subsystem SystemVerilog and
run `swap_ooc_module.py` (or `bazel run //fpga/eco:swap_ooc_module -- ...`) on
a host with Vivado:

```bash
# Regenerate the Chisel subsystem SystemVerilog (~30s warm):
bazel build //hdl/chisel/src/soc:CoralNPUChiselSubsystemMatrixHighmem.sv

# Synthesize LsuV3 OOC, carve and save a reusable shell, route the delta,
# and emit a SelectMAP .bin image:
python3 fpga/eco/swap_ooc_module.py \
  --checkpoint /tmp/coralnpu_ooc_baseline/chip_nexus_postroute.dcp \
  --module LsuV3 \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemMatrixHighmem.sv \
  --save-shell /tmp/coralnpu_ooc_baseline/chip_nexus_LsuV3_shell.dcp \
  --out-bin fpga/bitstreams/chip_nexus_eco.bin
```

If your baseline checkpoint includes the internal Xilinx DDR4 IP (instead of
`//fpga/ip/ddr4_stub`) and you want DDR4 calibration enabled on hardware, also
pass `--mmi /tmp/coralnpu_ooc_baseline/memories.mmi` and
`--elf internal/fpga/ip/ddr4/calibration_ddr.elf` (see
[DDR4 Calibration Firmware and External Builds](#ddr4-calibration-firmware-and-external-builds)).

### 3. Reuse the Placement-Locked Shell Across Further Edits

Passing `--save-shell` on the first swap writes a reusable shell checkpoint
that black-boxes the target module, locks static cell placement while keeping
static nets routed, and stores `pblock_eco_swap`. Subsequent iterations pass
the saved shell to `--checkpoint` to skip black-boxing and shell preparation:

```bash
python3 fpga/eco/swap_ooc_module.py \
  --checkpoint /tmp/coralnpu_ooc_baseline/chip_nexus_LsuV3_shell.dcp \
  --module LsuV3 \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemMatrixHighmem.sv \
  --out-bin fpga/bitstreams/chip_nexus_eco_v2.bin
```

To pre-build a shell checkpoint without running OOC synthesis or P&R, pass
`--save-shell` alone (omitting `--sv`, `--out-dcp`, and `--out-bin`). Pass
`--pblock <RANGE> --save-shell <out.dcp>` on an existing shell checkpoint to
update its Pblock without running P&R.

## CLI Reference

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--checkpoint` | *(required)* | Input post-route `.dcp` or previously saved shell `.dcp`. |
| `--module` | *(required)* | Verilog module name to synthesize OOC and swap (such as `LsuV3`). |
| `--cell` | `""` | Hierarchical instance path; auto-detected when `--module` has a unique instance. |
| `--sv` | `[]` *(repeatable)* | SystemVerilog or Verilog source files containing the updated module (required unless you pass only `--save-shell`). |
| `--include-dir` | `[]` | Verilog include directory (repeatable). |
| `--preset` | `matrix` | Macro preset: `matrix`, `vector`, or `none`. |
| `--define` | `[]` | Extra `KEY=VAL` Verilog macro definition (repeatable). |
| `--part` | `xcvu13p-fhga2104-2-e` | Target Xilinx FPGA part. |
| `--pblock` | `""` | Clock-region range override (such as `CLOCKREGION_X0Y12:CLOCKREGION_X7Y15`), or `none`. |
| `--directive` | `RuntimeOptimized` | Default directive for `place_design` and `route_design`: `RuntimeOptimized`, `Quick`, or `Default`. |
| `--place-directive` | *(from `--directive`)* | Optional directive override for `place_design`. |
| `--route-directive` | *(from `--directive`)* | Optional directive override for `route_design`. |
| `--save-shell` | *(none)* | Write a reusable black-boxed, placement-locked shell `.dcp` (skips synthesis and P&R when passed without `--out-dcp`/`--out-bin`). |
| `--out-dcp` | *(none)* | Write the swapped and routed `.dcp`. |
| `--out-bin` | *(none)* | Write the final SelectMAP `.bin` image (and sibling `.bit`). |
| `--mmi` / `--elf` | *(none)* | `memories.mmi` and `calibration_ddr.elf` for DDR4 MicroBlaze `updatemem` stitching (provide both together). |
| `--ddr-proc` | `i_ddr4/.../microblaze_I` | MicroBlaze instance path passed to `updatemem`. |
| `--no-extract` | `false` | Pass `--sv` files directly to Vivado without transitive module extraction. |
| `--vivado-bin` | `vivado` | Vivado executable name or path. |
| `--work-dir` | *(temp dir)* | Preserved working directory for extracted SV, OOC EDIF/DCP, and Tcl config. |
| `--dry-run` | `false` | Extract RTL and write `eco_swap_config.tcl` without invoking Vivado. |

## Directives and Timing Closure

* **`RuntimeOptimized` (default)**: Keeps timing-driven placement, timing-driven
  routing, and post-route hold fixing (`Phase 7`) active. Use this setting when
  producing a `.bin` image to flash onto real Nexus hardware.
* **`Quick`**: Runs non-timing-driven placement and routing and skips post-route
  hold fixing. On a 4-SLR VU13P, skipping hold fixing can leave negative `WHS`
  across SLR boundaries; use `--directive Quick` only for rapid structural,
  utilization, or routability checks.
* **Hybrid (`--place-directive Quick --route-directive RuntimeOptimized`)**:
  Combines fast wirelength placement with timing-driven routing and hold fixing
  when experimenting with large modules.

## Multi-SLR Pblock Confinement

On multi-SLR devices such as `xcvu13p` (`SLR0`–`SLR3`), unconstrained placement
of a swapped module can spill into occupied SLR regions and fail SLL cut
assignment (`[Route 35-3424]`). When `--pblock` is unset:

* Small modules (`< 25,000` primitives) stay confined to the SLR(s) holding at
  least 10% of their original baseline primitives.
* Large single-SLR modules (`>= 25,000` primitives, such as `LsuV3`) check
  projected LUT utilization in their original SLR after black-boxing. If the
  original SLR would exceed 75% LUT utilization (or overflow its capacity),
  `swap_ooc_module.tcl` relocates `pblock_eco_swap` to a less-occupied adjacent
  SLR with sufficient free LUT, FF, DSP, BRAM, and URAM capacity (for example,
  moving from `SLR2` to `SLR3` at `CLOCKREGION_X0Y12:CLOCKREGION_X7Y15`).

Override this behavior at any time with `--pblock <RANGE>` or `--pblock none`.

## DDR4 Calibration Firmware and External Builds

An OOC swap does **not** require `internal/fpga/ip/ddr4/` RTL:
`swap_ooc_module.py` synthesizes only the swapped open-source module (such as
`LsuV3`) and leaves the static checkpoint region intact. Whether you pass
`--mmi` and `--elf` depends on the baseline checkpoint configuration:

* **External / stub-DDR baseline (`//fpga/ip/ddr4_stub`)**: When `internal/` is
  absent (or `--//fpga:ddr4_stub=true`), `fpga/BUILD` builds the baseline
  checkpoint with `ddr4_stub` (no DDR4 MicroBlaze processor). Omit `--mmi` and
  `--elf`; `swap_ooc_module.tcl` writes `.bit` and `.bin` directly.
* **Managed Vivado DDR4 BD baseline (`u_ddr4_subsys` / `ddr4_subsys.bd`, default
  with `internal/`)**: Vivado natively associates and embeds
  `calibration_ddr.elf` into the MIG MicroBlaze BRAMs inside the checkpoint and
  `write_bitstream`. `swap_ooc_module.tcl` auto-detects
  `*u_ddr4_subsys*/*microblaze_I*`, so **no `--mmi` or `--elf` flags are
  needed** (and passing them is safely skipped without error).
* **Legacy exported-RTL MIG baseline (`i_ddr4`)**: Older checkpoints containing
  standalone `i_ddr4` RTL still support `--mmi <baseline>/memories.mmi` and
  `--elf <path>/calibration_ddr.elf` via `updatemem`.

For larger RTL edits that change internal module ports or require full-chip
incremental / DFX timing closure, also see:

* `fpga/ooc/` — parallel SHA-256 content-addressed OOC block synthesis cache
* `fpga/dfx/` — Xilinx DFX Static Shell + Abstract Shell flow for rapid core/VME
  iterations with unconstrained internal port changes and full hold closure.

## Constraints and Troubleshooting

* **Stable module ports**: The swapped module must preserve exact port names,
  widths, and directions from the baseline checkpoint. If a change adds or
  widens ports on `LsuV3`, isolate the enclosing parent module (`SCore`) during
  the baseline build, or clamp/adapt signals internally (as shown in
  [PLAYBOOK_LSUV3_RS.md](PLAYBOOK_LSUV3_RS.md)).
* **Unique instance**: By default, `swap_ooc_module.py` searches for the unique
  cell matching `--module`. Pass `--cell <hierarchical/instance/path>` if the
  design instantiates the module multiple times.
* **Standalone SV with file-level directives**: Transitive module extraction
  preserves `package` blocks, embedded CIRCT `.svh`/`.vh` header sections,
  file-scope `import` statements, and reachable `module` blocks (covering
  monolithic Chisel-emitted SystemVerilog targets including `LsuV3`, `SCore`,
  `FloatCore`, and `RvvCore`). For standalone SV files that rely on external
  file-level `` `include ``, `` `define ``, `typedef`, or `interface`
  declarations outside module or package bodies, pass `--no-extract` (and
  `--include-dir` if needed).
* **Missing cell error**: If Vivado reports `Could not find cell for module`,
  verify that the baseline checkpoint came from a build with
  `--//fpga:ooc_modules=<ModuleName>`.
