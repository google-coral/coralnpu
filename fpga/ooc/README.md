# Parallel Content-Addressed OOC Block Synthesis (`fpga/ooc/`)

Synthesizing all of CoralNPU monolithically (`CoralNPUChiselSubsystem` +
`ispyocto` + `RvvCore` + `Vme` + `SCore`) takes ~47–115 minutes even when only
a single block changed. `ddr4_subsys.bd` is already OOC-cached natively by
Vivado; `ooc_build_manager.py` extends content-addressed parallel OOC synthesis
to CoralNPU's heavy RTL blocks.

## How It Works

1. **Transitive Extraction**: Uses `fpga/eco/swap_ooc_module.py`'s transitive SV
   extractor to slice each requested module (`RvvCore`, `SCore`, `Vme`, `LsuV3`,
   `CoreAxi`, `isp_wrapper`, etc.) with all reachable submodules, packages,
   embedded CIRCT `.svh`/`.vh` headers, and file-scope imports.
2. **SHA-256 Content Hashing**: Hashes the extracted SV bytes, part, profile
   (`fast`/`signoff`), clock frequency, Verilog defines, include directories,
   `MUXF_REMAP` setting, and Vivado version into a 16-hex-char cache key.
3. **Parallel Synthesis & Atomic Caching**: Unchanged blocks hit
   `~/.cache/coralnpu_ooc_dcp/<Module>_<key>.dcp` instantaneously (`0.0s`).
   Stale blocks run concurrently (`--jobs N --threads-per-job M`) and write
   atomically via `.tmp` rename.
4. **Black-Box Stubs & Non-Project Link Script**: Emits `<Module>_bb.sv`
   (`(* black_box *)` port headers), `ooc_manifest.json`, and
   `link_ooc_blocks.tcl` (`read_checkpoint -cell` stitching before
   `opt_design` / DFX P&R).

## Quick Start

```bash
# 1. Emit Chisel subsystem SystemVerilog (~30s warm):
bazel build //hdl/chisel/src/soc:CoralNPUChiselSubsystemHighmem.sv

# 2. Synthesize/cache heavy blocks in parallel:
bazel run //fpga/ooc:ooc_build_manager -- \
  --sv bazel-bin/hdl/chisel/src/soc/CoralNPUChiselSubsystemHighmem.sv \
  --block RvvCore --block SCore \
  --preset vector --profile fast --clock-mhz 50 \
  --jobs 2 --threads-per-job 4 \
  --out-dir /tmp/coralnpu_ooc_out
```

Use `--dry-run` to inspect extracted SV, black-box stubs, cache keys, and
generated Vivado Tcl scripts without invoking Vivado.
