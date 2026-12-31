// Copyright 2023 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package coralnpu

import chisel3._
import chisel3.util._
import common._

object Bru {
  def apply(p: Parameters, first: Boolean): Bru = {
    return Module(new Bru(p, first))
  }
}

object BruOp extends ChiselEnum {
  val JAL       = Value
  val JALR      = Value
  val BEQ       = Value
  val BNE       = Value
  val BLT       = Value
  val BGE       = Value
  val BLTU      = Value
  val BGEU      = Value
  val EBREAK    = Value
  val ECALL     = Value
  val MPAUSE    = Value
  val MRET      = Value
  val WFI       = Value
  val FAULT     = Value
  val INTERRUPT = Value
}

class BruCmd(p: Parameters) extends Bundle {
  val fwd    = Bool()
  val op     = BruOp()
  val pc     = UInt(p.programCounterBits.W)
  val target = UInt(p.programCounterBits.W)
  val link   = UInt(log2Ceil(p.scalarRegCount).W)
  val inst   = UInt(p.instructionBits.W)
}

class BranchState(p: Parameters) extends Bundle {
  val fwd            = Bool()
  val op             = BruOp()
  val target         = UInt(p.programCounterBits.W)
  val originalTarget = UInt(p.programCounterBits.W)
  val linkValid      = Bool()
  val linkAddr       = UInt(log2Ceil(p.scalarRegCount).W)
  val linkData       = UInt(p.programCounterBits.W)
  val pcEx           = UInt(p.programCounterBits.W)
  val inst           = UInt(p.instructionBits.W)
  val interruptCause = UInt(p.xlen.W)
}

object BranchState {
  def default(p: Parameters): BranchState = {
    val result = Wire(new BranchState(p))
    result.fwd            := false.B
    result.op             := BruOp.JAL
    result.target         := 0.U
    result.originalTarget := 0.U
    result.linkValid      := false.B
    result.linkAddr       := 0.U
    result.linkData       := 0.U
    result.pcEx           := 0.U
    result.inst           := 0.U
    result.interruptCause := 0.U
    result
  }
}

/** A unit which calculates branch targets and handles associated control flow changes and
  * exceptions.
  * @param p
  *   Parameters for the overall core.
  * @param first
  *   Whether this unit is the first in the pipeline of branch units.
  */
class Bru(p: Parameters, first: Boolean) extends Module {
  val io = IO(new Bundle {
    // Decode cycle.
    val req = Flipped(Valid(new BruCmd(p)))

    // Execute cycle.
    val csr            = Option.when(first)(new CsrBruIO(p))
    val rs1            = Input(new RegfileReadDataIO(p))
    val rs2            = Input(new RegfileReadDataIO(p))
    val rd             = Valid(Flipped(new RegfileWriteDataIO(p)))
    val taken          = Valid(UInt(p.programCounterBits.W))
    val actually_taken = Output(Bool())
    val real_target    = Output(UInt(p.programCounterBits.W))
    val pc             = Output(UInt(p.programCounterBits.W))
    val target         = Flipped(new RegfileBranchTargetIO(p))
    val interlock      = Option.when(first)(Output(Bool()))
    val wfi            = Option.when(first)(Output(Valid(UInt(p.programCounterBits.W))))
    val wfi_busy       = Option.when(first)(Output(Bool()))
    val bxx_fault      = Option.when(first)(Output(Valid(new FaultManagerOutput(p))))

    val fault_manager = Option.when(first)(Input(Valid(Flipped(new FaultManagerOutput(p)))))
    val interrupt     = Option.when(first)(Flipped(Valid(UInt(p.programCounterBits.W))))
  })

  // Assign state
  val mode = if (first) { io.csr.get.out.mode }
  else { CsrMode.Machine }
  val fault_manager_valid = io.fault_manager.map(_.valid).getOrElse(false.B)
  val interrupt_req_valid = io.interrupt.map(_.valid).getOrElse(false.B)
  val interrupt_req_pc    = io.interrupt.map(_.bits).getOrElse(0.U)

  val pcDe  = io.req.bits.pc
  val pc4De = io.req.bits.pc + (p.instructionBits / 8).U

  val stateReg  = RegInit(MakeValid(false.B, BranchState.default(p)))
  val nextState = Wire(new BranchState(p))
  nextState.linkValid := io.req.valid && !fault_manager_valid && !interrupt_req_valid &&
    (io.req.bits.link =/= 0.U) && (io.req.bits.op.isOneOf(BruOp.JAL, BruOp.JALR))

  nextState.op := MuxCase(
    io.req.bits.op,
    Seq(
      fault_manager_valid -> BruOp.FAULT,
      interrupt_req_valid -> BruOp.INTERRUPT
    )
  )
  nextState.fwd := io.req.valid && io.req.bits.fwd

  nextState.linkAddr := io.req.bits.link
  nextState.linkData := pc4De
  nextState.pcEx     := Mux(interrupt_req_valid && !fault_manager_valid, interrupt_req_pc, pcDe)
  nextState.inst     := io.req.bits.inst
  nextState.originalTarget := io.req.bits.target
  nextState.interruptCause := io.csr.map(_.out.interrupt_cause).getOrElse(0.U)

  val mtvec = if (first) { Cat(io.csr.get.out.mtvec(p.programCounterBits - 1, 2), 0.U(2.W)) }
  else { 0.U(p.programCounterBits.W) }
  val pipeline0Target = if (first) {
    val mret  = (io.req.bits.op === BruOp.MRET)
    val ecall = io.req.bits.op === BruOp.ECALL
    MuxCase(
      io.req.bits.target,
      Seq(
        ecall                          -> mtvec,
        mret                           -> io.csr.get.out.mepc,
        (io.req.bits.op === BruOp.WFI) -> pc4De
      )
    )
  } else { io.req.bits.target }
  nextState.target := MuxCase(
    pipeline0Target,
    Seq(
      // Faults and interrupts
      fault_manager_valid -> mtvec,
      interrupt_req_valid -> mtvec,
      // Normal operation
      io.req.bits.fwd                   -> pc4De,
      ((io.req.bits.op === BruOp.JALR)) -> (io.target.data & ~1.U(p.programCounterBits.W))
    )
  )
  val stateRegValid = io.req.valid || fault_manager_valid || interrupt_req_valid
  stateReg.valid := stateRegValid
  stateReg.bits  := Mux(stateRegValid, nextState, stateReg.bits)

  // This mux sits on the critical path.
  // val rs1 = Mux(readRs, io.rs1.data, 0.U)
  // val rs2 = Mux(readRs, io.rs2.data, 0.U)
  val rs1 = io.rs1.data
  val rs2 = io.rs2.data

  val eq  = rs1 === rs2
  val neq = !eq
  val lt  = rs1.asSInt < rs2.asSInt
  val ge  = !lt
  val ltu = rs1 < rs2
  val geu = !ltu

  val op = stateReg.bits.op
  // These ops should only be decoded on pipeline0.
  if (!first) {
    assert(
      !op.isOneOf(
        BruOp.EBREAK,
        BruOp.ECALL,
        BruOp.MPAUSE,
        BruOp.MRET,
        BruOp.WFI,
        BruOp.INTERRUPT
      )
    )
  }

  val wfiResume = Option.when(first) {
    val state = RegInit(MakeInvalid(UInt(p.programCounterBits.W)))
    val entry = stateReg.valid && (op === BruOp.WFI)
    // The reason to wake up may be there already when the wfi arrives (a step, a halt request).
    val resume = (state.valid || entry) && io.csr.get.out.wfi_wakeup && !io.csr.get.out.interrupt
    val exit   = resume || (state.valid && interrupt_req_valid)
    state := MuxCase(
      state,
      Seq(
        exit  -> MakeInvalid(UInt(p.programCounterBits.W)),
        entry -> MakeValid(stateReg.bits.target)
      )
    )
    assert(!(exit && state.valid && stateReg.valid))
    io.wfi.get      := state
    io.wfi_busy.get := state.valid || entry
    MakeValid(resume, Mux(state.valid, state.bits, stateReg.bits.target))
  }

  // This mux contains the subset of ops that are only emitted in pipeline slot 0.
  val pipeline0Taken = if (first) {
    MuxLookup(op, false.B)(
      Seq(
        BruOp.EBREAK    -> false.B,
        BruOp.ECALL     -> true.B,
        BruOp.MPAUSE    -> false.B,
        BruOp.MRET      -> true.B,
        BruOp.WFI       -> false.B,
        BruOp.INTERRUPT -> true.B
      )
    )
  } else { false.B }

  val isTaken = MuxLookup(op, pipeline0Taken)(
    Seq(
      BruOp.JAL   -> true.B,
      BruOp.JALR  -> true.B,
      BruOp.BEQ   -> eq,
      BruOp.BNE   -> neq,
      BruOp.BLT   -> lt,
      BruOp.BGE   -> ge,
      BruOp.BLTU  -> ltu,
      BruOp.BGEU  -> geu,
      BruOp.FAULT -> true.B
    )
  )

  val bxxAlignFault = if (first) {
    stateReg.valid &&
    op.isOneOf(BruOp.BEQ, BruOp.BNE, BruOp.BLT, BruOp.BGE, BruOp.BLTU, BruOp.BGEU) &&
    isTaken && (stateReg.bits.originalTarget(1, 0) =/= 0.U)
  } else { false.B }

  val branchTakenValid = stateReg.valid && (bxxAlignFault || MuxLookup(
    op,
    pipeline0Taken
  )(
    Seq(
      BruOp.JAL   -> (true.B =/= stateReg.bits.fwd),
      BruOp.JALR  -> (true.B =/= stateReg.bits.fwd),
      BruOp.BEQ   -> (eq =/= stateReg.bits.fwd),
      BruOp.BNE   -> (neq =/= stateReg.bits.fwd),
      BruOp.BLT   -> (lt =/= stateReg.bits.fwd),
      BruOp.BGE   -> (ge =/= stateReg.bits.fwd),
      BruOp.BLTU  -> (ltu =/= stateReg.bits.fwd),
      BruOp.BGEU  -> (geu =/= stateReg.bits.fwd),
      BruOp.FAULT -> true.B
    )
  ))
  io.taken.valid    := wfiResume.map(_.valid || branchTakenValid).getOrElse(branchTakenValid)
  io.actually_taken := stateReg.valid && isTaken
  io.real_target    := Mux(
    stateReg.bits.fwd,
    Mux(
      stateReg.bits.op === BruOp.JALR,
      io.target.data & ~1.U(p.programCounterBits.W),
      stateReg.bits.originalTarget
    ),
    stateReg.bits.target
  )
  io.pc := stateReg.bits.pcEx

  val targetBits = wfiResume
    .map(w => Mux(w.valid, w.bits, stateReg.bits.target))
    .getOrElse(stateReg.bits.target)
  io.taken.bits := Mux(bxxAlignFault, mtvec, targetBits)

  io.rd.valid     := stateReg.valid && stateReg.bits.linkValid
  io.rd.bits.addr := stateReg.bits.linkAddr
  io.rd.bits.data := stateReg.bits.linkData

  if (first) {
    io.interlock.get := stateReg.valid &&
      (bxxAlignFault || op.isOneOf(
        BruOp.EBREAK,
        BruOp.ECALL,
        BruOp.MPAUSE,
        BruOp.MRET,
        BruOp.WFI,
        BruOp.FAULT,
        BruOp.INTERRUPT
      ))
    io.bxx_fault.get.valid       := bxxAlignFault
    io.bxx_fault.get.bits.mepc   := stateReg.bits.pcEx
    io.bxx_fault.get.bits.mcause := 0.U
    io.bxx_fault.get.bits.mtval  := stateReg.bits.originalTarget
    io.bxx_fault.get.bits.decode := false.B
    if (p.enableRvv) {
      io.bxx_fault.get.bits.is_rvv.get  := false.B
      io.bxx_fault.get.bits.rob_tag.get := 0.U
      io.bxx_fault.get.bits.vstart.get  := MakeInvalid(0.U)
    }

    // Usage Fault.
    val usageFault  = stateReg.valid && op.isOneOf(BruOp.EBREAK)
    val isInterrupt = stateReg.valid && (op === BruOp.INTERRUPT)

    io.csr.get.in.mode.valid := stateReg.valid && (op === BruOp.MRET)
    io.csr.get.in.mode.bits  := CsrMode.Machine

    io.csr.get.in.mepc.valid :=
      (stateReg.valid && (op.isOneOf(BruOp.ECALL, BruOp.INTERRUPT) || bxxAlignFault)) ||
        io.fault_manager.get.valid
    io.csr.get.in.mepc.bits := Mux(
      io.fault_manager.get.valid,
      io.fault_manager.get.bits.mepc,
      stateReg.bits.pcEx
    )

    io.csr.get.in.mcause.valid := (stateReg.valid &&
      (
        usageFault ||
          op.isOneOf(BruOp.ECALL, BruOp.INTERRUPT) ||
          bxxAlignFault
      ) || io.fault_manager.get.valid)

    io.csr.get.in.mcause.bits := MuxCase(
      0.U,
      Seq(
        // RISC-V standard exceptions.
        io.fault_manager.get.valid -> io.fault_manager.get.bits.mcause,
        (op === BruOp.ECALL)       -> 11.U,
        bxxAlignFault              -> 0.U,
        // CoralNPU-specific things, use the custom reserved region of the encoding space.
        usageFault -> (24 + 1).U,
        // Asynchronous, so lowest priority.
        isInterrupt -> stateReg.bits.interruptCause
      )
    )

    io.csr.get.in.mtval.valid := (stateReg.valid &&
      (
        usageFault ||
          op.isOneOf(BruOp.ECALL, BruOp.INTERRUPT) ||
          bxxAlignFault
      ) || io.fault_manager.get.valid)
    io.csr.get.in.mtval.bits := MuxCase(
      0.U,
      Seq(
        io.fault_manager.get.valid -> io.fault_manager.get.bits.mtval,
        bxxAlignFault              -> stateReg.bits.originalTarget
      )
    )

    // Pipeline will be halted.
    io.csr.get.in.halt := (stateReg.valid && (op === BruOp.MPAUSE)) ||
      io.csr.get.in.fault
    // Faults that should halt the processor.
    // A fault that can be handled by software exception routines should
    // not be captured here.
    io.csr.get.in.fault := usageFault
  }

  // Assertions.
  val ignore = op.isOneOf(
    BruOp.JAL,
    BruOp.JALR,
    BruOp.EBREAK,
    BruOp.ECALL,
    BruOp.MPAUSE,
    BruOp.MRET,
    BruOp.WFI,
    BruOp.FAULT,
    BruOp.INTERRUPT
  )

  assert(!(stateReg.valid && !io.rs1.valid) || ignore)
  assert(!(stateReg.valid && !io.rs2.valid) || ignore)
}
