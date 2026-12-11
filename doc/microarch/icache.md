# Instruction Fetch, Optional ITCM, and I-Cache

## Overview

CoralNPU fetches 128-bit instruction packets (`fetchDataBits`) over TileLink-UL through `Fetcher` ([hdl/chisel/src/coralnpu/scalar/UncachedFetch.scala](../../hdl/chisel/src/coralnpu/scalar/UncachedFetch.scala)). By default, instructions live in an on-core Instruction TCM (`ITCM`) at `0x0000_0000`. For SoC integrations or workloads where code resides in external memory (`EXTMEM`), ITCM can be omitted (`--enableItcm=False`) and optionally replaced with a configurable direct-mapped instruction cache (`ICache`, [hdl/chisel/src/coralnpu/scalar/ICache.scala](../../hdl/chisel/src/coralnpu/scalar/ICache.scala)).

## Configuration Parameters

All memory-map, TCM, and I-Cache options are defined in `Parameters` ([hdl/chisel/src/coralnpu/Parameters.scala](../../hdl/chisel/src/coralnpu/Parameters.scala)) and parsed in `EmitCore` ([hdl/chisel/src/coralnpu/Core.scala](../../hdl/chisel/src/coralnpu/Core.scala)):

| Flag / Parameter | Default | Constraints & Description |
| :--- | :--- | :--- |
| `--memoryMap=<default\|highmem>` | `default` | Selects memory map bases and max TCM sizes: `default` places `ITCM` at `0x0000_0000` (max 64 KB), `DTCM` at `0x0001_0000` (max 128 KB), CSRs at `0x0003_0000`; `highmem` places `ITCM` at `0x0000_0000` (max 1024 KB), `DTCM` at `0x0010_0000` (max 1024 KB), CSRs at `0x0020_0000`. |
| `--enableItcm=<True\|False>` (`enableItcm`) | `true` | Enables `BankedItcm` in `CoreAxi` (`p.enableItcm`) and includes ITCM in `MemoryRegions.forMap` (`includeItcm`). When `false`, `--enableAxiInstructionFetch=True` is required, `ITCM` is omitted without shifting `DTCM` or `CSR` bases, and `Fetcher` configures `FetchReorderBuffer(flowResponse = !p.enableItcm)`. |
| `--enableICache=<True\|False>` (`enableICache`) | `false` | Instantiates `ICache` between `fetch.io.tlul` and `io.tlul_fetch` in `SCore` ([hdl/chisel/src/coralnpu/scalar/SCore.scala](../../hdl/chisel/src/coralnpu/scalar/SCore.scala)). Requires `--enableAxiInstructionFetch=True` and `--enableItcm=False`. |
| `--icacheSizeKBytes=<N>` (`icacheSizeKBytes`) | `2` | Total cache capacity in KB (`nLines = cacheSizeBytes / lineBytes`, where `lineBytes = fetchDataBits / 8` is 16 bytes for `CoreMini`'s 128-bit fetch bus). Must be a positive power of two when `--enableICache=True`, holding at least 2 cache lines. |
| `fetchMaxConcurrentTx` | `2` | Number of concurrent instruction fetch transactions (`[0, fetchMaxConcurrentTx)`), shared across `Fetcher`, `CoreDomainTlulBridge`, and `ICache` miss bookkeeping. Must be a positive power of two representable by TL-UL `source` width (`tlParams.o`). |

## Microarchitecture

### Direct-Mapped Storage and Geometry

At the default 2 KB size with 128-bit (`lineBytes = 16`) cache lines:

- **Capacity**: 128 lines (`nLines`), single-way direct-mapped.
- **Address breakdown**:
  - Offset: `addr[3:0]` (`offsetBits = 4`)
  - Index: `addr[10:4]` (`indexBits = 7`)
  - Tag: `addr[31:11]` (`tagBits = 21` for 32-bit `fetchAddrBits`)
- **Arrays**: `validArray` (`VecInit` registers reset to `false.B`), `tagArray` (`VecInit` registers reset to `0.U`), and 1R1W `dataMem` (`Mem(nLines, UInt(128.W))`).

### Hit Path and `flowResponse`

- On a `core_tlul.a` request with `!io.invalidate`, `validArray(reqIdx)` asserted, and `tagArray(reqIdx) === reqTag`, `ICache` registers the 128-bit line (`sramRdata`), `source`, and `size` via `RegEnable` on `hitFire`, asserting `hitPending` on the next cycle for 1-cycle hit latency on `core_tlul.d`.
- When `enableItcm = false`, `Fetcher` enables `FetchReorderBuffer(flowResponse = true)` so arriving `core_tlul.d` beats can bypass into commit without an extra reorder-buffer register stage. Because `FetchControl` drains stale fetches during branches/jumps, `FetchControl.writeToBuffer` and fetch-fault reporting are gated by `inFlightValid` so stale 1-cycle responses do not enter `InstructionBuffer`.

### Pipelined / Out-of-Order Miss Handling

`ICache` does not serialize misses globally or enforce ordering itself (`FetchReorderBuffer` reorders responses upstream):

- **Source-Indexed `missTable`**: Each in-flight external fetch is tracked in `missTable(txid)` (`MissEntry`: `pending`, `fillValid`, `idx`, `tag`), indexed directly by `Fetcher`'s allocated TL-UL `source` ID (`reqSourceIdx`).
- **Channel D Priority**: Returning external responses (`io.ext_tlul.d`) take priority over `hitPending` on `io.core_tlul.d` (`io.ext_tlul.d.ready := true.B`), keeping bus pressure local between `Fetcher` and `ICache`. `ICache` asserts `!io.core_tlul.d.valid || io.core_tlul.d.ready` (matching `Fetcher`'s tied-high `tlul.d.ready`).
- **Hit-Under-Miss & Arbitration**: A hit can be accepted whenever `canAcceptHit = !(hitPending && extRespValid)` — only stalling if an already buffered hit cannot drain on Channel D because an external response preempts it.
- **Same-TXID Reuse Backpressure**: Because `Fetcher`'s `IndexAllocatorShifting` (which enables flow-through unconditionally) can reallocate a freed `source` ID on the same cycle `extDFire` retires it, `canIssueMiss = !missTable(reqSourceIdx).pending` holds same-ID miss issue for 1 cycle locally without creating a combinational `ext_tlul.d -> ext_tlul.a` path.

### Cache Invalidation (`fence.i`)

Executing `fence.i` triggers `lsu.io.flush.valid`, wired to `icache.io.invalidate`:

- Clears `validArray` across all cache lines in 1 cycle (`!io.invalidate && ...`) and disables hits on the invalidation cycle.
- Clears `fillValid` across every `missTable` slot — including any same-cycle external miss allocation (`allocOH`) — so pre-invalidation misses that return out-of-order later still forward to `Fetcher` on Channel D (`pending` clears on `extDFire`) without refilling stale instructions into `dataMem`/`validArray`.

## Software and Linker Layout

Without ITCM, executables use [toolchain/coralnpu_noitcm.ld.tpl](../../toolchain/coralnpu_noitcm.ld.tpl) (selected via `--//rules:enable_itcm=false` or `enable_itcm = False` on `coralnpu_v2_binary`):

- `.text`, `.init.array`, `.fini.array`, and `.rodata` are linked into `EXTMEM` (`0x2000_0000`, marked `(rwx)`).
- `.tdata`, `.tbss`, `.data`, `.bss`, `.noinit`, `.heap` (by default), and `.stack` remain in `DTCM` (`0x0001_0000` for `default`, `0x0010_0000` for `highmem`).
