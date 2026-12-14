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

// Scalar Core Frontend
package coralnpu

import chisel3._
import chisel3.util._
import bus._
import common._
import coralnpu.float.FloatCore
import coralnpu.rvv.{Rob2Rt, RvvCoreIO}

object SCore {
  def apply(p: Parameters): SCore = {
    return Module(new SCore(p))
  }
}

class SCore(p: Parameters) extends Module {
  val io = IO(new Bundle {
    val csr          = new CsrInOutIO(p)
    val halted       = Output(Bool())
    val fault        = Output(Bool())
    val wfi          = Output(Bool())
    val irq          = Input(Bool())
    val dm           = new CoreDMIO(p)
    val timer_irq    = Input(Bool())
    val software_irq = Input(Bool())

    val tlul_fetch = new TLULHost2Device[NoUser, NoUser](p.tlParams)
    val tlul_lsu   = new TLULHost2Device[NoUser, NoUser](p.tlParams)

    val rvvcore = Option.when(p.enableRvv)(Flipped(new RvvCoreIO(p)))

    val debug = Option.when(p.shouldExposeDebugPorts)(new DebugIO(p))
  })

  // The functional units that make up the core.
  val regfile = Regfile(p)
  val fetch   = Module(new UncachedFetch(p))

  val csr      = Csr(p)
  val dispatch = Module(new DispatchV2(p))

  val lsu               = Lsu(p)
  val fault_manager     = Module(new FaultManager(p))
  val retirement_buffer = Module(new RetirementBuffer(p, mini = !p.useRetirementBuffer))
  val rob_io            = retirement_buffer.io
  val lsuOffset         = p.instructionLanes + 1
  val lsuWriteMask      = lsu.io.faulted

  rob_io.inst            := dispatch.io.inst
  rob_io.jump            := dispatch.io.jump
  rob_io.branch          := dispatch.io.branch
  rob_io.writeAddrScalar := dispatch.io.rdMark
  (0 until p.instructionLanes + 2).foreach(i => {
    rob_io.writeDataScalar(i) := regfile.io.writeData(i)
  })
  rob_io.writeDataScalar(lsuOffset).valid :=
    regfile.io.writeData(lsuOffset).valid && !lsuWriteMask
  dispatch.io.retirement_buffer_nSpace       := rob_io.nSpace
  dispatch.io.retirement_buffer_empty        := rob_io.empty
  dispatch.io.retirement_buffer_trap_pending := rob_io.trapPending
  val rvvFlushReg = Option.when(p.enableRvv)(RegNext(rob_io.trapRetired, false.B))
  if (p.enableRvv) {
    rob_io.isVector.get                        := dispatch.io.isVector.get
    rob_io.writeAddrVector.get                 := dispatch.io.rvvRdMark.get
    dispatch.io.retirement_buffer_trap_pending := rob_io.trapPending || rvvFlushReg.get
    val rvvRdPipedValid = RegInit(VecInit.fill(p.rvvRetireLanes)(false.B))
    val rvvRdPipedBits  = RegInit(VecInit.fill(p.rvvRetireLanes)(0.U.asTypeOf(new Rob2Rt(p))))
    rvvRdPipedValid := Mux(
      rob_io.trapRetired || rvvFlushReg.get,
      VecInit.fill(p.rvvRetireLanes)(false.B),
      VecInit(io.rvvcore.get.rd_rob2rt_o.map(_.valid))
    )
    rvvRdPipedBits := io.rvvcore.get.rd_rob2rt_o
    (0 until p.rvvRetireLanes).foreach(i => {
      rob_io.writeDataVector.get(i).valid        := rvvRdPipedValid(i)
      rob_io.writeDataVector.get(i).bits.w_valid := rvvRdPipedBits(i).w_valid
      rob_io.writeDataVector.get(i).bits.addr    := rvvRdPipedBits(i).w_index
      rob_io.writeDataVector.get(i).bits.rob_tag := rvvRdPipedBits(i).rob_tag
      if (p.enableVerification) {
        rob_io.writeDataVector.get(i).bits.data.get   := rvvRdPipedBits(i).w_data.get
        rob_io.writeDataVector.get(i).bits.uop_pc.get := rvvRdPipedBits(i).uop_pc.get
      }
      rob_io.writeDataVector.get(i).bits.last_uop_valid := rvvRdPipedBits(i).last_uop_valid
    })
    if (p.enableVme) {
      rob_io.isTile.get         := dispatch.io.isTile.get
      rob_io.writeDataTile.get  := io.rvvcore.get.vmeRt.get
      rob_io.vmeMtypeWb.get     := io.rvvcore.get.vmeMtypeWb.get
      dispatch.io.mstatusMs.get := csr.io.mstatus_ms.get
      val vmeEventValid = !(rob_io.trapRetired || rvvFlushReg.get || io.rvvcore.get.trap.valid)
      csr.io.vme_discard.get  := RegNext(dispatch.io.vmeDiscard.get, false.B) && vmeEventValid
      csr.io.vme_ms_dirty.get := RegNext(dispatch.io.vmeMsDirty.get, false.B) && vmeEventValid
      csr.io.vme_vs_dirty.get := RegNext(dispatch.io.vmeVsDirty.get, false.B) && vmeEventValid
      if (p.enableFloat) {
        csr.io.vme_fp_dirty.get := RegNext(dispatch.io.vmeFpDirty.get, false.B) && vmeEventValid
      }
    }

  }
  rob_io.storeComplete := lsu.io.storeComplete

  dispatch.io.single_step := csr.io.dm.single_step || csr.io.dm.dcsr_step
  dispatch.io.debug_mode  := csr.io.dm.debug_mode
  fetch.io.debug_pc       := csr.io.dm.debug_pc

  val alu = Seq.fill(p.instructionLanes)(Alu(p))
  val bru = (0 until p.instructionLanes).map(x => Seq(Bru(p, x == 0))).reduce(_ ++ _)
  val mlu = Mlu(p)
  val dvu = Dvu(p)

  rob_io.fault := Mux(
    bru(0).io.bxx_fault.get.valid,
    bru(0).io.bxx_fault.get,
    fault_manager.io.out
  )

  // Wire up the core.
  val branchTaken = bru.map(x => x.io.taken.valid).reduce(_ || _)

  // ---------------------------------------------------------------------------
  // Flush logic
  fetch.io.iflush.valid  := lsu.io.flush.valid
  fetch.io.iflush.pcNext := lsu.io.flush.pcNext

  lsu.io.flush.ready := lsu.io.flush.valid && fetch.io.iflush.ready

  // ---------------------------------------------------------------------------
  // Fetch
  fetch.io.csr := io.csr.in

  for (i <- 0 until p.instructionLanes) {
    fetch.io.branch(i) := bru(i).io.taken
  }

  fetch.io.linkPort := regfile.io.linkPort

  // ---------------------------------------------------------------------------
  // Decode
  // Decode/Dispatch
  dispatch.io.inst <> fetch.io.inst.lanes
  dispatch.io.halted      := csr.io.halted || csr.io.dm.debug_mode || csr.io.dm.entering_debug_mode
  dispatch.io.wfi         := bru(0).io.wfi.get
  dispatch.io.lsuActive   := lsu.io.active
  dispatch.io.fetchActive := fetch.io.active
  dispatch.io.lsuQueueCapacity := lsu.io.queueCapacity
  dispatch.io.scoreboard.comb  := regfile.io.scoreboard.comb
  dispatch.io.scoreboard.regd  := regfile.io.scoreboard.regd
  dispatch.io.branchTaken      := branchTaken
  dispatch.io.interlock        := bru(0).io.interlock.get || lsu.io.flush.valid ||
    io.rvvcore.map(_.trap.valid).getOrElse(false.B)

  // Connect fault signaling to FaultManager.
  for (i <- 0 until p.instructionLanes) {
    fault_manager.io.in.fault(i).csr   := dispatch.io.csrFault(i)
    fault_manager.io.in.fault(i).jal   := dispatch.io.jalFault(i)
    fault_manager.io.in.fault(i).jalr  := dispatch.io.jalrFault(i)
    fault_manager.io.in.fault(i).bxx   := dispatch.io.bxxFault(i)
    fault_manager.io.in.fault(i).undef := dispatch.io.undefFault(i)
    if (p.enableRvv) {
      fault_manager.io.in.fault(i).rvv.get := dispatch.io.rvvFault.get(i)
    }
    if (p.enableVme) {
      fault_manager.io.in.fault(i).vmeLoadMisaligned.get := dispatch.io.vmeLoadMisalignedFault.get(
        i
      )
      fault_manager.io.in.fault(i).vmeStoreMisaligned.get := dispatch.io.vmeStoreMisalignedFault
        .get(i)
    }
    fault_manager.io.in.pc(i).pc       := fetch.io.inst.lanes(i).bits.addr
    fault_manager.io.in.jalr(i).target := regfile.io.target(i).data
    fault_manager.io.in.undef(i).inst  := fetch.io.inst.lanes(i).bits.inst
    fault_manager.io.in.jal(i).target  := dispatch.io.bruTarget(i)
  }
  if (p.enableVme) {
    fault_manager.io.in.vmeMisalignedAddr.get := dispatch.io.vmeMisalignedAddr.get
  }
  fault_manager.io.in.memory_fault := lsu.io.fault
  if (p.enableRvv) {
    fault_manager.io.in.rvv_fault.get.valid       := io.rvvcore.get.trap.valid
    fault_manager.io.in.rvv_fault.get.bits.mepc   := io.rvvcore.get.trap.bits.pc
    fault_manager.io.in.rvv_fault.get.bits.mcause := 2.U(32.W)
    fault_manager.io.in.rvv_fault.get.bits.mtval  :=
      io.rvvcore.get.trap.bits.originalEncoding()
    fault_manager.io.in.rvv_fault.get.bits.decode      := false.B
    fault_manager.io.in.rvv_fault.get.bits.is_rvv.get  := true.B
    fault_manager.io.in.rvv_fault.get.bits.rob_tag.get := io.rvvcore.get.trap.bits.rob_tag
    fault_manager.io.in.rvv_fault.get.bits.vstart.get  := MakeInvalid(0.U)
  }
  bru(0).io.fault_manager.get := fault_manager.io.out

  // ---------------------------------------------------------------------------
  // ALU
  for (i <- 0 until p.instructionLanes) {
    alu(i).io.req := dispatch.io.alu(i)
    alu(i).io.rs1 := regfile.io.readData(2 * i + 0)
    alu(i).io.rs2 := regfile.io.readData(2 * i + 1)
  }

  // ---------------------------------------------------------------------------
  // Branch Unit
  for (i <- 0 until p.instructionLanes) {
    bru(i).io.req             := dispatch.io.bru(i)
    bru(i).io.rs1             := regfile.io.readData(2 * i + 0)
    bru(i).io.rs2             := regfile.io.readData(2 * i + 1)
    bru(i).io.target          := regfile.io.target(i)
    dispatch.io.jalrTarget(i) := regfile.io.target(i)
    rob_io.targets(i)         := dispatch.io.bruTarget(i)
    rob_io.jalrTargets(i) := Cat(regfile.io.target(i).data(p.programCounterBits - 1, 1), 0.U(1.W))
  }

  bru(0).io.csr.get <> csr.io.bru
  dispatch.io.interrupt   := csr.io.bru.out.interrupt
  bru(0).io.interrupt.get := dispatch.io.interruptReq

  // Instruction counters
  csr.io.counters.nRetired := rob_io.nRetired

  // ---------------------------------------------------------------------------
  // Control Status Unit
  csr.io.csr <> io.csr
  csr.io.csr.in.value(12) := fetch.io.pc

  // Arbitrate requests from Dispatch and DM
  val csrReqArbiter = Module(new Arbiter(new CsrCmd(p), 2))
  csrReqArbiter.io.in(0).bits  := dispatch.io.csr.bits
  csrReqArbiter.io.in(0).valid := dispatch.io.csr.valid
  csrReqArbiter.io.in(1).valid := io.dm.csr.valid
  csrReqArbiter.io.in(1).bits  := io.dm.csr.bits
  csrReqArbiter.io.out.ready   := true.B
  csr.io.req.bits              := csrReqArbiter.io.out.bits
  csr.io.req.valid             := csrReqArbiter.io.out.valid

  val dmRs1 = Wire(new RegfileReadDataIO(p))
  dmRs1.valid  := true.B
  dmRs1.data   := io.dm.csr_rs1
  csr.io.rs1   := Mux(RegNext(dispatch.io.csr.valid, false.B), regfile.io.readData(0), dmRs1)
  io.dm.csr_rd := MakeValid(csr.io.rd.valid, csr.io.rd.bits.data)
  val bruTaken   = bru(0).io.actually_taken
  val realTarget = bru(0).io.real_target
  // In single-step mode, we break *before* the next architectural instruction
  // executes. Therefore, `nextInstPC` should point to this address so that upon
  // resumption, this instruction is executed.
  val nextInstPC = Mux(bruTaken, realTarget, fetch.io.nextPc)

  csr.io.dm.current_pc := fetch.io.nextPc
  csr.io.dm.next_pc    := nextInstPC

  val stepTriggered    = (!csr.io.dm.debug_mode && csr.io.dm.dcsr_step && dispatch.io.inst(0).fire)
  val stepTriggeredReg = RegNext(stepTriggered, false.B)
  csr.io.dm.debug_req  := io.dm.debug_req || /* Request from external debugger */
    stepTriggeredReg /* Single-step via CSR */
  csr.io.dm.resume_req := io.dm.resume_req
  io.dm.debug_mode     := csr.io.dm.debug_mode

  // ---------------------------------------------------------------------------
  // Status
  io.halted           := csr.io.halted
  io.fault            := csr.io.fault
  io.wfi              := bru(0).io.wfi.get.valid
  csr.io.irq          := io.irq
  csr.io.timer_irq    := io.timer_irq
  csr.io.software_irq := io.software_irq

  // ---------------------------------------------------------------------------
  // Load/Store Unit
  lsu.io.busPort := regfile.io.busPort
  lsu.io.req <> dispatch.io.lsu
  lsu.io.pipelineFlush := rob_io.trapRetired
  if (p.enableRvv) {
    lsu.io.rvvState.get := io.rvvcore.get.configState
    lsu.io.lsu2rvv.get <> io.rvvcore.get.lsu2rvv
    io.rvvcore.get.rvv2lsu <> lsu.io.rvv2lsu.get
    if (p.enableVme) {
      lsu.io.lsu2vme.get <> io.rvvcore.get.lsu2vme.get
      io.rvvcore.get.vme2lsu.get <> lsu.io.vme2lsu.get
    }
  }

  // ---------------------------------------------------------------------------
  // Multiplier Unit
  for (i <- 0 until p.instructionLanes) {
    mlu.io.req(i) <> dispatch.io.mlu(i)
    mlu.io.rs1(i) := regfile.io.readData(2 * i)
    mlu.io.rs2(i) := regfile.io.readData((2 * i) + 1)
  }

  // ---------------------------------------------------------------------------
  // Divide Unit
  dvu.io.req <> dispatch.io.dvu(0)
  dvu.io.rs1      := regfile.io.readData(0)
  dvu.io.rs2      := regfile.io.readData(1)
  dvu.io.rd.ready := !mlu.io.rd.valid

  // TODO: make port conditional on pipeline index.
  for (i <- 1 until p.instructionLanes) {
    dispatch.io.dvu(i).ready := false.B
  }

  // ---------------------------------------------------------------------------
  // Register File
  regfile.io.debugBusPort <> io.dm.scalar_rs
  for (i <- 0 until p.instructionLanes) {
    regfile.io.readAddr(2 * i + 0) := dispatch.io.rs1Read(i)
    regfile.io.readAddr(2 * i + 1) := dispatch.io.rs2Read(i)
    regfile.io.readSet(2 * i + 0)  := dispatch.io.rs1Set(i)
    regfile.io.readSet(2 * i + 1)  := dispatch.io.rs2Set(i)
    regfile.io.writeAddr(i)        := dispatch.io.rdMark(i)
    regfile.io.busAddr(i)          := dispatch.io.busRead(i)

    val csr0Valid = if (i == 0) csr.io.rd.valid else false.B
    val csr0Addr  = if (i == 0) csr.io.rd.bits.addr else 0.U
    val csr0Data  = if (i == 0) csr.io.rd.bits.data else 0.U

    val rvvCoreRdValid = io.rvvcore.map(_.rd(i).valid).getOrElse(false.B)
    val rvvCoreRdAddr  = MuxOR(rvvCoreRdValid, io.rvvcore.map(_.rd(i).bits.addr).getOrElse(0.U))
    val rvvCoreRdData  = MuxOR(rvvCoreRdValid, io.rvvcore.map(_.rd(i).bits.data).getOrElse(0.U))

    regfile.io.writeData(i).valid := csr0Valid ||
      alu(i).io.rd.valid || bru(i).io.rd.valid ||
      rvvCoreRdValid

    regfile.io.writeData(i).bits.addr :=
      MuxOR(csr0Valid, csr0Addr) |
        MuxOR(alu(i).io.rd.valid, alu(i).io.rd.bits.addr) |
        MuxOR(bru(i).io.rd.valid, bru(i).io.rd.bits.addr) |
        rvvCoreRdAddr

    regfile.io.writeData(i).bits.data :=
      MuxOR(csr0Valid, csr0Data) |
        MuxOR(alu(i).io.rd.valid, alu(i).io.rd.bits.data) |
        MuxOR(bru(i).io.rd.valid, bru(i).io.rd.bits.data) |
        rvvCoreRdData

    if (p.enableRvv) {
      assert(
        (csr0Valid +&
          alu(i).io.rd.valid +& bru(i).io.rd.valid +&
          io.rvvcore.get.rd(i).valid) <= 1.U
      )
    } else {
      assert(
        (csr0Valid +&
          alu(i).io.rd.valid +& bru(i).io.rd.valid) <= 1.U
      )
    }
  }

  // RV32F extension
  val floatCore       = Option.when(p.enableFloat)(FloatCore(p))
  val floatReadPorts  = if (p.enableRvv) 4 else 3
  val floatWritePorts = 2
  val fRegfile        =
    Option.when(p.enableFloat)(Module(new FRegfile(p, floatReadPorts, floatWritePorts)))
  if (p.enableFloat) {
    lsu.io.busPort_flt.get         := fRegfile.get.io.busPort
    fRegfile.get.io.busPortAddr    := dispatch.io.fbusPortAddr.get
    fRegfile.get.io.scoreboard_set :=
      MuxOR(dispatch.io.rdMark_flt.get.valid, UIntToOH(dispatch.io.rdMark_flt.get.addr))
    // Mux input to read port 0
    fRegfile.get.io.read_ports(0).valid := MuxCase(
      false.B,
      Seq(
        io.dm.float_rs.get.valid             -> true.B,
        floatCore.get.io.read_ports(0).valid -> true.B
      )
    )
    fRegfile.get.io.read_ports(0).addr := MuxCase(
      0.U,
      Seq(
        io.dm.float_rs.get.valid             -> io.dm.float_rs.get.addr,
        floatCore.get.io.read_ports(0).valid -> floatCore.get.io.read_ports(0).addr
      )
    )
    floatCore.get.io.read_ports(0).data := fRegfile.get.io.read_ports(0).data

    // Connect read ports 1 and 2 to floatCore
    for (j <- 1 until 3) {
      fRegfile.get.io.read_ports(j).valid := floatCore.get.io.read_ports(j).valid
      fRegfile.get.io.read_ports(j).addr  := floatCore.get.io.read_ports(j).addr
      floatCore.get.io.read_ports(j).data := fRegfile.get.io.read_ports(j).data
    }

    if (p.enableRvv) {
      fRegfile.get.io.read_ports(3).valid := dispatch.io.frs1Read.get(0).valid
      fRegfile.get.io.read_ports(3).addr  := dispatch.io.frs1Read.get(0).addr
    }

    // Broadcast data back from read port 0 to debug interface
    io.dm.float_rs.get.data := fRegfile.get.io.read_ports(0).data

    // Mux input to write port
    fRegfile.get.io.write_ports(0).valid := MuxCase(
      false.B,
      Seq(
        io.dm.float_rd.get.valid              -> true.B,
        floatCore.get.io.write_ports(0).valid -> true.B
      )
    )
    fRegfile.get.io.write_ports(0).addr := MuxCase(
      0.U,
      Seq(
        io.dm.float_rd.get.valid              -> io.dm.float_rd.get.addr,
        floatCore.get.io.write_ports(0).valid -> floatCore.get.io.write_ports(0).addr
      )
    )
    fRegfile.get.io.write_ports(0).data := MuxCase(
      Fp32.Zero(false.B),
      Seq(
        io.dm.float_rd.get.valid              -> io.dm.float_rd.get.data,
        floatCore.get.io.write_ports(0).valid -> floatCore.get.io.write_ports(0).data
      )
    )
    fRegfile.get.io.dm_write_valid := io.dm.float_rd.get.valid

    // Route RVV async FP writeback (vfmv.f.s) through fRegfile write port 1.
    // The LSU FP-load (floatCore.write_ports(1)) takes priority; async_frd
    // uses the port only when LSU isn't writing. The scoreboard is pre-marked
    // via rdMark_flt (see Decode.scala), so clearing on this write doesn't
    // trip FRegfile's scoreboard_error assertion.
    // Port 1: Arbitrate between LSU FP-load and RVV async writeback.
    // LSU takes priority; RVV is stalled if LSU is writing.
    val lsuWriting = floatCore.get.io.write_ports(1).valid
    fRegfile.get.io.write_mask(0) := false.B
    fRegfile.get.io.write_mask(1) := lsuWriting && lsuWriteMask
    if (p.enableRvv) {
      val asyncFrd = io.rvvcore.get.async_frd
      asyncFrd.ready                       := !lsuWriting
      fRegfile.get.io.write_ports(1).valid := lsuWriting || asyncFrd.valid
      fRegfile.get.io.write_ports(1).addr  := Mux(
        lsuWriting,
        floatCore.get.io.write_ports(1).addr,
        asyncFrd.bits.addr
      )
      fRegfile.get.io.write_ports(1).data := Mux(
        lsuWriting,
        floatCore.get.io.write_ports(1).data,
        Fp32.fromWord(asyncFrd.bits.data(31, 0))
      )
    } else {
      fRegfile.get.io.write_ports(1) := floatCore.get.io.write_ports(1)
    }

    floatCore.get.io.inst <> dispatch.io.float.get
    dispatch.io.fscoreboard.get := fRegfile.get.io.scoreboard
    dispatch.io.csrFrm.get      := csr.io.float.get.out.frm
    floatCore.get.io.csr <> csr.io.float.get
    floatCore.get.io.rs1 := regfile.io.readData(0)
    floatCore.get.io.rs2 := regfile.io.readData(1)

    floatCore.get.io.lsu_rd.valid     := lsu.io.rd_flt.get.valid
    floatCore.get.io.lsu_rd.bits.addr := lsu.io.rd_flt.get.bits.addr
    floatCore.get.io.lsu_rd.bits.data := lsu.io.rd_flt.get.bits.data

    rob_io.writeAddrFloat.get := dispatch.io.rdMark_flt.get
    (0 until 2).foreach(i => {
      rob_io.writeDataFloat.get(i).valid :=
        fRegfile.get.io.write_ports(i).valid && !fRegfile.get.io.write_mask(i)
      rob_io.writeDataFloat.get(i).bits.addr := fRegfile.get.io.write_ports(i).addr
      rob_io.writeDataFloat.get(i).bits.data := fRegfile.get.io.write_ports(i).data.asWord
    })
    csr.io.float_dirty.get := (0 until floatWritePorts)
      .map(i => fRegfile.get.io.write_ports(i).valid && !fRegfile.get.io.write_mask(i))
      .reduce(_ || _)
  }

  val mluDvuOffset = p.instructionLanes
  val mluDvuInputs = Seq(mlu.io.rd, dvu.io.rd) ++
    io.rvvcore.map(x => Seq(x.async_rd)).getOrElse(Seq()) ++
    floatCore.map(x => Seq(x.io.scalar_rd)).getOrElse(Seq()) ++
    Seq(io.dm.scalar_rd)

  val arb = Module(new Arbiter(new RegfileWriteDataIO(p), mluDvuInputs.length))
  arb.io.in <> mluDvuInputs
  arb.io.out.ready                             := true.B
  regfile.io.writeData(mluDvuOffset).valid     := arb.io.out.valid
  regfile.io.writeData(mluDvuOffset).bits.addr := arb.io.out.bits.addr
  regfile.io.writeData(mluDvuOffset).bits.data := arb.io.out.bits.data
  // MLU/DVU port is never masked
  regfile.io.writeMask(p.instructionLanes).valid := false.B

  regfile.io.writeData(lsuOffset).valid     := lsu.io.rd.valid
  regfile.io.writeData(lsuOffset).bits.addr := lsu.io.rd.bits.addr
  regfile.io.writeData(lsuOffset).bits.data := lsu.io.rd.bits.data
  regfile.io.writeMask(lsuOffset).valid     := lsuWriteMask

  // A dispatch fault redirects through bru(0) one cycle later. The lanes dispatched with it are
  // older than the faulting lane (dispatch stops there), so that redirect must not mask their
  // writes; only a real taken branch masks the lanes after it.
  val dispatchFault = fault_manager.io.in.fault
    .map(f =>
      f.csr || f.jal || f.jalr || f.bxx || f.undef || f.rvv.getOrElse(false.B) ||
        f.vmeLoadMisaligned.getOrElse(false.B) || f.vmeStoreMisaligned.getOrElse(false.B)
    )
    .reduce(_ || _)
  val faultRedirect = RegNext(dispatchFault, false.B)
  val branchMask    = bru.zipWithIndex.map { case (b, i) =>
    if (i == 0) { b.io.taken.valid && !faultRedirect }
    else { b.io.taken.valid }
  }
  val writeMask = branchMask.scan(false.B)(_ || _)
  for (i <- 0 until p.instructionLanes) {
    regfile.io.writeMask(i).valid := writeMask(i)
  }
  regfile.io.debugWriteValid := io.dm.scalar_rd.valid
  regfile.io.pipelineFlush   := rob_io.trapRetired
  fRegfile.foreach(_.io.pipelineFlush := rob_io.trapRetired)

  // ---------------------------------------------------------------------------
  // Rvv Extension
  if (p.enableRvv) {
    // Connect dispatch with dedicated ROB tag metadata
    val tagWidth = log2Ceil(p.retirementBufferSize)
    for (i <- 0 until p.instructionLanes) {
      val prevFires = PopCount((0 until i).map(j => dispatch.io.inst(j).fire))
      val tag       =
        if (p.retirementBufferSize > 1) (rob_io.enqPtr + prevFires)(tagWidth - 1, 0) else 0.U

      io.rvvcore.get.inst(i).valid        := dispatch.io.rvv.get(i).valid
      io.rvvcore.get.inst(i).bits         := dispatch.io.rvv.get(i).bits
      io.rvvcore.get.inst(i).bits.rob_tag := tag
      dispatch.io.rvv.get(i).ready        := io.rvvcore.get.inst(i).ready
    }
    dispatch.io.rvvState.get         := io.rvvcore.get.configState
    dispatch.io.rvvIdle.get          := io.rvvcore.get.rvv_idle
    dispatch.io.rvvQueueCapacity.get := io.rvvcore.get.queue_capacity
    dispatch.io.lsuFfLoadActive.get  := lsu.io.ffLoadActive.get
    io.rvvcore.get.vl_update         := lsu.io.vlUpdate.get

    // Register inputs
    io.rvvcore.get.rs := regfile.io.readData
    // Floating point register inputs. Stub-off if unused.
    if (p.enableFloat) {
      // The RVV front-end expects scalar operands to arrive one cycle after
      // dispatch (registered), similar to how the integer regfile's readData
      // ports work.
      val rvvFrsReg = RegInit(VecInit.fill(p.instructionLanes)(0.U(32.W)))
      for (i <- 0 until p.instructionLanes) {
        // We use read_ports(3) for all lanes because scalar float operands
        // are currently restricted to slot 0.
        rvvFrsReg(i) :=
          Mux(
            dispatch.io.frs1Read.get(i).valid,
            fRegfile.get.io.read_ports(3).data.asWord,
            rvvFrsReg(i)
          )
        io.rvvcore.get.frs(i) := rvvFrsReg(i)
      }
    } else {
      for (i <- 0 until p.instructionLanes) {
        io.rvvcore.get.frs(i) := 0.U
      }
    }

    val fault_vstart = fault_manager.io.out.bits.vstart.getOrElse(MakeInvalid(0.U))
    val vstart_write = Mux(fault_vstart.valid, fault_vstart, csr.io.rvv.get.vstart_write)
    io.rvvcore.get.csr.vstart_write := vstart_write
    io.rvvcore.get.csr.vxrm_write <> csr.io.rvv.get.vxrm_write
    io.rvvcore.get.csr.vxsat_write <> csr.io.rvv.get.vxsat_write
    io.rvvcore.get.csr.frm := csr.io.rvv.get.frm
    csr.io.rvv.get.vstart  := io.rvvcore.get.csr.vstart
    csr.io.rvv.get.vl      := io.rvvcore.get.configState.bits.vl
    csr.io.rvv.get.vtype   := io.rvvcore.get.configState.bits.vtype
    csr.io.rvv.get.vxrm    := io.rvvcore.get.csr.vxrm
    csr.io.rvv.get.vxsat   := io.rvvcore.get.csr.vxsat
    csr.io.rvv.get.fflags  := io.rvvcore.get.csr.fflags
    // Register the flush into the RVV core to break the cross-core combinational
    // path from branch resolution / retirement buffer trap scan through RVV ROB
    // and queue capacity into dispatch and LSU.
    io.rvvcore.get.flush        := rvvFlushReg.get
    io.rvvcore.get.clear_vstart := rob_io.clearVstart.getOrElse(false.B)
    if (p.enableVme) {
      csr.io.rvv.get.mtype := io.rvvcore.get.configState.bits.mtype.get
    } else {
      csr.io.rvv.get.mtype := 0.U
    }
    csr.io.rvv_dirty.get := io.rvvcore.get.rd_rob2rt_o.map(_.valid).reduce(_ || _) ||
      io.rvvcore.get.rd.map(_.valid).reduce(_ || _)
  }
  val hasFetchedInstructions = fetch.io.inst.lanes.map(_.valid).reduce(_ || _)
  val floatIdle              = fRegfile.map(_.io.scoreboard === 0.U).getOrElse(true.B)
  val rvvIdle                = io.rvvcore.map(_.rvv_idle).getOrElse(true.B)
  // Scalar and float arithmetics don't actually trap, we're just trying to be precise here.
  val fetchFaultValid = fetch.io.fault.valid &&
    !dispatch.io.halted &&
    !dispatch.io.wfi.valid &&
    !dispatch.io.interlock &&
    !dispatch.io.retirement_buffer_trap_pending &&
    (rob_io.nSpace > 0.U) &&
    !branchTaken &&                         // Branches and jumps
    (regfile.io.scoreboard.regd === 0.U) && // Pending scalar operation
    floatIdle &&                            // Pending float operation
    rvvIdle &&                              // Could have vill
    !lsu.io.active &&                       // Could fault
    !hasFetchedInstructions
  fault_manager.io.in.fetchFault := MakeValid(fetchFaultValid, fetch.io.fault.bits)

  // ---------------------------------------------------------------------------
  // Fetch Bus
  require(
    p.enableItcm || p.enableAxiInstructionFetch,
    "SCore: either enableItcm or enableAxiInstructionFetch must be true"
  )
  require(
    !p.enableICache || p.enableAxiInstructionFetch,
    "SCore: enableICache requires enableAxiInstructionFetch = true"
  )
  require(
    !(p.enableItcm && p.enableICache),
    "SCore: enableItcm and enableICache cannot both be true"
  )
  if (p.enableICache) {
    val icache = Module(new ICache(p))
    icache.io.core_tlul <> fetch.io.tlul
    icache.io.invalidate := lsu.io.flush.valid
    io.tlul_fetch <> icache.io.ext_tlul
  } else {
    io.tlul_fetch <> fetch.io.tlul
  }

  // ---------------------------------------------------------------------------
  // Data Bus (TileLink-UL)
  io.tlul_lsu <> lsu.io.tlul

  // ---------------------------------------------------------------------------
  // DEBUG
  require(
    io.debug.isDefined == rob_io.debug.isDefined,
    "Debug port presence mismatch between SCore and RetirementBuffer"
  )
  io.debug.zip(rob_io.debug).foreach { case (debug, robDebug) =>
    debug.cycles := csr.io.csr.out.value(4)

    val debugEn   = RegInit(0.U(p.instructionLanes.W))
    val debugAddr = RegInit(VecInit.fill(p.instructionLanes)(0.U(32.W)))
    val debugInst = RegInit(VecInit.fill(p.instructionLanes)(0.U(32.W)))

    val debugBrch = Cat(bru.map(_.io.taken.valid).scanRight(false.B)(_ || _))

    debugEn := Cat(fetch.io.inst.lanes.map(x => x.valid && x.ready && !branchTaken))

    for (i <- 0 until p.instructionLanes) {
      debugAddr(i) := Mux(debugEn(i), fetch.io.inst.lanes(i).bits.addr, debugAddr(i))
      debugInst(i) := Mux(debugEn(i), fetch.io.inst.lanes(i).bits.inst, debugInst(i))
    }

    debug.en := debugEn & ~debugBrch

    debug.addr <> debugAddr
    debug.inst <> debugInst

    val isWrite = io.tlul_lsu.a.bits.opcode === TLULOpcodesA.PutFullData.asUInt ||
      io.tlul_lsu.a.bits.opcode === TLULOpcodesA.PutPartialData.asUInt
    debug.dbus.valid      := io.tlul_lsu.a.fire
    debug.dbus.bits.addr  := io.tlul_lsu.a.bits.address
    debug.dbus.bits.wdata := io.tlul_lsu.a.bits.data
    debug.dbus.bits.write := isWrite

    for (i <- 0 until p.instructionLanes) {
      debug.dispatch(i).instFire := dispatch.io.inst(i).fire
      debug.dispatch(i).instAddr := dispatch.io.inst(i).bits.addr
      debug.dispatch(i).instInst := dispatch.io.inst(i).bits.inst
    }

    for (i <- 0 until p.instructionLanes) {
      debug.regfile.writeAddr(i).valid := regfile.io.writeAddr(i).valid
      debug.regfile.writeAddr(i).bits  := regfile.io.writeAddr(i).addr
    }

    for (i <- 0 until p.instructionLanes + 2) {
      debug.regfile.writeData(i) := regfile.io.writeData(i)
    }
    debug.regfile.writeData(lsuOffset).valid :=
      regfile.io.writeData(lsuOffset).valid && !lsuWriteMask

    if (p.enableFloat) {
      debug.float.get.writeAddr.valid := dispatch.io.rdMark_flt.get.valid
      debug.float.get.writeAddr.bits  := dispatch.io.rdMark_flt.get.addr
      for (i <- 0 until 2) {
        debug.float.get.writeData(i).valid :=
          fRegfile.get.io.write_ports(i).valid && !fRegfile.get.io.write_mask(i)
        debug.float.get.writeData(i).bits.addr := fRegfile.get.io.write_ports(i).addr
        debug.float.get.writeData(i).bits.data := fRegfile.get.io.write_ports(i).data.asWord
      }
    }

    debug.rb := robDebug
    if (p.useRetirementBuffer) {
      val rvvi = Module(new RvviTrace(p))
      rvvi.io.rb  := robDebug
      rvvi.io.csr := csr.io.trace
    }
  }
}

object EmitSCore extends App {
  val p = new Parameters
  ChiselEmitter.emit(new SCore(p), args)
}
