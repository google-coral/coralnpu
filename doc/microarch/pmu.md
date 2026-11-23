# Performance Monitoring Unit (PMU)

## Overview

CoralNPU implements RISC-V base performance counters (`mcycle` and `minstret`) in `Csr` (`hdl/chisel/src/coralnpu/scalar/Csr.scala`) with counter-inhibit control (`mcountinhibit`), Debug Mode stop-count gating (`dcsr.stopcount`), and unprivileged read-only Zicntr shadow aliases (`cycle` and `instret`).

## Control Registers

| CSR | Address | Access | Description | Exact RTL Signal Binding |
| --- | --- | --- | --- | --- |
| `mcountinhibit` | `0x320` | RW (WARL mask `0x5`) | Independently inhibits `mcycle` (`CY`, bit 0) and `minstret` (`IR`, bit 2) increments while allowing explicit software CSR writes. Bit 1 (`TM`) and bits `[XLEN-1:3]` are hardwired `0`. | `hdl/chisel/src/coralnpu/scalar/Csr.scala`: `mcountinhibit_cy` (bit 0), `mcountinhibit_ir` (bit 2, delayed 1 cycle via `minstret_inhibit = RegNext(mcountinhibit_ir, false.B)` to match `RetirementBuffer` `deqReady_reg` latency) |
| `dcsr.stopcount` | `0x7B0[10]` | RW (Debug) | Freezes `mcycle` while in or entering Debug Mode so debugger halts, single-step entry cycles, and abstract accesses do not inflate measurements. `minstret` remains ungated so single-stepped Machine-Mode instructions draining through `RetirementBuffer` are counted. | `hdl/chisel/src/coralnpu/scalar/Csr.scala`: `in_debug = (mode === CsrMode.Debug)`, `entering_debug_mode = !in_debug && (io.dm.debug_req \|\| trigger_match)`, gated by `(in_debug \|\| entering_debug_mode) && dcsr.stopcount` |

## Base Counters and Timers

| Counter / Timer | CSR / MMIO Address | Width | Description | Exact RTL Signal Binding |
| --- | --- | --- | --- | --- |
| `mcycle` / `mcycleh` | `0xB00` / `0xB80` (RW) | 64-bit | Counts gated core clock cycles (`+1`/cycle unless inhibited). Explicit software CSR writes override increment. | `hdl/chisel/src/coralnpu/scalar/Csr.scala`: `mcycle` (`64b`), `mcycle_inc = Mux(mcountinhibit_cy \|\| ((in_debug \|\| entering_debug_mode) && dcsr.stopcount), 0.U, 1.U)`, `mcycle_written` |
| `minstret` / `minstreth` | `0xB02` / `0xB82` (RW) | 64-bit | Counts retired instructions (`0..retirementLanes`/cycle). Explicit CSR writes mask retirement updates on the next cycle (`minstret_written_delayed`) to match retirement latency. | `hdl/chisel/src/coralnpu/RetirementBuffer.scala`: `RetirementBuffer.io.nRetired` -> `SCore.scala`: `csr.io.counters.nRetired` -> `Csr.scala`: `minstretThisCycle_delayed`, `minstret`, `minstret_val = minstret + minstretThisCycle_delayed` |
| `cycle` / `cycleh` | `0xC00` / `0xC80` (RO) | 64-bit | Unprivileged read-only alias of `mcycle[h]`. Writes trap (`mcause = 2`); `cycleh` traps on RV64. | `Csr.scala`: `cycleEn`/`cyclehEn` -> `mcycle`; `Decode.scala`: `is_csr_read_only`, `is_csr_rv32_only` |
| `instret` / `instreth` | `0xC02` / `0xC82` (RO) | 64-bit | Unprivileged read-only alias of `minstret[h]`. Writes trap (`mcause = 2`); `instreth` traps on RV64. | `Csr.scala`: `instretEn`/`instrethEn` -> `minstret_val`; `Decode.scala`: `is_csr_read_only`, `is_csr_rv32_only` |
| `time` / `timeh` | `0xC01` / `0xC81` (Unimplemented) | N/A | Intentionally unimplemented; accesses raise an illegal-instruction exception (`mcause = 2`). | `Decode.scala` / `Csr.scala`: excluded from implemented CSR map |
