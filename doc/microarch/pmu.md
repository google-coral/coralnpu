# Performance Monitoring Unit (PMU)

## Overview

CoralNPU implements the RISC-V base counters (`mcycle`, `minstret`), counter-inhibit control
(`mcountinhibit`), Debug Mode stop-count gating (`dcsr.stopcount`) and the unprivileged read-only
Zicntr shadows (`cycle`, `instret`) in `HartPmu`
(`hdl/chisel/src/coralnpu/HartPmu.scala`). `Csr` forwards counter CSR accesses to it, and
`PmuCsrAddress` in `hdl/chisel/src/coralnpu/CsrAddress.scala` decodes the counter address space.

## Control Registers

| CSR | Address | Access | Description | RTL |
| --- | --- | --- | --- | --- |
| `mcountinhibit` | `0x320` | RW (WARL) | Inhibits increments of `mcycle` (`CY`, bit 0) and `minstret` (`IR`, bit 2) while allowing explicit CSR writes. Bit 1 (`TM`) and bits `[XLEN-1:3]` are hardwired `0`, so the mask is `0x5`. | `HartPmu`: `mcountinhibit`, `countinhibitMask`. `IR` gating is delayed one cycle (`minstretInhibitDelayed`) to match `RetirementBuffer` latency |
| `dcsr.stopcount` | `0x7B0[10]` | RW (Debug) | Freezes `mcycle` while in or entering Debug Mode so debugger halts, single-step entry cycles, and abstract accesses do not inflate measurements. `minstret` remains ungated so single-stepped Machine-Mode instructions draining through `RetirementBuffer` are counted. | `Csr`: `pmu.stopCycle := (in_debug \|\| entering_debug_mode) && dcsr.stopcount`, `HartPmu` gates the `mcycle` increment with `io.csr.stopCycle` |

## Counters

| Counter | CSR Address | Width | Description | RTL |
| --- | --- | --- | --- | --- |
| `mcycle` / `mcycleh` | `0xB00` / `0xB80` (RW) | 64-bit | Counts core clock cycles unless inhibited or stopped. Explicit CSR writes override the increment. | `HartPmu`: `mcycle` |
| `minstret` / `minstreth` | `0xB02` / `0xB82` (RW) | 64-bit | Counts retired instructions (`0..retirementLanes`/cycle). Explicit CSR writes mask retirement updates on the next cycle to match retirement latency. | `RetirementBuffer.io.nRetired` -> `SCore`: `pmu.io.events.nRetired` -> `HartPmu`: `minstretWrittenDelayed`, `nRetired` |
| `cycle`, `instret` and high halves | `0xC00`, `0xC02` / `0xC80`, `0xC82` (RO) | 64-bit | Unprivileged read-only aliases of the machine counters. Writes trap (`mcause = 2`). | `PmuCsrAddress.decode`, `CsrAddress.canAccess` |
| `time` / `timeh` | `0xC01` / `0xC81` | N/A | Intentionally unimplemented, accesses raise an illegal-instruction exception (`mcause = 2`). | `PmuCsrAddress.decode` excludes slot 1 |

High halves and `mstatush` trap on RV64 (`CsrAddress.isSupported`).

## Usage

- Drain measured requests before freezing counters
- Read back `mcountinhibit` after changing it
- Keep counters frozen while reading RV32 halves

## Validation

```sh
bazel test \
  //hdl/chisel/src/coralnpu:coralnpu_hart_pmu_tests \
  //hdl/chisel/src/coralnpu:coralnpu_csr_tests \
  //hdl/chisel/src/coralnpu:coralnpu_dispatch_tests \
  //tests/cocotb/csr_test:csr_test_verilator --build_tests_only
```
