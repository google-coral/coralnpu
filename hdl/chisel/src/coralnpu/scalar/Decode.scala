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

// Decode: Contains decode logic to be forwarded to the appropriate functional
// block. A serialization mechanism is introduced to stall a decoded instruction
// from bring presented to the functional block until next cycle if the block has
// already been presented with an instruction from another decoder.

package coralnpu

import chisel3._
import chisel3.util._
import common._
import coralnpu.float.{FloatInstruction, FloatOpcode}
import coralnpu.rvv._

class DecodedInstruction(p: Parameters) extends Bundle {
  // The original encoding
  val inst = UInt(32.W)

  // Immediates
  val imm12  = UInt(p.xlen.W)
  val imm20  = UInt(p.xlen.W)
  val immjal = UInt(p.xlen.W)
  val immbr  = UInt(p.xlen.W)
  val immcsr = UInt(p.xlen.W)
  val immst  = UInt(p.xlen.W)

  // RV32I
  val lui   = Bool()
  val auipc = Bool()
  val jal   = Bool()
  val jalr  = Bool()
  val beq   = Bool()
  val bne   = Bool()
  val blt   = Bool()
  val bge   = Bool()
  val bltu  = Bool()
  val bgeu  = Bool()
  val csrrw = Bool()
  val csrrs = Bool()
  val csrrc = Bool()
  val vlenb = Bool()
  val lb    = Bool()
  val lh    = Bool()
  val lw    = Bool()
  val lbu   = Bool()
  val lhu   = Bool()
  val sb    = Bool()
  val sh    = Bool()
  val sw    = Bool()
  val ld    = Bool()
  val sd    = Bool()
  val lwu   = Bool()
  val fence = Bool()
  val addi  = Bool()
  val slti  = Bool()
  val sltiu = Bool()
  val xori  = Bool()
  val ori   = Bool()
  val andi  = Bool()
  val slli  = Bool()
  val srli  = Bool()
  val srai  = Bool()
  val add   = Bool()
  val sub   = Bool()
  val slt   = Bool()
  val sltu  = Bool()
  val xor   = Bool()
  val or    = Bool()
  val and   = Bool()
  val sll   = Bool()
  val srl   = Bool()
  val sra   = Bool()

  // RV64I
  val addiw = Bool()
  val slliw = Bool()
  val srliw = Bool()
  val sraiw = Bool()
  val addw  = Bool()
  val subw  = Bool()
  val sllw  = Bool()
  val srlw  = Bool()
  val sraw  = Bool()

  // RV32M
  val mul    = Bool()
  val mulh   = Bool()
  val mulhsu = Bool()
  val mulhu  = Bool()
  val mulw   = Bool()
  val div    = Bool()
  val divu   = Bool()
  val rem    = Bool()
  val remu   = Bool()
  val divw   = Bool()
  val divuw  = Bool()
  val remw   = Bool()
  val remuw  = Bool()

  // ZBB
  val andn  = Bool()
  val orn   = Bool()
  val xnor  = Bool()
  val clz   = Bool()
  val ctz   = Bool()
  val cpop  = Bool()
  val max   = Bool()
  val maxu  = Bool()
  val min   = Bool()
  val minu  = Bool()
  val sextb = Bool()
  val sexth = Bool()
  val rol   = Bool()
  val ror   = Bool()
  val orcb  = Bool()
  val rev8  = Bool()
  val zexth = Bool()
  val rori  = Bool()

  // ZBB (64-bit Word operations)
  val clzw  = Bool()
  val ctzw  = Bool()
  val cpopw = Bool()
  val rolw  = Bool()
  val rorw  = Bool()
  val roriw = Bool()

  // Core controls.
  val ebreak = Bool()
  val ecall  = Bool()
  val mpause = Bool()
  val mret   = Bool()
  val undef  = Bool()
  val wfi    = Bool()

  // Fences.
  val fencei   = Bool()
  val fencetso = Bool()

  val rvv = Option.when(p.enableRvv)(Valid(new RvvCompressedInstruction(p)))

  val float = Option.when(p.enableFloat)(Valid(new FloatInstruction(p)))

  def isAluImm(): Bool = {
    addi || slti || sltiu || xori || ori || andi || slli || srli || srai || rori ||
    addiw || slliw || srliw || sraiw || roriw
  }
  def isAluReg(): Bool = {
    add || sub || slt || sltu || xor || or || and || xnor || orn || andn || sll || srl || sra ||
    addw || subw || sllw || srlw || sraw
  }
  def isAlu1Bit(): Bool = {
    clz || ctz || cpop || sextb || sexth || zexth || orcb || rev8 || clzw || ctzw || cpopw
  }
  def isAlu2Bit(): Bool     = { min || minu || max || maxu || rol || ror || rolw || rorw }
  def isAlu(): Bool         = { isAluImm() || isAluReg() || isAlu1Bit() || isAlu2Bit() }
  def isCsr(): Bool         = { csrrw || csrrs || csrrc }
  def isCsrImm()            = { isCsr() && inst(14) }
  def isCsrReg()            = { isCsr() && !inst(14) }
  def isCondBr(): Bool      = { beq || bne || blt || bge || bltu || bgeu }
  def isScalarLoad(): Bool  = { lb || lh || lw || lbu || lhu || ld || lwu }
  def isScalarStore(): Bool = { sb || sh || sw || sd }
  def isFloat(): Bool       = { float.map(f => f.valid).getOrElse(false.B) }
  def isFloatLoad(): Bool   = {
    float.map(f => f.valid && f.bits.opcode === FloatOpcode.LOADFP).getOrElse(false.B)
  }
  def isFloatStore(): Bool = {
    float.map(f => f.valid && f.bits.opcode === FloatOpcode.STOREFP).getOrElse(false.B)
  }
  def isLsu(): Bool = {
    isScalarLoad() || isScalarStore() ||
    isFloatLoad() || isFloatStore() || (if (p.enableRvv) {
                                          rvv.get.valid && rvv.get.bits.isLoadStore()
                                        } else {
                                          false.B
                                        })
  }
  def isMul(): Bool       = { mul || mulh || mulhsu || mulhu || mulw }
  def isDvu(): Bool       = { div || divu || rem || remu || divw || divuw || remw || remuw }
  def drainsFetch(): Bool = { ebreak || wfi || mpause }
  def drainsLsu(): Bool   = { fencei || drainsFetch() }
  // Currently identical to drainsLsu() since every instruction that drains fetch also drains LSU.
  def isFency(): Bool = { drainsLsu() }

  // A conditional branch whose target offset has bit 1 set (inst[8]). The target is misaligned,
  // but the branch traps only if it is taken, which Bru decides.
  def isMisalignedBr(): Bool = { isCondBr() && inst(8) }

  // Instructions that should dispatch out of slot 0, with no other instructions
  // dispatched on the same cycle.
  def forceSlot0Only(): Bool = {
    isFency() || isCsr() || isFloat() || rvvReadsFloatRs1() || rvvWritesFrd() || isVtdiscard() ||
    isMisalignedBr()
  }

  // Checks if an instruction is an unconditional jump (jal/jalr).
  def isJump(): Bool = { jal || jalr }

  def floatWritesRd(): Bool = { float.map(f => f.valid && f.bits.scalar_rd).getOrElse(false.B) }
  def floatReadsScalarRs1(): Bool = {
    float.map(f => f.valid && f.bits.scalar_rs1).getOrElse(false.B)
  }
  def floatReadsFloatRs1(): Bool = {
    float.map(f => f.valid && f.bits.float_rs1).getOrElse(false.B)
  }
  def floatReadsRs2(): Bool = { float.map(f => f.valid && f.bits.uses_rs2).getOrElse(false.B) }
  def floatReadsRs3(): Bool = { float.map(f => f.valid && f.bits.uses_rs3).getOrElse(false.B) }

  def rvvReadsFloatRs1(): Bool = {
    rvv.map(x => x.valid && x.bits.readsFloatRs1()).getOrElse(false.B)
  }

  def rvvWritesFrd(): Bool = {
    rvv.map(x => x.valid && x.bits.writesFrd()).getOrElse(false.B)
  }

  def rvvWritesRd(): Bool = {
    if (p.enableRvv) {
      rvv.get.valid && rvv.get.bits.writesRd()
    } else {
      false.B
    }
  }

  // True for the VME (Zvt) mset* family. Always false when enableVme is off.
  def isVmeMset(): Bool = {
    if (p.enableVme) {
      rvv.get.valid && rvv.get.bits.isMsetAny()
    } else {
      false.B
    }
  }

  def isVector(): Bool = {
    rvv.map(_.valid).getOrElse(false.B)
  }

  def readsTile(): Bool = {
    if (p.enableVme) {
      rvv.map(r => r.valid && r.bits.readsTile()).getOrElse(false.B)
    } else {
      false.B
    }
  }

  def writesTile(): Bool = {
    if (p.enableVme) {
      rvv.map(r => r.valid && r.bits.writesTile()).getOrElse(false.B)
    } else {
      false.B
    }
  }

  def accessesTile(): Bool = {
    if (p.enableVme) {
      rvv.map(r => r.valid && r.bits.accessesTile()).getOrElse(false.B)
    } else {
      false.B
    }
  }

  def isVtdiscard(): Bool = {
    if (p.enableVme) {
      rvv.map(r => r.valid && r.bits.isVtdiscard()).getOrElse(false.B)
    } else {
      false.B
    }
  }

  def isVtfmm(): Bool = {
    if (p.enableVme) {
      rvv.map(r => r.valid && r.bits.isVtfmm()).getOrElse(false.B)
    } else {
      false.B
    }
  }

  def readsRs1(): Bool = {
    isCondBr() || isAluReg() || isAluImm() || isAlu1Bit() || isAlu2Bit() ||
    isCsr() || isMul() || isDvu() || jalr || floatReadsScalarRs1() ||
    (if (p.enableRvv) { rvv.get.valid && rvv.get.bits.readsRs1() }
     else { false.B })
  }
  def readsRs2(): Bool = {
    isCondBr() || isAluReg() || isAlu2Bit() || isScalarStore() || isCsrReg() ||
    isMul() || isDvu() ||
    (if (p.enableRvv) { rvv.get.valid && rvv.get.bits.readsRs2() }
     else { false.B })
  }

  // Check if argument should be set by immediate value
  def rs1Set(): Bool = { auipc || isCsrImm() }
  def rs2Set(): Bool = { rs1Set() || isAluImm() || isAlu1Bit() || lui || vlenb }
}

class Dispatch(p: Parameters) extends Module {
  val io = IO(new Bundle {
    // Core controls.
    val halted      = Input(Bool())
    val wfi         = Input(Valid(UInt(p.programCounterBits.W)))
    val interrupt   = Input(Bool())
    val lsuActive   = Input(Bool()) // lsu active
    val fetchActive = Input(Bool()) // fetch active

    val scoreboard = new Bundle {
      val regd = Input(UInt(32.W))
      val comb = Input(UInt(32.W))
    }
    val fscoreboard = Option.when(p.enableFloat)(Input(UInt(32.W)))

    // Branch status.
    val branchTaken = Input(Bool())

    // Fault status.
    val csrFault                = Output(Vec(p.instructionLanes, Bool()))
    val jalFault                = Output(Vec(p.instructionLanes, Bool()))
    val jalrFault               = Output(Vec(p.instructionLanes, Bool()))
    val bxxFault                = Output(Vec(p.instructionLanes, Bool()))
    val undefFault              = Output(Vec(p.instructionLanes, Bool()))
    val rvvFault                = Option.when(p.enableRvv)(Output(Vec(p.instructionLanes, Bool())))
    val vmeLoadMisalignedFault  = Option.when(p.enableVme)(Output(Vec(p.instructionLanes, Bool())))
    val vmeStoreMisalignedFault = Option.when(p.enableVme)(Output(Vec(p.instructionLanes, Bool())))
    val vmeMisalignedAddr       = Option.when(p.enableVme)(Output(UInt(p.programCounterBits.W)))
    val bruTarget               = Output(Vec(p.instructionLanes, UInt(p.programCounterBits.W)))
    val jalrTarget              = Input(Vec(p.instructionLanes, new RegfileBranchTargetIO(p)))

    val interlock = Input(Bool())

    // Decode input interface.
    val inst = Vec(p.instructionLanes, Flipped(Decoupled(new FetchInstruction(p))))

    // Register file decode cycle interface.
    val rs1Read    = Vec(p.instructionLanes, Flipped(new RegfileReadAddrIO(p)))
    val rs1Set     = Vec(p.instructionLanes, Flipped(new RegfileReadSetIO(p)))
    val rs2Read    = Vec(p.instructionLanes, Flipped(new RegfileReadAddrIO(p)))
    val rs2Set     = Vec(p.instructionLanes, Flipped(new RegfileReadSetIO(p)))
    val rdMark     = Vec(p.instructionLanes, Flipped(new RegfileWriteAddrIO(p)))
    val busRead    = Vec(p.instructionLanes, Flipped(new RegfileBusAddrIO(p)))
    val rdMark_flt = Option.when(p.enableFloat)(Flipped(new RegfileWriteAddrIO(p)))
    val rvvRdMark  =
      Option.when(p.enableRvv)(Vec(p.instructionLanes, Flipped(new RegfileWriteAddrIO(p))))
    val isVector = Option.when(p.enableRvv)(Output(Vec(p.instructionLanes, Bool())))
    val isTile   =
      Option.when(p.enableVme)(Output(Vec(p.instructionLanes, Bool())))
    val frs1Read =
      Option.when(p.enableFloat)(Vec(p.instructionLanes, Flipped(new RegfileReadAddrIO(p))))

    // ALU interface.
    val alu = Vec(p.instructionLanes, Valid(new AluCmd(p)))

    // Branch interface.
    val bru          = Vec(p.instructionLanes, Valid(new BruCmd(p)))
    val interruptReq = Output(Valid(UInt(p.programCounterBits.W)))

    // CSR interface.
    val csr = Valid(new CsrCmd(p))

    // LSU interface.
    val lsu              = Vec(p.instructionLanes, Decoupled(new LsuCmd(p)))
    val lsuQueueCapacity = Input(UInt(3.W))

    // Multiplier interface.
    val mlu = Vec(p.instructionLanes, Decoupled(new MluCmd(p)))

    // Divide interface.
    val dvu = Vec(p.instructionLanes, Decoupled(new DvuCmd(p)))

    // Rvv interface.
    val rvv =
      Option.when(p.enableRvv)(Vec(p.instructionLanes, Decoupled(new RvvCompressedInstruction(p))))
    val rvvState         = Option.when(p.enableRvv)(Input(Valid(new RvvConfigState(p))))
    val rvvIdle          = Option.when(p.enableRvv)(Input(Bool()))
    val rvvQueueCapacity = Option.when(p.enableRvv)(Input(UInt(4.W)))
    val rvvIllegal       = Option.when(p.enableRvv)(Input(Vec(p.instructionLanes, Bool())))
    val lsuFfLoadActive  = Option.when(p.enableRvv)(Input(Bool()))
    val mstatusMs        = Option.when(p.enableVme)(Input(UInt(2.W)))
    val vmeDiscard       = Option.when(p.enableVme)(Output(Bool()))
    val vmeMsDirty       = Option.when(p.enableVme)(Output(Bool()))
    val vmeVsDirty       = Option.when(p.enableVme)(Output(Bool()))
    val vmeFpDirty       = Option.when(p.enableVme && p.enableFloat)(Output(Bool()))

    // Float interface
    val float  = Option.when(p.enableFloat)(Decoupled(new FloatInstruction(p)))
    val csrFrm = Option.when(p.enableFloat)(Input(UInt(3.W)))

    val fbusPortAddr = Option.when(p.enableFloat)(Output(UInt(5.W)))

    val retirement_buffer_nSpace       = Input(UInt(log2Ceil(p.retirementBufferSize + 1).W))
    val retirement_buffer_empty        = Input(Bool())
    val retirement_buffer_trap_pending = Input(Bool())
    val single_step                    = Input(Bool())
    val debug_mode                     = Input(Bool())
    val branch                         = Output(Vec(p.instructionLanes, Bool()))
    val jump                           = Output(Vec(p.instructionLanes, Bool()))
  })
}

class DispatchV2(p: Parameters) extends Dispatch(p) {
  // Decode instructions
  val decodedInsts = (0 until p.instructionLanes).map(i =>
    DecodeInstruction(p, i, io.inst(i).bits.addr, io.inst(i).bits.inst, io.csrFrm.getOrElse(0.U))
  )

  // ---------------------------------------------------------------------------
  // Jumps
  // Determine if there has been a jump in the instruction stream. This can
  // include instructions that trigger context switches. Treat fences as jumps
  // as well.
  val isJump = decodedInsts.map(x => x.isJump() || x.ecall || x.mret || x.isFency())
  // NB: Only consumer of io.jump is ROB, for now.
  // Only report jal/jalr as jumps to ROB (not ecall, mret, ebreak, or mpause), since ROB
  // waits for a subsequent instruction to verify target continuity on isControlFlow entries
  // and prefetch stops at non-continuing instructions.
  io.jump := decodedInsts.map(_.isJump())
  val jumped = isJump.scan(false.B)(_ || _)

  // ---------------------------------------------------------------------------
  // Branching
  // The operations that can be dispatched after branching are ones that can be
  // completed in one cycle. In practice, this means Alu and Bru operations
  val isBranch = decodedInsts.map(_.isCondBr())
  io.branch := isBranch
  val branched        = isBranch.scan(false.B)(_ || _)
  val branchInterlock = (0 until p.instructionLanes).map(i => !branched(i))

  // ---------------------------------------------------------------------------
  // Scalar Scoreboard
  val rdAddr   = io.inst.map(_.bits.inst(11, 7))
  val writesRd = decodedInsts.map(d =>
    (!d.isVector() && !d.isScalarStore() && !d.isCondBr() && !d.isFloat()) ||
      (d.isFloat() && d.floatWritesRd()) ||
      d.rvvWritesRd()
  )

  val rdScoreboard = (0 until p.instructionLanes).map { i =>
    val rdOneHot = MuxOR(writesRd(i), UIntToOH(rdAddr(i), p.scalarRegCount))
    Cat(rdOneHot(p.scalarRegCount - 1, 1), 0.U(1.W))
  }
  val scoreboardScan = rdScoreboard.scan(0.U(p.scalarRegCount.W))(_ | _)
  // Note: regd comes from directly from registers, accessible on the same cycle
  // via the busPort of the register file. comb includes write forwarding.
  val regd               = scoreboardScan.map(_ | io.scoreboard.regd)
  val comb               = scoreboardScan.map(_ | io.scoreboard.comb)
  val rs1Addr            = io.inst.map(_.bits.inst(19, 15))
  val rs2Addr            = io.inst.map(_.bits.inst(24, 20))
  val usesRs1Regd        = decodedInsts.map(d => d.jalr || d.isLsu())
  val usesRs2Regd        = decodedInsts.map(d => d.isLsu() && d.readsRs2())
  val readScoreboardRegd = (0 until p.instructionLanes).map(i =>
    MuxOR(usesRs1Regd(i) && rs1Addr(i) =/= 0.U, UIntToOH(rs1Addr(i), 32)) |
      MuxOR(usesRs2Regd(i) && rs2Addr(i) =/= 0.U, UIntToOH(rs2Addr(i), 32))
  )

  val usesRs1Comb        = decodedInsts.map(d => d.readsRs1())
  val usesRs2Comb        = decodedInsts.map(d => d.readsRs2())
  val readScoreboardComb = (0 until p.instructionLanes).map(i =>
    MuxOR(usesRs1Comb(i) && rs1Addr(i) =/= 0.U, UIntToOH(rs1Addr(i), 32)) |
      MuxOR(usesRs2Comb(i) && rs2Addr(i) =/= 0.U, UIntToOH(rs2Addr(i), 32))
  )

  val readAfterWrite = (0 until p.instructionLanes).map(i =>
    (readScoreboardRegd(i) & regd(i)) =/= 0.U(32.W) ||
      (readScoreboardComb(i) & comb(i)) =/= 0.U(32.W)
  )
  val writeAfterWrite =
    (0 until p.instructionLanes).map(i => (rdScoreboard(i) & comb(i)) =/= 0.U(32.W))

  // ---------------------------------------------------------------------------
  // Floating-point Scoreboard
  val rs3Addr       = io.inst.map(_.bits.inst(31, 27))
  val writesFloatRd = decodedInsts.map(d =>
    (d.isFloat() && !d.floatWritesRd()) ||
      d.rvvWritesFrd()
  )
  val floatReadScoreboard = if (p.enableFloat) {
    (0 until p.instructionLanes).map(i =>
      MuxOR(
        decodedInsts(i).floatReadsFloatRs1() || decodedInsts(i).rvvReadsFloatRs1(),
        UIntToOH(rs1Addr(i), p.floatRegCount)
      ) |
        MuxOR(decodedInsts(i).floatReadsRs2(), UIntToOH(rs2Addr(i), p.floatRegCount)) |
        MuxOR(decodedInsts(i).floatReadsRs3(), UIntToOH(rs3Addr(i), p.floatRegCount))
    )
  } else { (0 until p.instructionLanes).map(_ => 0.U(p.floatRegCount.W)) }

  val floatRdScoreboard = if (p.enableFloat) {
    (0 until p.instructionLanes).map(i =>
      MuxOR(writesFloatRd(i), UIntToOH(rdAddr(i), p.floatRegCount))
    )
  } else { (0 until p.instructionLanes).map(_ => 0.U(p.floatRegCount.W)) }
  val floatScoreboardScan = floatRdScoreboard.scan(0.U(p.floatRegCount.W))(_ | _)
  val fcomb               = floatScoreboardScan.map(_ | io.fscoreboard.getOrElse(0.U))
  val floatReadAfterWrite = (0 until p.instructionLanes).map(i =>
    (floatReadScoreboard(i) & fcomb(i)) =/= 0.U(p.floatRegCount.W)
  )
  val floatWriteAfterWrite = (0 until p.instructionLanes).map(i =>
    (floatRdScoreboard(i) & fcomb(i)) =/= 0.U(p.floatRegCount.W)
  )
  // For floating point store
  if (p.enableFloat) {
    io.fbusPortAddr.get := rs2Addr(0)
  }

  // ---------------------------------------------------------------------------
  // Fence interlocks
  val drainLsuInterlock   = decodedInsts.map(x => !(x.drainsLsu() && io.lsuActive))
  val drainFetchInterlock = decodedInsts.map(x => !(x.drainsFetch() && io.fetchActive))

  // ---------------------------------------------------------------------------
  // Slot 0 interlock
  val slot0Interlock = (0 until p.instructionLanes).map(i =>
    if (i == 0) {
      true.B
    } else {
      !decodedInsts(0).forceSlot0Only() && !decodedInsts(i).forceSlot0Only()
    }
  )

  // ---------------------------------------------------------------------------
  // Rvv config interlock rules
  // RVV Load store unit requires valid config state on dispatch.
  val configInvalid = if (p.enableRvv) {
    val configChange = decodedInsts.map(x => x.rvv.get.valid && x.rvv.get.bits.isVset())
    configChange.scan(!io.rvvState.get.valid)(_ || _)
  } else {
    Seq.fill(p.instructionLanes)(false.B)
  }

  // Every RVV instruction resets vstart to zero, so an LSU op behind an older
  // RVV instruction in the same packet uses vstart = 0. This matches
  // RvvFrontEnd and the retirement buffer, which use the same rvv.valid
  // predicate. An older RVV instruction that doesn't reset vstart must trap,
  // and then this op is squashed. rvvVillRobEmptyInterlock ensures such a
  // squashed op is never a vector load/store.
  val rvvVstartCleared = Option.when(p.enableRvv) {
    decodedInsts.map(_.rvv.get.valid).scan(false.B)(_ || _)
  }

  val rvvConfigInterlock = if (p.enableRvv) {
    val ffLoadChange =
      decodedInsts.map(x => x.rvv.get.valid && x.rvv.get.bits.isFaultOnlyFirstLoad())
    val ffPending      = ffLoadChange.scan(io.lsuFfLoadActive.get)(_ || _)
    val canDispatchRvv = (0 until p.instructionLanes).map(i =>
      (!decodedInsts(i).rvv.get.valid ||               // Don't lock non-rvv
        !decodedInsts(i).rvv.get.bits.isLoadStore() || // Non-LSU can handle change
        // Wait for any older RVV instruction in an earlier lane or in RvvFrontEnd
        // to be validated before dispatching a vector load/store into the scalar LSU,
        // and require valid vtype state for non-whole-register loads/stores.
        (!rvvVstartCleared.get(i) &&
          io.rvvState.get.valid &&
          (decodedInsts(i).rvv.get.bits.isWholeRegisterLoadStore() || !configInvalid(i)))) &&
        !(decodedInsts(i).rvv.get.valid && ffPending(i)) && // Wait for fault-only-first vl update
        !(decodedInsts(i).isCsr() && ffPending(i))          // Wait before reading CSR vl
    )
    canDispatchRvv
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // ---------------------------------------------------------------------------
  // Rvv Vstart
  // If an instruction requires vstart == 0, don't allow that instruction to
  // execute when vstart != 0
  val rvvVstartInterlock = if (p.enableRvv) {
    (0 until p.instructionLanes).map(i => {
      val invalidVstart =
        decodedInsts(i).rvv.get.valid &&
          decodedInsts(i).rvv.get.bits.requireZeroVstart() &&
          (configInvalid(i) || (io.rvvState.get.bits.vstart =/= 0.U))
      !invalidVstart
    })
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // ---------------------------------------------------------------------------
  // In-flight vtype / VME mtwiden tracking
  // Track instructions that modify vtype or mtwiden (vset* and msetmtype{i})
  // without stalling back-to-back msettn/msettm/msettk dimension updates.
  val vtypeMtwidenInFlight = if (p.enableRvv) {
    RegNext(
      (0 until p.instructionLanes)
        .map(i =>
          io.rvv.get(i).fire &&
            decodedInsts(i).rvv.get.valid &&
            decodedInsts(i).rvv.get.bits.changesVtypeOrMtwiden()
        )
        .reduce(_ || _),
      false.B
    )
  } else {
    false.B
  }

  val vtypeMtwidenInvalid = if (p.enableRvv) {
    val change = decodedInsts.map(x => x.rvv.get.valid && x.rvv.get.bits.changesVtypeOrMtwiden())
    change.scan(vtypeMtwidenInFlight)(_ || _)
  } else {
    Seq.fill(p.instructionLanes)(false.B)
  }

  // CSR writes update frm in Csr one cycle after io.csr.valid; hold vector
  // floating-point arithmetic for that cycle so its legality is not evaluated
  // against a stale frm.
  val csrInFlight = RegNext(io.csr.valid, false.B)

  // ---------------------------------------------------------------------------
  // Rvv Dynamic Legality (vill, EMUL bounds, NF*EMUL <= 8, register group
  // alignment, indexed load/store overlap, VME mtwiden != 0, and OP-VE mode /
  // operand-base legality)
  // Check vill, mtwiden=0, and OP-VE dynamic legality at scalar dispatch so
  // trapping RVV/Zvt instructions fault at Slot 0 in Decode and never allow
  // younger scalar instructions in the same decode packet to execute ahead of
  // the trap.
  // Whole-register loads/stores (vl<nf>r.v / vs<nf>r.v) and whole-register moves
  // (vmv<nr>r.v) ignore vtype and vill (RVV 1.0 §7.9, §16.8).
  val rvvDynamicInterlock = if (p.enableRvv) {
    (0 until p.instructionLanes).map(i => {
      val dRvv         = decodedInsts(i).rvv.get
      val reqVillClear = dRvv.valid && dRvv.bits.requiresVillClear()
      val invalidVill  = reqVillClear && (vtypeMtwidenInvalid(i) || io.rvvState.get.bits.vill)
      val isVtxmmLegal = if (p.enableVme) {
        dRvv.bits.isLegalVtxmmDynamic(
          io.rvvState.get.bits.sew,
          io.rvvState.get.bits.lmul_orig,
          io.rvvState.get.bits.mtwiden.get,
          io.rvvState.get.bits.altfmt.get,
          io.csrFrm.getOrElse(0.U)
        )
      } else {
        true.B
      }
      val invalidVme = if (p.enableVme) {
        dRvv.valid && (
          (dRvv.bits.requiresValidMtwiden() &&
            (vtypeMtwidenInvalid(i) || !io.rvvState.get.bits.mtwiden.get.orR)) ||
            !isVtxmmLegal
        )
      } else {
        false.B
      }
      val isLsuLegal = dRvv.bits.isLegalLsuDynamic(
        io.rvvState.get.bits.sew,
        io.rvvState.get.bits.lmul_orig,
        io.rvvState.get.bits.vill,
        io.rvvState.get.bits.mtwiden.getOrElse(0.U)
      )
      val invalidLsu = dRvv.valid && dRvv.bits.isLoadStore() && !configInvalid(i) && !isLsuLegal
      // RvvFrontEnd judges register groups, overlaps, SEW and frm of vector
      // arithmetic. Its own trap comes one cycle too late for this packet.
      val invalidArithmetic = reqVillClear &&
        (io.rvvIllegal.get(i) || (dRvv.bits.isFloatArithmetic() && csrInFlight))
      !invalidVill && !invalidVme && !invalidLsu && !invalidArithmetic
    })
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // ---------------------------------------------------------------------------
  // VME mstatus.MS / vtdiscard interlocks
  // When mstatus.MS == Off (0), tile instructions and vtdiscard must fault as illegal instruction.
  // When vill == 1, vtdiscard must fault as illegal instruction.
  val vmeMsOffInterlock = if (p.enableVme) {
    (0 until p.instructionLanes).map(i => {
      val isTileOrDiscard = decodedInsts(i).accessesTile()
      val msOff           = io.mstatusMs.get === 0.U
      !(isTileOrDiscard && msOff)
    })
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  val vmeDiscardVillInterlock = if (p.enableVme) {
    (0 until p.instructionLanes).map(i => {
      val isDiscard = decodedInsts(i).isVtdiscard()
      val vill      = configInvalid(i) || io.rvvState.get.bits.vill
      val inFlight  = !io.retirement_buffer_empty || !io.rvvIdle.getOrElse(true.B) || io.lsuActive
      !(isDiscard && (vill || inFlight))
    })
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // Rvv Vill serialization
  // With vill=1, an older RVV arithmetic instruction traps in RvvFrontEnd after
  // it has been dispatched. Whole-register loads/stores are legal under vill,
  // so without this they could run in the scalar LSU ahead of that trap, and
  // the squashed op's lsu2rvv result would reach the RVV backend after the
  // flush and hang it. Rather than gating only whole-register loads/stores,
  // stall all RVV instructions (e.g. vset{i}vl{i}, whole-register moves, and
  // whole-register loads/stores) while vill=1 so they only dispatch from slot 0
  // once the retirement buffer has drained. rvvConfigInterlock keeps vector
  // loads/stores back while the config state is invalid, so vill is up to date
  // here.
  val rvvVillRobEmptyInterlock = if (p.enableRvv) {
    (0 until p.instructionLanes).map(i => {
      val isRvv = decodedInsts(i).rvv.get.valid
      !isRvv || !io.rvvState.get.bits.vill || ((i == 0).B && io.retirement_buffer_empty)
    })
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // ---------------------------------------------------------------------------
  // Rvv Interlock
  val rvvInterlock = if (p.enableRvv) {
    val isRvv      = decodedInsts.map(x => x.rvv.get.valid)
    val isRvvCount = isRvv.scan(0.U(4.W))(_ + _)
    (0 until p.instructionLanes).map(i => isRvvCount(i + 1) <= io.rvvQueueCapacity.get)
  } else {
    Seq.fill(p.instructionLanes)(true.B)
  }

  // ---------------------------------------------------------------------------
  // LSU Interlock
  val isLsu        = decodedInsts.map(x => x.isLsu())
  val isLsuCount   = isLsu.scan(0.U(4.W))(_ + _)
  val lsuInterlock =
    (0 until p.instructionLanes).map(i => isLsuCount(i + 1) <= io.lsuQueueCapacity)

  // ---------------------------------------------------------------------------
  // Undef
  // Ensure undef op is only handled in the first slot
  val undefInterlock = (0 until p.instructionLanes).map(i =>
    if (i == 0) { true.B }
    else { !decodedInsts(i).undef }
  )

  // ---------------------------------------------------------------------------
  // Core idle
  // Evaluate whether the core is idle.
  // The general method of operation is to check that
  // scoreboards for register files are clear, and no LSU operation is active.
  val coreIdle =
    (
      (io.scoreboard.regd === 0.U) &&
        (io.fscoreboard.getOrElse(0.U) === 0.U) &&
        io.rvvIdle.getOrElse(true.B) &&
        !io.lsuActive &&
        io.dvu(0).ready &&
        io.float.map(_.ready).getOrElse(true.B)
    )

  // ---------------------------------------------------------------------------
  // Single step
  val singleStepInterlock =
    (0 until p.instructionLanes).map(i => !io.single_step || ((i == 0).B && coreIdle))

  // ---------------------------------------------------------------------------
  // MPAUSE
  val mpauseInterlock =
    (0 until p.instructionLanes).map(i => !decodedInsts(i).mpause || ((i == 0).B && coreIdle))

  // ---------------------------------------------------------------------------
  // WFI
  val wfiInterlock = (0 until p.instructionLanes).map(i =>
    !decodedInsts(i).wfi || ((i == 0).B && coreIdle && io.retirement_buffer_empty)
  )

  // ---------------------------------------------------------------------------
  // VME Tile Load/Store Misalignment (Zvt v0.4 §1.1.6)
  val vmeMisaligned = Option.when(p.enableVme) {
    (0 until p.instructionLanes).map(i => {
      val isLegalVmeLdSt = decodedInsts(i).rvv.get.valid &&
        decodedInsts(i).rvv.get.bits.isVmeLdSt() &&
        (io.mstatusMs.get =/= 0.U) &&
        !configInvalid(i) &&
        !io.rvvState.get.bits.vill &&
        io.rvvState.get.bits.mtwiden.get.orR
      val effVstart = Mux(rvvVstartCleared.get(i), 0.U, io.rvvState.get.bits.vstart)
      val vlTile    = Mux(io.rvvState.get.bits.vl < p.vmeTe.U, io.rvvState.get.bits.vl, p.vmeTe.U)
      val nf        = io.inst(i).bits.inst(31, 29)
      val rs1Val    = io.jalrTarget(i).data
      val misalignedAddr =
        ((nf === "b001".U) && rs1Val(0)) ||
          ((nf === "b010".U) && (rs1Val(1, 0) =/= 0.U))
      isLegalVmeLdSt && !readAfterWrite(i) && (effVstart < vlTile) && misalignedAddr
    })
  }
  val vmeMisalignedInterlock = vmeMisaligned
    .map(_.map(!_))
    .getOrElse(
      Seq.fill(p.instructionLanes)(true.B)
    )

  // ---------------------------------------------------------------------------
  // Combine above rules. This variable represents which instructions can be
  // dispatched before in-orderness and back-pressure are considered.
  val canDispatch = (0 until p.instructionLanes).map(i =>
    !io.halted &&                 // Don't dispatch if halted
      !io.wfi.valid &&            // Don't dispatch while waiting in WFI
      !io.interrupt &&            // Stall new dispatches while taking an interrupt
      !io.interlock &&            // Don't dispatch when interlocked
      io.inst(i).valid &&         // Instruction should be valid to dispatch
      !jumped(i) &&               // Don't dispatch after a jump
      !readAfterWrite(i) &&       // Avoid RAW hazards
      !writeAfterWrite(i) &&      // Avoid WAW hazards
      !floatReadAfterWrite(i) &&  // Avoid RAW hazards
      !floatWriteAfterWrite(i) && // Avoid WAW hazards
      branchInterlock(i) &&       // Only branch/alu can be dispatched after a branch
      drainLsuInterlock(i) &&     // Don't dispatch if LSU drain interlocked
      drainFetchInterlock(i) &&   // Don't dispatch if fetch drain interlocked
      slot0Interlock(i) &&        // Special instructions execute out of slot 0 only
      rvvConfigInterlock(i) &&    // Rvv interlock rules
      rvvVstartInterlock(i) &&    // Don't dispatch illegal vstart != 0
      rvvDynamicInterlock(i) &&   // Don't dispatch dynamically illegal RVV instructions
      vmeMsOffInterlock(i) && // Don't dispatch tile instructions or vtdiscard if mstatus.MS == Off
      vmeDiscardVillInterlock(i) &&  // Don't dispatch vtdiscard if vill == 1
      vmeMisalignedInterlock(i) &&   // Don't dispatch misaligned vtle/vtse
      rvvVillRobEmptyInterlock(i) && // Stall RVV instructions until ROB drains when vill == 1
      // rvvLsuInterlock(i) &&  // Dispatch only one Rvv LsuOp
      lsuInterlock(i) &&                     // Ensure lsu instructions can be dispatched into queue
      rvvInterlock(i) &&                     // Ensure rvv instructions can be dispatched into queue
      undefInterlock(i) &&                   // Ensure undef is only dispatched from first slot
      (i.U < io.retirement_buffer_nSpace) && // Retirement buffer needs space for our slot
      !io.retirement_buffer_trap_pending &&  // Stall dispatch when a trap is pending
      (!decodedInsts(i)
        .isCsr() || io.retirement_buffer_empty) && // CSRs must wait for ROB to be empty
      // Branches with a misaligned target must wait for ROB to be empty, like CSRs.
      (!decodedInsts(i).isMisalignedBr() || io.retirement_buffer_empty) &&
      singleStepInterlock(i) &&
      mpauseInterlock(i) &&
      wfiInterlock(i)
  )

  io.undefFault := (0 until p.instructionLanes).map(i =>
    if (i == 0) { canDispatch(0) && decodedInsts(0).undef }
    else { false.B }
  )

  // Drain all in-flight work before injecting a precise interrupt into Bru(0).
  val interruptPc   = Mux(io.wfi.valid, io.wfi.bits, io.inst(0).bits.addr)
  val takeInterrupt = io.interrupt &&
    !io.halted &&
    !io.interlock &&
    !io.branchTaken &&
    (io.inst(0).valid || io.wfi.valid) &&
    coreIdle &&
    io.retirement_buffer_empty &&
    !io.retirement_buffer_trap_pending
  io.interruptReq := MakeValid(takeInterrupt, interruptPc)

  // ---------------------------------------------------------------------------
  // Try-dispatch loop.
  // Back-pressure from execution units gets applied here
  val lastReady = Wire(Vec(p.instructionLanes + 1, Bool()))
  lastReady(0) := true.B // TODO(derekjchow): Set to halted?
  for (i <- 0 until p.instructionLanes) {
    val tryDispatch = lastReady(i) && canDispatch(i)
    val d           = decodedInsts(i)

    // -------------------------------------------------------------------------
    // Alu
    val alu = MuxUpTo1H(
      MakeValid(false.B, AluOp.ADD),
      Seq(
        // RV32IM
        (d.auipc || d.addi || d.add) -> MakeValid(true.B, AluOp.ADD),
        d.sub                        -> MakeValid(true.B, AluOp.SUB),
        (d.slti || d.slt)            -> MakeValid(true.B, AluOp.SLT),
        (d.sltiu || d.sltu)          -> MakeValid(true.B, AluOp.SLTU),
        (d.xori || d.xor)            -> MakeValid(true.B, AluOp.XOR),
        (d.ori || d.or)              -> MakeValid(true.B, AluOp.OR),
        (d.andi || d.and)            -> MakeValid(true.B, AluOp.AND),
        (d.slli || d.sll)            -> MakeValid(true.B, AluOp.SLL),
        (d.srli || d.srl)            -> MakeValid(true.B, AluOp.SRL),
        (d.srai || d.sra)            -> MakeValid(true.B, AluOp.SRA),
        (d.lui || d.vlenb)           -> MakeValid(true.B, AluOp.LUI),
        // ZBB
        d.andn  -> MakeValid(true.B, AluOp.ANDN),
        d.orn   -> MakeValid(true.B, AluOp.ORN),
        d.xnor  -> MakeValid(true.B, AluOp.XNOR),
        d.clz   -> MakeValid(true.B, AluOp.CLZ),
        d.ctz   -> MakeValid(true.B, AluOp.CTZ),
        d.cpop  -> MakeValid(true.B, AluOp.CPOP),
        d.max   -> MakeValid(true.B, AluOp.MAX),
        d.maxu  -> MakeValid(true.B, AluOp.MAXU),
        d.min   -> MakeValid(true.B, AluOp.MIN),
        d.minu  -> MakeValid(true.B, AluOp.MINU),
        d.sextb -> MakeValid(true.B, AluOp.SEXTB),
        d.sexth -> MakeValid(true.B, AluOp.SEXTH),
        d.rol   -> MakeValid(true.B, AluOp.ROL),
        d.ror   -> MakeValid(true.B, AluOp.ROR),
        d.orcb  -> MakeValid(true.B, AluOp.ORCB),
        d.rev8  -> MakeValid(true.B, AluOp.REV8),
        d.zexth -> MakeValid(true.B, AluOp.ZEXTH),
        d.rori  -> MakeValid(true.B, AluOp.ROR),
        // ZBB (64-bit Word operations)
        d.clzw              -> MakeValid(true.B, AluOp.CLZW),
        d.ctzw              -> MakeValid(true.B, AluOp.CTZW),
        d.cpopw             -> MakeValid(true.B, AluOp.CPOPW),
        d.rolw              -> MakeValid(true.B, AluOp.ROLW),
        (d.rorw || d.roriw) -> MakeValid(true.B, AluOp.RORW),
        // RV64I
        (d.addiw || d.addw) -> MakeValid(true.B, AluOp.ADDW),
        d.subw              -> MakeValid(true.B, AluOp.SUBW),
        (d.slliw || d.sllw) -> MakeValid(true.B, AluOp.SLLW),
        (d.srliw || d.srlw) -> MakeValid(true.B, AluOp.SRLW),
        (d.sraiw || d.sraw) -> MakeValid(true.B, AluOp.SRAW)
      )
    )
    io.alu(i).valid     := tryDispatch && alu.valid
    io.alu(i).bits.addr := rdAddr(i)
    io.alu(i).bits.op   := alu.bits

    // -------------------------------------------------------------------------
    // Bru
    val bru = MuxUpTo1H(
      MakeValid(false.B, BruOp.JAL),
      Seq(
        d.jal    -> MakeValid(true.B, BruOp.JAL),
        d.jalr   -> MakeValid(true.B, BruOp.JALR),
        d.beq    -> MakeValid(true.B, BruOp.BEQ),
        d.bne    -> MakeValid(true.B, BruOp.BNE),
        d.blt    -> MakeValid(true.B, BruOp.BLT),
        d.bge    -> MakeValid(true.B, BruOp.BGE),
        d.bltu   -> MakeValid(true.B, BruOp.BLTU),
        d.bgeu   -> MakeValid(true.B, BruOp.BGEU),
        d.ebreak -> MakeValid(true.B, BruOp.EBREAK),
        d.ecall  -> MakeValid(true.B, BruOp.ECALL),
        d.mpause -> MakeValid(true.B, BruOp.MPAUSE),
        d.mret   -> MakeValid(true.B, BruOp.MRET),
        d.wfi    -> MakeValid(true.B, BruOp.WFI)
      )
    )
    val bru_target = io.inst(i).bits.addr + Mux(io.inst(i).bits.inst(2), d.immjal, d.immbr)
    io.bru(i).bits.fwd    := io.inst(i).bits.brchFwd
    io.bru(i).bits.op     := bru.bits
    io.bru(i).bits.pc     := io.inst(i).bits.addr
    io.bru(i).bits.target := bru_target
    io.bru(i).bits.link   := rdAddr(i)
    io.bru(i).bits.inst   := io.inst(i).bits.inst

    val jalFault =
      tryDispatch && bru.valid && (bru.bits === BruOp.JAL) && ((bru_target & 0x3.U) =/= 0.U) && !io.branchTaken
    val jalrFault = tryDispatch && bru.valid && (bru.bits === BruOp.JALR) && ((io
      .jalrTarget(i)
      .data & 0x2.U) =/= 0.U) && !io.branchTaken
    // A conditional branch with a misaligned target faults only when taken, so Bru raises
    // that fault after evaluating the branch condition.
    val bxxFault = false.B
    io.jalFault(i)  := jalFault
    io.jalrFault(i) := jalrFault
    io.bxxFault(i)  := bxxFault
    io.bruTarget(i) := io.bru(i).bits.target
    io.bru(i).valid := tryDispatch && bru.valid && !(jalFault || jalrFault || bxxFault)

    // -------------------------------------------------------------------------
    // Mlu
    val mlu = MuxUpTo1H(
      MakeValid(false.B, MluOp.MUL),
      Seq(
        d.mul    -> MakeValid(true.B, MluOp.MUL),
        d.mulh   -> MakeValid(true.B, MluOp.MULH),
        d.mulhsu -> MakeValid(true.B, MluOp.MULHSU),
        d.mulhu  -> MakeValid(true.B, MluOp.MULHU),
        d.mulw   -> MakeValid(true.B, MluOp.MULW)
      )
    )
    io.mlu(i).valid     := tryDispatch && mlu.valid
    io.mlu(i).bits.addr := rdAddr(i)
    io.mlu(i).bits.op   := mlu.bits

    // -------------------------------------------------------------------------
    // Dvu
    val dvu = MuxUpTo1H(
      MakeValid(false.B, DvuOp.DIV),
      Seq(
        d.div   -> MakeValid(true.B, DvuOp.DIV),
        d.divu  -> MakeValid(true.B, DvuOp.DIVU),
        d.rem   -> MakeValid(true.B, DvuOp.REM),
        d.remu  -> MakeValid(true.B, DvuOp.REMU),
        d.divw  -> MakeValid(true.B, DvuOp.DIVW),
        d.divuw -> MakeValid(true.B, DvuOp.DIVUW),
        d.remw  -> MakeValid(true.B, DvuOp.REMW),
        d.remuw -> MakeValid(true.B, DvuOp.REMUW)
      )
    )
    io.dvu(i).valid     := tryDispatch && dvu.valid
    io.dvu(i).bits.addr := rdAddr(i)
    io.dvu(i).bits.op   := dvu.bits

    // -------------------------------------------------------------------------
    // Lsu
    val lsu = MuxUpTo1H(
      MakeValid(false.B, LsuOp.LB),
      Seq(
        d.lb     -> MakeValid(true.B, LsuOp.LB),
        d.lh     -> MakeValid(true.B, LsuOp.LH),
        d.lw     -> MakeValid(true.B, LsuOp.LW),
        d.lbu    -> MakeValid(true.B, LsuOp.LBU),
        d.lhu    -> MakeValid(true.B, LsuOp.LHU),
        d.lwu    -> MakeValid(true.B, LsuOp.LWU),
        d.ld     -> MakeValid(true.B, LsuOp.LD),
        d.sb     -> MakeValid(true.B, LsuOp.SB),
        d.sh     -> MakeValid(true.B, LsuOp.SH),
        d.sw     -> MakeValid(true.B, LsuOp.SW),
        d.sd     -> MakeValid(true.B, LsuOp.SD),
        d.fencei -> MakeValid(true.B, LsuOp.FENCEI)
      ) ++ Option
        .when(p.enableFloat) {
          Seq(
            (d.isFloatLoad() || d.isFloatStore()) -> Mux(
              d.float.get.bits.rm === "b001".U,
              MakeValid(true.B, LsuOp.FLOAT_H),
              MakeValid(true.B, LsuOp.FLOAT)
            )
          )
        }
        .getOrElse(Seq()) ++ Option
        .when(p.enableRvv) {
          val isVme     = if (p.enableVme) d.rvv.get.bits.isVmeLdSt() else false.B
          val isRvvLoad = d.rvv.get.valid &&
            (d.rvv.get.bits.opcode === RvvCompressedOpcode.RVVLOAD) && !isVme
          val isRvvStore = d.rvv.get.valid &&
            (d.rvv.get.bits.opcode === RvvCompressedOpcode.RVVSTORE) && !isVme
          val mop = d.rvv.get.bits.mop
          Seq(
            (isRvvLoad && (mop === RvvAddressingMode.UNIT_STRIDE)) -> MakeValid(
              true.B,
              LsuOp.VLOAD_UNIT
            ),
            (isRvvLoad && (mop === RvvAddressingMode.INDEXED_UNORDERED)) -> MakeValid(
              true.B,
              LsuOp.VLOAD_UINDEXED
            ),
            (isRvvLoad && (mop === RvvAddressingMode.STRIDED)) -> MakeValid(
              true.B,
              LsuOp.VLOAD_STRIDED
            ),
            (isRvvLoad && (mop === RvvAddressingMode.INDEXED_ORDERED)) -> MakeValid(
              true.B,
              LsuOp.VLOAD_OINDEXED
            ),
            (isRvvStore && (mop === RvvAddressingMode.UNIT_STRIDE)) -> MakeValid(
              true.B,
              LsuOp.VSTORE_UNIT
            ),
            (isRvvStore && (mop === RvvAddressingMode.INDEXED_UNORDERED)) -> MakeValid(
              true.B,
              LsuOp.VSTORE_UINDEXED
            ),
            (isRvvStore && (mop === RvvAddressingMode.STRIDED)) -> MakeValid(
              true.B,
              LsuOp.VSTORE_STRIDED
            ),
            (isRvvStore && (mop === RvvAddressingMode.INDEXED_ORDERED)) -> MakeValid(
              true.B,
              LsuOp.VSTORE_OINDEXED
            )
          )
        }
        .getOrElse(Seq()) ++ Option
        .when(p.enableVme) {
          val isVmeLoad = d.rvv.get.valid &&
            (d.rvv.get.bits.opcode === RvvCompressedOpcode.RVVLOAD) &&
            d.rvv.get.bits.isVmeLdSt()
          val isVmeStore = d.rvv.get.valid &&
            (d.rvv.get.bits.opcode === RvvCompressedOpcode.RVVSTORE) &&
            d.rvv.get.bits.isVmeLdSt()
          Seq(
            isVmeLoad -> MakeValid(
              true.B,
              LsuOp.VTLOAD
            ),
            isVmeStore -> MakeValid(
              true.B,
              LsuOp.VTSTORE
            )
          )
        }
        .getOrElse(Seq())
    )
    io.lsu(i).valid      := tryDispatch && lsu.valid
    io.lsu(i).bits.store := io.inst(i).bits.inst(5)
    io.lsu(i).bits.addr  := rdAddr(i)
    io.lsu(i).bits.op    := lsu.bits
    io.lsu(i).bits.pc    := io.inst(i).bits.addr
    if (p.enableRvv) {
      io.lsu(i).bits.elemWidth.get     := io.inst(i).bits.inst(14, 12)
      io.lsu(i).bits.nfields.get       := io.inst(i).bits.inst(31, 29)
      io.lsu(i).bits.bit24To20.get     := io.inst(i).bits.inst(24, 20)
      io.lsu(i).bits.vm.get            := io.inst(i).bits.inst(25)
      io.lsu(i).bits.vstartCleared.get := rvvVstartCleared.get(i)
    }

    // -------------------------------------------------------------------------
    // Csr
    if (i == 0) {
      val csr = MuxUpTo1H(
        MakeValid(false.B, CsrOp.CSRRW),
        Seq(
          d.csrrw -> MakeValid(true.B, CsrOp.CSRRW),
          d.csrrs -> MakeValid(true.B, CsrOp.CSRRS),
          d.csrrc -> MakeValid(true.B, CsrOp.CSRRC)
        )
      )
      val csr_bits_index                   = io.inst(0).bits.inst(31, 20)
      val (csr_address, csr_address_valid) = CsrAddress.safe(csr_bits_index)
      val is_csr_write     = !(csr.bits.isOneOf(CsrOp.CSRRS, CsrOp.CSRRC) && rs1Addr(0) === 0.U)
      val is_csr_read_only = csr_bits_index(11, 10) === 3.U
      val is_csr_rv32_only = if (p.xlen == 64) {
        csr_address.isOneOf(
          CsrAddress.MSTATUSH,
          CsrAddress.MCYCLEH,
          CsrAddress.MINSTRETH,
          CsrAddress.CYCLEH,
          CsrAddress.INSTRETH
        )
      } else { false.B }
      // vcsr (0x00F) is only valid when RVV is enabled; trap as illegal on scalar-only cores.
      val is_vcsr_csr  = csr_address === CsrAddress.VCSR
      val is_debug_csr = csr_bits_index(11, 4) === 0x7b.U
      val csr_op_valid =
        csr_address_valid && !is_csr_rv32_only && (!is_vcsr_csr || p.enableRvv.B) &&
          !(is_csr_write && is_csr_read_only) && (!is_debug_csr || io.debug_mode)
      // Stall reads of vxsat (0x009), vcsr (0x00F), and (when VME is enabled)
      // mtype (0xC23) until the vector unit is idle. These CSRs can be
      // modified by in-flight vector instructions: saturating arithmetic sets
      // vxsat (vcsr contains vxsat as a bitfield); mset* updates mtype.
      val isVxsatOrVcsr = csr_bits_index === 0x009.U || csr_bits_index === 0x00f.U ||
        (if (p.enableVme) { csr_bits_index === 0xc23.U }
         else { false.B })
      val rvvIdleOrNotVxsat = io.rvvIdle.getOrElse(true.B) || !isVxsatOrVcsr
      io.csr.valid := tryDispatch && csr.valid && csr_op_valid &&
        io.float.map(_.ready).getOrElse(true.B) && rvvIdleOrNotVxsat
      io.csr.bits.addr  := rdAddr(i)
      io.csr.bits.index := csr_bits_index
      io.csr.bits.rs1   := rs1Addr(i)
      io.csr.bits.op    := csr.bits
      io.csrFault(0)    := csr.valid && !csr_op_valid && tryDispatch
    } else {
      io.csrFault(i) := false.B
    }

    // -------------------------------------------------------------------------
    // Rvv
    if (p.enableRvv) {
      io.rvv.get(i).valid := tryDispatch && d.rvv.get.valid
      io.rvv.get(i).bits  := d.rvv.get.bits
    }

    // -------------------------------------------------------------------------
    // Floating point
    if (p.enableFloat && (i == 0)) {
      io.float.get.valid := tryDispatch && d.float.get.valid && !(d.isFloatLoad() || d
        .isFloatStore())
      io.float.get.bits := d.float.get.bits
    }

    // -------------------------------------------------------------------------
    // WFI
    // wfi instruction is handled by the bru.

    // -------------------------------------------------------------------------
    // Fence
    val fenceValid = if (i == 0) { tryDispatch && (d.fence || d.fencetso) }
    else { false.B }

    // Set next lastReady if dispatched.
    val dispatched =
      Seq(io.alu(i).fire, io.bru(i).fire, io.mlu(i).fire, io.dvu(i).fire, io.lsu(i).fire) ++
        Option.when(i == 0)(Seq(io.csr.valid, fenceValid)).getOrElse(Seq()) ++
        Option.when(p.enableRvv)(Seq(io.rvv.get(i).fire)).getOrElse(Seq()) ++
        Option.when(p.enableFloat && i == 0)(Seq(io.float.get.fire)).getOrElse(Seq())
    lastReady(i + 1) := dispatched.reduce(_ || _)
  }

  for (i <- 0 until p.instructionLanes) {
    io.inst(i).ready := lastReady(i + 1)
  }

  // Fault handling for RVV
  if (p.enableRvv) {
    for (i <- 0 until p.instructionLanes) {
      io.rvvFault.get(i) := (if (i == 0) {
                               // Return fault if vstart != 0
                               val requireZeroVstart = decodedInsts(i).rvv.get.valid &&
                                 decodedInsts(0).rvv.get.bits.requireZeroVstart()
                               val vStartNotZero = io.rvvState.get.valid &&
                                 (io.rvvState.get.bits.vstart =/= 0.U)
                               val invalidVstart = requireZeroVstart && vStartNotZero

                               // Return fault if vill is set for instructions requiring a valid vtype.
                               val isNonWrLdSt = decodedInsts(0).rvv.get.valid &&
                                 decodedInsts(0).rvv.get.bits.isLoadStore() &&
                                 !decodedInsts(0).rvv.get.bits.isWholeRegisterLoadStore()
                               val reqVillClear = decodedInsts(0).rvv.get.valid &&
                                 decodedInsts(0).rvv.get.bits.requiresVillClear()
                               val villIsSet   = io.rvvState.get.valid && io.rvvState.get.bits.vill
                               val invalidVill = (isNonWrLdSt || reqVillClear) && villIsSet

                               // Return fault if mstatus.MS == Off (0) for tile instructions or vtdiscard.
                               val isTileOrDiscard = decodedInsts(0).accessesTile()
                               val invalidMs       = if (p.enableVme) {
                                 isTileOrDiscard && (io.mstatusMs.get === 0.U)
                               } else { false.B }

                               // Return fault if vill is set for vtdiscard.
                               val invalidVillVtdiscard = decodedInsts(0).isVtdiscard() && villIsSet

                               val invalidVme = if (p.enableVme) {
                                 decodedInsts(0).rvv.get.valid &&
                                 decodedInsts(0).rvv.get.bits.requiresValidMtwiden() &&
                                 io.rvvState.get.valid &&
                                 !io.rvvState.get.bits.mtwiden.get.orR
                               } else {
                                 false.B
                               }

                               val invalidRvvDynamic =
                                 !rvvDynamicInterlock(0) && !vtypeMtwidenInvalid(0) &&
                                   !csrInFlight && io.rvvState.get.valid

                               !io.halted &&
                               !io.wfi.valid &&
                               !io.interrupt &&
                               !io.interlock &&
                               !io.branchTaken &&
                               io.inst(0).valid &&
                               (invalidVstart || invalidVill || invalidMs ||
                                 invalidVillVtdiscard || invalidVme || invalidRvvDynamic) &&
                               io.retirement_buffer_empty &&
                               (0.U < io.retirement_buffer_nSpace) &&
                               !io.retirement_buffer_trap_pending &&
                               singleStepInterlock(0)
                             } else {
                               false.B
                             })

    }
  }

  for (i <- 0 until p.instructionLanes) {
    val d       = decodedInsts(i)
    val rs3Addr = io.inst(i).bits.inst(31, 27)
    io.rs1Read(i).valid := io.inst(i).fire && (d.readsRs1() || d.jalr)
    io.rs1Read(i).addr  := Mux(io.inst(i).bits.inst(0), rs1Addr(i), rs3Addr(i))
    io.rs2Read(i).valid := io.inst(i).fire && d.readsRs2()
    io.rs2Read(i).addr  := io.inst(i).bits.inst(24, 20)

    // Set immediates
    io.rs1Set(i).valid := io.inst(i).fire && d.rs1Set()
    io.rs1Set(i).value := Mux(d.isCsr(), d.immcsr, io.inst(i).bits.addr) // Program Counter (PC)
    io.rs2Set(i).valid := io.inst(i).fire && d.rs2Set()
    io.rs2Set(i).value := MuxCase(
      d.imm12,
      IndexedSeq(
        (d.auipc || d.lui) -> d.imm20,
        d.vlenb            -> p.rvvVlenb.U(p.xlen.W)
      )
    )

    if (p.enableFloat) {
      io.frs1Read.get(i).valid := io.inst(i).fire && d.rvvReadsFloatRs1()
      io.frs1Read.get(i).addr  := rs1Addr(i)
    }

    // Set scalar registers to write
    val rdMark_valid =
      io.alu(i).fire || io.mlu(i).fire || io.dvu(i).fire ||
        io.lsu(i).fire && d.isScalarLoad() ||
        (if (i == 0) { io.csr.valid }
         else { false.B }) ||
        io.rvv.map(x => x(i).fire && x(i).bits.writesRd()).getOrElse(false.B) ||
        (if (i == 0) { io.float.map(x => x.fire && x.bits.scalar_rd).getOrElse(false.B) }
         else { false.B }) ||
        (io.bru(i).valid && (io.bru(i).bits.op.isOneOf(BruOp.JAL, BruOp.JALR)) && rdAddr(i) =/= 0.U)

    io.rdMark(i).valid := rdMark_valid
    io.rdMark(i).addr  := rdAddr(i)

    // Set floating point registers to write
    if (p.enableFloat && (i == 0)) {
      val rvvWritesFrd = if (p.enableRvv) { io.rvv.get(0).fire && d.rvvWritesFrd() }
      else { false.B }

      // Double-check that our slot0 restriction is working: no other lane should fire a write.
      if (p.instructionLanes > 1) {
        val rvvWritesFrdOtherLanes = io.rvv
          .map(x => (1 until p.instructionLanes).map(j => x(j).fire && x(j).bits.writesFrd()))
          .getOrElse(Seq.fill(p.instructionLanes - 1)(false.B))
        assert(!VecInit(rvvWritesFrdOtherLanes).asUInt.orR)
      }

      val rdMark_flt_valid = (io.float.get.fire && !d.float.get.bits.scalar_rd) ||
        (io.lsu(0).fire && d.isFloatLoad()) ||
        rvvWritesFrd
      io.rdMark_flt.get.valid := rdMark_flt_valid
      io.rdMark_flt.get.addr  := rdAddr(0)
    }

    // Set RVV vector registers to write
    if (p.enableRvv) {
      val rvvRdMark_valid = io.rvv.get(i).fire && d.rvv.get.bits.writesVectorRegister()
      io.rvvRdMark.get(i).valid := rvvRdMark_valid
      io.rvvRdMark.get(i).addr  := d.rvv.get.bits.bits(4, 0) // vd
      io.isVector.get(i)        := d.isVector()
      if (p.enableVme) {
        io.isTile.get(i) := d.writesTile()
      }
    }

    // Register file bus address port.
    // Load/Store immediate selection keys off bit5, and RET off bit6.
    io.busRead(i).valid := io.lsu(i).valid

    // SB,SH,SW   0100011
    val storeSelect = d.inst(6, 3) === 4.U && d.inst(1, 0) === 3.U
    io.busRead(i).immen := true.B
    io.busRead(i).immed := Mux(
      d.rvv.map(_.valid).getOrElse(false.B),
      0.U,
      Cat(d.imm12(p.xlen - 1, 5), Mux(storeSelect, d.immst(4, 0), d.imm12(4, 0)))
    )
  }

  if (p.enableVme) {
    io.vmeDiscard.get := (0 until p.instructionLanes)
      .map(i => io.inst(i).fire && decodedInsts(i).isVtdiscard())
      .reduce(_ || _)
    io.vmeMsDirty.get := (0 until p.instructionLanes)
      .map(i => io.inst(i).fire && decodedInsts(i).writesTile())
      .reduce(_ || _)
    io.vmeVsDirty.get := (0 until p.instructionLanes)
      .map(i => io.inst(i).fire && (decodedInsts(i).accessesTile() || decodedInsts(i).isVmeMset()))
      .reduce(_ || _)
    if (p.enableFloat) {
      io.vmeFpDirty.get := (0 until p.instructionLanes)
        .map(i => io.inst(i).fire && decodedInsts(i).isVtfmm())
        .reduce(_ || _)
    }

    val vmeFaultReady = io.inst(0).valid &&
      vmeMisaligned.get(0) &&
      io.retirement_buffer_empty &&
      !io.halted &&
      !io.wfi.valid &&
      !io.interrupt &&
      !io.interlock &&
      !io.branchTaken &&
      !io.lsuFfLoadActive.get &&
      singleStepInterlock(0) &&
      (0.U < io.retirement_buffer_nSpace) &&
      !io.retirement_buffer_trap_pending
    val isVmeStore0 = io.inst(0).bits.inst(5)
    for (i <- 0 until p.instructionLanes) {
      io.vmeLoadMisalignedFault.get(i)  := (if (i == 0) vmeFaultReady && !isVmeStore0 else false.B)
      io.vmeStoreMisalignedFault.get(i) := (if (i == 0) vmeFaultReady && isVmeStore0 else false.B)
    }
    val nf0       = io.inst(0).bits.inst(31, 29)
    val vstart0   = io.rvvState.get.bits.vstart.pad(p.programCounterBits)
    val elemShift = MuxLookup(nf0, 0.U(p.programCounterBits.W))(
      Seq(
        "b001".U -> (vstart0 << 1)(p.programCounterBits - 1, 0),
        "b010".U -> (vstart0 << 2)(p.programCounterBits - 1, 0)
      )
    )
    io.vmeMisalignedAddr.get := io.jalrTarget(0).data + elemShift
  }
}

object DecodeInstruction {

  def table(p: Parameters): Seq[(String, BitPat)] = {
    // RV32I
    val rv32i = Seq(
      "lui"   -> BitPat("b????????????????????_?????_0110111"),
      "auipc" -> BitPat("b????????????????????_?????_0010111"),
      "jal"   -> BitPat("b????????????????????_?????_1101111"),
      "jalr"  -> BitPat("b????????????_?????_000_?????_1100111"),
      "beq"   -> BitPat("b???????_?????_?????_000_?????_1100011"),
      "bne"   -> BitPat("b???????_?????_?????_001_?????_1100011"),
      "blt"   -> BitPat("b???????_?????_?????_100_?????_1100011"),
      "bge"   -> BitPat("b???????_?????_?????_101_?????_1100011"),
      "bltu"  -> BitPat("b???????_?????_?????_110_?????_1100011"),
      "bgeu"  -> BitPat("b???????_?????_?????_111_?????_1100011"),
      "csrrw" -> BitPat("b????????????_?????_?01_?????_1110011"),
      "csrrs" -> BitPat("b????????????_?????_?10_?????_1110011"),
      "csrrc" -> BitPat("b????????????_?????_?11_?????_1110011"),
      "lb"    -> BitPat("b????????????_?????_000_?????_0000011"),
      "lh"    -> BitPat("b????????????_?????_001_?????_0000011"),
      "lw"    -> BitPat("b????????????_?????_010_?????_0000011"),
      "lbu"   -> BitPat("b????????????_?????_100_?????_0000011"),
      "lhu"   -> BitPat("b????????????_?????_101_?????_0000011"),
      "sb"    -> BitPat("b????????????_?????_000_?????_0100011"),
      "sh"    -> BitPat("b????????????_?????_001_?????_0100011"),
      "sw"    -> BitPat("b????????????_?????_010_?????_0100011"),
      "fence" -> BitPat("b0000_????_????_00000_000_00000_0001111"),
      "addi"  -> BitPat("b????????????_?????_000_?????_0010011"),
      "slti"  -> BitPat("b????????????_?????_010_?????_0010011"),
      "sltiu" -> BitPat("b????????????_?????_011_?????_0010011"),
      "xori"  -> BitPat("b????????????_?????_100_?????_0010011"),
      "ori"   -> BitPat("b????????????_?????_110_?????_0010011"),
      "andi"  -> BitPat("b????????????_?????_111_?????_0010011"),
      "slli"  -> (if (p.xlen == 32) BitPat("b0000000_?????_?????_001_?????_0010011")
                 else BitPat("b000000?_?????_?????_001_?????_0010011")),
      "srli" -> (if (p.xlen == 32) BitPat("b0000000_?????_?????_101_?????_0010011")
                 else BitPat("b000000?_?????_?????_101_?????_0010011")),
      "srai" -> (if (p.xlen == 32) BitPat("b0100000_?????_?????_101_?????_0010011")
                 else BitPat("b010000?_?????_?????_101_?????_0010011")),
      "add"  -> BitPat("b0000000_?????_?????_000_?????_0110011"),
      "sub"  -> BitPat("b0100000_?????_?????_000_?????_0110011"),
      "slt"  -> BitPat("b0000000_?????_?????_010_?????_0110011"),
      "sltu" -> BitPat("b0000000_?????_?????_011_?????_0110011"),
      "xor"  -> BitPat("b0000000_?????_?????_100_?????_0110011"),
      "or"   -> BitPat("b0000000_?????_?????_110_?????_0110011"),
      "and"  -> BitPat("b0000000_?????_?????_111_?????_0110011"),
      "sll"  -> BitPat("b0000000_?????_?????_001_?????_0110011"),
      "srl"  -> BitPat("b0000000_?????_?????_101_?????_0110011"),
      "sra"  -> BitPat("b0100000_?????_?????_101_?????_0110011")
    )

    // RV64I
    val rv64i =
      if (p.xlen == 64)
        Seq(
          "ld"    -> BitPat("b????????????_?????_011_?????_0000011"),
          "sd"    -> BitPat("b????????????_?????_011_?????_0100011"),
          "lwu"   -> BitPat("b????????????_?????_110_?????_0000011"),
          "addiw" -> BitPat("b????????????_?????_000_?????_0011011"),
          "slliw" -> BitPat("b0000000_?????_?????_001_?????_0011011"),
          "srliw" -> BitPat("b0000000_?????_?????_101_?????_0011011"),
          "sraiw" -> BitPat("b0100000_?????_?????_101_?????_0011011"),
          "addw"  -> BitPat("b0000000_?????_?????_000_?????_0111011"),
          "subw"  -> BitPat("b0100000_?????_?????_000_?????_0111011"),
          "sllw"  -> BitPat("b0000000_?????_?????_001_?????_0111011"),
          "srlw"  -> BitPat("b0000000_?????_?????_101_?????_0111011"),
          "sraw"  -> BitPat("b0100000_?????_?????_101_?????_0111011"),
          "mulw"  -> BitPat("b0000001_?????_?????_000_?????_0111011"),
          "divw"  -> BitPat("b0000001_?????_?????_100_?????_0111011"),
          "divuw" -> BitPat("b0000001_?????_?????_101_?????_0111011"),
          "remw"  -> BitPat("b0000001_?????_?????_110_?????_0111011"),
          "remuw" -> BitPat("b0000001_?????_?????_111_?????_0111011")
        )
      else Seq.empty

    // RV32M
    val rv32m = Seq(
      "mul"    -> BitPat("b0000_001_?????_?????_000_?????_0110011"),
      "mulh"   -> BitPat("b0000_001_?????_?????_001_?????_0110011"),
      "mulhsu" -> BitPat("b0000_001_?????_?????_010_?????_0110011"),
      "mulhu"  -> BitPat("b0000_001_?????_?????_011_?????_0110011"),
      "div"    -> BitPat("b0000_001_?????_?????_100_?????_0110011"),
      "divu"   -> BitPat("b0000_001_?????_?????_101_?????_0110011"),
      "rem"    -> BitPat("b0000_001_?????_?????_110_?????_0110011"),
      "remu"   -> BitPat("b0000_001_?????_?????_111_?????_0110011")
    )

    // ZBB
    val zbb = Seq(
      "andn"  -> BitPat("b0100000_?????_?????_111_?????_0110011"),
      "orn"   -> BitPat("b0100000_?????_?????_110_?????_0110011"),
      "xnor"  -> BitPat("b0100000_?????_?????_100_?????_0110011"),
      "clz"   -> BitPat("b0110000_00000_?????_001_?????_0010011"),
      "ctz"   -> BitPat("b0110000_00001_?????_001_?????_0010011"),
      "cpop"  -> BitPat("b0110000_00010_?????_001_?????_0010011"),
      "max"   -> BitPat("b0000101_?????_?????_110_?????_0110011"),
      "maxu"  -> BitPat("b0000101_?????_?????_111_?????_0110011"),
      "min"   -> BitPat("b0000101_?????_?????_100_?????_0110011"),
      "minu"  -> BitPat("b0000101_?????_?????_101_?????_0110011"),
      "sextb" -> BitPat("b0110000_00100_?????_001_?????_0010011"),
      "sexth" -> BitPat("b0110000_00101_?????_001_?????_0010011"),
      "rol"   -> BitPat("b0110000_?????_?????_001_?????_0110011"),
      "ror"   -> BitPat("b0110000_?????_?????_101_?????_0110011"),
      "orcb"  -> BitPat("b0010100_00111_?????_101_?????_0010011"),
      "rev8"  -> (if (p.xlen == 32) BitPat("b0110100_11000_?????_101_?????_0010011")
                 else BitPat("b0110101_11000_?????_101_?????_0010011")),
      "zexth" -> (if (p.xlen == 32) BitPat("b0000100_00000_?????_100_?????_0110011")
                  else BitPat("b0000100_00000_?????_100_?????_0111011")),
      "rori" -> (if (p.xlen == 32) BitPat("b0110000_?????_?????_101_?????_0010011")
                 else BitPat("b011000?_?????_?????_101_?????_0010011"))
    )

    // ZBB (64-bit Word operations)
    val zbb64 =
      if (p.xlen == 64)
        Seq(
          "clzw"  -> BitPat("b0110000_00000_?????_001_?????_0011011"),
          "ctzw"  -> BitPat("b0110000_00001_?????_001_?????_0011011"),
          "cpopw" -> BitPat("b0110000_00010_?????_001_?????_0011011"),
          "rolw"  -> BitPat("b0110000_?????_?????_001_?????_0111011"),
          "rorw"  -> BitPat("b0110000_?????_?????_101_?????_0111011"),
          "roriw" -> BitPat("b0110000_?????_?????_101_?????_0011011")
        )
      else Seq.empty

    // [extensions] Core controls.
    val coreControls = Seq(
      "ebreak" -> BitPat("b000000000001_00000_000_00000_11100_11"),
      "ecall"  -> BitPat("b000000000000_00000_000_00000_11100_11"),
      "mpause" -> BitPat("b000010000000_00000_000_00000_11100_11"),
      "mret"   -> BitPat("b001100000010_00000_000_00000_11100_11"),
      "wfi"    -> BitPat("b000100000101_00000_000_00000_11100_11")
    )

    // Fences.
    val fences = Seq(
      "fencei"   -> BitPat("b0000_0000_0000_00000_001_00000_0001111"),
      "fencetso" -> BitPat("b1000_0011_0011_00000_000_00000_0001111")
    )

    rv32i ++ rv64i ++ rv32m ++ zbb ++ zbb64 ++ coreControls ++ fences
  }

  def apply(
    p: Parameters,
    pipeline: Int,
    addr: UInt,
    op: UInt,
    csrFrm: UInt
  ): DecodedInstruction = {
    val d = Wire(new DecodedInstruction(p))

    d.inst := op

    // Immediates
    d.imm12 := Cat(Fill(p.xlen - 12, op(31)), op(31, 20))
    d.imm20 := (if (p.xlen > 32) Cat(Fill(p.xlen - 32, op(31)), op(31, 12), 0.U(12.W))
                else Cat(op(31, 12), 0.U(12.W)))
    d.immjal := Cat(Fill(p.xlen - 20, op(31)), op(19, 12), op(20), op(30, 21), 0.U(1.W))
    d.immbr  := Cat(Fill(p.xlen - 12, op(31)), op(7), op(30, 25), op(11, 8), 0.U(1.W))
    d.immcsr := Cat(0.U((p.xlen - 5).W), op(19, 15))
    d.immst  := Cat(Fill(p.xlen - 12, op(31)), op(31, 25), op(11, 7))

    val tbl    = table(p)
    val tblMap = tbl.toMap

    // Pure reads of the read-only architectural constant vlenb
    // (csrrs/csrrc/csrrsi/csrrci with rs1/uimm == 0) execute as 1-cycle ALU
    // constant loads on any lane instead of draining the retirement buffer.
    val isVlenbRead = if (p.enableRvv) {
      (op === tblMap("csrrs") || op === tblMap("csrrc")) &&
      (op(31, 20) === CsrAddress.VLENB.asUInt) &&
      (op(19, 15) === 0.U)
    } else {
      false.B
    }

    d.elements.foreach { case (name, data) =>
      data match {
        case b: Bool if name == "vlenb" =>
          b := isVlenbRead
        case b: Bool if name == "csrrs" || name == "csrrc" =>
          b := (if (pipeline == 0) (op === tblMap(name)) && !isVlenbRead else false.B)
        case b: Bool if tblMap.contains(name) =>
          b := (op === tblMap(name))
        case b: Bool if name != "undef" =>
          b := false.B
        case _ =>
      }
    }

    if (p.enableFloat) {
      val float      = FloatInstruction.decode(p, op, addr)
      val floatValid = float.valid && float.bits.validate_csrfrm(csrFrm)
      d.float.get := MakeValid(floatValid, float.bits)
    }

    // Stub out decoder state not used beyond pipeline0.
    if (pipeline > 0) {
      d.csrrw := false.B

      d.div   := false.B
      d.divu  := false.B
      d.rem   := false.B
      d.remu  := false.B
      d.divw  := false.B
      d.divuw := false.B
      d.remw  := false.B
      d.remuw := false.B

      d.ebreak := false.B
      d.ecall  := false.B
      d.mpause := false.B
      d.mret   := false.B
      d.wfi    := false.B

      d.fence    := false.B
      d.fencei   := false.B
      d.fencetso := false.B

      if (p.enableFloat) {
        d.float.get := MakeInvalid(new FloatInstruction(p))
      }
    }

    if (p.enableRvv) {
      d.rvv.get := RvvCompressedInstruction.from_uncompressed(p, op, addr)
    }

    // Generate the undefined opcode.
    val decodedSignals: Seq[UInt] = tbl.map { case (name, _) => d.elements(name).asUInt } ++
      Seq(
        d.vlenb.asUInt,
        d.rvv.map(_.valid.asUInt).getOrElse(0.U(1.W)),
        d.float.map(_.valid.asUInt).getOrElse(0.U(1.W))
      )
    val decoded = Cat(decodedSignals)

    d.undef := decoded === 0.U

    d
  }
}
