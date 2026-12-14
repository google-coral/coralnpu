// Copyright 2026 Google LLC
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

package dma

import bus._

import chisel3._
import chisel3.util._

object CsrState extends ChiselEnum {
  val sIdle, sRunning = Value
}

object DmaCsrAddrs {
  val CTRL         = 0x00
  val STATUS       = 0x04
  val DONE_COUNT   = 0x08
  val PASS_REM     = 0x0c
  val SRC_ADDR_HI  = 0x10
  val DST_ADDR_HI  = 0x14
  val ROW_REM      = 0x18
  val RSVD_1C      = 0x1c
  val SRC_ADDR     = 0x20
  val DST_ADDR     = 0x24
  val SRC_STRIDE   = 0x28
  val DST_STRIDE   = 0x2c
  val ROW_BYTES    = 0x30
  val ROWS         = 0x34
  val PLANE_STRIDE = 0x38
  val CFG          = 0x3c
  val MAP_BYTES    = 0x40
}

class DmaCsr(p: TLULParameters) extends Module {
  import DmaCsrAddrs._

  val N      = p.w
  val gMax   = DmaGeometry.gMax(p)
  val sWidth = DmaGeometry.sWidth(p)

  val tWidth = DmaGeometry.pWidth(p)

  val regWidth     = 32
  val regBytes     = regWidth / 8
  val lanesPerBeat = (8 * p.w) / regWidth

  val io = IO(new Bundle {
    val tl          = Flipped(new TLULHost2Device[NoUser, NoUser](p))
    val fillDesc    = Decoupled(new FillDescriptor(p))
    val drainDesc   = Decoupled(new DrainDescriptor(p))
    val fillBusy    = Input(Bool())
    val drainBusy   = Input(Bool())
    val engineError = Input(Bool())
    // PASS_REM and ROW_REM both come from the fill engine; each reads 0 when fill is idle.
    val passRemaining = Input(UInt(DmaGeometry.pWidth(p).W)) // in the current row; 0 in bypass
    val rowRemaining  = Input(UInt(DmaGeometry.rowsBits.W))
    val abort         = Output(Bool())                       // to both engines
    val busy          = Output(Bool())
    val error         = Output(Bool())
  })

  val tl_a = io.tl.a
  val tl_d = io.tl.d

  // Low bits only, so the block does not care about its crossbar base address.
  val addr        = tl_a.bits.address(11, 0)
  val alignedAddr = addr & ~((p.w - 1).U(12.W))

  val isGet = tl_a.bits.opcode === TLULOpcodesA.Get.asUInt
  val isPut = tl_a.bits.opcode === TLULOpcodesA.PutFullData.asUInt ||
    tl_a.bits.opcode === TLULOpcodesA.PutPartialData.asUInt

  // A register's 32-bit lane follows from its offset. Deriving it from p.w keeps
  // this right whether the bus is 16 or 32 bytes; the map just splits across
  // more beats on a narrow bus.
  def laneOf(offset: Int): Int = (offset % p.w) / regBytes
  def wdata(offset: Int): UInt = {
    val lo = regWidth * laneOf(offset)
    tl_a.bits.data(lo + regWidth - 1, lo)
  }

  // A Put writes every register in its beat whose four byte enables are all set.
  val laneFull = VecInit.tabulate(lanesPerBeat) { i =>
    tl_a.bits.mask(regBytes * i + regBytes - 1, regBytes * i).andR
  }
  // A lane with some but not all four byte enables set makes the whole Put a bus error:
  // it writes no lane, never submits or stalls, and sets no sticky DMA error.
  val laneMixed = VecInit.tabulate(lanesPerBeat) { i =>
    val laneMask = tl_a.bits.mask(regBytes * i + regBytes - 1, regBytes * i)
    laneMask.orR && !laneMask.andR
  }
  val partialPut = isPut && laneMixed.asUInt.orR
  // offered: the beat on the A channel carries this register. hits: it is written this cycle.
  def offered(offset: Int): Bool =
    isPut && !partialPut && (alignedAddr === (offset & ~(p.w - 1)).U) &&
      laneFull(laneOf(offset))
  def hits(offset: Int): Bool = tl_a.fire && offered(offset)

  // ==========================================
  // SOFTWARE-VISIBLE REGISTERS
  // ==========================================
  val enableReg = RegInit(false.B)
  val staged    = RegInit(0.U.asTypeOf(new DmaDescriptorRegs(p)))
  val job       = RegInit(0.U.asTypeOf(new DmaDescriptorRegs(p)))
  val doneCount = RegInit(0.U(8.W))

  val doneReg     = RegInit(false.B)
  val alignErrReg = RegInit(false.B)
  val cfgErrReg   = RegInit(false.B)
  val xferErrReg  = RegInit(false.B)
  val errorAny    = alignErrReg || cfgErrReg || xferErrReg

  val state   = RegInit(CsrState.sIdle)
  val idle    = state === CsrState.sIdle
  val running = state === CsrState.sRunning

  val ctrlData = wdata(CTRL)

  // Taken from the beat's own CTRL lane, so a CTRL write in the submitting beat counts.
  // CTRL[1] and CTRL[2] are reserved. CTRL[3] clears the sticky errors.
  // State uses only the accepted beat (hits). a_ready alone may look at the offered beat.
  // xxEff is for  accepted beat; xxOffered is for the beat on the bus, befor eit is accepted.
  val enableEff     = Mux(hits(CTRL), ctrlData(0), enableReg)
  val errorEff      = Mux(hits(CTRL) && ctrlData(3), false.B, errorAny)
  val enableOffered = Mux(offered(CTRL), ctrlData(0), enableReg)
  val errorOffered  = Mux(offered(CTRL) && ctrlData(3), false.B, errorAny)
  val clearErr      = hits(CTRL) && ctrlData(3)

  // ==========================================
  // DESCRIPTOR WINDOW — staging and submit
  // ==========================================
  // The submitted descriptor is the staging merged with every lane of this same beat.
  val merged = Wire(new DmaDescriptorRegs(p))
  merged.srcAddr   := Mux(hits(SRC_ADDR), wdata(SRC_ADDR), staged.srcAddr)
  merged.dstAddr   := Mux(hits(DST_ADDR), wdata(DST_ADDR), staged.dstAddr)
  merged.srcStride := Mux(hits(SRC_STRIDE), wdata(SRC_STRIDE), staged.srcStride)
  merged.dstStride := Mux(hits(DST_STRIDE), wdata(DST_STRIDE), staged.dstStride)
  merged.rowBytes  := Mux(
    hits(ROW_BYTES),
    wdata(ROW_BYTES)(DmaGeometry.lenBits - 1, 0),
    staged.rowBytes
  )
  merged.rows        := Mux(hits(ROWS), wdata(ROWS)(DmaGeometry.rowsBits - 1, 0), staged.rows)
  merged.planeStride := Mux(hits(PLANE_STRIDE), wdata(PLANE_STRIDE), staged.planeStride)
  // Only [9:0] are defined; asTypeOf zero-fills the reserved field above them.
  merged.cfg := Mux(hits(CFG), wdata(CFG)(9, 0).asTypeOf(new DmaCfgWord), staged.cfg)

  def beatsOf(bytes: UInt): UInt   = ((bytes +& (N - 1).U) >> gMax).asUInt
  def misaligned(addr: UInt): Bool = addr(gMax - 1, 0) =/= 0.U

  val mergedDeint = merged.cfg.mode === DmaMode.DeInterleave.U
  // Row strides are used, and so checked, only with more than one row.
  val alignError = misaligned(merged.srcAddr) || misaligned(merged.dstAddr) ||
    ((merged.rows > 1.U) && (misaligned(merged.srcStride) || misaligned(merged.dstStride))) ||
    (mergedDeint && misaligned(merged.planeStride))
  val badShape = (merged.rows === 0.U) || (merged.rowBytes === 0.U)
  val badMode  = merged.cfg.mode >= DmaMode.Transpose.U
  // De-interleave needs 2..N channels (one channel is a COPY), whole elements in each
  // plane row, and planes that fit their pitch.
  val elemMask = (1.U(DmaGeometry.lenBits.W) << merged.cfg.xferWidth).asUInt - 1.U
  val badDeint = mergedDeint && (
    (merged.cfg.nChannels < 2.U) || (merged.cfg.nChannels > N.U) ||
      (merged.cfg.xferWidth > gMax.U) || (merged.rowBytes & elemMask).orR ||
      (merged.planeStride < (beatsOf(merged.rowBytes) << gMax))
  )
  val cfgError = badShape || badMode || badDeint

  // Submit outcomes, in priority order: disabled -> drop with cfg_err; sticky error ->
  // drop; running -> stall the beat; otherwise check and start.
  val submitStall    = offered(CFG) && enableOffered && !errorOffered && running
  val submitDisabled = hits(CFG) && !enableEff
  val submitChecked  = hits(CFG) && enableEff && !errorEff
  val startOk        = submitChecked && !alignError && !cfgError

  // ==========================================
  // DERIVED GEOMETRY — from the latched job
  // ==========================================
  val strided  = job.cfg.mode === DmaMode.DeInterleave.U
  val fullMask = Fill(N, 1.U)

  // Everything below derives from ROW_BYTES with shifts and compares.
  val tailBytes   = job.rowBytes(gMax - 1, 0)
  val beatsPerRow = beatsOf(job.rowBytes)
  val lastMask    = Mux(
    tailBytes === 0.U,
    fullMask,
    ((1.U((N + 1).W) << tailBytes).asUInt - 1.U)(N - 1, 0)
  )

  // ==========================================
  // MODE TABLE — one whole descriptor per mode
  // ==========================================
  val stStride = job.cfg.nChannels(sWidth - 1, 0)

  // COPY streams through the bypass buffer; its pass fields are unused.
  val fillMc = Wire(new FillDescriptor(p))
  fillMc.srcAddr       := job.srcAddr
  fillMc.stride        := N.U
  fillMc.passes        := 0.U
  fillMc.lastPassBeats := 0.U
  // Forced, not taken from software: a smaller xfer_width would transpose and scramble the copy.
  fillMc.logElemSize := gMax.U
  fillMc.bypass      := true.B
  fillMc.rows        := job.rows
  fillMc.beatsPerRow := beatsPerRow
  fillMc.srcStride   := job.srcStride

  // DE-INTERLEAVE walks rows of passes; passes and the tail mask are per plane row.
  val fillSt = Wire(new FillDescriptor(p))
  fillSt.srcAddr       := job.srcAddr
  fillSt.stride        := stStride
  fillSt.passes        := beatsPerRow
  fillSt.lastPassBeats := stStride
  fillSt.logElemSize   := job.cfg.xferWidth
  fillSt.bypass        := false.B
  fillSt.rows          := job.rows
  fillSt.beatsPerRow   := 0.U
  fillSt.srcStride     := job.srcStride

  val drainMc = Wire(new DrainDescriptor(p))
  drainMc.dstAddr       := job.dstAddr
  drainMc.stride        := N.U
  drainMc.passes        := 0.U
  drainMc.lastPassBeats := 0.U
  drainMc.rowPitch      := N.U
  drainMc.passAdvance   := 0.U
  drainMc.lastMask      := lastMask
  drainMc.maskAll       := false.B
  drainMc.bypass        := true.B
  drainMc.rows          := job.rows
  drainMc.beatsPerRow   := beatsPerRow
  drainMc.dstStride     := job.dstStride

  val drainSt = Wire(new DrainDescriptor(p))
  drainSt.dstAddr       := job.dstAddr
  drainSt.stride        := stStride
  drainSt.passes        := beatsPerRow
  drainSt.lastPassBeats := stStride
  // Software supplies the plane pitch; every plane starts N-aligned, and
  // maskAll keeps the tail from writing into the gap before the next plane.
  drainSt.rowPitch    := job.planeStride
  drainSt.passAdvance := N.U
  drainSt.lastMask    := lastMask
  drainSt.maskAll     := true.B
  drainSt.bypass      := false.B
  drainSt.rows        := job.rows
  drainSt.beatsPerRow := 0.U
  drainSt.dstStride   := job.dstStride

  val fillDesc  = Mux(strided, fillSt, fillMc)
  val drainDesc = Mux(strided, drainSt, drainMc)

  // ==========================================
  // DESCRIPTOR ISSUE — one whole-job descriptor per engine
  // ==========================================
  // Each engine takes its descriptor once per job, whenever it is ready; the two
  // need not fire on the same cycle.
  val fillDescIssued  = RegInit(false.B)
  val drainDescIssued = RegInit(false.B)

  fillDescIssued  := Mux(startOk, false.B, Mux(io.fillDesc.fire, true.B, fillDescIssued))
  drainDescIssued := Mux(startOk, false.B, Mux(io.drainDesc.fire, true.B, drainDescIssued))

  io.fillDesc.valid  := running && !fillDescIssued
  io.drainDesc.valid := running && !drainDescIssued
  io.fillDesc.bits   := fillDesc
  io.drainDesc.bits  := drainDesc

  // ==========================================
  // SEQUENCER
  // ==========================================
  // Issued flags set the cycle after fire, the same cycle engine busy rises.
  val allDone = running && fillDescIssued && drainDescIssued &&
    !io.fillBusy && !io.drainBusy

  assert(!(idle && startOk && allDone))
  state := MuxCase(
    state,
    Seq(
      (idle && startOk) -> CsrState.sRunning, // start accepted
      allDone           -> CsrState.sIdle     // both engines finished
    )
  )

  enableReg := Mux(hits(CTRL), ctrlData(0), enableReg)

  // Software may stage the next descriptor while a job runs; the job keeps its own copy.
  staged := merged
  job    := Mux(startOk, merged, job)

  // Errors are sticky: only an explicit CTRL.clear_error write clears them.
  // Done sets only on a clean finish, so an abort reads busy=0, done=0, error=1.
  val cleanFinish = allDone && !errorAny
  doneReg     := MuxCase(doneReg, Seq(submitChecked -> false.B, cleanFinish -> true.B))
  alignErrReg := MuxCase(
    alignErrReg,
    Seq((submitChecked && alignError) -> true.B, clearErr -> false.B)
  )
  cfgErrReg := MuxCase(
    cfgErrReg,
    Seq((submitDisabled || (submitChecked && cfgError)) -> true.B, clearErr -> false.B)
  )
  xferErrReg := Mux(clearErr, false.B, Mux(io.engineError, true.B, xferErrReg))
  doneCount  := Mux(cleanFinish, doneCount + 1.U, doneCount)

  io.busy  := running
  io.error := errorAny
  // Only bus errors abort; align/config errors stop the start, so nothing is running.
  io.abort := xferErrReg

  assert(!submitChecked || idle, "Submit evaluated while a job is running")
  assert(!io.fillDesc.fire || running, "Fill descriptor issued outside a transfer")
  assert(!io.drainDesc.fire || running, "Drain descriptor issued outside a transfer")

  // Geometry checks guard on fire: that is when the engine actually takes the
  // descriptor, and the job copy is fixed from start until then.
  // Pass fields are unused in bypass, so only strided descriptors are checked.
  DmaChecks.passGeometry(
    p,
    io.fillDesc.fire && !fillDesc.bypass,
    fillDesc.stride,
    fillDesc.passes,
    fillDesc.lastPassBeats
  )

  // ==========================================
  // READ PATH
  // ==========================================
  val ctrlVal   = Cat(0.U((regWidth - 1).W), enableReg)
  val statusVal = Cat(
    0.U((regWidth - 8).W),
    false.B, // queue_empty, reserved
    false.B, // queue_full, reserved
    xferErrReg,
    cfgErrReg,
    alignErrReg,
    errorAny,
    doneReg,
    running
  )

  val readMap = Map(
    CTRL         -> ctrlVal,
    STATUS       -> statusVal,
    DONE_COUNT   -> doneCount.pad(regWidth),
    PASS_REM     -> io.passRemaining.pad(regWidth),
    SRC_ADDR_HI  -> 0.U(regWidth.W),
    DST_ADDR_HI  -> 0.U(regWidth.W),
    ROW_REM      -> io.rowRemaining.pad(regWidth),
    RSVD_1C      -> 0.U(regWidth.W),
    SRC_ADDR     -> staged.srcAddr.pad(regWidth),
    DST_ADDR     -> staged.dstAddr.pad(regWidth),
    SRC_STRIDE   -> staged.srcStride.pad(regWidth),
    DST_STRIDE   -> staged.dstStride.pad(regWidth),
    ROW_BYTES    -> staged.rowBytes.pad(regWidth),
    ROWS         -> staged.rows.pad(regWidth),
    PLANE_STRIDE -> staged.planeStride.pad(regWidth),
    CFG          -> staged.cfg.asUInt
  )

  // A read returns every register sharing that aligned beat, each in its lane.
  val readData = VecInit.tabulate(lanesPerBeat) { i =>
    MuxLookup(alignedAddr + (i * regBytes).U, 0.U(regWidth.W))(
      readMap.toSeq.sortBy(_._1).map { case (offset, value) => offset.U -> value }
    )
  }

  val addrValid = addr < MAP_BYTES.U

  // ==========================================
  // D CHANNEL
  // ==========================================
  val d_valid_reg  = RegInit(false.B)
  val d_opcode_reg = RegInit(0.U(3.W))
  val d_size_reg   = RegInit(0.U(tl_a.bits.size.getWidth.W))
  val d_source_reg = RegInit(0.U(tl_a.bits.source.getWidth.W))
  val d_data_reg   = RegInit(0.U((8 * p.w).W))
  val d_error_reg  = RegInit(false.B)

  // One-deep response buffer: hold means the consumer has not taken the last
  // response yet, so do not overwrite it and do not accept a new request.
  val hold = d_valid_reg && !tl_d.ready
  d_valid_reg := Mux(hold, true.B, tl_a.fire)

  when(!hold) {
    d_opcode_reg := Mux(isGet, TLULOpcodesD.AccessAckData.asUInt, TLULOpcodesD.AccessAck.asUInt)
    d_size_reg   := tl_a.bits.size
    d_source_reg := tl_a.bits.source
    d_error_reg  := !addrValid || partialPut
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

  // A submit that must wait for the running job holds its beat on the A channel.
  tl_a.ready := (!d_valid_reg || tl_d.ready) && !submitStall
}

import common.ChiselEmitter

object DmaCsrEmitter extends App {
  val tlul_p = new TLULParameters(dataBits = 128, addrBits = 32, idBits = 6)
  ChiselEmitter.emit(new DmaCsr(tlul_p), args)
}
