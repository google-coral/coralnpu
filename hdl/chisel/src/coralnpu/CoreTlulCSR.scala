// Copyright 2024 Google LLC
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

import bus._

object CoreTlulCsrAddrs {
  val DbgReqAddr = 0x800.U
  val DbgReqData = 0x804.U
  val DbgReqOp   = 0x808.U
  val DbgRspData = 0x80c.U
  val DbgRspOp   = 0x810.U
  val DbgStatus  = 0x814.U
}

class CoreTlulCSR(p: Parameters, addrBits: Int = 12, extraIdBits: Int = 0) extends Module {
  val io = IO(new Bundle {
    val tl = Flipped(
      new TLULHost2Device[NoUser, NoUser](p.toTLUL().withAddrBits(addrBits).augmentId(extraIdBits))
    )
    // Input indicating that the transaction is coming from inside CoralNPU.
    val internal = Input(Bool())

    val reset        = Output(Bool())
    val cg           = Output(Bool())
    val pcStart      = Output(UInt(p.fetchAddrBits.W))
    val bootAddr     = Input(UInt(p.fetchAddrBits.W))
    val halted       = Input(Bool())
    val fault        = Input(Bool())
    val coralnpu_csr = Input(new CsrOutIO(p))
    val debug        = Flipped(new DebugModuleIO(p))
  })

  // Bit 0 - Reset (Active High)
  // Bit 1 - Clock Gate (Active High)
  // By default, be in reset and with the clock gated.
  val resetReg = RegInit(3.U(p.fetchAddrBits.W))
  // pcStartReg loads from boot_addr wire on the first clock after reset.
  val pcStartReg      = RegInit(0.U(p.fetchAddrBits.W))
  val bootAddrCapture = RegInit(true.B)
  val statusReg       = RegInit(0.U(p.fetchAddrBits.W))

  // Debug module registers, conditionally present.
  val debugReqAddrReg = RegInit(0.U(32.W))
  val debugReqDataReg = RegInit(0.U(32.W))
  val debugReqOpReg   = RegInit(DmReqOp.NOP.asUInt)

  val tl_a = io.tl.a
  val tl_d = io.tl.d

  val a_fire = tl_a.fire
  val isPut  =
    tl_a.bits.opcode === TLULOpcodesA.PutFullData.asUInt || tl_a.bits.opcode === TLULOpcodesA.PutPartialData.asUInt
  val isGet = tl_a.bits.opcode === TLULOpcodesA.Get.asUInt

  val kRegWidthBits  = 32
  val kRegWidthBytes = kRegWidthBits / 8
  val kCsrBaseAddr   = 0x100

  val writeEn          = a_fire && isPut && !io.internal
  val writeAddr        = tl_a.bits.address
  val alignedWriteAddr = writeAddr & ~((p.axi2DataBytes - 1).U(writeAddr.getWidth.W))
  val writeData        = tl_a.bits.data
  val writeMask        = tl_a.bits.mask
  val isMultiReg       = tl_a.bits.size > log2Ceil(kRegWidthBytes).U

  // AXI4 allows bus-sized partial writes with word-aligned sub-line addresses when lower lanes are masked.
  val subLineValid = if (p.axi2DataBytes > kRegWidthBytes) {
    val subLineOffset = writeAddr(log2Ceil(p.axi2DataBytes) - 1, 0)
    val lowerMask     = ((1.U(1.W) << subLineOffset) - 1.U)(p.axi2DataBytes - 1, 0)
    writeAddr(1, 0) === 0.U && (writeMask & lowerMask) === 0.U
  } else {
    writeAddr(1, 0) === 0.U
  }

  def regLaneData(regOffset: Int): UInt = {
    val bitOff = (regOffset % p.axi2DataBytes) * 8
    writeData(bitOff + kRegWidthBits - 1, bitOff)
  }

  def hasOtherActiveLanes(regOffset: Int): Bool = {
    val byteOff  = regOffset % p.axi2DataBytes
    val selfMask = (BigInt(0xf) << byteOff).U(p.axi2DataBytes.W)
    (writeMask & ~selfMask).orR
  }

  def regWriteHit(regOffset: Int): Bool = {
    val lineBase = regOffset & ~(p.axi2DataBytes - 1)
    val byteOff  = regOffset % p.axi2DataBytes
    val laneMask = writeMask(byteOff + 3, byteOff)
    writeEn && Mux(
      isMultiReg,
      alignedWriteAddr === lineBase.U && subLineValid && laneMask.orR,
      writeAddr === regOffset.U
    )
  }

  // Debug module handling logic.
  // Queue for debug responses.
  val rsp_queue = Module(new Queue(new DebugModuleRspIO(p), 1))
  rsp_queue.io.enq <> io.debug.rsp

  // Pulse valid signal for a single cycle on a write to the op register.
  // Ignore NOP lanes during multi-lane writes so setup beats do not trigger an operation.
  val opRegOff        = CoreTlulCsrAddrs.DbgReqOp.litValue.toInt
  val opLaneData      = regLaneData(opRegOff)
  val req_valid_pulse = RegInit(false.B)
  val write_to_op_reg = regWriteHit(opRegOff) &&
    (!(isMultiReg && hasOtherActiveLanes(opRegOff)) || opLaneData =/= DmReqOp.NOP.asUInt)
  req_valid_pulse    := Mux(write_to_op_reg && io.debug.req.ready, true.B, false.B)
  io.debug.req.valid := req_valid_pulse

  // Wire up debug request signals.
  io.debug.req.bits.address := debugReqAddrReg
  io.debug.req.bits.data    := debugReqDataReg
  val (req_op, req_op_valid) = DmReqOp.safe(debugReqOpReg)
  io.debug.req.bits.op := Mux(req_op_valid, req_op, DmReqOp.NOP)

  // Dequeue from the response queue when the status register is written to.
  // Only dequeue during multi-lane writes when the status lane writes zero.
  val statusRegOff        = CoreTlulCsrAddrs.DbgStatus.litValue.toInt
  val statusLaneData      = regLaneData(statusRegOff)
  val write_to_status_reg = regWriteHit(statusRegOff) &&
    (!(isMultiReg && hasOtherActiveLanes(statusRegOff)) || statusLaneData === 0.U)
  rsp_queue.io.deq.ready := write_to_status_reg

  val readAddr = tl_a.bits.address
  // Align the read address to the AXI data bus width.
  val alignedAddr = readAddr & ~((p.axi2DataBytes - 1).U(readAddr.getWidth.W))

  val regsPerBus = p.axi2DataBits / kRegWidthBits
  val readData   = Wire(Vec(regsPerBus, UInt(kRegWidthBits.W)))
  for (i <- 0 until regsPerBus) {
    readData(i) := 0.U
  }

  // Map of core control registers.
  val coreRegMap = Map(
    0x0 -> resetReg,
    0x4 -> pcStartReg,
    0x8 -> statusReg
  )

  // Map of CoralNPU's internal CSRs.
  val csrRegs   = io.coralnpu_csr.value
  val csrRegMap = (0 until p.csrOutCount).map { i =>
    (kCsrBaseAddr + i * kRegWidthBytes) -> csrRegs(i)
  }.toMap

  // Map of debug registers, conditionally present.
  val debugStatusReg = Cat(rsp_queue.io.deq.valid, io.debug.req.ready)
  val debugReadMap   = Map(
    CoreTlulCsrAddrs.DbgReqAddr.litValue.toInt -> debugReqAddrReg,
    CoreTlulCsrAddrs.DbgReqData.litValue.toInt -> debugReqDataReg,
    CoreTlulCsrAddrs.DbgReqOp.litValue.toInt   -> debugReqOpReg,
    CoreTlulCsrAddrs.DbgRspData.litValue.toInt -> rsp_queue.io.deq.bits.data,
    CoreTlulCsrAddrs.DbgRspOp.litValue.toInt   -> rsp_queue.io.deq.bits.op.asUInt,
    CoreTlulCsrAddrs.DbgStatus.litValue.toInt  -> debugStatusReg
  )

  // Combine all register maps.
  val allReadRegs = coreRegMap ++ csrRegMap ++ debugReadMap

  // Group registers by their aligned base address to prevent multiple writers.
  val groupedRegs = allReadRegs.groupBy { case (offset, _) =>
    offset & ~(p.axi2DataBytes - 1)
  }

  // Generate read logic for all registers in deterministic address order.
  for ((base, regs) <- groupedRegs.toSeq.sortBy(_._1)) {
    when(alignedAddr === base.U) {
      for ((offset, reg) <- regs.toSeq.sortBy(_._1)) {
        // Place the register value into the correct 32-bit lane of the output bus.
        readData((offset % p.axi2DataBytes) / kRegWidthBytes) := reg
      }
    }
  }

  // A read is valid if it hits any of the registers in our map.
  val readDataValid = MuxLookup(readAddr, false.B)(
    allReadRegs.keys.toSeq.sorted.map(addr => addr.U -> true.B)
  )

  io.reset   := resetReg(0)
  io.cg      := resetReg(1)
  io.pcStart := Mux(bootAddrCapture, io.bootAddr, pcStartReg)
  statusReg  := Cat(io.fault, io.halted)

  // Register write logic.
  resetReg   := Mux(regWriteHit(0x0), regLaneData(0x0), resetReg)
  pcStartReg := Mux(
    bootAddrCapture,
    io.bootAddr,
    Mux(regWriteHit(0x4), regLaneData(0x4), pcStartReg)
  )
  bootAddrCapture := false.B
  val dbgAddrOff = CoreTlulCsrAddrs.DbgReqAddr.litValue.toInt
  val dbgDataOff = CoreTlulCsrAddrs.DbgReqData.litValue.toInt
  debugReqAddrReg := Mux(
    regWriteHit(dbgAddrOff),
    regLaneData(dbgAddrOff),
    debugReqAddrReg
  )
  debugReqDataReg := Mux(
    regWriteHit(dbgDataOff),
    regLaneData(dbgDataOff),
    debugReqDataReg
  )
  debugReqOpReg := Mux(
    write_to_op_reg && io.debug.req.ready,
    opLaneData,
    DmReqOp.NOP.asUInt
  )

  // Map of valid write addresses for the debug module.
  val debugWriteValidMap = Map(
    CoreTlulCsrAddrs.DbgReqAddr.litValue.toInt -> true.B,
    CoreTlulCsrAddrs.DbgReqData.litValue.toInt -> true.B,
    CoreTlulCsrAddrs.DbgReqOp.litValue.toInt   -> true.B,
    CoreTlulCsrAddrs.DbgStatus.litValue.toInt  -> true.B
  )

  val allWriteRegs = Map(
    0x0 -> true.B,
    0x4 -> true.B
  ) ++ debugWriteValidMap

  val groupedWriteRegs = allWriteRegs.keys.toSeq.sorted.groupBy(_ & ~(p.axi2DataBytes - 1))

  // TL-UL D-channel response generation
  val d_valid_reg  = RegInit(false.B)
  val d_opcode_reg = RegInit(0.U(3.W))
  val d_size_reg   = RegInit(0.U(tl_a.bits.size.getWidth.W))
  val d_source_reg = RegInit(0.U(tl_a.bits.source.getWidth.W))
  val d_data_reg   = RegInit(0.U(p.axi2DataBits.W))
  val d_error_reg  = RegInit(false.B)

  val hold = d_valid_reg && !tl_d.ready
  d_valid_reg := Mux(hold, true.B, a_fire)

  val writeLineValid = subLineValid && MuxLookup(alignedWriteAddr, false.B)(
    groupedWriteRegs.toSeq.sortBy(_._1).map { case (base, offsets) =>
      val anyLaneMasked = offsets
        .map { off =>
          val byteOff = off % p.axi2DataBytes
          writeMask(byteOff + 3, byteOff).orR
        }
        .reduce(_ || _)
      base.U -> anyLaneMasked
    }
  )
  val writeWordValid = MuxLookup(writeAddr, false.B)(
    allWriteRegs.toSeq.sortBy(_._1).map { case (k, v) => k.U -> v }
  )
  val writeDataValid = Mux(isMultiReg, writeLineValid, writeWordValid)

  when(!hold) {
    d_opcode_reg := Mux(isGet, TLULOpcodesD.AccessAckData.asUInt, TLULOpcodesD.AccessAck.asUInt)
    d_size_reg   := tl_a.bits.size
    d_source_reg := tl_a.bits.source
    d_error_reg  := Mux(isGet, !readDataValid, !writeDataValid)
    d_data_reg   := readData.asUInt
  }

  tl_d.valid       := d_valid_reg
  tl_d.bits.opcode := d_opcode_reg
  tl_d.bits.size   := d_size_reg
  tl_d.bits.source := d_source_reg
  tl_d.bits.data   := d_data_reg
  tl_d.bits.error  := d_error_reg
  tl_d.bits.param  := 0.U
  tl_d.bits.sink   := 0.U
  tl_d.bits.user   := DontCare

  tl_a.ready := !d_valid_reg || tl_d.ready
}

class CoreTlulAxiCSR(p: Parameters, axiReadAddrDelay: Int = 0, axiReadDataDelay: Int = 0)
    extends Module {
  val io = IO(new Bundle {
    val axi = Flipped(new AxiMasterIO(p.axi2AddrBits, p.axi2DataBits, p.axi2IdBits))
    // Input indicating that the transaction is coming from inside CoralNPU.
    val internal = Input(Bool())

    val reset        = Output(Bool())
    val cg           = Output(Bool())
    val pcStart      = Output(UInt(p.fetchAddrBits.W))
    val bootAddr     = Input(UInt(p.fetchAddrBits.W))
    val halted       = Input(Bool())
    val fault        = Input(Bool())
    val coralnpu_csr = Input(new CsrOutIO(p))
    val debug        = Flipped(new DebugModuleIO(p))
  })

  val csrRegion   = p.m.find(_.memType == MemoryRegionType.Peripheral).get
  val csrAddrBits = log2Ceil(csrRegion.memSize)
  val routeFn     = (a: TileLink_A_Channel) => {
    val inCsr = csrRegion.contains(a.address)
    Seq(inCsr, !inCsr)
  }

  val readConv    = Module(new AxiRead2TLUL(p.toTLUL()))
  val writeConv   = Module(new AxiWrite2TLUL(p.toTLUL()))
  val readRouter  = Module(new TlulRouter(p.toTLUL(), n = 1, route = routeFn))
  val writeRouter = Module(new TlulRouter(p.toTLUL(), n = 1, route = routeFn))
  val arbiter     = Module(new TlulArbiter(p.toTLUL(), M = 2))
  val csr         = Module(new CoreTlulCSR(p, addrBits = csrAddrBits, extraIdBits = 1))

  // Connect AXI ports to converters (with optional delay)
  readConv.io.axiRead.addr <> Queue(io.axi.read.addr, axiReadAddrDelay)
  io.axi.read.data <> Queue(readConv.io.axiRead.data, axiReadDataDelay)
  writeConv.io.axiWrite <> io.axi.write

  // Route and arbitrate CSR access, stripping region base address at the boundary
  readRouter.io.tl_h <> readConv.io.tl
  writeRouter.io.tl_h <> writeConv.io.tl
  arbiter.io.tl_h(0) <> readRouter.io.tl_d(0)
  arbiter.io.tl_h(1) <> writeRouter.io.tl_d(0)
  val csrOffset = (arbiter.io.tl_d.a.bits.address - csrRegion.memStart.U)(csrAddrBits - 1, 0)
  arbiter.io.tl_d.connectNarrowAddr(csr.io.tl, csrOffset)

  csr.io.internal := io.internal

  io.reset            := csr.io.reset
  io.cg               := csr.io.cg
  io.pcStart          := csr.io.pcStart
  csr.io.bootAddr     := io.bootAddr
  csr.io.halted       := io.halted
  csr.io.fault        := io.fault
  csr.io.coralnpu_csr := io.coralnpu_csr
  io.debug <> csr.io.debug
}
