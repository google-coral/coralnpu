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

// One definition so the derived port widths cannot drift apart across modules.
object DmaGeometry {
  def gMax(p: TLULParameters)   = log2Ceil(p.w)
  def eMax(p: TLULParameters)   = gMax(p) // elemSize == N gives G == 1: pass-through (memcopy)
  def eWidth(p: TLULParameters) = log2Ceil(eMax(p) + 1)
  def sWidth(p: TLULParameters) = log2Ceil(p.w + 1)
  def lenBits                   = 24      // ROW_BYTES[23:0]
  def rowsBits                  = 16      // ROWS[15:0]
  def pWidth(p: TLULParameters) = lenBits - gMax(p) + 1
  // Holds beatsPerRow = ceil(ROW_BYTES / N) for the largest ROW_BYTES.
  def beatWidth(p: TLULParameters) = log2Ceil(((BigInt(1) << lenBits) + p.w - 1) / p.w + 1)
  val bypassDepth                  = 16
  def bypassTagWidth               = log2Ceil(bypassDepth)
  def outstandingWidth             = log2Ceil(bypassDepth + 1)
}

object DmaChecks {
  def passGeometry(
    p: TLULParameters,
    fire: Bool,
    stride: UInt,
    passes: UInt,
    lastPassBeats: UInt
  ): Unit = {
    assert(!fire || ((stride =/= 0.U) && (stride <= p.w.U)), "stride must be in 1..N")
    assert(!fire || (passes =/= 0.U), "passes must be non-zero")
    assert(
      !fire || ((lastPassBeats =/= 0.U) && (lastPassBeats <= stride)),
      "lastPassBeats must be in 1..stride"
    )
  }

  def aligned(p: TLULParameters, fire: Bool, addr: UInt, name: String): Unit =
    assert(!fire || (addr(p.z - 1, 0) === 0.U), s"$name must be aligned to ${p.w} bytes")
}

class FillDescriptor(val p: TLULParameters) extends Bundle {
  val srcAddr = UInt(p.a.W)
  // Beats the buffer takes per pass: N in memcopy, nAreas in strided.
  val stride        = UInt(DmaGeometry.sWidth(p).W)
  val lastPassBeats = UInt(DmaGeometry.sWidth(p).W) // Number of beats in the last pass
  val passes        = UInt(DmaGeometry.pWidth(p).W) // per row in DE-INTERLEAVE
  val logElemSize   = UInt(DmaGeometry.eWidth(p).W)
  // Memcopy streams through the bypass buffer; pass fields are then unused.
  val bypass      = Bool()
  val rows        = UInt(DmaGeometry.rowsBits.W)
  val beatsPerRow = UInt(DmaGeometry.beatWidth(p).W)
  val srcStride   = UInt(p.a.W)
}

class DrainDescriptor(val p: TLULParameters) extends Bundle {
  val dstAddr       = UInt(p.a.W)
  val stride        = UInt(DmaGeometry.sWidth(p).W)
  val lastPassBeats = UInt(DmaGeometry.sWidth(p).W)
  val passes        = UInt(DmaGeometry.pWidth(p).W) // per row in DE-INTERLEAVE
  val rowPitch      = UInt(p.a.W)
  val passAdvance   = UInt(p.a.W)
  // Byte enables for the last beat of each row in COPY, and of the last pass of each row in
  // DE-INTERLEAVE; all-ones when ROW_BYTES is a whole multiple of p.w.
  val lastMask    = UInt(p.w.W)
  val maskAll     = Bool()
  val bypass      = Bool()
  val rows        = UInt(DmaGeometry.rowsBits.W)
  val beatsPerRow = UInt(DmaGeometry.beatWidth(p).W)
  val dstStride   = UInt(p.a.W)
}

class DrainStatus(val p: TLULParameters) extends Bundle {
  val issued        = UInt(DmaGeometry.sWidth(p).W)
  val received      = UInt(DmaGeometry.sWidth(p).W)
  val errSticky     = Bool()
  val passRemaining = UInt(DmaGeometry.pWidth(p).W)
  val passBase      = UInt(p.a.W) // row base in COPY
  val addr          = UInt(p.a.W)
  val rowBase       = UInt(p.a.W) // DE-INTERLEAVE only
  val row           = UInt(DmaGeometry.rowsBits.W)
  // Bypass only: beat being issued, Put tag, and Puts not yet acked.
  val beat        = UInt(DmaGeometry.beatWidth(p).W)
  val putTag      = UInt(DmaGeometry.bypassTagWidth.W)
  val outstanding = UInt(DmaGeometry.outstandingWidth.W)
}

class FillStatus(val p: TLULParameters) extends Bundle {
  val cfgDone       = Bool()
  val issued        = UInt(DmaGeometry.sWidth(p).W)
  val received      = UInt(DmaGeometry.sWidth(p).W)
  val errSticky     = Bool()
  val passRemaining = UInt(DmaGeometry.pWidth(p).W)
  val srcBase       = UInt(p.a.W) // row base in COPY
  val rowBase       = UInt(p.a.W) // DE-INTERLEAVE only
  val row           = UInt(DmaGeometry.rowsBits.W)
  // Bypass only: beat being issued, and Gets not yet answered.
  val beat        = UInt(DmaGeometry.beatWidth(p).W)
  val outstanding = UInt(DmaGeometry.outstandingWidth.W)
}

object DmaMode {
  val Copy         = 0
  val DeInterleave = 1
  val Transpose    = 2 // reserved
}

// W7 (CFG / SUBMIT), defined bits [9:0] only; [31:10] are reserved and not stored.
// First field is the MSB, so mode lands at [1:0].
class DmaCfgWord extends Bundle {
  val nChannels = UInt(5.W)
  val xferWidth = UInt(3.W)
  val mode      = UInt(2.W)
}

// The descriptor window W0..W7: staged by software, latched at submit.
class DmaDescriptorRegs(val p: TLULParameters) extends Bundle {
  val srcAddr     = UInt(p.a.W)
  val dstAddr     = UInt(p.a.W)
  val srcStride   = UInt(p.a.W)
  val dstStride   = UInt(p.a.W)
  val rowBytes    = UInt(DmaGeometry.lenBits.W)
  val rows        = UInt(DmaGeometry.rowsBits.W)
  val planeStride = UInt(p.a.W)
  val cfg         = new DmaCfgWord
}
