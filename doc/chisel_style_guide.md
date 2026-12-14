# CoralNPU Chisel Style Guide

This guide defines idiomatic Chisel for CoralNPU RTL and unit tests.
It covers language idioms, hardware structure, deterministic elaboration,
and `ChiselSim` test suite organization.

Apply these conventions to all new Chisel files and substantial refactors.
Leave existing files untouched when making localized edits so diffs stay
focused and easy to review.

## 1. Automated Checks and Formatting

CoralNPU enforces a subset of this guide automatically in CI:

- **Formatting (`scalafmt`)**: Root `.scalafmt` (Scala 2.13, 100-column
  limit, 2-space indentation, `align.preset = more`, scalastyle import
  sorting) is the sole formatting configuration. Run
  `BASE_BRANCH=HEAD~ ./utils/run_linters.sh --fix` after committing to
  format only modified files.
- **Compiler warnings (`-Xfatal-warnings`)**: `chisel_library` targets
  compile with `-Xfatal-warnings`, `-Xcheckinit`, `-Xlint:infer-any`,
  and `-Xlint:unused` in `rules/chisel.bzl`. Fix warnings at the root
  cause; never suppress them.
- **Elaboration hermeticity (`chisel-hermeticity`)**: All `chisel_library`
  and `chisel_binary` targets run the custom scalac plugin in
  `rules/chisel_hermeticity/`. It rejects nondeterministic collections,
  randomness, ambient I/O, and default-charset calls at compile time.
- **RTL lint (`chisel-lint`)**: All `chisel_library` and `chisel_binary`
  targets run the custom scalac plugin in `rules/chisel_lint/` at
  compile time (`--//rules:chisel_lint=error|warn|off`, default
  `error`). Suppress an intentional exception with
  `@SuppressWarnings(Array("chisel-lint:<rule>"))` or
  `// chisel-lint: allow(<rule>)` on the same or preceding line.
- **Byte-reproducible RTL (`chisel_determinism_test`)**: Production
  emitters verify byte-identical SystemVerilog and `.zip` outputs across
  JVM and environment perturbations.

## 2. Files, Packages, and Naming

### File Layout and Alignment

- Place one primary `Module` per file and match the `UpperCamelCase`
  filename to the primary class name (for example, `AxiMaster.scala`
  defines `class AxiMaster`). Multi-definition interface or utility
  files (`Interfaces.scala`, `Library.scala`) are exempt.
- Keep filenames unique on case-insensitive filesystems. Never place
  files whose names differ only by case (such as `SRAM.scala` and
  `Sram.scala`) in the same directory.
- Start every new `.scala` file with the standard Apache 2.0 license
  header using the current year (`// Copyright YYYY Google LLC`). Keep
  the original year on pre-existing files.
- Use **CoralNPU** and **Chisel** in new names, comments, and docs.
  Avoid legacy codenames, colloquialisms (such as `VanillaTileLink`),
  or unestablished acronyms.

### Identifier Naming and Casing

- Use `camelCase` for pure Chisel and Scala internals, methods, values,
  and internal CoralNPU `Bundle` fields.
- Use `snake_case` at external SystemVerilog, blackbox, or bus-protocol
  boundaries (such as TL-UL, AXI, OpenTitan, and FPnew interfaces) so
  emitted port names match external specifications and blackbox ports.
- Rename signals and fields when their semantics change during a
  refactor (for example, renaming `addr` to `regIdx` when a field holds
  a register index instead of a memory address, or updating an FSM
  status flag whose condition changed).

### Suffix Conventions

- **Interface bundles**: End directional interface `Bundle` names with
  `IO` (for example, `AxiMasterIO`, `FetchIO`, `CsrInOutIO`).
- **Structure bundles**: Omit `IO` on directionless data payloads and
  state structs (for example, `Fp32`, `FetchInstruction`, `FaultInfo`).
- **Emitters**: Name new emitter objects `<Module>Emitter` (following
  `ChiselEmitter`), extending `App` and delegating to
  `common.ChiselEmitter.emit(...)`. Leave existing `Emit<Module>`
  objects as-is unless refactoring them.
- **Test suites**: Name new ScalaTest files `<Module>Spec.scala`
  containing `class <Module>Spec extends AnyFreeSpec with ChiselSim` so
  the filename matches the spec class. Co-locate test files beside the
  RTL file in the same package directory. Leave existing `*Test.scala`
  files as-is.

## 3. Bundles, Interfaces, and Handshakes

### Structure Bundles vs. Interface Bundles

`Bundle` serves two distinct roles in Chisel:

1. **Structure bundles** group logically related signals that travel in
   the same direction: arithmetic fields (`Fp32`), state updated
   together in one register, or interface payloads (`DmaDesc`). Omit
   `Input`/`Output` direction annotations on structure bundles.

   ```scala
   class Fp32 extends Bundle {
     val sign     = Bool()
     val exponent = UInt(8.W)
     val mantissa = UInt(23.W)

     def isZero(): Bool = (exponent === 0.U) && (mantissa === 0.U)
   }
   ```

2. **Interface bundles** define directional port contracts between
   modules and end with `IO`.

   ```scala
   class ExampleSramIO extends Bundle {
     val enable = Input(Bool())
     val addr   = Input(UInt(32.W))
     val rdata  = Output(UInt(32.W))
   }
   ```

Group state registers that update under the same conditions into a
single structure `Bundle` register instead of maintaining parallel
scalar registers.

### Pure Methods and Atomic State Transitions

Define pure predicates and combinational helpers directly on the
`Bundle` (for example, `DecodedInstruction.isCsr()` or
`Fp32.isZero()`).

For stateful `Bundle`s, express transitions as pure `Bundle => Bundle`
methods and select the next state atomically with `MuxLookup` or
`MuxCase`:

```scala
class AccumulatorState extends Bundle {
  val phase = AccPhase()
  val total = UInt(32.W)

  def add(data: UInt): AccumulatorState = {
    val next = Wire(new AccumulatorState)
    // Preserve unchanged fields cleanly when a Bundle has many members.
    next       := this
    next.total := total + data
    next
  }
}

state := MuxLookup(state.phase, state)(Seq(
  AccPhase.sAccumulate -> state.add(io.in.bits),
  AccPhase.sReset      -> 0.U.asTypeOf(new AccumulatorState)
))
```

Mux entire structs as the default for small, cohesive state bundles
whose fields update together. Whole-struct muxing separates control from
datapath and simplifies review.

Split updates out per field when a state bundle grows large or
heterogeneous (for example, a wide struct containing sub-arrays or
datapath fields written in only one FSM state). Routing sparsely written
fields through deep whole-struct mux trees leaks unrelated conditions
into their enable cones and can emit redundant muxes; see
[Writing Clock-Gating-Friendly Chisel](#writing-clock-gating-friendly-chisel).

### `Valid`, `Decoupled`, and `Irrevocable`

Never hand-roll `val valid = Bool()` inside a payload `Bundle`. Define
the payload cleanly and wrap it at use sites so bulk connects (`<>`)
and standard helpers work out of the box:

- **`Valid(new Payload)`**: Producer-to-consumer flow without
  backpressure. When `valid` is false, `bits` may be `DontCare` or hold
  its previous value. Construct values with `common.MakeValid` and
  `common.MakeInvalid`.
- **`Decoupled(new Payload)`**: Producer-to-consumer flow with
  backpressure. Always check handshakes with `.fire` (`valid && ready`)
  instead of spelling out `valid && ready`.
- **`Irrevocable(new Payload)`**: Strong `Decoupled` contract requiring
  `valid` and `bits` to remain stable once asserted until `.fire`. Never
  mask `.valid` combinationally (for example, with a `halted` signal);
  prevent the state transition that asserts `valid` instead. Use
  `common.MakeIrrevocable` and `common.IrrevocableChecker` to verify the
  contract.
- **Bulk connects**: Prefer `<>` over field-by-field wiring or `_tmp`
  adapter wires whenever bundle directions align.
- **Non-backpressured pipelines**: Use Chisel's `Pipe` for
  valid-qualified register stages without backpressure, and keep timing
  queues outside pure mux or arbitration primitives.

## 4. Control Flow, State, and Types

### Prefer Static Single Assignment Over `when`

Define signals with static single assignment (`:=`) and expression-based
muxes instead of imperative `when` / `elsewhen` / `otherwise` chains.

Imperative `when` chains allow last-connect overrides that complicate
waveform debugging, hide incomplete state updates across branches, and
obscure combinational depth.

CIRCT emits identical register enable (`if (en)`) blocks for `when(en)`
and SSA `Mux(en, next, reg)`, including under `RequireAsyncReset` and
dynamic `Vec` writes (`VecInit.tabulate`). Clock-gating regressions in
SSA code come from wrapping the self-hold path in non-mux operators (such
as `MuxUpTo1H(reg, ...)`) or muxing `DontCare` wires onto registers, not
from avoiding `when`; see
[Writing Clock-Gating-Friendly Chisel](#writing-clock-gating-friendly-chisel).

Choose the mux construct that matches the selector semantics:

| Construct | Use Case |
| :--- | :--- |
| `Mux(cond, t, f)` | Binary selection |
| `MuxOR(valid, data)` | Gate `UInt` or `Bool` to zero when invalid (`common.MuxOR`) |
| `Mux1H(sels, vals)` | Strictly one-hot selector (exactly one bit true) |
| `MuxUpTo1H(default, Seq(...))` | Combinational at-most-one-hot selector with default fallback (`common.MuxUpTo1H`); generates a balanced tree and inserts `assert(PopCount(sel) <= 1.U)`. Do not pass a register as `default` (breaks clock-enable inference) |
| `MuxCase(default, Seq(...))` | Priority-ordered boolean conditions |
| `MuxLookup(key, default)(Seq(...))` | Equality dispatch against a key (especially `ChiselEnum`) |

```scala
val op = MuxUpTo1H(
  MakeInvalid(RvvAluOp()),
  Seq(
    (f6vm === BitPat("b000000_?")) -> MakeValid(RvvAluOp.VADD),
    (f6vm === BitPat("b000010_?")) -> MakeValid(RvvAluOp.VSUB)
  )
)
```

Narrow exceptions where `when` is acceptable:

- Guarding hardware `assert(...)` statements (for example,
  `when(prevPending) { assert(...) }` in `common.IrrevocableChecker`).
- Guarding temporary debug `printf` statements during local bring-up
  (remove debug prints before submission).
- Updating a small subset of fields in a large heterogeneous state
  `Bundle` under a shared guard when `when` is clearer than repeating
  the same predicate across separate field muxes, without overriding an
  earlier assignment in the same scope.

### Always Initialize Registers and State Vectors

Never instantiate bare `Reg(...)` or uninitialized `Vec(...)` for
control or transaction state. Always initialize registers with
`RegInit(...)` and vectors with `VecInit(...)`, and pass an explicit
reset default to `RegNext(next, init)`.

Uninitialized registers pass in 2-state Verilator simulation but
trigger X-propagation failures in 4-state VCS and gate-level
simulations.

```scala
val state = RegInit(0.U.asTypeOf(new AxiCmdState))
val entry = RegInit(MakeInvalid(new LsuSlot(p)))
val prev  = RegNext(io.in.valid, false.B)
```

Prefer `WireDefault(...)` over the deprecated alias `WireInit(...)`.

Note that `RegEnable(next, init, en)` emits both reset and a clock
enable (`if (en)`), whereas `RegEnable(next, en)` (without `init`) and
`Pipe(en, data, 1)` omit reset on the payload register. Omit reset
initialization only on pure datapath payloads qualified by a reset
`valid` register.

### `ChiselEnum` and Type Safety

Use `ChiselEnum` for opcodes, FSM states, and typed register encodings:

- Specify explicit bit patterns when wire encoding matters (such as
  MMIO offsets or fault-hardened multi-bit booleans):

  ```scala
  object MuBi4 extends ChiselEnum {
    val True  = Value("b0110".U(4.W))
    val False = Value("b1001".U(4.W))
  }
  ```

- Use compiler-assigned values when only identity matters:

  ```scala
  object AluOp extends ChiselEnum {
    val ADD, SUB, SLT, SLTU = Value
  }
  ```

Follow these type-safety habits:

- Match multiple enum values with `.isOneOf(State.sA, State.sB)` instead
  of chaining `===` expressions.
- Keep zero `[W001]` non-literal `UInt`-to-`ChiselEnum` cast warnings.
  Use `.safe` or enum-preserving mux helpers (`common.MuxUpTo1H`), and
  never suppress compiler warnings.
- Omit redundant casts (`.asSInt` on an `SInt`, `.asUInt` on a `UInt`);
  unnecessary casts mask type errors. For sign extension, use
  `common.SignExtend(x, width)` instead of manual `.asSInt.pad(...).asUInt`.
- Use `BigInt(1) << 63` instead of `1L << 63` when constructing 64-bit
  unsigned Chisel literals (`1L << 63` overflows Scala's signed `Long`
  and throws on `.U`).
- Handle pattern matches exhaustively (for example, explicitly handling
  `Reset` and `AsyncReset` alongside `Bool`), and avoid catch-all
  `default` arms that mask unexpected cases.
- Use `scala.jdk.CollectionConverters` instead of deprecated
  `scala.collection.JavaConverters`.

### `require` vs. `assert`

Keep elaboration-time preconditions strictly separate from hardware
assertions. With `import chisel3._` in scope, `assert` overloads on
argument type, creating a subtle trap:

| Call | Argument Type | Executes When | Emitted to SystemVerilog? |
| :--- | :--- | :--- | :--- |
| `require(cond, msg)` | Scala `Boolean` | Scala elaboration | **No** — throws `IllegalArgumentException` during elaboration |
| `assert(cond, msg)` | Chisel `Bool` | Hardware simulation / formal | **Yes** — lowers to `Verification` layer (`ifndef SYNTHESIS` via `ChiselEmitter`) |
| `assert(cond, msg)` | Scala `Boolean` | Scala elaboration (`Predef.assert`) | **No** — avoid! Looks like a hardware assertion at a glance |

- **Use `require(...)`** for all elaboration-time checks: parameter
  domains (`require(p.xlen == 32 || p.xlen == 64)`), power-of-two sizes,
  matching vector lengths, and index-width caps that guard against
  accidental area blowup.
- **Use `assert(...)`** exclusively for runtime hardware invariants
  (`chisel3.Bool`), such as protocol checks, mutual exclusion, and
  scoreboard invariants.
- Never drop or silently relax existing hardware assertions during a
  refactor; update the condition accurately or prove why the invariant
  changed.

### Idiomatic Scala Patterns and Shared Helpers

- Use `Option.when(cond)(...)` instead of `if (cond) Some(...) else None`,
  and consume optional ports with `.map(...).getOrElse(false.B)`.
- Use `Seq`, `map`, `VecInit.tabulate`, and `reduce(_ || _)` over
  repetitive lane or region wiring. Combine `Bool` sequences with
  logical `||` (`reduce(_ || _)`), not bitwise `|`.
- Use named arguments for boolean flags (`Queue(in, 2, pipe = true)`).
- Use single-bit indexing `bits(7)` instead of `bits(7, 7)`.
- Use binary literals (`"b0110".U(4.W)`) when bit positions or mutual
  exclusion clarify intent.
- Extract duplicated hardware logic into a shared helper method or
  `common` object instead of maintaining parallel definitions (such as
  separate CSR readback and trace legalization logic).

Reuse existing `common/` utilities before writing new helpers:

| Utility (`hdl/chisel/src/common/`) | Purpose |
| :--- | :--- |
| `MakeValid`, `MakeInvalid`, `MakeDecoupled`, `MakeWireBundle` | Concise `ValidIO`, `DecoupledIO`, and `Wire(Bundle)` builders (`MakeInvalid` zeros `bits`; prefer `MakeValid(false.B, reg.bits)` when clearing wide registers) |
| `MuxUpTo1H`, `MuxOR` | Balanced combinational at-most-one-hot mux tree (do not pass a register as `default`); valid-gated zero mux |
| `ForceZero` | Zero `ValidIO.bits` when `!valid` (use selectively; holding the prior value often reduces switching power) |
| `SignExtend`, `UIntToVec`, `Clz` | Sign extension, fixed-width slicing to `Vec[UInt]`, leading zeros |
| `MuBi4` | Multi-bit boolean `ChiselEnum` (`0x6`/`0x9`) for integrity signals |
| `VectorWindow.{mux2,mux4,circularMux2,circularMux4}` | Radix-2/radix-4 barrel-shift window extractors |
| `OneHotInOrder`, `IrrevocableChecker`, `MakeIrrevocable` | Unary ordering check and `IrrevocableIO` stability assertions |
| `LoopingCounter` | Self-contained wraparound counter `Bundle` |
| `CoralNPURRArbiter`, `CircularBufferMulti`, `IndexAllocatorShifting`, `Aligner` | Reusable structural primitives (also `coralnpu.GateDecoupled`, `bus.TlulLocalXbar`) |
| `ChiselEmitter.emit(...)` | Unified monolithic `.sv` and split-module `.zip` emitter |

## 5. Parameterization, Clocking, and Synthesis

### Parameterization and Single Canonical Modules

- Pull widths, depths, and counts from `Parameters` or subsystem config
  classes instead of hardcoding literals (`log2Ceil(p.lsuDataBytes)`
  instead of `4`, `p.csrInCount` instead of `13`). If a constant is
  genuinely architectural and independent of parameters, add a comment
  explaining why.
- Keep descriptive semantic parameter names (`p.programCounterBits`,
  `p.instructionBits`, `p.fetchAddrBits`) derived from base settings
  (`p.xlen`). Avoid over-parameterizing constants baked into a module's
  identity (such as `SramNx128`).
- Validate legal parameter domains fatally with `require(...)` at
  elaboration time (including lower bounds on compute units so the core
  cannot decode instructions for a disabled unit). Fatal validation
  eliminates defensive `if/else` fallbacks downstream.
- Prefer strongly typed Scala configuration objects over JSON or ad-hoc
  serialization layers, and prefer Chisel programmatic parameterization
  over SystemVerilog `` `ifdef `` guards.
- Scale one canonical module gracefully through parameters instead of
  forking stripped-down copies for smaller configurations.

### Clock Domains, Resets, and Clock Gating

- **CDC partitioning**: Split multi-clock modules into single-domain
  submodules (for example, `Spi2TLULV2_SpiDomain` and
  `Spi2TLULV2_TlulDomain`) stitched together by a thin top wrapper that
  owns all `AsyncQueue` crossings.
- **Reset synchronization**: Never combine an asynchronous reset and a
  synchronous soft reset with a bare combinational gate. Pass combined
  resets through a 2-FF synchronizer under `withClockAndReset`.
- **Clock gating**: Gate compute blocks with `LatchCG` and thread `TE`
  (test enable) cleanly. Evaluate switching power before clamping idle
  inputs to zero with `common.ForceZero`—holding the previous value
  often avoids unnecessary bit transitions.
- **Memory macros**: Keep memory interfaces shaped like standard SRAMs
  so FPGA flows map cleanly to BRAM/URAM and ASIC flows map to foundry
  SRAM macros.

### Writing Clock-Gating-Friendly Chisel

CIRCT extracts a register clock enable (`if (en) r <= next;`) only when
the register's self-hold (`r`) sits directly on a branch of an outer
`mux` tree (`Mux`, `MuxCase`, `MuxLookup`, `RegEnable`, or `when`).
Wrapping the self-feedback path in any arithmetic, bitwise,
OR-reduction, or concatenation operator blocks enable inference and
leaves flip-flops clocking every cycle.

Shape register updates so the hold path stays on the outside:

- **One-hot register updates (`MuxUpTo1H` / `Mux1H`)**: `MuxUpTo1H`
  appends `(!anySel) -> default` inside `Mux1H`'s OR-reduction tree.
  Keep `MuxUpTo1H(0.U, arms)` for combinational zero-default muxes
  (where CIRCT collapses it to a bare OR-tree), but hoist the self-hold
  outside `Mux1H` for registers:

  ```scala
  // Avoid: hides `reg` inside an OR-reduction tree; emits ungated FF.
  reg := MuxUpTo1H(reg, Seq(s0 -> v0, s1 -> v1))

  // Prefer: outer Mux preserves `if (s0 | s1) reg <= ...;` and drops
  // the hold arm from the OR-tree.
  val sels = Seq(s0, s1)
  val vals = Seq(v0, v1)
  reg := Mux(sels.reduce(_ || _), Mux1H(sels, vals), reg)
  ```

- **Counters and accumulators**: Keep the enable outside `+` so wide
  counters clock only when incremented:

  ```scala
  // Avoid: `+` wraps `cnt`; clocks all 64 bits every cycle.
  cnt := cnt + en
  cnt := cnt + Mux(en, inc, 0.U)

  // Prefer: emits `if (en) cnt <= cnt + ...;`.
  cnt := Mux(en, cnt + 1.U, cnt)
  cnt := Mux(en, cnt + inc, cnt)
  ```

- **Bit-sliced updates and shift registers**: Avoid `Mux` inside `Cat`
  on a single wide `UInt` register. Hoist `Mux` outside `Cat`, or store
  sub-fields as a `Bundle` or `Vec`:

  ```scala
  // Avoid: `Cat` wraps `r`; emits ungated FF.
  r := Cat(Mux(en, r(23, 0), r(31, 8)), Mux(en, din, r(7, 0)))

  // Prefer: outer Mux (or a `Vec` register) emits `if (en)`.
  r := Mux(en, Cat(r(23, 0), din), r)
  ```

- **`DontCare` on register updates**: CIRCT lowers a `DontCare` `Wire`
  passed into `Mux` (such as an `unreachable` bundle helper) to literal
  `0`, turning the guard into real enable logic and a `<= 0` clear
  branch. Omit dead conditions or hold `reg` on reachable idle cycles
  instead:

  ```scala
  // Avoid: lowers `DontCare` to `0` and synthesizes `if (dead) r <= 0;`.
  r := Mux(dead, WireDefault(UInt(8.W), DontCare), Mux(en, din, r))

  // Prefer: emits only `if (en) r <= din;`.
  r := Mux(en, din, r)
  ```

- **Invariant guards on register updates**: Never wrap a register update
  in an asserted invariant predicate (`Mux(precondition, next, reg)` or
  `Mux(precondition, next, DontCare)`). CIRCT does not optimize `next`
  from `DontCare`, and holding `reg` on `!precondition` emits
  `if (precondition) reg <= next;`. Synthesis keeps the invariant cone
  alive, inserts always-enabled (100% duty-cycle) clock gates that save
  zero flip-flop power, and masks real inner holds from clock-gating
  inference and lint. Check invariants with `assert(precondition)` and
  drive the register directly with its real enable:

  ```scala
  assert(precondition)

  // Avoid: synthesizes `precondition` into an always-open ICG enable.
  r := Mux(precondition, nextWithRealHold, r)

  // Prefer: keeps `precondition` in verification only and gates on `en`.
  r := Mux(en, nextData, r)
  ```

- **Clearing wide `Valid` registers**: `MakeInvalid` drives `bits` to
  `0`, which clocks and toggles every payload flip-flop on clear. Hold
  `bits` when invalidating wide payload registers:

  ```scala
  // Avoid: emits `if (clear) r_bits <= 32'h0;`.
  r := MuxCase(r, Seq(clear -> MakeInvalid(UInt(32.W)), enq.valid -> enq))

  // Prefer: leaves `r_bits` untouched on `clear`.
  r := MuxCase(r, Seq(clear -> MakeValid(false.B, r.bits), enq.valid -> enq))
  ```

- **Sparse fields in wide or heterogeneous FSMs**: Priority chains
  (`MuxLookup`, `MuxCase`, and `switch`) do not fold mutually exclusive
  enum comparisons (`phase === sA` vs. `phase === sB`). `MuxLookup`
  nests arms bottom-to-top; `MuxCase` and `switch` nest top-to-bottom. A
  field written in only one state inherits higher-arm conditions into
  its enable cone unless updated directly:

  ```scala
  // Prefer: split sparsely written wide fields out of whole-struct muxes
  // so each field gets its minimal enable cone.
  addr := Mux(phase === FsmPhase.sIdle && io.start, io.startAddr, addr)
  ```

Sanity-check emitted SystemVerilog after changing wide state (`>= 16`
bits):

- Expect `if (<enable>) reg <= ...;` inside `always @(posedge ...)`,
  not an unconditional `reg <= ...;`.
- Expect 1-bit `Bool` flags cleared to `false.B` or set to `true.B` to
  fold into boolean expressions (`flag <= ~clr & (en ? din : flag)`);
  synthesis does not clock-gate single flip-flops, whereas multi-bit
  constants (`0.U`, `0xff.U`) remain inside `if` enables.
- Dynamic `Vec` writes (`when(wen) { mem(waddr) := wdata }` and
  `VecInit.tabulate(n)(i => Mux(wen && waddr === i.U, wdata, mem(i)))`)
  emit identical per-entry `if (wen & waddr == ...)` enables.

### Emission, Synthesis, and Simulator Hygiene

- Emit all SystemVerilog through `common.ChiselEmitter.emit(...)`
  instead of invoking `ChiselStage` directly. Omit `ChiselStage`
  imports in non-emitter files.
- Keep `--enableVerification=True` strictly isolated to verification
  targets. Never add it to shared generator flag lists in
  `hdl/chisel/src/coralnpu/flags.bzl`; it introduces non-synthesizable
  logic that breaks production synthesis.
- Elaborate full top-level targets (such as `RvvCoreMiniAxi.sv` or
  `CoreMiniAxi.sv`) when changing shared RTL so cross-module FIRRTL
  combinational loops and uninitialized bundle sinks fail early.
  Inspect emitted SystemVerilog diffs after structural or timing
  refactors, and confirm production configurations stay invariant across
  behavior-preserving changes.
- Preserve architectural CSR and commit ordering when inserting
  pipeline registers (`RegNext`) for timing closure.
- Fix Verilator (`UNOPTFLAT`) and VCS (`TFIPC`) warnings instead of
  suppressing them. Guard any Verilator-specific pragmas with
  `/* verilator ... */` or `` `ifdef VERILATOR `` so VCS accepts the
  emitted SystemVerilog cleanly.
- Never check in generated SystemVerilog artifacts, line-number-locked
  `.vlt` waivers, or dummy rebuild constants (`val dummyForRebuild = 1`).
  Fix Bazel dependency edges instead of running `bazel clean`.

## 6. Hermetic and Deterministic Elaboration

Chisel elaboration must produce byte-identical SystemVerilog across
JVMs, operating systems, timezones, and host configurations. The
`chisel-hermeticity` scalac plugin enforces these rules at compile time:

- **Never iterate unordered `Map`, `Set`, or `.groupBy(...)` results
  when generating hardware.** In Scala 2.13, calling `.map(...)` on a
  `Set` or `Map` to produce Chisel `Data` (`UInt`, `Bool`, or tuples
  containing them) builds a `HashSet`/`HashMap` keyed by JVM identity
  hash once size exceeds 4. That scrambles `MuxLookup` and OR-chain
  order across runs and shifts downstream synthesis area.
  - Convert and sort first: `.toSeq.sorted` or `.toSeq.sortBy(_._1)`.
  - Or construct ordered collections from the start: `SeqMap`,
    `ListMap`, `TreeMap`, `TreeSet`, `mutable.LinkedHashMap`, or
    `mutable.LinkedHashSet`.
- **Avoid `.view.mapValues(...)` for hardware expressions.** Lazy views
  re-evaluate on every traversal and silently duplicate Chisel hardware
  if consumed more than once.
- **Avoid ambient nondeterminism during elaboration**: no `Random`,
  wall-clock timestamps (`Instant.now`, `currentTimeMillis`,
  `new Date()`), `sys.env`, unsorted `File.listFiles`,
  `System.identityHashCode`, or parallel collections.
- **Specify UTF-8 explicitly** on JVM file/string I/O
  (`StandardCharsets.UTF_8`), and use `LocalDateTime.of(1980, 1, 2, 0, 0, 0)`
  or later for deterministic ZIP entries (OpenJDK treats `1980-01-01`
  as a sentinel and injects a timezone-dependent extra field).
- **Prefer Scala compile-time introspection over regexes.** Dump
  metadata (such as decoder tables) from a Scala `App` or enforce rules
  in a scalac plugin instead of scraping `.scala` text with Python
  regexes.
- Suppress an intentional exception only when justified, using
  `// chisel-hermeticity: allow` or
  `@SuppressWarnings(Array("chisel-hermeticity"))`.

## 7. Idiomatic Chisel Test Suites (`ChiselSim`)

### Framework and Layout

- Extend `org.scalatest.freespec.AnyFreeSpec with chisel3.simulator.scalatest.ChiselSim`.
  Do not introduce legacy `chiseltest` or alternate ScalaTest styles.
- Co-locate `<Module>Spec.scala` in the same package directory as
  `<Module>.scala`.
- Write plain-English test names for human readers. Omit math
  punctuation (`[`, `,`, `+`), bug-tracker ticket numbers, and generic
  placeholders (`bug_1`, `repro_case_1`).
- Add regression tests to the owning module's existing suite instead
  of creating standalone `repro/` tests.

### Two-Tier `ChiselSim` Batching Architecture

Every `simulate(new MyModule(p))` invocation runs Scala elaboration,
FIRRTL lowering, Verilator C++ code generation, compilation, and
linking (typically 3–5 seconds per call, versus milliseconds of cycle
execution). CoralNPU uses a two-tier structure to stay fast and
flake-free:

1. **Bazel target tier — one ScalaTest suite per `chisel_test` target.**
   `rules/chisel_test_runner.sh` forces Verilator to `-j 1` to avoid
   parallel compiler crashes in constrained sandboxes. Placing each
   module's suite in its own `chisel_test` rule lets Bazel parallelize
   across suites cleanly.
2. **Suite internal tier — one `simulate(...)` call per distinct
   hardware parameterization.** Group all sub-tests sharing identical
   DUT parameters inside one `simulate` block, name the outer test
   generically so future authors add to it instead of duplicating
   `simulate`, and isolate each sub-test in a braced lexical scope
   `{ ... }`.

Reference implementation: `hdl/chisel/src/coralnpu/scalar/AluTest.scala`.

```scala
class MyModuleSpec extends AnyFreeSpec with ChiselSim {
  val p = new Parameters

  // Helper takes `dut` explicitly rather than wrapping its own `simulate`.
  private def resetDut(dut: MyModule): Unit = {
    dut.io.in.valid.poke(false.B)
    dut.reset.poke(true.B)
    dut.clock.step()
    dut.reset.poke(false.B)
  }

  private def runOp(dut: MyModule, a: Long, b: Long, expected: BigInt): Unit = {
    dut.io.in.valid.poke(true.B)
    dut.io.in.bits.a.poke(a.U)
    dut.io.in.bits.b.poke(b.U)
    dut.clock.step()
    dut.io.out.valid.expect(true.B)
    dut.io.out.bits.expect(expected.U)
  }

  "MyModule Operations" in {
    simulate(new MyModule(p)) { dut =>
      // Reset check
      dut.io.out.valid.expect(false.B)

      // Basic addition
      {
        resetDut(dut)
        runOp(dut, 3L, 4L, BigInt(7))
      }

      // Overflow wraparound
      {
        resetDut(dut)
        runOp(dut, 0xffffffffL, 1L, BigInt(0))
      }
    }
  }
}
```

### Verification Rigor and Test Hygiene

- **Keep passing tests quiet**: Remove `println("DEBUG: ...")` before
  committing. Assert directly with `.expect(...)`, `assert(...)`, or
  `common.ProcessTestResults(..., printfn = info(_))` instead of
  printing values for manual inspection.
- **Reset or drain state between sub-tests**: Ensure pipelines and
  FIFOs are idle or reset via `dut.reset.poke(true.B); dut.clock.step(); dut.reset.poke(false.B)`
  before starting the next lexical block.
- **Bound waiting loops**: Give every polling loop an explicit cycle
  limit so broken RTL fails fast instead of hanging until the Bazel
  test timeout.
- **Verify Red → Green**: For every RTL bugfix, confirm the new test
  fails before the fix and passes with it.
- **Scope unit vs. system tests**: Use `ChiselSim` for module-level
  logic, corner cases, parameter sweeps, and backpressure/protocol
  invariants. Graduate full-core ISA, memory-system, X-propagation,
  and architectural lockstep checks to Cocotb (Verilator + VCS) and
  3-way UVM co-simulation.

## 8. Comments and Open-Source Hygiene

- **Explain why, not what**: Document non-obvious bit slices (including
  what ignored bits represent), complex boolean guards, novel patterns
  (such as `Queue(Queue(...))`), check-ordering invariants, and
  intentional hardware workarounds.
- **Destination, not journey**: Strip scratch thinking, commented-out
  code, and resolved `TODO`s before review. Comments describe the
  committed design, not how it evolved during drafting.
- **Keep the public repository clean**: Never embed inaccessible bug
  tracker IDs, internal review links, internal codenames, proprietary
  foundry names, internal tool names, or personal paths in code,
  comments, or test names. Describe the technical behavior directly.
