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
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec

class ICacheSpec extends AnyFreeSpec with ChiselSim {
  def makeParams(
    icacheSizeKBytes: Int = Parameters.icacheSizeKBytesDefault,
    enableAxiInstructionFetch: Boolean = true,
    enableItcm: Boolean = false,
    fetchMaxConcurrentTx: Int = 2
  ): Parameters = {
    val p = new Parameters
    p.fetchDataBits = 128
    p.lsuDataBits = 128
    p.enableItcm = enableItcm
    p.enableICache = true
    p.icacheSizeKBytes = icacheSizeKBytes
    p.fetchMaxConcurrentTx = fetchMaxConcurrentTx
    p.enableAxiInstructionFetch = enableAxiInstructionFetch
    p
  }

  def initPorts(dut: ICache): Unit = {
    dut.reset.poke(true.B)
    dut.io.core_tlul.a.valid.poke(false.B)
    dut.io.core_tlul.a.bits.opcode.poke(TLULOpcodesA.Get.asUInt)
    dut.io.core_tlul.a.bits.param.poke(0.U)
    dut.io.core_tlul.a.bits.size.poke(4.U)
    dut.io.core_tlul.a.bits.source.poke(0.U)
    dut.io.core_tlul.a.bits.address.poke(0.U)
    dut.io.core_tlul.a.bits.mask.poke(0xffff.U)
    dut.io.core_tlul.a.bits.data.poke(0.U)
    dut.io.core_tlul.d.ready.poke(true.B)

    dut.io.ext_tlul.a.ready.poke(false.B)
    dut.io.ext_tlul.d.valid.poke(false.B)
    dut.io.ext_tlul.d.bits.opcode.poke(TLULOpcodesD.AccessAckData.asUInt)
    dut.io.ext_tlul.d.bits.param.poke(0.U)
    dut.io.ext_tlul.d.bits.size.poke(4.U)
    dut.io.ext_tlul.d.bits.source.poke(0.U)
    dut.io.ext_tlul.d.bits.sink.poke(0.U)
    dut.io.ext_tlul.d.bits.data.poke(0.U)
    dut.io.ext_tlul.d.bits.error.poke(false.B)

    dut.io.invalidate.poke(false.B)
    dut.clock.step()
    dut.reset.poke(false.B)
  }

  def demandFill(dut: ICache, addr: Long, source: Int, data: BigInt, latency: Int = 2): Unit = {
    dut.io.core_tlul.a.valid.poke(true.B)
    dut.io.core_tlul.a.bits.address.poke(addr.U)
    dut.io.core_tlul.a.bits.source.poke(source.U)
    dut.io.ext_tlul.a.valid.expect(true.B)
    dut.io.ext_tlul.a.bits.address.expect((addr & ~0xfL).U)
    dut.io.core_tlul.a.ready.expect(false.B)

    dut.io.ext_tlul.a.ready.poke(true.B)
    dut.io.core_tlul.a.ready.expect(true.B)
    dut.clock.step()

    dut.io.core_tlul.a.valid.poke(false.B)
    dut.io.ext_tlul.a.ready.poke(false.B)

    for (_ <- 1 until latency) {
      dut.io.core_tlul.d.valid.expect(false.B)
      dut.clock.step()
    }

    dut.io.ext_tlul.d.valid.poke(true.B)
    dut.io.ext_tlul.d.bits.source.poke(source.U)
    dut.io.ext_tlul.d.bits.data.poke(data.U)
    dut.io.ext_tlul.d.bits.error.poke(false.B)

    dut.io.core_tlul.d.valid.expect(true.B)
    dut.io.core_tlul.d.bits.source.expect(source.U)
    dut.io.core_tlul.d.bits.data.expect(data.U)
    dut.clock.step()

    dut.io.ext_tlul.d.valid.poke(false.B)
    dut.io.ext_tlul.d.bits.data.poke(0.U)
  }

  "ICache (Direct-Mapped Tag-Based over TL-UL)" - {
    "Operations (2 KB default)" in {
      val p = makeParams()
      simulate(new ICache(p)) { dut =>
        // Cold miss demand-fills from external TL-UL bus and hits in 1 cycle preserving source ID
        {
          initPorts(dut)

          val addr0 = 0x20000140L
          val data0 = BigInt("112233445566778899aabbccddeeff00", 16)

          // 1. Cold miss with multi-cycle external latency
          demandFill(dut, addr0, source = 1, data = data0, latency = 3)

          // 2. Subsequent fetch hits in 1 cycle with source ID preserved and no external request
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.core_tlul.a.bits.source.poke(2.U)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(2.U)
          dut.io.core_tlul.d.bits.data.expect(data0.U)
          dut.io.core_tlul.d.bits.error.expect(false.B)
          dut.clock.step()

          dut.io.core_tlul.d.valid.expect(false.B)
        }

        // Direct-mapped conflict misses and tag updates
        {
          initPorts(dut)

          // Two addresses 2 KB apart map to the same index (index = 4), different tags
          val addrA = 0x20000040L
          val addrB = 0x20000840L
          val dataA = BigInt("aaaa0000aaaa0000aaaa0000aaaa0000", 16)
          val dataB = BigInt("bbbb1111bbbb1111bbbb1111bbbb1111", 16)

          // 1. Fill addrA
          demandFill(dut, addrA, source = 0, data = dataA)

          // 2. Fetch addrB -> conflict miss, evicts addrA and fills dataB
          demandFill(dut, addrB, source = 1, data = dataB)

          // 3. Re-fetch addrB -> hits with dataB
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrB.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.data.expect(dataB.U)
          dut.clock.step()

          // 4. Re-fetch addrA -> misses because it was evicted by addrB
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrA.U)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.io.core_tlul.a.ready.expect(false.B)
        }

        // Flash-invalidates all valid bits on fence.i and suppresses in-flight fill allocation
        {
          initPorts(dut)

          val addr0 = 0x20000200L
          val data0 = BigInt("00010002000300040005000600070008", 16)

          // 1. Fill addr0
          demandFill(dut, addr0, source = 0, data = data0)

          // Verify addr0 hits
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()
          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.clock.step()

          // 2. Pulse invalidate (fence.i) -> clears validArray
          dut.io.invalidate.poke(true.B)
          dut.clock.step()
          dut.io.invalidate.poke(false.B)

          // Next fetch to addr0 must miss!
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.io.ext_tlul.a.ready.poke(true.B)
          dut.clock.step()
          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.ext_tlul.a.ready.poke(false.B)

          // 3. Pulse invalidate while miss is in flight before ext_tlul.d arrives
          dut.io.invalidate.poke(true.B)
          dut.clock.step()
          dut.io.invalidate.poke(false.B)

          // External response arrives -> still delivered on core_tlul.d, but NOT allocated
          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.data.poke(data0.U)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.clock.step()
          dut.io.ext_tlul.d.valid.poke(false.B)

          // Subsequent fetch must still miss because in-flight fill was invalidated
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.io.core_tlul.a.ready.expect(false.B)
        }

        // Pipelined misses returning out of order
        {
          initPorts(dut)

          val addr0 = 0x20000100L
          val addr1 = 0x20000140L
          val data0 = BigInt("01010101010101010101010101010101", 16)
          val data1 = BigInt("02020202020202020202020202020202", 16)

          // Issue miss 0 (source=0) and miss 1 (source=1) back-to-back before either returns
          dut.io.ext_tlul.a.ready.poke(true.B)
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          dut.io.core_tlul.a.bits.address.poke(addr1.U)
          dut.io.core_tlul.a.bits.source.poke(1.U)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.ext_tlul.a.ready.poke(false.B)

          // Return source=1 first, then source=0
          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.source.poke(1.U)
          dut.io.ext_tlul.d.bits.data.poke(data1.U)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(1.U)
          dut.io.core_tlul.d.bits.data.expect(data1.U)
          dut.clock.step()

          dut.io.ext_tlul.d.bits.source.poke(0.U)
          dut.io.ext_tlul.d.bits.data.poke(data0.U)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(0.U)
          dut.io.core_tlul.d.bits.data.expect(data0.U)
          dut.clock.step()
          dut.io.ext_tlul.d.valid.poke(false.B)

          // Both addresses now hit with the right data
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addr0.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          dut.io.core_tlul.a.bits.address.poke(addr1.U)
          dut.io.core_tlul.a.bits.source.poke(1.U)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(0.U)
          dut.io.core_tlul.d.bits.data.expect(data0.U)
          dut.clock.step()

          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(1.U)
          dut.io.core_tlul.d.bits.data.expect(data1.U)
          dut.clock.step()
        }

        // Hit-under-miss with external miss priority on Channel D
        {
          initPorts(dut)

          val addrHit  = 0x20000180L
          val addrMiss = 0x200001c0L
          val dataHit  = BigInt("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 16)
          val dataMiss = BigInt("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", 16)

          demandFill(dut, addrHit, source = 0, data = dataHit)

          // Issue miss (source=0)
          dut.io.ext_tlul.a.ready.poke(true.B)
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrMiss.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()
          dut.io.ext_tlul.a.ready.poke(false.B)

          // Hit under miss (source=1) is accepted while miss is in flight
          dut.io.core_tlul.a.bits.address.poke(addrHit.U)
          dut.io.core_tlul.a.bits.source.poke(1.U)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()
          dut.io.core_tlul.a.valid.poke(false.B)

          // Next cycle: hitPending=1 AND ext_tlul.d.valid=1; miss response wins immediately
          // and a simultaneous hit must wait because the 1-entry hit buffer cannot drain
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrHit.U)
          dut.io.core_tlul.a.bits.source.poke(2.U)
          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.source.poke(0.U)
          dut.io.ext_tlul.d.bits.data.poke(dataMiss.U)
          dut.io.ext_tlul.d.ready.expect(true.B)
          dut.io.core_tlul.a.ready.expect(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(0.U)
          dut.io.core_tlul.d.bits.data.expect(dataMiss.U)
          dut.clock.step()
          dut.io.ext_tlul.d.valid.poke(false.B)

          // Now hitPending=1 AND ext_tlul.d.valid=0: held hit drains and new hit can enter
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(1.U)
          dut.io.core_tlul.d.bits.data.expect(dataHit.U)
          dut.clock.step()

          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(2.U)
          dut.io.core_tlul.d.bits.data.expect(dataHit.U)
          dut.clock.step()
          dut.io.core_tlul.d.valid.expect(false.B)

          // When hitPending=0 AND ext_tlul.d.valid=1, a simultaneous hit IS accepted.
          // First issue another miss (addrMiss2, source=0) so respEntry.pending holds.
          val addrMiss2 = 0x20000200L
          dut.io.ext_tlul.a.ready.poke(true.B)
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrMiss2.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()
          dut.io.ext_tlul.a.ready.poke(false.B)

          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrHit.U)
          dut.io.core_tlul.a.bits.source.poke(3.U)
          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.source.poke(0.U)
          dut.io.ext_tlul.d.bits.data.poke(dataMiss.U)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(0.U)
          dut.io.core_tlul.d.bits.data.expect(dataMiss.U)
          dut.clock.step()
          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.ext_tlul.d.valid.poke(false.B)

          dut.io.core_tlul.d.valid.expect(true.B)
          dut.io.core_tlul.d.bits.source.expect(3.U)
          dut.io.core_tlul.d.bits.data.expect(dataHit.U)
          dut.clock.step()
          dut.io.core_tlul.d.valid.expect(false.B)
        }

        // Same-cycle txid reuse is backpressured by 1 cycle to avoid ext.d -> ext.a comb path
        {
          initPorts(dut)

          val addrA = 0x20000300L
          val addrB = 0x20000340L
          val dataA = BigInt("cafebabecafebabecafebabecafebabe", 16)
          val dataB = BigInt("deadbeefdeadbeefdeadbeefdeadbeef", 16)

          dut.io.ext_tlul.a.ready.poke(true.B)
          dut.io.core_tlul.a.valid.poke(true.B)
          dut.io.core_tlul.a.bits.address.poke(addrA.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.clock.step()

          // On the cycle source=0 retires on ext_tlul.d, reusing source=0 on core_tlul.a waits
          dut.io.core_tlul.a.bits.address.poke(addrB.U)
          dut.io.core_tlul.a.bits.source.poke(0.U)
          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.source.poke(0.U)
          dut.io.ext_tlul.d.bits.data.poke(dataA.U)
          dut.io.core_tlul.a.ready.expect(false.B)
          dut.io.ext_tlul.a.valid.expect(false.B)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.clock.step()
          dut.io.ext_tlul.d.valid.poke(false.B)

          // Next cycle: source=0 is free and addrB issues cleanly
          dut.io.core_tlul.a.ready.expect(true.B)
          dut.io.ext_tlul.a.valid.expect(true.B)
          dut.clock.step()
          dut.io.core_tlul.a.valid.poke(false.B)
          dut.io.ext_tlul.a.ready.poke(false.B)

          dut.io.ext_tlul.d.valid.poke(true.B)
          dut.io.ext_tlul.d.bits.source.poke(0.U)
          dut.io.ext_tlul.d.bits.data.poke(dataB.U)
          dut.io.core_tlul.d.valid.expect(true.B)
          dut.clock.step()
        }
      }
    }

    "Supports multi-miss invalidation with out-of-order returns" in {
      val p = makeParams(fetchMaxConcurrentTx = 4)
      simulate(new ICache(p)) { dut =>
        initPorts(dut)

        val addrA    = 0x20000100L
        val addrB    = 0x20000140L
        val oldDataA = BigInt("11111111111111111111111111111111", 16)
        val newDataA = BigInt("22222222222222222222222222222222", 16)
        val oldDataB = BigInt("33333333333333333333333333333333", 16)

        // Issue two misses before invalidation (source=0 -> addrA, source=1 -> addrB)
        dut.io.ext_tlul.a.ready.poke(true.B)
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrA.U)
        dut.io.core_tlul.a.bits.source.poke(0.U)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()

        dut.io.core_tlul.a.bits.address.poke(addrB.U)
        dut.io.core_tlul.a.bits.source.poke(1.U)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()
        dut.io.core_tlul.a.valid.poke(false.B)

        // Flash invalidate -> marks both source=0 and source=1 ineligible to fill
        dut.io.invalidate.poke(true.B)
        dut.clock.step()
        dut.io.invalidate.poke(false.B)

        // Issue fresh miss to addrA after invalidation (source=2)
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrA.U)
        dut.io.core_tlul.a.bits.source.poke(2.U)
        dut.io.ext_tlul.a.valid.expect(true.B)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()
        dut.io.core_tlul.a.valid.poke(false.B)
        dut.io.ext_tlul.a.ready.poke(false.B)

        // Post-invalidation source=2 returns first and fills addrA with newDataA
        dut.io.ext_tlul.d.valid.poke(true.B)
        dut.io.ext_tlul.d.bits.source.poke(2.U)
        dut.io.ext_tlul.d.bits.data.poke(newDataA.U)
        dut.clock.step()

        // Stale pre-invalidation misses (source=0, source=1) return after source=2:
        // must still pass through on core_tlul.d, but MUST NOT overwrite newDataA or fill addrB
        dut.io.ext_tlul.d.bits.source.poke(0.U)
        dut.io.ext_tlul.d.bits.data.poke(oldDataA.U)
        dut.io.core_tlul.d.valid.expect(true.B)
        dut.clock.step()

        dut.io.ext_tlul.d.bits.source.poke(1.U)
        dut.io.ext_tlul.d.bits.data.poke(oldDataB.U)
        dut.io.core_tlul.d.valid.expect(true.B)
        dut.clock.step()
        dut.io.ext_tlul.d.valid.poke(false.B)

        // addrA must hit with newDataA (not overwritten by oldDataA)
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrA.U)
        dut.io.core_tlul.a.bits.source.poke(3.U)
        dut.io.ext_tlul.a.valid.expect(false.B)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()

        dut.io.core_tlul.d.valid.expect(true.B)
        dut.io.core_tlul.d.bits.data.expect(newDataA.U)

        // addrB must still miss
        dut.io.core_tlul.a.bits.address.poke(addrB.U)
        dut.io.core_tlul.a.bits.source.poke(0.U)
        dut.io.ext_tlul.a.valid.expect(true.B)
        dut.io.core_tlul.a.ready.expect(false.B)
      }
    }

    "Supports configurable icacheSizeKBytes (4 KB)" in {
      val p = makeParams(icacheSizeKBytes = 4)
      simulate(new ICache(p)) { dut =>
        initPorts(dut)

        // 2 KB apart maps to distinct lines in a 4 KB cache (index 4 vs index 132)
        val addrA = 0x20000040L
        val addrB = 0x20000840L
        // 4 KB apart aliases to the same line as addrA (index 4)
        val addrC = 0x20001040L
        val dataA = BigInt("aaaa0000aaaa0000aaaa0000aaaa0000", 16)
        val dataB = BigInt("bbbb1111bbbb1111bbbb1111bbbb1111", 16)
        val dataC = BigInt("cccc2222cccc2222cccc2222cccc2222", 16)

        demandFill(dut, addrA, source = 0, data = dataA)
        demandFill(dut, addrB, source = 1, data = dataB)

        // Both addrA and addrB should hit without conflict
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrA.U)
        dut.io.core_tlul.a.bits.source.poke(2.U)
        dut.io.ext_tlul.a.valid.expect(false.B)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()

        dut.io.core_tlul.a.bits.address.poke(addrB.U)
        dut.io.core_tlul.a.bits.source.poke(3.U)
        dut.io.core_tlul.d.valid.expect(true.B)
        dut.io.core_tlul.d.bits.source.expect(2.U)
        dut.io.core_tlul.d.bits.data.expect(dataA.U)
        dut.io.ext_tlul.a.valid.expect(false.B)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()

        dut.io.core_tlul.a.valid.poke(false.B)
        dut.io.core_tlul.d.valid.expect(true.B)
        dut.io.core_tlul.d.bits.source.expect(3.U)
        dut.io.core_tlul.d.bits.data.expect(dataB.U)
        dut.clock.step()

        // Fill addrC (4 KB away from addrA) -> evicts addrA
        demandFill(dut, addrC, source = 0, data = dataC)

        // addrC hits
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrC.U)
        dut.io.core_tlul.a.bits.source.poke(1.U)
        dut.io.ext_tlul.a.valid.expect(false.B)
        dut.io.core_tlul.a.ready.expect(true.B)
        dut.clock.step()
        dut.io.core_tlul.a.valid.poke(false.B)
        dut.io.core_tlul.d.valid.expect(true.B)
        dut.io.core_tlul.d.bits.data.expect(dataC.U)
        dut.clock.step()

        // addrA misses because it was evicted by addrC
        dut.io.core_tlul.a.valid.poke(true.B)
        dut.io.core_tlul.a.bits.address.poke(addrA.U)
        dut.io.ext_tlul.a.valid.expect(true.B)
        dut.io.core_tlul.a.ready.expect(false.B)
      }
    }

    "Rejects invalid ICache configurations statically" in {
      val noAxiEx = intercept[IllegalArgumentException] {
        _root_.circt.stage.ChiselStage.emitCHIRRTL(
          new ICache(makeParams(enableAxiInstructionFetch = false))
        )
      }
      assert(noAxiEx.getMessage.contains("enableAxiInstructionFetch"))

      val withItcmEx = intercept[IllegalArgumentException] {
        _root_.circt.stage.ChiselStage.emitCHIRRTL(
          new ICache(makeParams(enableItcm = true))
        )
      }
      assert(withItcmEx.getMessage.contains("enableItcm"))

      assertThrows[IllegalArgumentException] {
        _root_.circt.stage.ChiselStage.emitCHIRRTL(new ICache(makeParams(icacheSizeKBytes = 0)))
      }

      assertThrows[IllegalArgumentException] {
        _root_.circt.stage.ChiselStage.emitCHIRRTL(new ICache(makeParams(icacheSizeKBytes = 3)))
      }

      assertThrows[IllegalArgumentException] {
        _root_.circt.stage.ChiselStage.emitCHIRRTL(new ICache(makeParams(fetchMaxConcurrentTx = 3)))
      }
    }
  }
}
