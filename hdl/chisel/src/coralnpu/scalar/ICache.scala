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

package coralnpu

import bus._
import chisel3._
import chisel3.util._
import common._

/** Configurable Direct-Mapped Tag-Based Instruction Cache over TileLink-UL.
  *
  * Configured via `p.icacheSizeKBytes` (default 2 KB). Geometry (at default 2 KB and fetchDataBits =
  * 128):
  *   - 128 lines x 16 B (128 bits) = 2048 B
  *   - Offset: addr[3:0] (4 bits)
  *   - Index: addr[10:4] (7 bits)
  *   - Tag: addr[31:11] (21 bits)
  *   - 1-cycle hit latency on TL-UL Channel D; pipelined / out-of-order demand fill + bypass on
  *     miss indexed by Fetcher source ID; flash invalidation on fence.i.
  */
class ICache(p: Parameters) extends Module {
  require(
    p.enableAxiInstructionFetch,
    "ICache requires enableAxiInstructionFetch = true"
  )
  require(
    !p.enableItcm,
    "ICache cannot be enabled when enableItcm = true"
  )
  val tlParams       = p.tlParams
  val cacheSizeBytes = p.icacheSizeKBytes * 1024
  val lineBytes      = p.fetchDataBits / 8
  require(
    p.icacheSizeKBytes > 0 && isPow2(cacheSizeBytes),
    s"icacheSizeKBytes (${p.icacheSizeKBytes}) must be a positive power of two"
  )
  require(
    cacheSizeBytes >= 2 * lineBytes,
    s"ICache size ($cacheSizeBytes B) must hold at least 2 cache lines ($lineBytes B each)"
  )
  val nLines     = cacheSizeBytes / lineBytes
  val offsetBits = log2Ceil(lineBytes)
  val indexBits  = log2Ceil(nLines)
  val tagBits    = p.fetchAddrBits - indexBits - offsetBits
  require(
    tagBits > 0,
    s"ICache tagBits ($tagBits) must be positive (fetchAddrBits=${p.fetchAddrBits}, indexBits=$indexBits, offsetBits=$offsetBits)"
  )

  val maxOutstanding = p.fetchMaxConcurrentTx
  require(
    maxOutstanding > 0 && isPow2(maxOutstanding),
    s"fetchMaxConcurrentTx ($maxOutstanding) must be a positive power of two"
  )
  val txidBits = log2Ceil(maxOutstanding)
  require(
    (1 << tlParams.o) >= maxOutstanding,
    s"TL-UL source width (${tlParams.o}) cannot represent $maxOutstanding concurrent fetch IDs"
  )

  val io = IO(new Bundle {
    val core_tlul  = Flipped(new TLULHost2Device[NoUser, NoUser](tlParams))
    val ext_tlul   = new TLULHost2Device[NoUser, NoUser](tlParams)
    val invalidate = Input(Bool())
  })

  val validArray = RegInit(VecInit.fill(nLines)(false.B))
  val tagArray   = RegInit(VecInit.fill(nLines)(0.U(tagBits.W)))
  val dataMem    = Mem(nLines, UInt(p.fetchDataBits.W))

  // Because ICache does not need to preserve response order across misses (unlike
  // FetchReorderBuffer), it can index in-flight miss bookkeeping directly by
  // Fetcher's allocated txid (source in [0, maxOutstanding)).
  class MissEntry extends Bundle {
    val pending   = Bool()
    val fillValid = Bool()
    val idx       = UInt(indexBits.W)
    val tag       = UInt(tagBits.W)
  }
  val missTable = RegInit(VecInit.fill(maxOutstanding)(0.U.asTypeOf(new MissEntry)))

  val reqAddr      = io.core_tlul.a.bits.address
  val reqIdx       = reqAddr(offsetBits + indexBits - 1, offsetBits)
  val reqTag       = reqAddr(p.fetchAddrBits - 1, offsetBits + indexBits)
  val reqSourceIdx = if (txidBits > 0) io.core_tlul.a.bits.source(txidBits - 1, 0) else 0.U

  val isHit = !io.invalidate && validArray(reqIdx) && (tagArray(reqIdx) === reqTag)

  val hitPending   = RegInit(false.B)
  val extRespValid = io.ext_tlul.d.valid

  // Prioritize returning external misses on Channel D to relieve external bus
  // backpressure. core_tlul.d is assumed never to backpressure (Fetcher ties
  // d.ready := true.B), so every valid beat fires immediately and stays irrevocable.
  assert(
    !io.core_tlul.d.valid || io.core_tlul.d.ready,
    "ICache does not support Channel D backpressure"
  )

  // A new hit can be accepted whenever the 1-entry hit buffer is empty or
  // drains this cycle (!extRespValid). Only block when an undelivered hit
  // is held by a returning external miss on Channel D.
  // Note: dataMem is currently a 1R1W Mem (simultaneous hit read + fill write
  // is valid); if migrated to a 1RW SRAM macro, also gate on !fillFire.
  val canAcceptHit = !(hitPending && extRespValid)

  // Fetcher's IndexAllocatorShifting (flow = true) can reissue a freed txid on
  // the same cycle extDFire retires it. Gating on registered !pending holds
  // same-txid reuse by 1 cycle locally instead of creating a combinational
  // ext_tlul.d -> ext_tlul.a path.
  val canIssueMiss = !missTable(reqSourceIdx).pending

  val hitFire   = io.core_tlul.a.valid && isHit && canAcceptHit
  val sramRdata = RegEnable(dataMem(reqIdx), 0.U(p.fetchDataBits.W), hitFire)
  val hitSource = RegEnable(io.core_tlul.a.bits.source, 0.U(tlParams.o.W), hitFire)
  val hitSize   = RegEnable(io.core_tlul.a.bits.size, 0.U(tlParams.z.W), hitFire)

  hitPending := hitFire || (hitPending && extRespValid)

  io.ext_tlul.a.valid := io.core_tlul.a.valid && !isHit && canIssueMiss
  io.ext_tlul.a.bits  := io.core_tlul.a.bits

  io.core_tlul.a.ready := Mux(isHit, canAcceptHit, canIssueMiss && io.ext_tlul.a.ready)

  val hitResp = MakeWireBundle[TileLink_D_ChannelBase[NoUser]](
    chiselTypeOf(io.core_tlul.d.bits),
    _        -> 0.U.asTypeOf(io.core_tlul.d.bits),
    _.opcode -> TLULOpcodesD.AccessAckData.asUInt,
    _.size   -> hitSize,
    _.source -> hitSource,
    _.data   -> sramRdata
  )

  io.core_tlul.d.valid := extRespValid || hitPending
  io.core_tlul.d.bits  := Mux(extRespValid, io.ext_tlul.d.bits, hitResp)
  io.ext_tlul.d.ready  := true.B

  val extAFire      = io.ext_tlul.a.fire
  val extDFire      = io.ext_tlul.d.fire
  val respSourceIdx = if (txidBits > 0) io.ext_tlul.d.bits.source(txidBits - 1, 0) else 0.U
  val respEntry     = missTable(respSourceIdx)

  assert(
    !extAFire || io.core_tlul.a.bits.source < maxOutstanding.U,
    "ICache miss source ID exceeds fetchMaxConcurrentTx"
  )
  assert(
    !extDFire || (io.ext_tlul.d.bits.source < maxOutstanding.U && respEntry.pending),
    "ICache received external response for inactive or out-of-range source ID"
  )

  // Each slot's fillValid mirrors validArray on io.invalidate, clearing every
  // in-flight (and same-cycle) external fetch so stale responses cannot refill
  // the cache when they return out of order.
  val allocOH  = MuxOR(extAFire, UIntToOH(reqSourceIdx, maxOutstanding))
  val retireOH = MuxOR(extDFire, UIntToOH(respSourceIdx, maxOutstanding))
  for (i <- 0 until maxOutstanding) {
    val doAlloc  = allocOH(i)
    val doRetire = retireOH(i)
    val entry    = missTable(i)
    entry.pending   := doAlloc || (entry.pending && !doRetire)
    entry.fillValid := (doAlloc || (entry.fillValid && !doRetire)) && !io.invalidate
    entry.idx       := Mux(doAlloc, reqIdx, entry.idx)
    entry.tag       := Mux(doAlloc, reqTag, entry.tag)
  }

  val fillIdx  = respEntry.idx
  val fillTag  = respEntry.tag
  val fillFire = extDFire && respEntry.fillValid && !io.invalidate && !io.ext_tlul.d.bits.error
  val fillOH   = MuxOR(fillFire, UIntToOH(fillIdx, nLines))

  validArray := VecInit.tabulate(nLines)(i => !io.invalidate && (validArray(i) || fillOH(i)))
  tagArray   := VecInit.tabulate(nLines) { i =>
    Mux(fillOH(i), fillTag, tagArray(i))
  }
  when(fillFire) {
    dataMem.write(fillIdx, io.ext_tlul.d.bits.data)
  }
}
