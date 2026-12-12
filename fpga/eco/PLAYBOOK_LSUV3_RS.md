# Playbook: Swapping an `LsuV3` Reservation-Station Change on Nexus

This playbook walks through a complete Out-of-Context (OOC) module swap on the
CoralNPU Nexus (`xcvu13p`) FPGA build. We double the `LsuV3` reservation station
depth from 4 entries to 8 entries in Chisel, hot-swap the updated `LsuV3` into a
boundary-preserved post-route checkpoint, and emit a bootable SelectMAP `.bin`
image without rerunning the 10-hour full-chip build.

See [README.md](README.md) for the architecture overview and full CLI flag
reference.

## Prerequisites

* A Linux build host with Vivado on `$PATH` (or passed via `--vivado-bin`) and
  a valid `XILINXD_LICENSE_FILE`. We evaluated this procedure with **Vivado
  2024.2** on a 64-core Linux host with 503 GiB RAM (the `xcvu13p` checkpoint
  and P&R session used ~50–60 GiB peak RAM and a few GiB of scratch disk
  space).
* A CoralNPU checkout. **Internal DDR4 IP (`internal/fpga/ip/ddr4/`) is
  optional**:
  * Without `internal/`, Bazel builds the baseline with `//fpga/ip/ddr4_stub`,
    and you omit `--mmi` and `--elf` during swaps.
  * With `internal/fpga/ip/ddr4/`, the baseline includes Xilinx DDR4 IP; pass
    `--mmi` and `--elf` during swaps if you need active DDR4 calibration on
    hardware (you still do not need DDR4 RTL during the swap itself).
* A persistent working directory outside `bazel-bin/`:

```bash
export ECO_WORK=/tmp/coralnpu_ooc_lsu
mkdir -p "${ECO_WORK}/baseline" "${ECO_WORK}/runs"
```

## Step 1: Build the `LsuV3`-Isolated Baseline Checkpoint (Once per Week)

Run one baseline Nexus build with `--//fpga:ooc_modules=LsuV3` and request the
`bitstream`, `checkpoint`, and `reports` output groups. Run this inside `tmux`
or `screen` because a full `xcvu13p` build takes ~9.5 to 10 hours.

```bash
bazel build //fpga:build_chip_nexus_bitstream \
  --//fpga:ooc_modules=LsuV3 \
  --output_groups=all,bitstream,checkpoint,reports
```

Copy the exported deliverables out of `bazel-bin/` so later Bazel builds cannot
invalidate or overwrite your baseline checkpoint:

```bash
cp -a bazel-bin/fpga/build.build_chip_nexus_bitstream_matrix/exported/* \
  "${ECO_WORK}/baseline/"
ls -lh "${ECO_WORK}/baseline/"
```

You should see `chip_nexus.bin`, `chip_nexus.bit`, `chip_nexus_postroute.dcp`,
`memories.mmi`, and four `.rpt` files.

### Optional: Verify the Preserved `LsuV3` Boundary

Confirm that `LsuV3` survived post-route physical optimization with `DONT_TOUCH`
and its full RTL port boundary intact:

```bash
cat > "${ECO_WORK}/check_boundary.tcl" << 'EOF'
open_checkpoint [lindex $argv 0]
set c [get_cells -hierarchical -filter {REF_NAME == LsuV3}]
puts "CELL=[get_property NAME $c] DONT_TOUCH=[get_property DONT_TOUCH $c]"
puts "BOUNDARY_PINS=[llength [get_pins -of_objects $c]]"
current_instance $c
puts "LEAF_PRIMITIVES=[llength [get_cells -hierarchical -filter {IS_PRIMITIVE == 1}]]"
current_instance
exit 0
EOF

vivado -mode batch -nojournal -nolog -notrace \
  -source "${ECO_WORK}/check_boundary.tcl" \
  -tclargs "${ECO_WORK}/baseline/chip_nexus_postroute.dcp"
```

What to verify:

* A single `LsuV3` cell exists (for example, ending in `.../score/lsu`).
* `DONT_TOUCH=1`.
* `BOUNDARY_PINS` is non-zero and matches `module LsuV3`'s RTL port bit count in
  your baseline SystemVerilog, and `LEAF_PRIMITIVES` is non-zero (at the time of
  writing, `LsuV3` had 1,782 boundary pins and ~155K leaf primitives, though
  exact counts will change as the RTL evolves).

## Step 2: Modify `LsuV3` in Chisel While Preserving Its Ports

Open `hdl/chisel/src/coralnpu/scalar/Lsu.scala` and double the `LsuV3`
reservation station from 4 entries to 8 entries. (Exact syntax or surrounding
code may drift as `LsuV3` evolves; the key pattern is keeping `LsuV3`'s
top-level port widths identical to the baseline checkpoint.)

Inside `class LsuV3`, update three spots:

1. **Double the `CircularBufferMulti` depth** (`val rs = Module(...)`):

   ```scala
   // Before:
   val rs = Module(
     new CircularBufferMulti(new LsuUOp(p), p.instructionLanes, math.max(4, p.instructionLanes))
   )

   // After:
   val rs = Module(
     new CircularBufferMulti(new LsuUOp(p), p.instructionLanes, math.max(8, p.instructionLanes))
   )
   ```

2. **Saturate `io.queueCapacity` to keep its output port width unchanged**. At
   the time of writing, 4 entries made `rs.io.nSpace` fit in 3 bits (`0..4`),
   while 8 entries widened `rs.io.nSpace` to 4 bits (`0..8`). Clamping at `7`
   keeps `LsuV3`'s top-level port width identical to the baseline checkpoint:

   ```scala
   // Before:
   io.queueCapacity := rs.io.nSpace

   // After:
   io.queueCapacity := Mux(rs.io.nSpace > 7.U, 7.U(3.W), rs.io.nSpace(2, 0))
   ```

3. **Match the fault-only-first RS occupancy counter depth**
   (`val rsEntries = ...`):

   ```scala
   // Before:
   val rsEntries = math.max(4, p.instructionLanes)

   // After:
   val rsEntries = math.max(8, p.instructionLanes)
   ```

Run the Chisel decode/LSU interlock tests as a fast sanity check:

```bash
bazel test //hdl/chisel/src/coralnpu:coralnpu_decode_tests //hdl/chisel/src/coralnpu:coralnpu_dispatch_tests
```

## Step 3: Re-emit the Chisel Subsystem SystemVerilog

Regenerate the Matrix Highmem SystemVerilog target (~30 seconds with a warm
Bazel server):

```bash
bazel build //hdl/chisel/src/soc:CoralNPUChiselSubsystemMatrixHighmem.sv
```

## Step 4: Dry-Run Extraction and Config Check

First, set optional DDR4 firmware stitching flags to match your baseline
checkpoint configuration. Leave `DDR_FLAGS` empty for external (`ddr4_stub`)
baselines or ITCM/DTCM-only runs:

```bash
DDR_FLAGS=()
if [[ -f internal/fpga/ip/ddr4/calibration_ddr.elf ]]; then
  DDR_FLAGS=(
    --mmi "${ECO_WORK}/baseline/memories.mmi"
    --elf internal/fpga/ip/ddr4/calibration_ddr.elf
  )
fi
```

Run `swap_ooc_module.py --dry-run` first (takes ~2 seconds) to verify
transitive module extraction and inspect the generated Vivado configuration:

```bash
python3 fpga/eco/swap_ooc_module.py \
  --checkpoint "${ECO_WORK}/baseline/chip_nexus_postroute.dcp" \
  --module LsuV3 \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemMatrixHighmem.sv \
  "${DDR_FLAGS[@]}" \
  --save-shell "${ECO_WORK}/baseline/chip_nexus_LsuV3_shell.dcp" \
  --out-bin "${ECO_WORK}/runs/chip_nexus_eco_rs8.bin" \
  --work-dir "${ECO_WORK}/runs/work_rs8" \
  --dry-run
```

Verify that stdout lists `LsuV3` and its transitive submodules (such as
`CircularBufferMulti` and `LsuSuperSlot`) without pulling in `Vme` or
`RvvCore`, and check `${ECO_WORK}/runs/work_rs8/eco_swap_config.tcl`.

## Step 5: Run the First Hot-Swap and Save the Reusable Shell

Remove `--dry-run` to execute the swap in Vivado. The default directive
(`RuntimeOptimized`) keeps timing-driven placement, timing-driven routing, and
post-route hold fixing enabled so the resulting `.bin` is safe for hardware:

```bash
python3 fpga/eco/swap_ooc_module.py \
  --checkpoint "${ECO_WORK}/baseline/chip_nexus_postroute.dcp" \
  --module LsuV3 \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemMatrixHighmem.sv \
  "${DDR_FLAGS[@]}" \
  --save-shell "${ECO_WORK}/baseline/chip_nexus_LsuV3_shell.dcp" \
  --out-bin "${ECO_WORK}/runs/chip_nexus_eco_rs8.bin" \
  --work-dir "${ECO_WORK}/runs/work_rs8" \
  2>&1 | tee "${ECO_WORK}/runs/swap_rs8.log"
```

### What to Watch in the Log

1. **OOC synthesis and `MUXF*` remapping**:
   Look for `Remapping <N> MUXF* wide-mux primitives to LUTs...` (when wide
   muxes are present) and `Completed OOC synthesis of 'LsuV3'`.
2. **Automatic multi-SLR Pblock confinement**:
   Look for `Configured pblock_eco_swap -> ...`. When a large module's home SLR
   already holds heavy locked static logic (such as `i_ddr4` and AXI crossbars
   on DDR4-enabled baselines), the script also logs
   `Relocating large module (...) from congested <SLR> (...) to <SLR> (...)`.
   On lighter baselines (such as `ddr4_stub`), `swap_ooc_module.tcl` may keep
   the module in its original SLR instead.
3. **EDIF stitch**:
   Look for `Stitched OOC EDIF into '<target_cell>'`.
4. **Incremental P&R and global clock update**:
   Look for `Completed incremental place_design`, `Updated global clock
   routing`, and `Completed incremental route_design`.
5. **Route convergence, timing, and bitstream**:
   Confirm `# of nets with routing errors : 0`, check `Post-ECO Timing: WNS=...
   ns, WHS=... ns` (verify `WHS >= 0.000 ns` before booting on hardware), and
   confirm `Wrote SelectMAP BIN image ... -> .../chip_nexus_eco_rs8.bin`
   (matching the byte size of your baseline `chip_nexus.bin`).

> **Fast structural check alternative:** If you only want to verify area,
> utilization, or routability without waiting for timing-driven closure, add
> `--directive Quick`. Remember that `Quick` skips post-route hold fixing; do
> not flash a `Quick` image onto hardware if `WHS < 0`.

## Step 6: Iterate on Further Edits Using the Saved Shell

For your second and subsequent `Lsu.scala` changes, re-emit the SystemVerilog
and point `--checkpoint` at the saved shell (`chip_nexus_LsuV3_shell.dcp`).
This skips black-boxing, antenna cleanup, `lock_design`, and shell saving:

```bash
bazel build //hdl/chisel/src/soc:CoralNPUChiselSubsystemMatrixHighmem.sv

python3 fpga/eco/swap_ooc_module.py \
  --checkpoint "${ECO_WORK}/baseline/chip_nexus_LsuV3_shell.dcp" \
  --module LsuV3 \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemMatrixHighmem.sv \
  "${DDR_FLAGS[@]}" \
  --out-bin "${ECO_WORK}/runs/chip_nexus_eco_iter2.bin" \
  --work-dir "${ECO_WORK}/runs/work_iter2"
```

## Step 7: Load and Verify on a Nexus FPGA Board

Follow [../README.md](../README.md) to deploy the generated `.bin` to a Nexus
board (replace `XX` with your board ID):

```bash
# 1. Copy the ECO bitstream to the Zynq SOM:
scp "${ECO_WORK}/runs/chip_nexus_eco_rs8.bin" \
  root@nexusXX.mtv.corp.google.com:/data/chip_nexus_eco_rs8.bin

# 2. Program the FPGA via zturn:
ssh root@nexusXX.mtv.corp.google.com "zturn -d /data/chip_nexus_eco_rs8.bin"

# 3. Wait 1 second for DDR4 MicroBlaze calibration, then verify register access:
sleep 1
nexus_loader --serial Nexus-FTDI-XX --soft_reset
nexus_loader --serial Nexus-FTDI-XX --read_word_addr 0x0
```

## Reference Timings Snapshot (`xcvu13p-fhga2104-2-e`)

As a point-in-time reference recorded at the time of writing (Vivado 2024.2 on a
64-core host, `LsuV3` at ~155K primitives relocated into `SLR3` with
`--directive Quick`), the 8-entry RS swap measured:

| Stage | Full-Chip Monday Build | OOC `LsuV3` Swap |
| :--- | :---: | :---: |
| Chisel -> SV emission | *(included)* | `0m 30s` (warm) |
| Synthesis + `opt_design -muxf_remap` | `1h 55m 46s` | `0h 06m 37s` |
| Open shell + EDIF stitch | — | `0h 05m 50s` |
| Incremental place + `update_clock_routing` | `3h 12m 50s` | `0h 31m 47s` |
| Incremental route (`0` errors) | `3h 43m 50s` | `0h 29m 40s` |
| Route check + `write_bitstream` + `updatemem` + `.bin` | `~0h 05m 00s` | `0h 07m 12s` |
| **Total Turnaround** | **`9h 48m 46s`** | **`1h 21m 07s`** (`1h 14m 30s` from shell) |

Pre-building a reusable shell checkpoint alone (`--save-shell` without
`--out-dcp` or `--out-bin`) took `14m 44s` (`884s`) on the same baseline.
Smaller modules (for example, scalar control blocks with `< 10K` primitives)
typically finish in 10 to 20 minutes from a saved shell.

## Cleanup

When done experimenting, restore `Lsu.scala` if you do not intend to keep the
test edit:

```bash
git checkout -- hdl/chisel/src/coralnpu/scalar/Lsu.scala
```
