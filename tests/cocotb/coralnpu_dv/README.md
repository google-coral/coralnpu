# CoralNPU DV: UVM-style cocotb testbench

`coralnpu_dv` is a cocotb testbench for the CoralNPU core that is structured
like a UVM environment. Stimulus comes from sequences, and checking is done by
passive monitors and scoreboards that observe the DUT's pins, so a test never
relies on the driver or the BFM to tell it what happened.

## When to use this style

CoralNPU has three ways to test the core in simulation. They complement each
other:

| | CoralFlow / standard cocotb (`tests/cocotb`) | `coralnpu_dv` (this directory) | SystemVerilog UVM (`tests/uvm`) |
| :--- | :--- | :--- | :--- |
| Test shape | Load an ELF, write inputs, run to halt, read outputs, assert | Sequences drive the core's interfaces while monitors, scoreboards, protocol checkers and lockstep cosim check the run | ELF regressions with lockstep cosim |
| What is checked | End results in memory | Every AXI transaction on both ports (data and protocol), every retired instruction (lockstep against MPACT), interrupts, and end results | Every retired instruction (3-way lockstep against MPACT and Spike: GPR, FPR, vector, tile, CSR and LSU transactions) |
| Backends | MPACT, Verilator, VCS, UVM and FPGA from one test | Verilator and VCS | Verilator and VCS |
| Language | Python | Python | SystemVerilog |
| Python interaction during the run | Through the BFM | Yes: sequences, monitors and scoreboards run alongside the core | No: inputs are staged into the ELF image before the run |
| Checker logic tested without a simulator | n/a | Yes (`tb_unit_test`) | No |

Use **CoralFlow** for kernels and programs whose correctness is visible in
their outputs. One test then runs on every backend, including FPGA.

Use **`coralnpu_dv`** when the test needs to interact with the core while it
runs, or check the interfaces themselves:

- AXI traffic on either port: concurrent or randomized accesses, responses,
  protocol rules, and what the DUT actually puts on the bus, not just what the
  BFM returns;
- interrupts and the core's status pins;
- directed or randomized stimulus combined with instruction-level lockstep in
  the same test;
- new checkers and golden models written quickly in Python and NumPy, and
  unit-tested before they ever see a simulator;
- debugging in Python: a lockstep mismatch is reported at the first diverging
  instruction, with its PC, disassembly and register writes.

Use **SystemVerilog UVM** for large ELF regressions that need the strongest
architectural-state comparison (3-way, including vector, tile and CSR state).

## Architecture

```text
 test (BaseTest phases)
   |  sequences                          |  IrqPulseSequence
   v                                     v
 Sequencer -> AxiDriver -> BFM ----> DUT <---- IrqDriver (io_irq, io_timer_irq,
                                     | |                  io_software_irq)
              AXI slave pins --------+ +-------- AXI master pins (BFM = memory)
                    |                |                  |
           AxiMonitor (write_ap,     |        AxiMonitor (write_ap, read_ap)
           read_ap) + protocol       |        + protocol checker
           checker                   |        = AxiMasterAgent (passive)
                    |                |
     +--------------+-------+        +-- RVVI trace --> RvviMonitor (retire_ap)
     v              v       v        |                        |
 test scoreboards  AxiMemory  Cosim  +-- io_halted/fault/wfi  v
 (golden models)   Scoreboard Score- |   --> HaltMonitor   CosimScoreboard
                              board <--------------------- (lockstep vs MPACT)
```

`CoralNpuEnv` builds, connects, starts and checks these components. A test
picks what it needs through `EnvConfig` and can pass in its own scoreboards:

| `EnvConfig` field | Default | Builds | Checked by `env.check_phase()` |
| :--- | :--- | :--- | :--- |
| (always) | | `AxiSlaveAgent` (driver, sequencer, monitor, protocol checker) | slave-port protocol |
| `cosim` | `True` | `RvviMonitor` + `CosimScoreboard` (needs an ISS and the verification core) | lockstep results |
| `halt_monitor` | `False` | `HaltMonitor` | a clean halt, no fault |
| `irq_agent` | `False` | `IrqAgent` | (drives pins) |
| `master_agent` | `False` | passive `AxiMasterAgent` | master-port protocol |
| `memory_scoreboard` | `False` | `AxiMemoryScoreboard` on both slave-port analysis ports | read data. Only valid while the core doesn't write memory |

| Component | File | UVM equivalent |
| :--- | :--- | :--- |
| `AxiTransaction` | `tb/transaction.py` | `uvm_sequence_item` |
| `AnalysisPort` | `tb/analysis.py` | `uvm_analysis_port` |
| `Sequencer`, sequences | `tb/sequences.py` | `uvm_sequencer`, `uvm_sequence` |
| `AxiDriver`, `AxiSlaveAgent` | `tb/axi_slave_agent.py` | `uvm_driver`, `uvm_agent` (active) |
| `AxiMasterAgent` | `tb/axi_master_agent.py` | `uvm_agent` (passive) |
| `AxiMonitor` | `tb/axi_monitor.py`, `tb/axi_beats.py` | `uvm_monitor` (one class for either AXI port) |
| `AxiProtocolChecker`, `AxiProtocolMonitor` | `tb/axi_protocol.py`, `tb/axi_protocol_monitor.py` | protocol checker (SVA-style rules) |
| `MemoryModel`, `AxiMemoryScoreboard` | `tb/memory_model.py`, `tb/memory_scoreboard.py` | `uvm_scoreboard` with a reference memory |
| `IrqAgent`, `IrqPulseSequence` | `tb/irq_agent.py`, `tb/irq.py` | `uvm_agent` on the interrupt pins |
| `HaltMonitor` | `tb/halt_monitor.py` | `uvm_monitor` on the status pins |
| `RvviMonitor`, `RetiredInsn` | `tb/rvvi_monitor.py`, `tb/retired_insn.py` | `uvm_monitor` on the RVVI trace |
| `LockstepChecker`, `CosimScoreboard` | `tb/lockstep.py`, `tb/cosim.py` | `uvm_scoreboard` with an ISS reference model |
| `CoralNpuEnv`, `EnvConfig` | `tb/env.py` | `uvm_env`, a config object |
| `BaseTest` | `tb/base_test.py` | `uvm_test` (reset, build, connect, run, check and report phases) |

Files whose names don't end in `_monitor`, `_agent` or `_scoreboard`
(`axi_beats.py`, `axi_protocol.py`, `memory_model.py`, `lockstep.py`, `irq.py`,
`isa.py`, `retired_insn.py`, `analysis.py`) hold pure logic with no cocotb
imports, and are unit-tested in `tb_unit_test`.

## Running the tests

```bash
bazel test //tests/cocotb/coralnpu_dv:all                 # Verilator
bazel test --config=vcs //tests/cocotb/coralnpu_dv:all    # VCS (needs VCS and a license)
```

Every suite except `cosim_test` has a VCS twin named `vcs_<suite>_<testcase>`.
It's tagged `vcs`, so it only runs with `--config=vcs`. `cosim_test` is
Verilator-only for now: building the ISS under `--config=vcs` needs Java 11+
on PATH, and the VCS CI image has Java 8.

The directed tests run on two cores: the **verification** core
(`VmeCoreMiniVerificationAxi`, with the RVVI trace) and the **product** core
(`VmeCoreMiniAxi`, the RTL that ships, which uses a different retirement-buffer
mode). Cosim needs RVVI, so it runs on the verification core only.

| Suite | Cores | What it checks |
| :--- | :--- | :--- |
| `tb_unit_test` | none | The pure modules: ISA decoding, retirement unpacking, analysis ports, lockstep rules, AXI beat and byte-address arithmetic, the memory model (including X bytes), the protocol rules, interrupt tables. Also the memory scoreboard's error, X and queue handling, and the IRQ pulse-length check, called directly without a simulator |
| `smoke_test`, `smoke_product_test` | both | The core boots and runs `vwmul` to completion |
| `axi_agent_test`, `axi_agent_product_test` | both | `axi_write_read_back`: writes are read back and seen exactly once by the monitor. `axi_slave_rw_random`: random unaligned DTCM accesses, every read checked by the memory scoreboard. `axi_slave_csr`: control registers, including SLVERR on read-only and unmapped ones. `axi_master_ext_mem`: the core's external-memory traffic on the master port |
| `irq_test`, `irq_product_test` | both | Each interrupt pin is taken once, with the right `mcause` |
| `cosim_test` | verification | RVVI trace ordering; `vwmul` checked by a golden model, by lockstep against MPACT, and by comparing its output with ISS memory |

## Adding a test

1. Add the program under `programs/` and a `coralnpu_v2_binary` for it in
   `BUILD`.
2. Subclass `BaseTest` (or write a `@cocotb.test()` function): load the ELF,
   create a `CoralNpuEnv` with the `EnvConfig` switches the test relies on,
   start sequences, then call `env.check_phase()` and the test's own checks.
   `VwmulCosimTest` in `cosim_test.py` and `irq_test.py` are examples.
3. If the program needs a golden model, write it as a scoreboard with an
   `analysis_export` queue and pass it in `scoreboards=[...]`.
4. Add the testcase to the matching `*_TESTCASES` list in `BUILD`. If it
   doesn't use RVVI, it runs on both cores automatically.

To test another core configuration, add an entry to the `template_rule` map of
Verilator models in `BUILD`.

## Current limitations

- Lockstep compares the PC and integer register writes. Float, vector and
  matrix tile results are checked through memory, and counter CSR reads are
  expected differences.
- Interrupt tests check end results, not lockstep: the ISS can't know on which
  cycle the RTL takes an interrupt.
- On the master port the BFM answers with a fixed latency and always OKAY
  inside its memory model. Backpressure, delays and error injection need a
  reactive agent.
- The protocol checker covers handshake stability, 4 KB crossing, burst
  lengths, response IDs, response timing and completion, and reports X or Z
  on control fields. Data may carry X (VCS is 4-state): the memory scoreboard
  flags X read back from a written byte and skips bytes it never saw written.
  WRAP lengths and exclusive accesses aren't checked.
