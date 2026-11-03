# Constrained-Random Instruction Stream Generation for CoralNPU

## Overview & Motivation

Verification of the CoralNPU core presents challenges that differ from standard in-order or out-of-order processors:

* **Microarchitecture:** CoralNPU uses an in-order, 4-wide dispatch front end. It connects to asymmetric back-end execution units and retires out of order into a retirement buffer (`RetirementBuffer.scala`).
* **Hazard & Contention Hotspots:**
  * Scoreboard tracking for RAW and WAW dependencies across variable-latency units.
  * Structural contention on constrained execution units. Only one Multiply Unit (Mlu) operates per cycle. A non-pipelined Divide Unit (Dvu) applies backpressure. A single Load/Store Unit (Lsu) slot handles memory operations.
  * Serialization at dispatch-group boundaries. Control flow (`jal`, `jalr`), CSR writes (`csrrw`, `csrrs`, `csrrc`), and pipeline fences (`fence.i`) terminate dispatch groups and limit execution to slot 0.
  * Multi-beat bus transactions in the LSU. The 128-bit `dbus` splits boundary-crossing scalar accesses across two beats in the in-order super-slot.

Standard test streams have verification gaps:

1. **Architectural compliance suites (`riscv-tests`):** These uniform single-issue sequences rarely cause dispatch congestion, structural stalls, or retirement buffer reordering.
2. **Unconstrained random fuzzing (such as `core_mini_axi_rand_instr_test`):** Random 32-bit words mostly hit undefined opcodes, branch out of bounds, or trigger illegal memory accesses. They terminate execution after one instruction without exercising multi-cycle pipeline interactions.
3. **Static random binaries (`riscv-dv` replays):** Pre-generated static binaries run without active seed sweeps or lock-step comparison.

The **Constrained-Random Instruction Stream Generator (ISG)** resolves these gaps. It generates short (64 slots by default), self-terminating programs that enforce **straight-line execution invariants** and **sandboxed memory accesses**. Every batch covers 100% of the active instruction alphabet while it exercises back-to-back hazards (see [Dealt-Based Coverage Guarantee](#dealt-based-coverage-guarantee)). The active alphabet excludes privileged and terminating opcodes. Each program runs in lock-step co-simulation against reference instruction set simulators.

```text
+------------------------------------------------+
| Hardware BitPat Decoders                       |
| - DecodeInstruction.table (Scalar Decode.scala)|
| - RvvInstruction.table (Vector RVV table)      |
| - VmeInstruction.table (Matrix Zvt table)      |
+------------------------------------------------+
                        |
                        v
+------------------------------------------------+
| Alphabet Dumper (DecodeTableDump)              |
| -> alphabet_<config>.json                      |
+------------------------------------------------+
                        |
                        v
+------------------------------------------------+     +----------------------+
| Instruction Stream Generator (Python)          | <-- | isg_rules.bzl        |
|  - Dealt partitioning (guaranteed              |     | seed, batch size,    |
|    active-alphabet coverage)                   |     | length, trap rate,   |
|  - Dispatch shaping (15 + 4 RVV + 4 Zvt modes) |     | align mode, shaping  |
|  - Operand, vector & matrix constraint engine  |     +----------------------+
|  - 4096-byte tile shadow & definedness tracker |
|  - Controlled trap injection                   |
+------------------------------------------------+
                        |
                        v
+------------------------------------------------+     +----------------------+
| .S assembly                                    | --> | Source validator     |
|                                                |     | (validator.py)       |
+------------------------------------------------+     +----------------------+
                        |
                        v
+------------------------------------------------+
| coralnpu_v2_binary -> ELF                      |
+------------------------------------------------+
           |                                  |
           v                                  v
+----------------------------+   +------------------------+
| Post-link checks           |   | UVM 3-way lock-step    |
| (postlink.py,              |   | co-simulation          |
|  payload_elf_test.py)      |   | (RVVI vs MPACT M4 vs   |
| - decode vs. alphabet      |   |  Spike)                |
| - encoded invariants       |   |                        |
+----------------------------+   +------------------------+
```

---

## Core Invariants

To make sure that random instruction sequences execute deterministically without early termination or bus faults, operand generation follows mathematical invariants.

### 1. Memory Architecture & Spatial Safety Sandboxing

CoralNPU uses a Harvard-style memory subsystem that separates instruction and data spaces. The ISG does not use physical base addresses. It uses linker symbols instead of hardcoded memory offsets.

* **Memory Map & Interconnect Topology (`core_mini_axi` / `coralnpu_v2`):**
  * *ITCM (`0x00000000` - `0x00002000`, 8 KB):* Read-only memory for the core. It contains `.text`. Instructions execute only from ITCM (or external SRAM at `0x20000000`). CoralNPU does not support instruction fetch from DTCM. Fetch from DTCM falls back to AXI EXTMEM. Store instructions that target ITCM cause bus or memory faults.
  * *DTCM (`0x00010000` - `0x00018000`, 32 KB):* Read/write data memory that contains `.data`, `.bss`, stack, and scratchpad structures.
  * *CSR / Peripheral Aperture (`0x00030000` - `0x00040000`):* MMIO registers.
* **Relocatable ISG Design:**
  * *Symbol Relocation:* The generator emits no hardcoded numerical addresses. All references use relocatable symbols:

    ```assembly
    la  xB,  isg_scratch       # Base pointer for memory fuzzing (.bss in DTCM)
    la  x5,  isg_trap_save      # Base pointer for trap handler log (.bss in DTCM)
    la  x2,  tohost             # HTIF termination mailbox (.htif section in DTCM)
    ```

  * *Linker & Build Macro Parameterization:* Linker scripts (`coralnpu_tcm.ld.tpl`) template `ITCM_ORIGIN` and `DTCM_ORIGIN`. `tests/isg/isg_rules.bzl` provides a `binary_macro` parameter that defaults to `coralnpu_v2_binary`.
* **Base Pointer Selection:** Each program selects a random register $x_b \in \{x1 \dots x31\}$ (`base_reg`, default `x31`). All load and store instructions use $x_b$ as the base address register `rs1`.
* **Scratchpad Allocation:** The prologue writes the 2048-byte `isg_scratch` address into $x_b$. It also exports the register index in the `isg_base_reg` ELF symbol.
* **Destination Register Exclusion:** Payload instructions must not use $x_b$ as the destination register `rd`. All other registers $\{x1 \dots x31\} \setminus \{x_b\}$ remain available as payload operands and destinations. The post-link checker reads `isg_base_reg` from the ELF symbol table. It determines whether an instruction writes a GPR from its encoding (`tests/isg/isa/encoding.py`). It inspects the major opcode and specific subfields rather than a mnemonic list. This check supports new opcodes in known spaces (such as RVV) without code changes. Any instruction in an unclassified opcode space fails verification.
* **Bounded Immediate Offsets:** For an access of size $S \in \{1, 2, 4\}$ bytes, the generator constrains the immediate offset. The entire operand stays within the buffer:
  $$\text{offset} \in [0, 2048 - S]$$
* **Alignment Modes:** CoralNPU `LsuV3` queues commands in a circular reservation station and executes them in order through one super-slot. Generation supports four alignment policies:
  1. *Natural Alignment (`natural`):* $\text{offset} = k \times S$, matching standard RISC-V conventions.
  2. *Unaligned Random (`unaligned`):* Uniform random valid offsets within $[0, 2048 - S]$.
  3. *Bus-Boundary Straddling (`straddle`):* Offsets cross a 16-byte boundary ($\lfloor \text{addr} / 16 \rfloor \neq \lfloor (\text{addr} + S - 1) / 16 \rfloor$). Hardware splits each access into two `dbus` beats (`tx1` and `tx2`).
  4. *Mixed Alignment (`mixed`):* Selects 40% natural, 40% boundary-straddling, and 20% unaligned offsets.

### 2. Constrained Control Flow

Branches are necessary to test branch resolution, dispatch serialization, and pipeline redirects. However, unconstrained branch targets break linear execution.

* **Reflexive Comparison ($rs1 == rs2$):** The generator tests conditional branches (`beq`, `bne`, `blt`, `bge`, `bltu`, `bgeu`). It sets both source registers to the same random register $r \in \{x1 \dots x31\} \setminus \{x_b\}$:
  * `beq`, `bge`, and `bgeu` evaluate as **always taken** ($r == r$, $r \ge r$).
  * `bne`, `blt`, and `bltu` evaluate as **always not taken** ($r \ne r$, $r < r$ is false).
* **Target Invariant (+4):** All conditional branch instructions set their target offset to $+4$. Taken branches jump to the next instruction word. Untaken branches fall through to that same instruction.
* **Direct Jumps (`jal`):** The generator sets the target immediate for `jal` to $+4$.
* **Indirect Jumps (`jalr`):** The generator emits `jalr` as an atomic two-instruction macro:

  ```assembly
  auipc   xT, 0            # xT = current PC
  jalr    xD, 8(xT)        # Jump to instruction immediately following jalr
  ```

  The temporary register $xT \in \{x1 \dots x31\} \setminus \{x_b\}$ is distinct from $x_b$.

### 3. CSR Sandboxing

`tests/isg/gen/constraints.py` defines the CSR policy. The generator, the source validator, and the post-link checker enforce this policy.

* **Instruction Forms:** The generator creates all six Zicsr instructions: `csrrw`, `csrrs`, `csrrc`, and their immediate forms `csrrwi`, `csrrsi`, `csrrci`. Decoder BitPats use wildcards for `funct3[2]`, so the hardware alphabet lists only register forms. The generator splits each entry into register and immediate forms so dealt partitioning covers both.
* **Write Access (`SAFE_WRITABLE_CSRS_*`):** The generator permits writes only to registers that do not change execution privilege:
  * `0x001` (`fflags`), `0x002` (`frm`), `0x003` (`fcsr`), `0x009` (`vxsat`), and `0x00a` (`vxrm`).
  * `0x340` (`mscratch`), **only with traps disabled**. With traps enabled, `mscratch` holds the save-area pointer for the trap handler. The payload never writes to it.
* **Read Access (`SAFE_READABLE_CSRS`):** Any instruction with `rd != x0` reads the previous CSR value. Therefore, the CSR must return identical values in RTL, MPACT, and Spike: `misa`, `mie`, `mtvec`, `mscratch`, `mepc`, `mcause`, `mip`, `frm`, `vstart`, `vxrm`, `vl`, `vtype`, `vlenb`, and `mtype`.
  * `mip` shows pending interrupts. Interrupts can depend on cycle timing in RTL, but not in an ISS. `mip` is readable only because ISG programs run without active interrupt sources. CoralNPU operates as an accelerator rather than a microcontroller, and ISG does not target interrupts.
  * Programs can read `mepc` and `mcause` before the first trap, and `mscratch` with traps disabled. These reads return reset values. RTL, MPACT, and Spike must agree on these reset values.
  * `fflags`, `fcsr`, and `vxsat` are writable but not readable (see Anomaly 3). Writes to these registers must use `rd = x0`.
  * `fflags`, `fcsr`, and `vxsat` support only full overwrites (`csrrw` and `csrrwi`). Set or clear instructions (`csrrs`, `csrrc`, and immediate forms) fold diverging accrued flags into the written value, which triggers co-simulation mismatches during writeback.
  * `mtval` is not readable (see Anomaly 1).
* The generator excludes writes to execution-control or privilege-changing CSRs (`mstatus`, `satp`, `mie`, `mtvec`).
* **Floating-Point CSR Coverage:** Random writes to `frm` and full overwrites of `fflags` and `fcsr` interleave with floating-point arithmetic. Every floating-point instruction uses a static rounding mode. Therefore, arbitrary `frm` values (including reserved encodings) do not affect arithmetic results. Reading `frm` checks that RTL and ISS models agree on its architectural value.

### 4. Controlled Trap Generation & `mscratch` Handling

The CoralNPU ISG exercises the core trap handling pipeline and maintains deterministic execution.

* **Trap Sources:** The generator injects undefined opcodes (from `undef` patterns in the Chisel decoder) and `ecall` instructions.
* **Trap Vectoring:** The prologue sets `mtvec` to Direct mode pointing to the test trap handler `isg_trap_handler`.
* **Zero-Register-Overhead Trap Handler:** The trap handler uses the standard RISC-V `csrrw` swap idiom on `mscratch`. This saves and restores temporary registers without reserving general-purpose registers:

  ```assembly
  # mscratch points to isg_trap_save:
  #   [0] x6  [4] x7  [8] trap count  [16+] {mcause, mepc} log (bounded)
  .balign 64
  isg_trap_handler:
      csrrw   x5, mscratch, x5        # x5 = &isg_trap_save, mscratch = saved x5
      sw      x6, 0(x5)               # Spill working register x6
      sw      x7, 4(x5)               # Spill working register x7

      lw      x6, 8(x5)               # x6 = trap count
      addi    x7, x6, 1
      sw      x7, 8(x5)               # Increment trap count
      li      x7, TRAP_LOG_MAX_ENTRIES
      bgeu    x6, x7, 9f              # Log full: count, but do not log
      slli    x6, x6, 3               # x6 = count * TRAP_LOG_ENTRY_SIZE (8)
      add     x6, x6, x5              # x6 = &isg_trap_save + count * 8
      csrr    x7, mcause
      sw      x7, 16(x6)              # Log mcause
      csrr    x7, mepc
      sw      x7, 20(x6)              # Log mepc
  9:
      csrr    x6, mepc
      addi    x6, x6, 4               # mepc += 4 (skip faulting instruction)
      csrw    mepc, x6

      lw      x6, 0(x5)               # Restore x6
      lw      x7, 4(x5)               # Restore x7
      csrrw   x5, mscratch, x5        # Restore x5 and reset mscratch pointer
      mret
  ```

* **Payload Register Allocation:** Because the trap handler preserves all registers, the payload retains access to all general-purpose registers except $x_b$.
* **CSR Exclusion:** With trap generation enabled (`trap_rate > 0` or `shaping = "trap_storm"`), the generator removes `mscratch` from the writable CSR set. This protects the save-area pointer.
* **Trap Verification:** The epilogue compares the observed trap count in `isg_trap_save` against the expected count from code generation. This checks that all injected traps executed before the test writes PASS to `tohost`.

### 5. Architectural State Normalization

To avoid false mismatches from uninitialized state during lock-step co-simulation, the test environment normalizes initial state:

* The `_start` entry point clears `.bss` (which holds `isg_scratch` and `isg_trap_save`). A word-store loop clears memory to the word-aligned boundary, and a byte-store loop clears any remaining tail. The linker script aligns `__bss_start__` to 16 bytes. ISG `_start` overrides the CRT weak `_start` symbol, and the ELF loader does not populate NOBITS sections.
* The prologue clears all non-base GPRs in $\{x1 \dots x31\} \setminus \{x_b\}$ to zero (`li r, 0`).
* The prologue clears floating-point registers `f0` through `f31` to zero (`fmv.w.x fN, x0`).
* The prologue clears `fcsr` to reset dynamic rounding modes and sticky accrued flags.
* The prologue initializes `mstatus.FS = Initial` to enable floating-point execution.
* For vector configurations, the prologue sets `mstatus.VS = Initial` (`0x200`) and clears vector registers `v0` through `v31` to zero (`vmv.v.i vN, 0`).

---

## Architectural Coupling: Chisel Decoder as Source of Truth

To prevent coverage drift as the processor changes, tooling extracts the instruction alphabet automatically from `hdl/chisel/src/coralnpu/scalar/Decode.scala` and `hdl/chisel/src/coralnpu/rvv/RvvInstruction.scala`.

```text
hdl/chisel/src/coralnpu/scalar/Decode.scala
hdl/chisel/src/coralnpu/rvv/RvvInstruction.scala
  └── DecodeInstruction.table(p: Parameters): Seq[(String, BitPat)]
            │
            ├──> Chisel Hardware Elaboration (d.elements.foreach / BitPat matching)
            │
            └──> DecodeTableDump (scala_binary)
                      │
                      v
                 alphabet_<config>.json (name, mask, match, pattern)
                      │
                      v
                 Python ISG Generator & Post-Link Validator
```

1. **First-Class Decoder Table:** `DecodeInstruction.table(p: Parameters)` provides the supported `(mnemonic, BitPat)` sequence. Core configuration parameters (`xlen`, `enableFloat`, `enableRvv`, `enableZfbfmin`) select the entries.
2. **Bundle Reflection:** The Chisel hardware decoder iterates over `DecodedInstruction` bundle fields, driving `field := table.get(name).map(op === _).getOrElse(false.B)`. Hardware decode logic and verification tooling share identical definitions.
3. **Automated Extraction:** `DecodeTableDump` instantiates the table for target configurations and outputs `alphabet_<config>.json`. This file contains `(mask, match)` pairs and CSR address lists (`CsrAddress.all`).
4. **Alphabet Consistency Checks:** `decode_probe_test.py` checks the dumped alphabet:
  * Every `match` value fits within its `mask`.
  * Each entry decodes uniquely.
  * Known illegal words (such as `0x00000000` and `0x0000007b`) match no entry.
  * All CSR addresses are unique.
  The post-link checker (`postlink.py`) decodes each linked payload word against this same table.

---

## Dealt Partitioning & Dispatch Shaping

### Dealt-Based Coverage Guarantee

With uniform random generation, covering an alphabet of size $M$ within short programs requires impractically large tests. The ISG guarantees full coverage with **Dealt-Based Partitioning**:

* A batch contains $B$ test programs ($B = 32$ for baseline regression).
* Each program $i \in [0, B - 1]$ receives a deterministic dealt cover:
  $$\text{dealtCover}(i) = \{ \text{alphabet}[j] \mid j \equiv i \pmod B \}$$
* Program $i$ distributes its dealt cover across the instruction stream. The union of all programs in the batch covers 100% of the active alphabet:
  $$\bigcup_{i=0}^{B-1} \text{dealtCover}(i) = \text{alphabet}$$
* The generator fills the remaining program slots according to the active dispatch-shaping profile.
* The active alphabet contains the dumped decoder alphabet without privileged or terminating opcodes (`mret`, `wfi`, `ebreak`, `mpause`, `ecall`). The generator expands each `csrr*` entry into both register and immediate forms.

### CoralNPU Dispatch-Pressure Shaping

The generator structures instruction streams to target CoralNPU structural bottlenecks:

| Shaping Profile | Instruction Biasing | Targeted Microarchitectural Structure |
|---|---|---|
| `uniform` | Equal probability across alphabet | Baseline functional verification |
| `mlu_contention` | Clusters of `mul`, `mulh`, `mulhu`, `mulhsu` with 1-3 ALU ops | 4-to-1 `Mlu` dispatch arbiter backpressure and pipeline occupancy |
| `dvu_backpressure`| Clusters of `div`, `divu`, `rem`, `remu` | Iterative Dvu stalls and dispatch hold-offs |
| `lsu_serial` | Sequential `lw`, `sw`, `lh`, `sh`, `lb`, `sb` | In-order LSU reservation station and super-slot throughput |
| `lsu_straddle` | Multi-byte loads and stores crossing 16-byte boundaries | Two-beat `dbus` transfer splitting (`tx1`/`tx2`) and byte steering |
| `retire_reorder` | Interleaved multi-cycle ops (`div`) and 1-cycle ALU | Out-of-order retirement buffer reordering and tag release |
| `scoreboard_raw`| Tight producer-consumer register dependency chains | Register forwarding bypass and RAW/WAW hazard stalls |
| `dispatch_fragment` | Interspersed `fence*`, `csrr*`, and jump macros | Slot-0 restrictions and dispatch-group serialization |
| `trap_storm` | Clustered illegal encodings and `ecall` instructions | Pipeline flushes and exception recovery |
| `writeback_contention` | Simultaneous writeback collisions from MLU, DVU, and FPU | Shared scalar writeback arbiter (`mluDvuInputs`) |
| `lsu_stlf` | Paired stores and loads with matching or sub-word offsets | Back-to-back DTCM bank turnaround and sub-word byte-mask aliasing |
| `rob_saturation` | Head-of-line iterative divider followed by independent ALUs | Circular ROB capacity stalls and 8-lane commit bursts |
| `fetch_reorder` | Clustered forward branches and jump macros across 16-byte lines | `UncachedFetch` redirect flushes and `FetchReorderBuffer` reissues |
| `mixed` | Permutation queue cycling through profiles | Multi-hazard stress without starvation |
| `distributed` | Deterministic round-robin profile assignment across batches | Maximum profile diversity across batch tranches |

---

## RISC-V Vector Extension (zve32f) Support

For vector configurations (`rvv_core_mini_axi`), the ISG supports the RISC-V Vector `zve32f` extension and `Zvfbfmin`/`Zvfbfwma` BF16 vector extensions (524 vector instructions):

### 1. Vector Microarchitecture & Parameters

* **Hardware Parameters:** `VLEN = 128` bits and `ELEN = 32` bits. Hardware supports vector register groups $LMUL \in \{1/4, 1/2, 1, 2, 4, 8\}$ and element widths $SEW \in \{8, 16, 32\}$.
* **Execution & Dispatch:** The front end dispatches vector instructions through a 1-wide vector issue port to `RvvCore`. Instructions retire out of order into the retirement buffer.
* **Memory Subsystem:** Vector loads and stores issue from `LsuV3` across the 128-bit `dbus`. Hardware applies byte masking for unit-stride, strided, and indexed memory operations.

### 2. Dynamic Vector State Tracking

Valid RISC-V vector execution requires stateful tracking of configuration registers:

* **Virtual State Tracking:** The generator maintains a compile-time model of `(sew, lmul, vl, vtype)` in `tests/isg/gen/rvv_constraints.py`.
* **Dynamic Configuration Synthesis:** When a candidate instruction requires specific element widths or register groups, the generator synthesizes `vsetvli` or `vsetivli` instructions to establish valid state.
* **Architectural Normalization:** Configurations set tail and mask policies to tail-agnostic and mask-agnostic (`ta`, `ma`). This maintains deterministic equivalence across RTL, MPACT, and Spike.

### 3. Vector Memory Sandboxing & Hazard Prevention

* **Footprint Calculation:** For vector loads and stores, the generator computes the total memory span:
  $$\text{footprint} = \text{max}(0, (\text{vl} - 1) \times \text{stride}) + \text{elem\_bytes}$$
  All memory operations ensure that $\text{offset} + \text{footprint} \le 2048$ within `isg_scratch`.
* **Mask Register Protection:** For masked vector instructions, destination registers must not overwrite mask register `v0`.
* **Overlap Invariants:** Widening and narrowing instructions follow standard RISC-V register overlap rules. Destination groups cannot overlap source operands when element sizes differ.

### 4. Vector Dispatch-Pressure Shaping

Four dedicated vector shaping profiles target vector execution and memory structures:

| Shaping Profile | Instruction Biasing | Targeted Microarchitectural Structure |
|---|---|---|
| `rvv_chaining` | Sequential vector RAW dependency chains | Vector register scoreboard forwarding and chaining |
| `rvv_config_churn` | Alternating `vsetvli` with diverse SEW and LMUL | Vector configuration decode and pipeline flush logic |
| `rvv_lsu_straddle` | Vector loads and stores crossing 16-byte boundaries | Multi-beat vector LSU transfers across 16-byte `dbus` lines |
| `rvv_cross_domain` | Interleaved scalar and vector moves or reductions | Scalar-to-vector synchronization and cross-domain stalls |

### 5. Vector State Normalization

* The prologue initializes `mstatus.VS = Initial` (`0x200`) to enable vector instructions.
* The prologue clears all 32 vector registers `v0` through `v31` to zero using `vsetvli t0, x0, e32, m1, ta, ma` followed by `vmv.v.i vN, 0`.

### 6. Vector-Matrix (Zvt) Dispatch-Pressure Shaping

Four dedicated matrix shaping profiles stress the Vector-Matrix Extension coprocessor pipelines, configuration registers, tile memory, and execution units:

| Shaping Profile | Instruction Biasing | Targeted Microarchitectural Structure |
|---|---|---|
| `zvt_accumulate` | Back-to-back matrix multiplies (`vtmmu`, `vtmms`, `vtfmm`) into accumulator tiles with interleaved `vtmv.v.t` reads | Matrix multiply accumulation pipelines, tile hazard bypass networks, and accumulator forwarding |
| `zvt_config_churn` | Rapid matrix configuration switching (`msetmtype`, `msetmtypei`, `msettn`, `msettm`, `msettk`) interleaved with tile ops | Matrix configuration decode registers, hardware-derived LMUL updates, and epoch pipeline serialization |
| `zvt_lsu_contention` | Tile loads and stores (`vtle8`/`vtse8`, `vtle16`/`vtse16`, `vtle32`/`vtse32`) interleaved with memory ops | Shared memory crossbar, AXI interconnect contention, multi-beat tile burst sequencing, and STLF |
| `zvt_mixed` | Balanced mixture of matrix configurations, tile memory transfers, matrix arithmetic, and vector/scalar operations | Full end-to-end multi-domain coprocessor concurrency and hazard resolution |

### 7. Tile Shadow Memory Model & Matrix State Normalization

* **4096-Byte Tile Shadow Model:** The generator maintains a virtual 4096-byte tile shadow memory model (`TileShadow`). This model tracks per-byte definedness and poison state across TE=16 elements and four physical tiles (`mt0`..`mt3`).
* **Tile Punning Layout:** The model maps row and column addresses under element widths (`TEW = 8, 16, 32`) to physical byte offsets. Writing a tile in one `TEW` (for example, `vtle8`) and reading in another (for example, `vtmv.v.t`) reads initialized data.
* **Epoch Protection:** Operations within a matrix epoch enforce the hardware-derived LMUL relationship (`LMUL = 1` for SEW8, `LMUL = 2` for SEW16, `LMUL = 4` for SEW32). Any interleaved vector operation that violates epoch safety or `vl != 16` triggers an automated epoch closure sequence (`msetmtypei sew=32, mtwiden=0`).
* **Prologue Normalization:** When matrix generation is active, the prologue opens an epoch with `msetmtypei sew=32, mtwiden=1`. It zeroes all four `TEW32` tiles (`mt0`..`mt3`) with `vtzero` and closes the epoch. This sequence prevents power-on X-state divergence between RTL and reference models.
* **Epilogue Observation Flush:** The epilogue walks all defined tile rows and flushes them into vector registers (`vtmv.v.t`). This flush makes tile results observable on RVVI and verifies every tile modification against the MPACT model.

---

## Mathematical Coverage Closure

The generator provides mathematical coverage guarantees for the instruction alphabet and dispatch-shaping profiles (`tests/isg/validate/coverage.py`):

* **Algebraic Partition:** With alphabet size $M$ and batch size $B$, program capacity is $P \ge \lceil M / B \rceil$.
* **Balanced Bucket Assignment:** The generator distributes dealt instructions across programs with round-robin bucket assignment:
  $$k_i = \begin{cases} \lceil M / B \rceil & \text{if } i < (M \bmod B) \\ \lfloor M / B \rfloor & \text{otherwise} \end{cases}$$
  This distribution covers every opcode across batch tranches and avoids capacity skew.
* **Complete Opcode and Shape Closure:** The batch validator checks coverage:
  $$\bigcup_{i=0}^{B-1} \text{Opcodes}(P_i) = \text{Alphabet}, \quad \bigcup_{i=0}^{B-1} \text{Shape}(P_i) = \text{ShapingProfiles}$$
  Any coverage shortfall terminates execution before simulation.

---

## Build System & Verification Flow

### Hybrid Bazel Generation Flow

The generator integrates into Bazel to provide test streams while maintaining build hermeticity and test caching:

1. **`isg_program` Macro:** Runs the Python generator in a Bazel action (`isg_asm_gen` rule) to produce the `.S` assembly file. It then runs the source validator (`validator.py`) on the assembly text. The build fails on any validation error. The macro accepts parameters for payload length, shaping profile, trap rate, and RNG seed.
2. **`coralnpu_v2_binary` Macro:** Compiles `.S` files into bare-metal ELF binaries with the hermetic RISC-V toolchain. It links against the default memory layout (`toolchain/coralnpu_tcm.ld.tpl`).
3. **Post-Link Check (`<batch>_postlink_test`):** Reads linked instruction words between `isg_payload_start` and `isg_payload_end`. It decodes each word against the hardware alphabet and rechecks memory, branch, jump, CSR, and rounding-mode invariants. This verifies that assembler or linker passes (such as pseudo-op expansion, relaxation, or compression) did not violate invariants. With traps enabled, the checker accepts only approved stimulus words (`ILLEGAL_STIMULUS_WORDS`: `0x0000007b`, `0x00000000`, `0x0000002b`, as defined in `traps.ILLEGAL_WORDS`).
4. **Payload/ELF Consistency (`<batch>_payload_elf_test`):** For each batch program, this test verifies that the linked payload contains one word per source line. It also verifies that each word decodes to the source mnemonic.
5. **Execution Tiers:**
  * **Tier A (Fixed Regression Tranche):** Uses a pinned seed (`seed = "20260921"`) to generate 32 programs. This tranche is deterministic, fully cached, and executes during every regression pass.
  * **Tier B (Fresh CI Tranche):** Seed driven by Bazel build setting `--//tests/isg:isg_seed`. In CI, passing `--//tests/isg:isg_seed=run-${GITHUB_RUN_ID}` invalidates previous outputs and generates 50 new test binaries. Locally, the default seed preserves incremental caching.
6. **Batched Execution (`isg_batch` Macro):** Instantiates `isg_program` per binary and registers `<batch>_verilator`, `<batch>_vcs`, and `<batch>_uvm` (`uvm_batch = False`, because `isg_coralflow_test.py` invokes `fixture.run_batch` directly). Each backend runs all batch ELFs in one simulator process, amortizing startup overhead and license checkouts.
7. **Subset Filtering & Per-Program Triage:** Pass `--test_filter=<prog_1>,<prog_2>` to `<batch>_uvm` to replay selected ELFs inside one simulation. `isg_batch` also registers `manual`-tagged `<batch>_<k>_<backend>` targets that compile and run a single binary:

   ```bash
   bazel test --//tests/isg:isg_seed=run-12345 //tests/isg:isg_ci_50_017_uvm
   ```

### 3-Way Lock-Step Co-Simulation Oracle

Tests execute in the UVM co-simulation environment (`tests/uvm/`):

* **Retirement Interface (RVVI):** The default UVM DUT is `VmeCoreMiniVerificationAxi` (`RvvCoreMiniVerificationAxi` with `--//tests/uvm:dut=rvv`). It exports retirement signals across up to 8 lanes per cycle. These signals include `valid`, `pc_rdata`, `insn`, `x_wb`, `x_wdata`, `csr_wb`, and `csr`.
* **Reference Models:**
  * **MPACT-Sim:** Architectural instruction set simulator stepped on every retired instruction.
  * **Spike (`riscv-isa-sim`):** Reference simulator connected via DPI-C.
* **Lock-Step Checking:** `coralnpu_cosim_checker_pkg.sv` compares destination registers (GPR, FPR, VPR) and CSR state at every instruction retirement boundary.
* **Dirty Register Masking:** Dynamic taint tracking identifies registers that read variable-latency cycle counters (`mcycle`, `minstret`). It masks these registers to prevent false mismatch reports.

---

## CI Automation & Continuous Stress Testing

The ISG suite provides automated test runners for stress testing and regression verification:

### CI Tranche Runner (`run_ci_tranche.py`)

The CI tranche runner (`//tests/isg:ci_runner`) executes dynamic test tranches in continuous integration:

* Generates 50 pseudo-random binaries across all active shaping modes, mixed memory alignment, and architectural traps.
* Verifies 100% opcode and shape coverage closure before starting simulation.
* Runs 3-way lock-step co-simulation across CoralNPU RTL, MPACT-Sim, and Spike.
* Extracts failing program names from UVM logs and prints pinned-seed reproduction commands.

### Continuous Hammer Stress Runner (`run_hammer.py`)

The hammer stress runner (`//tests/isg:hammer_runner`) executes soak tests across fresh random seeds:

* Cycles fresh tranches with configurable duration (`--duration-minutes <M>` or `--continuous`) and tranche limits (`--max-tranches <N>`).
* Supports custom batch targets (`--target`), batch sizes (`--batch-size`), and fail-fast control (`--stop-on-fail` or `--no-stop-on-fail`).
* Extracts failing binaries from batch logs, prints single-target and filtered-batch reproduction commands, and writes optional JSON reports (`--output-json`).

---

## Triage & Debugging Workflow

Follow these steps to isolate and debug a failing ISG tranche:

1. **Identify the Failing Binary:** `coralnpu_regression_test` wraps each program in `--- STARTING TEST: isg_ci_50_XXX.elf ---` markers. On failure, `UvmTestFixture` writes `uvm_sim_error_*.log` to `TEST_UNDECLARED_OUTPUTS_DIR` (`test.outputs/outputs.zip`), and the runners print the failing target.
2. **Reproduce the Failure:** Re-run the single program target (compiles one ELF) or filter the batch target:

   ```bash
   bazel test --//tests/isg:isg_seed=<failing_seed> \
              //tests/isg:isg_ci_50_017_uvm

   bazel test --//tests/isg:isg_seed=<failing_seed> \
              --test_filter=isg_ci_50_017 \
              //tests/isg:isg_ci_50_uvm
   ```

3. **Inspect Artifacts:** Normal test runs suppress per-program generation, validation, and simulation output. Pass `--//tests/isg:isg_verbose=true`, `--test_env=ISG_VERBOSE=1`, or `--test_env=CORALFLOW_VERBOSE=1` for verbose traces, and inspect `test.outputs/outputs.zip`.
4. **Run VCS or Capture Waveforms:** Select VCS UVM (`--define uvm_simulator=vcs`), capture waveforms (`CORALFLOW_TRACE`), or run batched VCS Cocotb (`--config=vcs`):

   ```bash
   bazel test --define uvm_simulator=vcs \
              --action_env=PATH --host_action_env=PATH \
              --test_env=CORALFLOW_TRACE=/tmp/isg_017.fsdb \
              --//tests/isg:isg_seed=<failing_seed> \
              //tests/isg:isg_ci_50_017_uvm

   bazel test --config=vcs \
              --//tests/isg:isg_seed=<failing_seed> \
              //tests/isg:isg_ci_50_vcs
   ```

5. **Promote to Regression:** Add the failing seed to `tests/isg/BUILD` to keep it in the permanent regression suite.

---

## Hardware & Verification Anomalies (Reconciliation Log)

This log records hardware and simulator behaviors that diverge or require generator constraints for co-simulation.

### Anomaly 1: mtval Exception Value Divergence on Illegal Instructions

* **Observation:** When an illegal instruction exception occurs (`mcause = 2`, such as undefined word `0x0000007b`):
  * CoralNPU RTL writes the 32-bit faulting instruction word (`0x0000007b`) into `mtval` (`0x343`) in `FaultManager.scala:148`.
  * MPACT leaves `mtval` as `0x00000000`.
  * Both behaviors comply with the RISC-V Privileged Architecture Specification v1.12, Section 3.1.16. The specification permits setting `mtval` to zero or to the faulting instruction bits.
* **Formal Ground Truth (Sail RISC-V):**
  * The formal Sail RISC-V specification (`model/postlude/step.sail`, `model/sys/sys_control.sail`, `model/core/platform_config.sail`) defines writing the faulting opcode as a platform configuration option:

    ```sail
    let illegal_instruction_writes_xtval : bool = config base.xtval_nonzero.illegal_instruction
    ```

  * In Sail's default platform configuration (`config/config.json.in`), `base.xtval_nonzero.illegal_instruction` is **`true`**.
  * Therefore, **CoralNPU RTL matches the default Sail formal model**. MPACT implements the alternative specification option (`illegal_instruction = false`).
* **Co-Simulation Discrepancy:** If an instruction reads `mtval` via `csrrw`, `csrrs`, or `csrrc`, RTL returns `0x0000007b` and MPACT returns `0x00000000`. This divergence causes a `3WAY_COSIM_MISMATCH`.
* **Current ISG Mitigation:** The ISG defines `SAFE_READABLE_CSRS` in `tests/isg/gen/constraints.py` and excludes `mtval` (`0x343`) from random read accesses.
* **Potential Long-Term Solutions:**
  1. *Simulator Alignment:* Configure MPACT to capture faulting instruction bits in `mtval` on illegal instructions, matching Sail and RTL.
  2. *Co-Simulation Checker Masking:* Update the SystemVerilog lockstep checker (`coralnpu_cosim_checker_pkg.sv`) to mask `mtval` comparison when `mcause == 2`.
  3. *ISG Generator Exclusion (Retained):* Keep `mtval` excluded from `SAFE_READABLE_CSRS` so co-simulation passes without changes to external tools.

### Anomaly 2: Dynamic Rounding Mode (`dyn`) Illegal Instruction Divergence with Invalid `fcsr.frm`

* **Observation:** The RISC-V Unprivileged Specification (v20191213, Section 11.2) defines dynamic rounding (`dyn`, `rm = 7`). Such instructions must use the mode in `fcsr.frm` (bits 7:5). If `fcsr.frm` contains an invalid value (5, 6, or 7):
  * **Architectural Requirement:** Any instruction executed with `rm = 7` when `fcsr.frm` is invalid must raise an illegal instruction exception (`mcause = 2`).
  * **CoralNPU Hardware Behavior:** Hardware RTL implements this check in `FloatCoreInterface.scala:72-76`:

    ```scala
    val illegalRm = rm === 7.U && (frm === 5.U || frm === 6.U || frm === 7.U)
    ```

    When `illegalRm` is high, RTL decodes the instruction as illegal and generates a trap.
  * **Reference ISS (MPACT) Behavior:** In `riscv_instruction_helpers.h:500`, MPACT logs an internal error message. It does not raise an illegal instruction exception, and continues simulation with default rounding.
* **Co-Simulation Discrepancy:** When the ISG generated floating-point instructions with dynamic rounding mode (`dyn`) and random `fcsr.frm` values, RTL generated an illegal instruction trap. MPACT continued simulation without trapping, causing a co-simulation mismatch.
* **ISG Resolution:** In `tests/isg/gen/constraints.py`, instruction synthesis for all floating-point operations with rounding mode fields uses a static rounding mode, never `dyn`. `ROUNDING_MODES` is currently restricted to `["rne"]`. Static `rdn` and `rup` expose a defect in the reference ISS: host rounding modes leak into subsequent vector floating-point operations and cause false mismatches. After resolution of that defect, re-enable `rtz`, `rdn`, `rup`, and `rmm`.

### Anomaly 3: Floating-Point Accrued Exception Flag (`fflags` / `fcsr` Inexact `NX`) Divergence

* **Observation:** IEEE 754 floating-point operations set sticky exception flags in `fcsr` and `fflags`. These flags include NX (Inexact), UF (Underflow), OF (Overflow), DZ (Divide by Zero), and NV (Invalid Operation).
  * Some operations (such as square root `fsqrt.s`) set the inexact flag (`NX`, bit 0) in CoralNPU hardware according to IEEE 754-2008.
  * Host C++ standard library functions in the reference ISS (MPACT) do not emulate inexact flag accumulation consistently across all operand ranges.
* **Co-Simulation Discrepancy:** An ISG program read `fcsr` (`0x003`) or `fflags` (`0x001`) via `csrrs rd, fcsr, rs1`. RTL retired with `fcsr = 0x1` (`NX` set), whereas MPACT retired with `fcsr = 0x0`. This difference caused a false CSR retirement mismatch.
* **ISG Resolution:** `tests/isg/gen/constraints.py` excludes `0x001` (`fflags`) and `0x003` (`fcsr`) from `SAFE_READABLE_CSRS`. They remain in the writable set. Random overwrites (`csrrw` and `csrrwi`) interleave with floating-point arithmetic, but they always use `rd = x0`. This avoids reading diverging previous values. The generator does not use set or clear forms (`csrrs` and `csrrc`) on these CSRs. Those forms fold diverging previous flags into the written value (for example, `csrrc x0, fcsr, x7` produced RTL `0x10` versus MPACT `0x0`). The source validator and post-link checker reject any non-`x0` destination for these CSRs. Directed tests check flag updates and interlocks (`core_mini_axi_float_csr_test` and `core_mini_axi_frm_test`).

### Anomaly 4: Scalar `Zfbfmin` Static Rounding Mode & NaN-Boxing Semantics

* **Observation:** CoralNPU RTL, MPACT (`coralnpu_v2` and `coralnpu_m3`), and Spike implement `RV32F` (26 instructions) and scalar `Zfbfmin`. The `Zfbfmin` set includes `flh`, `fsh`, `fcvt.s.bf16`, `fcvt.bf16.s`, `fmv.x.h`, and `fmv.h.x`.
  * `FloatInstruction.table(p)` in `FloatCoreInterface.scala` exports the six `Zfbfmin` instructions when `p.enableZfbfmin` is true.
  * `fcvt.bf16.s` carries a 3-bit rounding mode (`rm`) field and requires a static rounding mode (see Anomaly 2). `fcvt.s.bf16` is always exact and uses two operands (`fcvt.s.bf16 fd, fs1`).
* **ISG Resolution:** `DecodeTableDump.scala` exports all 32 scalar floating-point instructions (`RV32F` plus `Zfbfmin`). `tests/isg/gen/constraints.py` synthesizes `flh` and `fsh` as 2-byte memory accesses. It synthesizes `fcvt.bf16.s` with a static rounding mode from `ROUNDING_MODES` and `fcvt.s.bf16` as a two-operand conversion. It synthesizes `fmv.x.h` and `fmv.h.x` as cross-domain moves. The source validator and post-link checker verify `flh` and `fsh` bounds and `fcvt.bf16.s` static rounding modes.

### Anomaly 5: Debug Scratch CSR Divergence (`dscratch0`) and `mscratch` Save Area Preservation

* **Observation:**
  1. *Debug CSRs:* Debug registers `dscratch0` (`0x7b2`) and `dscratch1` (`0x7b3`) exist in CoralNPU RTL and reset to `0x00000000`. In MPACT, `0x7b2` lacks a mapping or initializes to `0x0000ffdf` for semihosting. Random reads or writes to `0x7b2` cause errors or value mismatches.
  2. *`mscratch` Save Area:* The trap handler requires `mscratch` (`0x340`) to point to `isg_trap_save`. If a payload instruction writes to `mscratch` during a test with active traps, subsequent traps corrupt memory.
* **ISG Resolution:**
  1. Constraints exclude `0x7b2` and `0x7b3` from all CSR pools.
  2. `mscratch` belongs only to `SAFE_WRITABLE_CSRS_NO_TRAP`. In trapping mode, the payload never writes to `mscratch`. The source validator and post-link checker reject any write to `mscratch`.

### Anomaly 6: Spike ISS Support for Zvt Matrix Extension (Draft 0.3 vs Draft 0.4 Reconciliation)

* **Observation:** The RISC-V reference simulator (Spike / `riscv-isa-sim`) implements `RV32IMAFCB` and RVV 1.0. Upstream Spike supports the Vector-Matrix Extension (`ext_zvtbase`, `ext_zvt16t`, `ext_zvt8e`, `ext_zvt16e`, `ext_zvti8i32mm`, `ext_zvtfmm`, `ext_zvtbf16fmm`). However, Spike uses Draft 0.4 encodings under custom opcode `0x0B` (`ROCC` / `custom-0`). CoralNPU RTL and MPACT implement Draft 0.3, which uses opcode `0x77` (`OP-VE`) and `LOAD-FP` / `STORE-FP` (`0x07` and `0x27`).
* **Co-Simulation Discrepancy:** Without instruction adaptation, Spike decoded CoralNPU Draft 0.3 opcodes as illegal instructions. This difference prevented unified three-way lockstep co-simulation across RTL, MPACT, and Spike for VME workloads. In addition, executing tile or matmul operations without active tile dimensions (`tn`, `tm`, `tk`) triggered RTL decode check failures.
* **Resolution:**
  1. *Spike Custom Instruction Adapter:* `sw/coralnpu_sim/spike_simulator.cc` and `spike_simulator.h` configure Spike with all Zvt extension flags (`_zvtbase_zvt16t_zvt8e_zvt16e_zvti8i32mm_zvtfmm_zvtbf16fmm`). A runtime translator maps CoralNPU Draft 0.3 opcodes (`0x77` `OP-VE` matmuls, `OP-V` config/tile ops, and tile loads/stores) to Draft 0.4 `0x0B` encodings. It also maintains architectural tile state and TSS addressing in lockstep with RTL and MPACT.
  2. *Hardware & UVM Co-Simulation Fixes:*
    * Added `+define+ZVTBF16FMM_ON` to both verilator and VCS VME targets in `tests/uvm/BUILD` and `Core.scala`, ensuring BF16 matmuls (`vtfmm.alt.tvv`) generate complete uop sequences and assert `peCmdVld`.
    * In `hdl/chisel/src/coralnpu/RetirementBuffer.scala`, architectural `mtype` tracking is registered per ROB tag, ensuring accurate retirement tracking across RVVI during rapid configuration transitions.
  3. *ISG Dimension Legality Constraints:* In `tests/isg/gen/zvt_constraints.py`, instruction synthesis sets non-zero tile dimensions (`tn > 0`, `tm > 0`, `tk > 0`) via `msettn`, `msettm`, and `msettk`. It sets these dimensions before any tile (`vtzero`, `vtmv.t.v`) or matmul instruction to prevent `check_tn` and `check_tm` decode failures.
  4. *Unified 3-Way Co-Simulation:* All VME targets have been removed from `rules/uvm_denylist.bzl:SPIKE_DENYLIST`. Unified 3-way lockstep co-simulation (RTL vs MPACT vs Spike) is now active and verified across all Zvt directed probe tests and ISG VME regression suites.

### Anomaly 7: Tile Shadow Memory Model and Data Dependency Tracking

* **Observation:** Hardware matrix tile registers (`mt0`..`mt3`) retain uninitialized SRAM state at power-on. Reading uninitialized or unwritten tile elements into vector registers via `vtmv.v.t` exposes uninitialized X-propagation in RTL versus zero or unmodeled state in the MPACT ISS.
* **Co-Simulation Discrepancy:** Reading unwritten tile elements into vector registers and retiring them across the RVVI boundary results in false data mismatches between RTL and MPACT.
* **ISG Resolution:**
  1. *Prologue Normalization:* The test prologue opens a matrix epoch and zeroes all four TEW32 tiles (`mt0`..`mt3`) using `vtzero`.
  2. *Virtual Shadow Model:* The generator tracks a 4096-byte virtual tile model (`TileShadow`). It marks rows readable only after initialization via `vtzero`, a tile load (`vtle8`, `vtle16`, `vtle32`), or a matrix multiply (`vtmmu`, `vtmms`, `vtfmm`).
  3. *Tile Punning Safety:* Modifying tiles with differing element widths (TEW) correctly invalidates or updates overlapping byte spans according to the hardware byte-lane layout.

### Anomaly 8: Hardware-Derived LMUL and VTYPE Invariants

* **Observation:** In the CoralNPU VME coprocessor, matrix configuration instructions (`msetmtype` and `msetmtypei`) configure both matrix state (`mtype`) and vector state (`vtype`). Per the Zvt specification, the architectural vector grouping (`LMUL`) is hardware-derived directly from the selected element width (`SEW`):
  * `SEW = 8` $\implies$ `LMUL = 1`
  * `SEW = 16` $\implies$ `LMUL = 2`
  * `SEW = 32` $\implies$ `LMUL = 4`
* **Co-Simulation Discrepancy:** Vector instructions within a matrix epoch must align their register indices to the hardware-derived `LMUL`. For example, using odd register `v1` when `SEW = 16` (`LMUL = 2`) causes an illegal instruction trap or bank conflict in RTL.
* **ISG Resolution:** The generator and assembly validator keep a shadow `vstate` synchronized with `msetmtype` and `msetmtypei`. All subsequent vector operations satisfy register alignment for the derived `LMUL`. Between vector and matrix workloads, the generator emits epoch open and close transitions (`vsetivli x0, 0, e32, m1, tu, mu` / `msetmtypei sew=32, mtwiden=0`).

### Anomaly 9: Base Register Invariant for Tile Memory Operations (`vtle` / `vtse`)

* **Observation:** CoralNPU tile load and store operations (`vtle8`, `vtle16`, `vtle32`, `vtse8`, `vtse16`, `vtse32`) transfer up to 256 bytes per tile row or column. They transfer data between TCM/SRAM and the matrix register file.
* **Co-Simulation Discrepancy:** Unconstrained pointer synthesis can point tile transfers outside the `isg_scratch` buffer. Out-of-bounds transfers corrupt the test harness or stack frame, or trigger bus error exceptions.
* **ISG Resolution:** Tile load and store instructions use the program base register $x_b$ (`rs1 == base_reg`). The generator bounds offsets within `[0, SCRATCH_SIZE - 256]`. The validator and post-link checker enforce `rs1 == base_reg` for all tile memory instructions.
