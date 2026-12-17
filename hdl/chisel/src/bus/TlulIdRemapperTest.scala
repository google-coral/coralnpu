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

package bus

import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec

import scala.collection.mutable
import scala.util.Random

class TlulIdRemapperTest extends AnyFreeSpec with ChiselSim {

  private def pokeA(
    dut: TlulIdRemapper[NoUser, NoUser],
    valid: Boolean,
    source: Int = 0,
    addr: BigInt = 0x80000000L,
    opcode: Int = TLULOpcodesA.Get.litValue.toInt,
    size: Int = 5
  ): Unit = {
    dut.io.tl_a_in.valid.poke(valid.B)
    dut.io.tl_a_in.bits.opcode.poke(opcode.U)
    dut.io.tl_a_in.bits.param.poke(0.U)
    dut.io.tl_a_in.bits.size.poke(size.U)
    dut.io.tl_a_in.bits.source.poke(source.U)
    dut.io.tl_a_in.bits.address.poke(addr.U)
    dut.io.tl_a_in.bits.mask.poke(((BigInt(1) << (1 << size)) - 1).U)
    dut.io.tl_a_in.bits.data.poke(0.U)
  }

  private def pokeD(
    dut: TlulIdRemapper[NoUser, NoUser],
    valid: Boolean,
    source: Int = 0,
    data: BigInt = 0,
    size: Int = 5
  ): Unit = {
    dut.io.tl_d_in.valid.poke(valid.B)
    dut.io.tl_d_in.bits.opcode.poke(TLULOpcodesD.AccessAckData.asUInt)
    dut.io.tl_d_in.bits.param.poke(0.U)
    dut.io.tl_d_in.bits.size.poke(size.U)
    dut.io.tl_d_in.bits.source.poke(source.U)
    dut.io.tl_d_in.bits.sink.poke(0.U)
    dut.io.tl_d_in.bits.data.poke(data.U)
    dut.io.tl_d_in.bits.error.poke(false.B)
  }

  private def resetDut(dut: TlulIdRemapper[NoUser, NoUser]): Unit = {
    dut.reset.poke(true.B)
    pokeA(dut, valid = false)
    pokeD(dut, valid = false)
    dut.io.tl_a_out.ready.poke(false.B)
    dut.io.tl_d_out.ready.poke(false.B)
    dut.clock.step(2)
    dut.reset.poke(false.B)
    dut.clock.step()
  }

  "Same-cycle 0-latency a_fire and d_fire on same ID never leaks or aliases" in {
    val pIn  = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 6)
    val pOut = pIn.shrinkId(2) // 4-bit remapped ID (16 slots)

    simulate(new TlulIdRemapper(pIn, pOut, () => new NoUser, () => new NoUser)) { dut =>
      resetDut(dut)

      // 1. Prime slot 5 with source 0x15 so saved_source_id_map(5) holds a stale upper-bit tag.
      pokeA(dut, valid = true, source = 0x15, addr = 0x80000000L)
      assert(dut.io.tl_a_in.ready.peek().litValue == 1)
      dut.clock.step()
      pokeA(dut, valid = false)

      dut.io.tl_a_out.ready.poke(true.B)
      assert(dut.io.tl_a_out.valid.peek().litValue == 1)
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x5)
      dut.clock.step()
      dut.io.tl_a_out.ready.poke(false.B)

      pokeD(dut, valid = true, source = 0x5, data = 0x1111L)
      assert(dut.io.tl_d_in.ready.peek().litValue == 1)
      dut.clock.step()
      pokeD(dut, valid = false)

      dut.io.tl_d_out.ready.poke(true.B)
      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_out.bits.source.peek().litValue == 0x15)
      assert(dut.io.tl_d_out.bits.data.peek().litValue == 0x1111L)
      dut.clock.step()

      // 2. Send source 0x25 (same truncated ID 0x5, different upper bits) and fire a 0-cycle
      //    combinational D response on the exact cycle tl_a_out fires.
      pokeA(dut, valid = true, source = 0x25, addr = 0x80000020L)
      dut.clock.step()
      pokeA(dut, valid = false)

      dut.io.tl_a_out.ready.poke(true.B)
      assert(dut.io.tl_a_out.valid.peek().litValue == 1)
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x5)
      pokeD(dut, valid = true, source = 0x5, data = 0xcafeL)
      assert(dut.io.tl_d_in.ready.peek().litValue == 1)
      dut.clock.step()
      dut.io.tl_a_out.ready.poke(false.B)
      pokeD(dut, valid = false)

      // The bypassed D response must restore 0x25 (never stale 0x15).
      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(
        dut.io.tl_d_out.bits.source.peek().litValue == 0x25,
        s"0-cycle response aliased source ID: got 0x${dut.io.tl_d_out.bits.source.peek().litValue.toString(16)}"
      )
      assert(dut.io.tl_d_out.bits.data.peek().litValue == 0xcafeL)
      dut.clock.step()

      // 3. Re-issue immediately on slot 5 with source 0x35.
      //    If outstanding_reg(5) leaked on the 0-cycle response, tl_a_out.valid would stay 0.
      pokeA(dut, valid = true, source = 0x35, addr = 0x80000040L)
      dut.clock.step()
      pokeA(dut, valid = false)

      assert(
        dut.io.tl_a_out.valid.peek().litValue == 1,
        "Slot 5 leaked after same-cycle 0-latency a_fire && d_fire"
      )
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x5)
      dut.io.tl_a_out.ready.poke(true.B)
      dut.clock.step()
      dut.io.tl_a_out.ready.poke(false.B)

      pokeD(dut, valid = true, source = 0x5, data = 0xbeefL)
      dut.clock.step()
      pokeD(dut, valid = false)

      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_out.bits.source.peek().litValue == 0x35)
      assert(dut.io.tl_d_out.bits.data.peek().litValue == 0xbeefL)
      dut.clock.step()
    }
  }

  "Same-cycle a_fire and d_fire on different IDs and same-slot stall work cleanly" in {
    val pIn  = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 6)
    val pOut = pIn.shrinkId(2)

    simulate(new TlulIdRemapper(pIn, pOut, () => new NoUser, () => new NoUser)) { dut =>
      resetDut(dut)
      dut.io.tl_d_out.ready.poke(true.B)

      // Issue 0x12 (slot 2) and keep in flight.
      pokeA(dut, valid = true, source = 0x12)
      dut.clock.step()
      pokeA(dut, valid = true, source = 0x27) // enqueue 0x27 (slot 7) into tl_a_q
      dut.io.tl_a_out.ready.poke(true.B)
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x2)
      dut.clock.step()
      pokeA(dut, valid = false)

      // On this cycle, 0x27 (slot 7) fires on tl_a_out while 0x12 (slot 2) retires on tl_d_in.
      assert(dut.io.tl_a_out.valid.peek().litValue == 1)
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x7)
      pokeD(dut, valid = true, source = 0x2, data = 0x1212L)
      dut.clock.step()
      pokeD(dut, valid = false)
      dut.io.tl_a_out.ready.poke(false.B)

      // Verify 0x12 returned on tl_d_out.
      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_out.bits.source.peek().litValue == 0x12)

      // Slot 7 must still be busy: colliding source 0x37 (slot 7) must stall.
      pokeA(dut, valid = true, source = 0x37)
      dut.clock.step()
      pokeA(dut, valid = false)
      assert(dut.io.tl_a_out.valid.peek().litValue == 0, "Colliding slot 7 failed to stall")

      // Retire slot 7 (0x27); next cycle 0x37 must issue cleanly.
      pokeD(dut, valid = true, source = 0x7, data = 0x2727L)
      dut.clock.step()
      pokeD(dut, valid = false)

      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_out.bits.source.peek().litValue == 0x27)
      assert(dut.io.tl_a_out.valid.peek().litValue == 1)
      assert(dut.io.tl_a_out.bits.source.peek().litValue == 0x7)
      dut.io.tl_a_out.ready.poke(true.B)
      dut.clock.step()
      dut.io.tl_a_out.ready.poke(false.B)

      pokeD(dut, valid = true, source = 0x7, data = 0x3737L)
      dut.clock.step()
      pokeD(dut, valid = false)

      assert(dut.io.tl_d_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_out.bits.source.peek().litValue == 0x37)
      dut.clock.step()
    }
  }

  "0-cycle response backpressured by full tl_d_out queue still tracks and restores ID" in {
    val pIn  = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 6)
    val pOut = pIn.shrinkId(2)

    simulate(new TlulIdRemapper(pIn, pOut, () => new NoUser, () => new NoUser)) { dut =>
      resetDut(dut)
      // Hold tl_d_out.ready = false so the 2-entry D queue fills up.
      dut.io.tl_d_out.ready.poke(false.B)

      // Push and retire 2 transactions (0x01, 0x02) into the D output queue.
      for (src <- Seq(0x01, 0x02)) {
        pokeA(dut, valid = true, source = src)
        dut.clock.step()
        pokeA(dut, valid = false)
        dut.io.tl_a_out.ready.poke(true.B)
        dut.clock.step()
        dut.io.tl_a_out.ready.poke(false.B)
        pokeD(dut, valid = true, source = src & 0xf, data = src)
        assert(dut.io.tl_d_in.ready.peek().litValue == 1)
        dut.clock.step()
        pokeD(dut, valid = false)
      }

      // Now D output queue is full (tl_d_in.ready == 0).
      assert(dut.io.tl_d_in.ready.peek().litValue == 0)

      // Issue 0x3a (slot 0xa) while slave presents a 0-cycle response that cannot fire yet.
      pokeA(dut, valid = true, source = 0x3a)
      dut.clock.step()
      pokeA(dut, valid = false)

      dut.io.tl_a_out.ready.poke(true.B)
      pokeD(dut, valid = true, source = 0xa, data = 0x3a3aL)
      assert(dut.io.tl_a_out.valid.peek().litValue == 1)
      assert(dut.io.tl_d_in.ready.peek().litValue == 0)
      dut.clock.step() // a_fire = 1, d_fire = 0 -> slot 0xa must become outstanding!
      dut.io.tl_a_out.ready.poke(false.B)

      // Drain the 2 earlier responses, then let 0xa's D response fire.
      dut.io.tl_d_out.ready.poke(true.B)
      val seen   = mutable.ArrayBuffer[(BigInt, BigInt)]()
      var dFired = false
      for (_ <- 0 until 8) {
        if (dut.io.tl_d_out.valid.peek().litValue == 1) {
          seen += ((
            dut.io.tl_d_out.bits.source.peek().litValue,
            dut.io.tl_d_out.bits.data.peek().litValue
          ))
        }
        val willFireD = !dFired && dut.io.tl_d_in.ready.peek().litValue == 1
        dut.clock.step()
        if (willFireD) {
          dFired = true
          pokeD(dut, valid = false)
        }
      }
      assert(
        seen == Seq(
          (BigInt(0x01), BigInt(0x01)),
          (BigInt(0x02), BigInt(0x02)),
          (BigInt(0x3a), BigInt(0x3a3aL))
        )
      )
    }
  }

  "Randomized 6b-to-3b remapping with OoO and 0-cycle responses preserves every source ID" in {
    val pIn  = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 6)
    val pOut = pIn.shrinkId(3) // 3-bit remapped ID (8 slots, matching 5-host ExtArbiter)

    simulate(new TlulIdRemapper(pIn, pOut, () => new NoUser, () => new NoUser)) { dut =>
      resetDut(dut)
      val rng = new Random(20260417)

      val expectedByOutId = mutable.HashMap[Int, (Int, BigInt)]()
      val inFlightOutIds  = mutable.ArrayBuffer[Int]()
      var completed       = 0

      // Tag data uniquely with (origSource << 16) | seq so we can verify every restored source ID.
      val inflightOrig = mutable.HashSet[Int]()
      val pendingA     = mutable.Queue[(Int, BigInt)]()
      for (i <- 0 until 80) {
        pendingA.enqueue((i & 0x3f, (BigInt(i & 0x3f) << 16) | BigInt(i)))
      }
      val aQueueModel = mutable.Queue[(Int, BigInt)]()

      var cycles = 0
      while (completed < 80 && cycles < 2000) {
        cycles += 1

        // Drive tl_a_in if we have a pending item whose original source ID isn't currently active
        // (respecting TL-UL invariant: unique source ID among in-flight upstream requests).
        val canOfferA = pendingA.nonEmpty && !inflightOrig.contains(pendingA.head._1)
        if (canOfferA) {
          val (src, _) = pendingA.head
          pokeA(dut, valid = true, source = src)
        } else {
          pokeA(dut, valid = false)
        }

        // Random downstream A ready and upstream D ready
        val aOutReady = rng.nextDouble() < 0.75
        val dOutReady = rng.nextDouble() < 0.75
        dut.io.tl_a_out.ready.poke(aOutReady.B)
        dut.io.tl_d_out.ready.poke(dOutReady.B)

        val aOutValid = dut.io.tl_a_out.valid.peek().litValue == 1
        val aOutSrc   = dut.io.tl_a_out.bits.source.peek().litValue.toInt

        // Decide whether to respond with a 0-cycle response to a_out or respond to an in-flight ID.
        var offeredZeroCycle             = false
        var offeredInflight: Option[Int] = None
        if (aOutValid && aOutReady && rng.nextDouble() < 0.35) {
          // 0-cycle combinational response for the transaction firing right now!
          val (origSrc, tagData) = aQueueModel.head
          assert((origSrc & 0x7) == aOutSrc)
          pokeD(dut, valid = true, source = aOutSrc, data = tagData)
          offeredZeroCycle = true
        } else if (inFlightOutIds.nonEmpty && rng.nextDouble() < 0.65) {
          val idx    = rng.nextInt(inFlightOutIds.length)
          val outId  = inFlightOutIds(idx)
          val (_, d) = expectedByOutId(outId)
          pokeD(dut, valid = true, source = outId, data = d)
          offeredInflight = Some(outId)
        } else {
          pokeD(dut, valid = false)
        }

        val aInFired  = canOfferA && dut.io.tl_a_in.ready.peek().litValue == 1
        val aOutFired = aOutValid && aOutReady
        val dInFired  = (offeredZeroCycle || offeredInflight.isDefined) &&
          dut.io.tl_d_in.ready.peek().litValue == 1
        val dOutFired = dOutReady && dut.io.tl_d_out.valid.peek().litValue == 1
        val dOutSrc   = dut.io.tl_d_out.bits.source.peek().litValue.toInt
        val dOutData  = dut.io.tl_d_out.bits.data.peek().litValue

        dut.clock.step()

        if (aInFired) {
          val item = pendingA.dequeue()
          inflightOrig += item._1
          aQueueModel.enqueue(item)
        }
        if (aOutFired) {
          val (origSrc, tagData) = aQueueModel.dequeue()
          if (!(offeredZeroCycle && dInFired)) {
            assert(!expectedByOutId.contains(aOutSrc), s"Duplicate active outId $aOutSrc")
            expectedByOutId(aOutSrc) = (origSrc, tagData)
            inFlightOutIds += aOutSrc
          }
        }
        if (dInFired && offeredInflight.isDefined) {
          val outId = offeredInflight.get
          expectedByOutId.remove(outId)
          inFlightOutIds -= outId
        }
        if (dOutFired) {
          val expectedSrc = (dOutData >> 16).toInt
          assert(
            dOutSrc == expectedSrc,
            s"Source ID mismatch: got 0x${dOutSrc.toHexString}, expected 0x${expectedSrc.toHexString}"
          )
          inflightOrig -= dOutSrc
          completed += 1
        }
      }

      assert(
        completed == 80,
        s"Only completed $completed/80 transactions in $cycles cycles (slot leak?)"
      )
      assert(inFlightOutIds.isEmpty, s"Remaining in-flight IDs: $inFlightOutIds")
    }
  }
}
