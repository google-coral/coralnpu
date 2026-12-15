# CoralNPU Nexus VU13P DFX Static Shell & Abstract Shell Flow (`fpga/dfx/`)

Provides a Xilinx Dynamic Function eXchange (DFX) Static Shell + Abstract Shell
flow for rapid core/RVV/VME iterations on the Nexus VU13P board without
re-synthesizing or re-routing the 512-bit DDR4 MIG subsystem, 16 GiB ECC
scrubber, ISP, crossbar, or 4 MB System SRAM.

## Architecture & Nexus VU13P Floorplan

- **Static Shell (locked once):**
  - `SLR2`: `u_ddr4_subsys` (512-bit MIG v2.2 with `PARTIAL_RECONFIG_FLOW_MIG=true`
    and native `calibration_ddr.elf`), `u_ddr_ecc_scrubber`, `u_ddr_ready_gate`,
    `u_ddr_axi_reg_slice`.
  - `SLR3`: `u_isp`, `i_clkgen` (`MMCME4_ADV`), `wide_spi2tlul` (Bank 75),
    `spim_flash`, `uart1`.
  - `SLR1` (right half + `X4` IOBs + `X7Y4:X7Y7` `CONFIG_SITE_X0Y1` corridor):
    `i_startupe3`, `dbg_hub` (`BSCANE2`), 4 MB System SRAM (`128` URAM288s),
    `CoralNPUXbar`, FTDI `spi2tlul`.
- **Reconfigurable Partition (`HD.RECONFIGURABLE = true`):**
  - Default RP cell: `i_coralnpu_soc/i_chisel_subsystem/rvv_core` (`rvv_coreTlul`,
    containing `SCore`, `RvvCore`, optional `Vme`, and ITCM/DTCM).
  - Placed across `SLR0` + left half of `SLR1` (`CLOCKREGION_X0Y0:X7Y3`,
    `CLOCKREGION_X0Y4:X3Y7`) with all static IOB clock regions (`X4Y2`, `X4Y3`,
    `X4Y5`, ...) and the `CONFIG_SITE_X0Y1` (`X7Y4:X7Y7`) corridor automatically
    carved out.
  - Because the RP boundary sits at `rvv_coreTlul`'s stable TileLink/IRQ ports,
    internal edits to `SCore`, `LsuV3`, `RvvCore`, `Vme`, or `ICache` can change
    arbitrary internal module ports without rebuilding the static shell!

## Comparison vs. Other CoralNPU Iteration Flows

| Flow | Port Changes Inside Core? | Hold Closure (`WHS >= 0`) | Typical Warm Turnaround |
| :--- | :---: | :---: | :--- |
| Full `--//fpga:build_profile=fast` | Any (full chip) | Enforced | ~5–6h cold / ~1–2h incremental (`--//fpga:incremental_dcp`) |
| `fpga/eco/swap_ooc_module.py` | Frozen on target cell | Only with `RuntimeOptimized` | ~45–75m (loads full 440 MB DCP) |
| **`fpga/dfx/` Abstract Shell** | **Unconstrained inside `rvv_core`** | **Enforced (`-hold_fix` gate)** | **~15–40m** (lightweight `abstract_shell.dcp`) |

## Quick Start

### 1. Build & Lock the Static Shell + Abstract Shell (Once)

First ensure a FuseSoC `synth-vivado/` workspace exists (e.g. from
`bazel build //fpga:build_chip_nexus_elab_only_vector` or
`//fpga:build_chip_nexus_bitstream_vector`), then build the shell:

```bash
bazel run //fpga/dfx:dfx_build -- shell \
  --fusesoc-dir bazel-bin/fpga/build.build_chip_nexus_elab_only_vector/com.google.coralnpu_fpga_chip_nexus_0.1/synth-vivado \
  --out-dir /tmp/coralnpu_dfx_shell \
  --profile fast --threads 8
```

### 2. Iterate Rapidly on Core / RVV / VME Against `abstract_shell.dcp`

```bash
# Re-emit updated Chisel SV (~30s warm):
bazel build //hdl/chisel/src/soc:CoralNPUChiselSubsystemHighmem.sv

# Rebuild ONLY rvv_core against abstract_shell.dcp, run pr_verify, emit full .bin:
bazel run //fpga/dfx:dfx_build -- iter \
  --shell-dir /tmp/coralnpu_dfx_shell \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemHighmem.sv \
  --out-dir /tmp/coralnpu_dfx_iter1 \
  --out-bin /tmp/coralnpu_dfx_iter1/chip_nexus_dfx_iter1.bin \
  --preset vector --profile fast --threads 8
```
