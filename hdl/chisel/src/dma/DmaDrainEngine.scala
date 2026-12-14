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

class DmaDrainEngine(p: TLULParameters) extends Module {
  val N = p.w

  val io = IO(new Bundle {
    val descriptor = Flipped(Decoupled(new DrainDescriptor(p)))
    val tl         = new TLULHost2Device[NoUser, NoUser](p)
    val beat       = Flipped(Decoupled(Vec(N, UInt(8.W))))
    val bypassBeat = Flipped(Decoupled(Vec(N, UInt(8.W))))
    val abort      = Input(Bool())
    // bufIdle distinguishes between "buffer in between passes" and "fill has aborted passes"
    val bufIdle = Input(Bool())
    val busy    = Output(Bool())
    val error   = Output(Bool())
  })

  // ==========================================
  // DESCRIPTOR CAPTURE & STATE
  // ==========================================
  val active = RegInit(0.U.asTypeOf(Valid(new DrainDescriptor(p))))
  val status = RegInit(0.U.asTypeOf(new DrainStatus(p)))

  val lastPass      = status.passRemaining === 1.U
  val beatsThisPass = Mux(lastPass, active.bits.lastPassBeats, active.bits.stride)
  val moreToIssue   = status.issued < beatsThisPass
  val allAcked      = status.received === beatsThisPass
  val passEnd       = active.valid && !active.bits.bypass && allAcked

  // Bypass: on a bus error stop issuing, then wait for every outstanding ack, not for more data.
  val bpStop      = io.abort || status.errSticky
  val bpMoreBeats = status.row < active.bits.rows
  val bpCanIssue  =
    active.valid && active.bits.bypass && bpMoreBeats && !bpStop &&
      (status.outstanding < DmaGeometry.bypassDepth.U)
  val bpJobEnd =
    active.valid && active.bits.bypass && (status.outstanding === 0.U) && (!bpMoreBeats || bpStop)
  val bpPutFire = io.tl.a.fire && active.bits.bypass
  val bpAckFire = io.tl.d.fire && active.bits.bypass
  // Bypass walks rows x beats: the last beat of each row is masked and moves to the next row.
  val bpLastBeatOfRow = status.beat === active.bits.beatsPerRow - 1.U
  val bpRowEnd        = bpPutFire && bpLastBeatOfRow

  val loaded  = MakeValid(io.descriptor.bits)
  val cleared = MakeValid(false.B, active.bits)

  // Four ways a job ends:
  // 1. Normal completion : last pass of the last row : jobEnd
  // 2. Abort arrived mid pass, drain finishes the pass it is on and then stops: passEnd && io.abort
  // 3. Aborted while drain was between passes with an empty buffer: abortIdle
  // 4. Bypass: no Put outstanding, and all beats issued or a bus error: bpJobEnd
  val lastRow   = status.row === active.bits.rows - 1.U
  val jobEnd    = passEnd && lastPass && lastRow
  val abortIdle =
    io.abort && active.valid && !active.bits.bypass && (status.issued === 0.U) && io.bufIdle
  val clearNow = jobEnd || (passEnd && io.abort) || abortIdle || bpJobEnd

  assert(!(io.descriptor.fire && clearNow))
  active := MuxCase(
    active,
    Seq(
      io.descriptor.fire -> loaded, // new job
      clearNow           -> cleared // job ended
    )
  )

  val jobStart = Wire(new DrainStatus(p))
  jobStart.issued        := 0.U
  jobStart.received      := 0.U
  jobStart.errSticky     := false.B
  jobStart.passRemaining := io.descriptor.bits.passes
  jobStart.passBase      := io.descriptor.bits.dstAddr
  jobStart.addr          := io.descriptor.bits.dstAddr
  jobStart.rowBase       := io.descriptor.bits.dstAddr
  jobStart.row           := 0.U
  jobStart.beat          := 0.U
  jobStart.putTag        := 0.U
  jobStart.outstanding   := 0.U

  // Inside a row each pass moves passBase by passAdvance; the last pass of a row moves
  // to the next row: rowBase += dstStride, passes reload.
  val nextRowBase  = status.rowBase + active.bits.dstStride
  val nextPassBase = Mux(lastPass, nextRowBase, status.passBase + active.bits.passAdvance)

  val nextPass = Wire(new DrainStatus(p))
  nextPass.issued        := 0.U
  nextPass.received      := 0.U
  nextPass.errSticky     := status.errSticky
  nextPass.passRemaining := Mux(lastPass, active.bits.passes, status.passRemaining - 1.U)
  nextPass.passBase      := nextPassBase
  nextPass.addr          := nextPassBase
  nextPass.rowBase       := Mux(lastPass, nextRowBase, status.rowBase)
  nextPass.row           := status.row + lastPass.asUInt
  nextPass.beat          := 0.U
  nextPass.putTag        := 0.U
  nextPass.outstanding   := 0.U

  val advanced = Wire(new DrainStatus(p))
  advanced.issued   := Mux(io.tl.a.fire && !active.bits.bypass, status.issued + 1.U, status.issued)
  advanced.received := Mux(
    io.tl.d.fire && !active.bits.bypass,
    status.received + 1.U,
    status.received
  )
  advanced.errSticky     := status.errSticky || (io.tl.d.fire && io.tl.d.bits.error)
  advanced.passRemaining := status.passRemaining
  advanced.passBase      := Mux(bpRowEnd, status.passBase + active.bits.dstStride, status.passBase)
  advanced.addr          := MuxCase(
    status.addr,
    Seq(
      bpRowEnd     -> (status.passBase + active.bits.dstStride),
      io.tl.a.fire -> (status.addr + active.bits.rowPitch)
    )
  )
  advanced.rowBase := status.rowBase
  advanced.row     := Mux(bpRowEnd, status.row + 1.U, status.row)
  advanced.beat    := MuxCase(status.beat, Seq(bpRowEnd -> 0.U, bpPutFire -> (status.beat + 1.U)))
  advanced.putTag  := Mux(bpPutFire, status.putTag + 1.U, status.putTag)
  advanced.outstanding := status.outstanding + bpPutFire.asUInt - bpAckFire.asUInt

  status := MuxUpTo1H(
    advanced,
    Seq(
      io.descriptor.fire -> jobStart, // new job
      passEnd            -> nextPass  // pass boundary
    )
  )

  val d = io.descriptor.bits
  DmaChecks.passGeometry(p, io.descriptor.fire && !d.bypass, d.stride, d.passes, d.lastPassBeats)
  DmaChecks.aligned(p, io.descriptor.fire, d.dstAddr, "dstAddr")
  assert(!io.tl.d.fire || active.valid, "Ack outside a drain")
  assert(
    !io.tl.d.fire || (io.tl.d.bits.opcode === TLULOpcodesD.AccessAck.asUInt),
    "Drain expects AccessAck, not AccessAckData"
  )
  assert(status.received <= status.issued, "More acks than Puts issued")
  assert(!bpAckFire || (status.outstanding =/= 0.U), "Bypass ack with no Put outstanding")
  assert(!io.beat.fire || active.valid, "Beat consumed outside a drain")
  assert(
    !io.descriptor.fire || ((d.rows =/= 0.U) && (!d.bypass || (d.beatsPerRow =/= 0.U))),
    "Job with zero rows, or bypass job with zero beats"
  )
  DmaChecks.aligned(p, io.descriptor.fire && (d.rows > 1.U), d.dstStride, "dstStride")

  // A zero rowPitch makes every beat of a pass overwrite the same address.
  assert(
    !io.descriptor.fire || ((d.rowPitch =/= 0.U) && (d.rowPitch(p.z - 1, 0) === 0.U)),
    "rowPitch must be non-zero and N-aligned"
  )
  assert(
    !io.descriptor.fire || d.bypass || ((d.passAdvance =/= 0.U) && (d
      .passAdvance(p.z - 1, 0) === 0.U)),
    "passAdvance must be non-zero and N-aligned"
  )

  io.descriptor.ready := !active.valid
  io.busy             := active.valid

  // ==========================================
  // A-CHANNEL — PUT ISSUE
  // ==========================================
  val canIssue = active.valid && moreToIssue && !active.bits.bypass
  val lastBeat = status.issued === beatsThisPass - 1.U
  // passRemaining reloads per row, so lastPass is the last pass of every row.
  val useMask = lastPass && (active.bits.maskAll || lastBeat)
  val putMask = MuxCase(
    Fill(N, 1.U),
    Seq(
      (active.bits.bypass && bpLastBeatOfRow) -> active.bits.lastMask,
      (!active.bits.bypass && useMask)        -> active.bits.lastMask
    )
  )

  io.tl.a.valid := Mux(
    active.bits.bypass,
    bpCanIssue && io.bypassBeat.valid,
    canIssue && io.beat.valid
  )
  io.beat.ready := canIssue && io.tl.a.ready
  // The Put pops the buffer head in the same cycle it is accepted.
  io.bypassBeat.ready := bpCanIssue && io.tl.a.ready
  io.tl.a.bits.opcode := Mux(
    putMask.andR,
    TLULOpcodesA.PutFullData,
    TLULOpcodesA.PutPartialData
  ).asUInt
  io.tl.a.bits.param := 0.U
  io.tl.a.bits.size  := p.z.U
  // Bypass Puts carry drain's own wrapping tag, not the buffer slot tag.
  io.tl.a.bits.source  := Mux(active.bits.bypass, status.putTag, status.issued)
  io.tl.a.bits.address := status.addr
  io.tl.a.bits.mask    := putMask
  io.tl.a.bits.data    := Mux(active.bits.bypass, io.bypassBeat.bits, io.beat.bits).asUInt

  // ==========================================
  // D-CHANNEL — ACK TRACKING
  // ==========================================
  io.tl.d.ready := true.B
  // Only while a job runs: DmaCsr latches it, and a stale error must not re-latch after CLEAR_ERROR.
  io.error := active.valid && status.errSticky
}
