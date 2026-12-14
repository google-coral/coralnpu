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
import common._

import chisel3._
import chisel3.util._

class DmaFillEngine(p: TLULParameters) extends Module {
  val N      = p.w
  val eMax   = DmaGeometry.eMax(p)
  val eWidth = DmaGeometry.eWidth(p)
  val sWidth = DmaGeometry.sWidth(p)
  val pWidth = DmaGeometry.pWidth(p)
  val tagW   = DmaGeometry.bypassTagWidth

  val io = IO(new Bundle {
    val descriptor = Flipped(Decoupled(new FillDescriptor(p)))
    val tl         = new TLULHost2Device[NoUser, NoUser](p)
    val cfg        = Decoupled(new Bundle { // -> io.cfg
      val stride      = UInt(sWidth.W)
      val logElemSize = UInt(eWidth.W)
    })
    val beat = Decoupled(new Bundle {
      val row  = UInt(sWidth.W)
      val data = Vec(N, UInt(8.W))
    }) // -> io.in
    val bypassAlloc   = Flipped(Decoupled(UInt(tagW.W)))
    val bypassWrite   = Valid(new BypassWrite(Vec(N, UInt(8.W)), tagW))
    val passRemaining = Output(UInt(pWidth.W)) // in the current row
    val rowRemaining  = Output(UInt(DmaGeometry.rowsBits.W))
    val abort         = Input(Bool())
    val busy          = Output(Bool())
    val error         = Output(Bool())
  })

// ==========================================
// DESCRIPTOR CAPTURE & STATE
// ==========================================
  val active = RegInit(0.U.asTypeOf(Valid(new FillDescriptor(p))))
  val status = RegInit(0.U.asTypeOf(new FillStatus(p)))

  val idle    = !active.valid
  val config  = active.valid && !status.cfgDone
  val issuing = active.valid && status.cfgDone

  val lastPass      = status.passRemaining === 1.U
  val beatsThisPass = Mux(lastPass, active.bits.lastPassBeats, active.bits.stride)

  val moreToIssue = status.issued < beatsThisPass
  val allReceived = status.received === beatsThisPass
  val passEnd     = issuing && !active.bits.bypass && allReceived

  // Bypass: on a bus error stop issuing, then wait for every outstanding Get.
  val bpStop      = io.abort || status.errSticky
  val bpMoreBeats = status.row < active.bits.rows
  val bpCanIssue  = issuing && active.bits.bypass && bpMoreBeats && !bpStop
  val bpJobEnd    =
    issuing && active.bits.bypass && (status.outstanding === 0.U) && (!bpMoreBeats || bpStop)
  val bpGetFire  = io.tl.a.fire && active.bits.bypass
  val bpRespFire = io.tl.d.fire && active.bits.bypass
  // Bypass walks rows x beats: the Get for the last beat of a row moves to the next row.
  val bpRowEnd = bpGetFire && (status.beat === active.bits.beatsPerRow - 1.U)

  val loaded  = MakeValid(io.descriptor.bits)
  val cleared = MakeValid(false.B, active.bits)

  // Four ways a job ends:
  // 1. Normal completion : last pass of the last row : jobEnd
  // 2. Abort arrived mid pass, fill finishes the pass it is fetching and then stops: passEnd && io.abort
  // 3. Aborted while fill was in config state: abortConfig
  // 4. Bypass: no Get outstanding, and all beats issued or a bus error: bpJobEnd
  val lastRow     = status.row === active.bits.rows - 1.U
  val jobEnd      = passEnd && lastPass && lastRow
  val abortConfig = config && io.abort
  val clearNow    = jobEnd || (passEnd && io.abort) || abortConfig || bpJobEnd

  assert(!(io.descriptor.fire && clearNow))
  active := MuxCase(
    active,
    Seq(
      io.descriptor.fire -> loaded, // new job
      clearNow           -> cleared // job ended
    )
  )

  val jobStart = Wire(new FillStatus(p))
  jobStart.cfgDone   := io.descriptor.bits.bypass // bypass never configures the transpose buffer
  jobStart.issued    := 0.U
  jobStart.received  := 0.U
  jobStart.errSticky := false.B
  jobStart.passRemaining := Mux(io.descriptor.bits.bypass, 0.U, io.descriptor.bits.passes)
  jobStart.srcBase       := io.descriptor.bits.srcAddr
  jobStart.rowBase       := io.descriptor.bits.srcAddr
  jobStart.row           := 0.U
  jobStart.beat          := 0.U
  jobStart.outstanding   := 0.U

  // The last pass of a row moves to the next row: rowBase += srcStride, passes reload.
  val nextRowBase = status.rowBase + active.bits.srcStride

  val nextPass = Wire(new FillStatus(p))
  nextPass.cfgDone       := false.B
  nextPass.issued        := 0.U
  nextPass.received      := 0.U
  nextPass.errSticky     := status.errSticky
  nextPass.passRemaining := Mux(lastPass, active.bits.passes, status.passRemaining - 1.U)
  nextPass.srcBase       := Mux(lastPass, nextRowBase, status.srcBase + (active.bits.stride << p.z))
  nextPass.rowBase       := Mux(lastPass, nextRowBase, status.rowBase)
  nextPass.row           := status.row + lastPass.asUInt
  nextPass.beat          := 0.U
  nextPass.outstanding   := 0.U

  val advanced = Wire(new FillStatus(p))
  advanced.cfgDone  := status.cfgDone || io.cfg.fire
  advanced.issued   := Mux(io.tl.a.fire && !active.bits.bypass, status.issued + 1.U, status.issued)
  advanced.received := Mux(
    io.tl.d.fire && !active.bits.bypass,
    status.received + 1.U,
    status.received
  )
  advanced.errSticky     := status.errSticky || (io.tl.d.fire && io.tl.d.bits.error)
  advanced.passRemaining := status.passRemaining
  advanced.srcBase       := Mux(bpRowEnd, status.srcBase + active.bits.srcStride, status.srcBase)
  advanced.rowBase       := status.rowBase
  advanced.row           := Mux(bpRowEnd, status.row + 1.U, status.row)
  advanced.beat := MuxCase(status.beat, Seq(bpRowEnd -> 0.U, bpGetFire -> (status.beat + 1.U)))
  advanced.outstanding := status.outstanding + bpGetFire.asUInt - bpRespFire.asUInt

  status := MuxUpTo1H(
    advanced,
    Seq(
      io.descriptor.fire -> jobStart, // new job
      passEnd            -> nextPass  // pass boundary
    )
  )

  val d = io.descriptor.bits
  DmaChecks.passGeometry(p, io.descriptor.fire && !d.bypass, d.stride, d.passes, d.lastPassBeats)
  DmaChecks.aligned(p, io.descriptor.fire, d.srcAddr, "srcAddr")
  assert(
    !io.descriptor.fire || (d.logElemSize <= eMax.U),
    s"logElemSize must be less than or equal to $eMax"
  )
  assert(
    !io.descriptor.fire || ((d.rows =/= 0.U) && (!d.bypass || (d.beatsPerRow =/= 0.U))),
    "Job with zero rows, or bypass job with zero beats"
  )
  DmaChecks.aligned(p, io.descriptor.fire && (d.rows > 1.U), d.srcStride, "srcStride")
  assert(!io.tl.d.fire || issuing, "Response outside a fill")
  assert(!bpRespFire || (status.outstanding =/= 0.U), "Bypass response with no Get outstanding")

  // A bypass job never uses the transpose buffer, so it does not wait for its cfg port.
  io.descriptor.ready     := idle && (io.descriptor.bits.bypass || io.cfg.ready)
  io.busy                 := active.valid
  io.cfg.valid            := config
  io.cfg.bits.stride      := beatsThisPass
  io.cfg.bits.logElemSize := active.bits.logElemSize
  io.passRemaining        := Mux(active.valid, status.passRemaining, 0.U)
  io.rowRemaining         := Mux(active.valid, active.bits.rows - status.row, 0.U)

// ==========================================
// A-CHANNEL — GET ISSUE
// ==========================================
  io.tl.a.valid := Mux(
    active.bits.bypass,
    bpCanIssue && io.bypassAlloc.valid,
    issuing && moreToIssue
  )
  io.tl.a.bits.opcode := TLULOpcodesA.Get.asUInt
  io.tl.a.bits.param  := 0.U
  io.tl.a.bits.size   := p.z.U
  // Bypass tags each Get with its buffer slot, so the response lands in that slot.
  io.tl.a.bits.source := Mux(active.bits.bypass, io.bypassAlloc.bits, status.issued)
  // The last pass of each row always fetches a full stride × N bytes even when less is
  // real. Software must make each source row readable up to N_CHANNELS × N rounded up;
  // the padding need only be readable, not initialised, since the drain masks it off.
  io.tl.a.bits.address := Mux(
    active.bits.bypass,
    status.srcBase + (status.beat << p.z),
    status.srcBase + (status.issued << p.z)
  )
  io.tl.a.bits.mask := Fill(N, 1.U)
  io.tl.a.bits.data := DontCare

  // The slot is taken in the same cycle the Get is accepted.
  io.bypassAlloc.ready := bpGetFire

// ==========================================
// D-CHANNEL — RESPONSE TO BUFFER
// ==========================================
  io.beat.valid := io.tl.d.valid && issuing && !active.bits.bypass
  // Every bypass Get owns a slot, so its response can always be taken.
  io.tl.d.ready := Mux(active.bits.bypass, true.B, io.beat.ready)
  // Only while a job runs: DmaCsr latches it, and a stale error must not re-latch after CLEAR_ERROR.
  io.error          := active.valid && status.errSticky
  io.beat.bits.row  := io.tl.d.bits.source(sWidth - 1, 0)
  io.beat.bits.data := io.tl.d.bits.data.asTypeOf(Vec(N, UInt(8.W)))

  io.bypassWrite.valid     := bpRespFire
  io.bypassWrite.bits.tag  := io.tl.d.bits.source(tagW - 1, 0)
  io.bypassWrite.bits.data := io.tl.d.bits.data.asTypeOf(Vec(N, UInt(8.W)))
}
