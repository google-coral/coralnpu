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
  // Descriptor queue: whole descriptors, one enqueued per valid submit. The head is dequeued
  // once both engines hold it, so 1 job runs while descSlots wait.
  val descSlots = 2
  val descQ     = Module(new Queue(new DmaDescriptorRegs(p), descSlots, hasFlush = true))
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
  // DESCRIPTOR WINDOW — W0..W6 staged, CFG submits
  // ==========================================
  val flushPending = RegInit(false.B)

  // W0..W6 hold their last written values, written in any order. Writes while disabled or
  // with a sticky error are dropped. The submitting beat's lanes are staged too.
  val stagedOffsets = Seq(SRC_ADDR, DST_ADDR, SRC_STRIDE, DST_STRIDE, ROW_BYTES, ROWS, PLANE_STRIDE)
  val staged        = RegInit(VecInit(Seq.fill(stagedOffsets.length)(0.U(regWidth.W))))
  val stageWrite    = enableEff && !errorEff
  staged := VecInit(stagedOffsets.zip(staged).map { case (offset, word) =>
    Mux(stageWrite && hits(offset), wdata(offset), word)
  })

  def toDesc(w: Seq[UInt]): DmaDescriptorRegs = {
    val d = Wire(new DmaDescriptorRegs(p))
    d.srcAddr     := w(0)
    d.dstAddr     := w(1)
    d.srcStride   := w(2)
    d.dstStride   := w(3)
    d.rowBytes    := w(4)(DmaGeometry.lenBits - 1, 0)
    d.rows        := w(5)(DmaGeometry.rowsBits - 1, 0)
    d.planeStride := w(6)
    // Only [9:0] are defined; [31:10] are dropped.
    d.cfg := w(7)(9, 0).asTypeOf(new DmaCfgWord)
    d
  }

  // The staged words, overridden by any of them in the CFG beat, then CFG itself.
  val submitDesc = toDesc(
    stagedOffsets.zip(staged).map { case (offset, word) =>
      Mux(offered(offset), wdata(offset), word)
    } :+ wdata(CFG)
  )

  // Only a CFG write stalls: while the queue is full, or a flush is pending so the flush
  // cannot drop the new descriptor. Built from offered, not fire, so a_ready does not loop.
  val windowStall =
    offered(CFG) && enableOffered && !errorOffered && (!descQ.io.enq.ready || flushPending)

  def beatsOf(bytes: UInt): UInt   = ((bytes +& (N - 1).U) >> gMax).asUInt
  def misaligned(addr: UInt): Bool = addr(gMax - 1, 0) =/= 0.U

  val submitDeint = submitDesc.cfg.mode === DmaMode.DeInterleave.U
  // Row strides are used, and so checked, only with more than one row.
  val alignError = misaligned(submitDesc.srcAddr) || misaligned(submitDesc.dstAddr) ||
    ((submitDesc.rows > 1.U) &&
      (misaligned(submitDesc.srcStride) || misaligned(submitDesc.dstStride))) ||
    (submitDeint && misaligned(submitDesc.planeStride))
  val badShape = (submitDesc.rows === 0.U) || (submitDesc.rowBytes === 0.U)
  val badMode  = submitDesc.cfg.mode >= DmaMode.Transpose.U
  // De-interleave needs 2..N channels (one channel is a COPY), whole elements in each
  // plane row, and planes that fit their pitch.
  val elemMask = (1.U(DmaGeometry.lenBits.W) << submitDesc.cfg.xferWidth).asUInt - 1.U
  val badDeint = submitDeint && (
    (submitDesc.cfg.nChannels < 2.U) || (submitDesc.cfg.nChannels > N.U) ||
      (submitDesc.cfg.xferWidth > gMax.U) || (submitDesc.rowBytes & elemMask).orR ||
      (submitDesc.planeStride < (beatsOf(submitDesc.rowBytes) << gMax))
  )
  val cfgError = badShape || badMode || badDeint

  // Submit outcomes, in priority order: disabled -> drop with cfg_err; sticky error ->
  // drop; invalid -> align/cfg error; otherwise enqueue the whole descriptor.
  val submitDisabled = hits(CFG) && !enableEff
  val submitChecked  = hits(CFG) && enableEff && !errorEff
  val submitOk       = submitChecked && !alignError && !cfgError
  descQ.io.enq.valid := submitOk
  descQ.io.enq.bits  := submitDesc

  // A job starts when the engines are idle and a descriptor is queued; the engines see it
  // in that cycle, one after the CFG write. Nothing starts while an error is set or a flush
  // is pending.
  val flush   = Wire(Bool())
  val startOk = idle && descQ.io.deq.valid && !errorAny && !flushPending

  // ==========================================
  // DERIVED GEOMETRY — from the head job
  // ==========================================
  val head     = descQ.io.deq.bits
  val strided  = head.cfg.mode === DmaMode.DeInterleave.U
  val fullMask = Fill(N, 1.U)

  // Everything below derives from ROW_BYTES with shifts and compares.
  val tailBytes   = head.rowBytes(gMax - 1, 0)
  val beatsPerRow = beatsOf(head.rowBytes)
  val lastMask    = Mux(
    tailBytes === 0.U,
    fullMask,
    ((1.U((N + 1).W) << tailBytes).asUInt - 1.U)(N - 1, 0)
  )

  // ==========================================
  // MODE TABLE — one whole descriptor per mode
  // ==========================================
  val stStride = head.cfg.nChannels(sWidth - 1, 0)

  // COPY streams through the bypass buffer; its pass fields are unused.
  val fillMc = Wire(new FillDescriptor(p))
  fillMc.srcAddr       := head.srcAddr
  fillMc.stride        := N.U
  fillMc.passes        := 0.U
  fillMc.lastPassBeats := 0.U
  // Forced, not taken from software: a smaller xfer_width would transpose and scramble the copy.
  fillMc.logElemSize := gMax.U
  fillMc.bypass      := true.B
  fillMc.rows        := head.rows
  fillMc.beatsPerRow := beatsPerRow
  fillMc.srcStride   := head.srcStride

  // DE-INTERLEAVE walks rows of passes; passes and the tail mask are per plane row.
  val fillSt = Wire(new FillDescriptor(p))
  fillSt.srcAddr       := head.srcAddr
  fillSt.stride        := stStride
  fillSt.passes        := beatsPerRow
  fillSt.lastPassBeats := stStride
  fillSt.logElemSize   := head.cfg.xferWidth
  fillSt.bypass        := false.B
  fillSt.rows          := head.rows
  fillSt.beatsPerRow   := 0.U
  fillSt.srcStride     := head.srcStride

  val drainMc = Wire(new DrainDescriptor(p))
  drainMc.dstAddr       := head.dstAddr
  drainMc.stride        := N.U
  drainMc.passes        := 0.U
  drainMc.lastPassBeats := 0.U
  drainMc.rowPitch      := N.U
  drainMc.passAdvance   := 0.U
  drainMc.lastMask      := lastMask
  drainMc.maskAll       := false.B
  drainMc.bypass        := true.B
  drainMc.rows          := head.rows
  drainMc.beatsPerRow   := beatsPerRow
  drainMc.dstStride     := head.dstStride

  val drainSt = Wire(new DrainDescriptor(p))
  drainSt.dstAddr       := head.dstAddr
  drainSt.stride        := stStride
  drainSt.passes        := beatsPerRow
  drainSt.lastPassBeats := stStride
  // Software supplies the plane pitch; every plane starts N-aligned, and
  // maskAll keeps the tail from writing into the gap before the next plane.
  drainSt.rowPitch    := head.planeStride
  drainSt.passAdvance := N.U
  drainSt.lastMask    := lastMask
  drainSt.maskAll     := true.B
  drainSt.bypass      := false.B
  drainSt.rows        := head.rows
  drainSt.beatsPerRow := 0.U
  drainSt.dstStride   := head.dstStride

  val fillDesc  = Mux(strided, fillSt, fillMc)
  val drainDesc = Mux(strided, drainSt, drainMc)

  // ==========================================
  // DESCRIPTOR ISSUE — one whole-job descriptor per engine
  // ==========================================
  // Each engine takes its descriptor once per job, whenever it is ready; the two
  // need not fire on the same cycle. Both see it from the start cycle on.
  val fillDescIssued  = RegInit(false.B)
  val drainDescIssued = RegInit(false.B)

  fillDescIssued  := Mux(startOk, io.fillDesc.fire, fillDescIssued || io.fillDesc.fire)
  drainDescIssued := Mux(startOk, io.drainDesc.fire, drainDescIssued || io.drainDesc.fire)

  io.fillDesc.valid  := startOk || (running && !fillDescIssued)
  io.drainDesc.valid := startOk || (running && !drainDescIssued)
  io.fillDesc.bits   := fillDesc
  io.drainDesc.bits  := drainDesc

  // Nothing reads the descriptor once both engines hold it, so it is dequeued then.
  val released     = RegInit(false.B)
  val release      = running && fillDescIssued && drainDescIssued && !released
  val headInFlight = running && !released
  released           := Mux(startOk, false.B, released || release)
  descQ.io.deq.ready := release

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

  // Errors are sticky: only an explicit CTRL.clear_error write clears them.
  // A job finishes cleanly when it ends without a bus error; a bad submit meanwhile does
  // not abort it. doneReg means "a job finished cleanly since the last start".
  val cleanFinish = allDone && !xferErrReg
  val badSubmit   = submitDisabled || (submitChecked && (alignError || cfgError))
  val newXferErr  = io.engineError && !xferErrReg
  doneReg     := MuxCase(doneReg, Seq(startOk -> false.B, cleanFinish -> true.B))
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

  // A newly set error drops every waiting descriptor once the running job's head has been
  // dequeued; they never run.
  flush              := flushPending && !headInFlight
  flushPending       := Mux(badSubmit || newXferErr, true.B, Mux(flush, false.B, flushPending))
  descQ.io.flush.get := flush

  // Descriptors queued; while a flush is pending only the in-flight head stays.
  val descsQueued = Mux(flushPending, headInFlight.asUInt, descQ.io.count)
  val anyQueued   = descsQueued =/= 0.U
  io.busy  := running || anyQueued
  io.error := errorAny
  // Only bus errors abort the running job; align/config errors only reject the submit.
  io.abort := xferErrReg

  assert(!io.fillDesc.fire || startOk || running, "Fill descriptor issued outside a transfer")
  assert(!io.drainDesc.fire || startOk || running, "Drain descriptor issued outside a transfer")

  // Geometry checks guard on fire: that is when the engine actually takes the
  // descriptor, and the head slot is fixed from start until then.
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
  val ctrlVal = Cat(0.U((regWidth - 1).W), enableReg)
  // done: nothing running or waiting, no error, and a job finished cleanly since the last start.
  val doneVal = idle && !anyQueued && !errorAny && doneReg
  // The head of the running job stays queued until released; it is not waiting.
  val noneWaiting = descsQueued === headInFlight.asUInt
  val statusVal   = Cat(
    0.U((regWidth - 8).W),
    noneWaiting,                 // queue_empty
    descsQueued === descSlots.U, // queue_full: no free slot
    xferErrReg,
    cfgErrReg,
    alignErrReg,
    errorAny,
    doneVal,
    running || anyQueued // busy
  )

  // The descriptor window W0..W7 is write-only: its reads fall through to 0.
  val readMap = Map(
    CTRL        -> ctrlVal,
    STATUS      -> statusVal,
    DONE_COUNT  -> doneCount.pad(regWidth),
    PASS_REM    -> io.passRemaining.pad(regWidth),
    SRC_ADDR_HI -> 0.U(regWidth.W),
    DST_ADDR_HI -> 0.U(regWidth.W),
    ROW_REM     -> io.rowRemaining.pad(regWidth),
    RSVD_1C     -> 0.U(regWidth.W)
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

  // A CFG write waits for a free queue entry, or for a pending flush.
  tl_a.ready := (!d_valid_reg || tl_d.ready) && !windowStall
}

import common.ChiselEmitter

object DmaCsrEmitter extends App {
  val tlul_p = new TLULParameters(dataBits = 128, addrBits = 32, idBits = 6)
  ChiselEmitter.emit(new DmaCsr(tlul_p), args)
}
