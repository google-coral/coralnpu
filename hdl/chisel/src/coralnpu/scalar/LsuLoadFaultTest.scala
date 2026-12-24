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

import bus.TLULOpcodesD
import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec
import scala.collection.mutable

class LsuLoadFaultSpec extends AnyFreeSpec with ChiselSim {
  private def initDut(dut: LsuV3, p: Parameters): Unit = {
    for (i <- 0 until p.instructionLanes) {
      dut.io.req(i).valid.poke(false.B)
      dut.io.req(i).bits.store.poke(false.B)
      dut.io.req(i).bits.addr.poke(0.U)
      dut.io.req(i).bits.op.poke(LsuOp.LW)
      dut.io.req(i).bits.pc.poke(0.U)
      dut.io.busPort.addr(i).poke(0.U)
      dut.io.busPort.data(i).poke(0.U)
      dut.io.busPort_flt.foreach { port =>
        port.addr(i).poke(0.U)
        port.data(i).poke(0.U)
      }
    }
    dut.io.tlul.a.ready.poke(true.B)
    dut.io.tlul.d.valid.poke(false.B)
    dut.io.tlul.d.bits.opcode.poke(TLULOpcodesD.AccessAckData.asUInt)
    dut.io.tlul.d.bits.param.poke(0.U)
    dut.io.tlul.d.bits.size.poke(2.U)
    dut.io.tlul.d.bits.source.poke(0.U)
    dut.io.tlul.d.bits.sink.poke(0.U)
    dut.io.tlul.d.bits.data.poke(0.U)
    dut.io.tlul.d.bits.error.poke(false.B)
    dut.io.flush.ready.poke(true.B)
    dut.io.pipelineFlush.poke(false.B)
  }

  private def flushAndResetSlot(dut: LsuV3): Unit = {
    dut.io.pipelineFlush.poke(true.B)
    dut.clock.step()
    dut.io.pipelineFlush.poke(false.B)
    var guard = 0
    while (dut.io.active.peek().litToBoolean && guard < 16) {
      dut.clock.step()
      guard += 1
    }
    dut.io.active.expect(false.B)
  }

  /** Runs one e32, m8 vector access and checks that it completes with the right trap or vl.
    *
    * Unit-stride loads are fault-only-first. Requests are answered in order, `latency` cycles after
    * they are accepted, and only transaction `faultIdx` returns an error.
    */
  private def runVectorFault(dut: LsuV3, op: LsuOp.Type, latency: Int, faultIdx: Int): Unit = {
    val store = op == LsuOp.VSTORE_STRIDED
    val req   = dut.io.req(0)
    req.bits.store.poke(store.B)
    req.bits.op.poke(op)
    req.bits.elemWidth.get.poke("b110".U)
    req.bits.nfields.get.poke(0.U)
    // umop for unit-stride, nonzero rs2 for strided
    req.bits.bit24To20.get.poke("b10000".U)
    req.bits.vm.get.poke(true.B)
    req.bits.vstartCleared.get.poke(true.B)
    dut.io.busPort.addr(0).poke(0xa0000000L.U)
    dut.io.busPort.data(0).poke(16.U)
    val rvvState = dut.io.rvvState.get
    rvvState.valid.poke(true.B)
    rvvState.bits.vl.poke(32.U)
    rvvState.bits.sew.poke("b010".U)
    rvvState.bits.lmul.poke(3.U)
    rvvState.bits.lmul_orig.poke(3.U)
    val storeData = dut.io.rvv2lsu.get(0)
    storeData.valid.poke(store.B)
    storeData.bits.vregfile.valid.poke(store.B)
    storeData.bits.mask.valid.poke(store.B)
    storeData.bits.mask.bits.poke(0xffff.U)
    dut.io.lsu2rvv.get(0).ready.poke(true.B)

    req.valid.poke(true.B)
    dut.clock.step()
    req.valid.poke(false.B)

    val responses = mutable.Queue[(Int, UInt, Boolean)]() // (cycle, source, error)
    var vl        = 32
    var requests  = 0
    var trapped   = false
    var cycle     = 0
    while (cycle < 300 && dut.io.active.peek().litToBoolean) {
      // A trap retires after the fault and flushes the LSU
      dut.io.pipelineFlush.poke(trapped.B)
      val response = responses.headOption.filter(_._1 <= cycle)
      dut.io.tlul.d.valid.poke(response.isDefined.B)
      response.foreach { case (_, source, error) =>
        responses.dequeue()
        dut.io.tlul.d.bits.source.poke(source)
        dut.io.tlul.d.bits.error.poke(error.B)
      }
      if (dut.io.tlul.a.valid.peek().litToBoolean) {
        val source = dut.io.tlul.a.bits.source.peek()
        responses.enqueue((cycle + latency, source, requests == faultIdx))
        requests += 1
      }
      trapped = trapped || dut.io.fault.valid.peek().litToBoolean
      if (dut.io.vlUpdate.get.valid.peek().litToBoolean) {
        vl = dut.io.vlUpdate.get.bits.peek().litValue.toInt
      }
      dut.clock.step()
      cycle += 1
    }
    dut.io.tlul.d.valid.poke(false.B)
    dut.io.pipelineFlush.poke(false.B)

    val clue     = s"op=$op latency=$latency faultIdx=$faultIdx"
    val trimsVl  = op == LsuOp.VLOAD_UNIT && faultIdx > 0
    val expected = if (trimsVl) 4 * faultIdx else 32
    assert(!dut.io.active.peek().litToBoolean, s"LSU never went idle, $clue")
    assert(trapped == !trimsVl, clue)
    assert(vl == expected, clue)
  }

  "LsuV3 completes vector accesses whose bus error arrives before all requests are sent" in {
    val p = new Parameters()
    p.enableRvv = true
    p.lsuDataBits = 128

    simulate(new LsuV3(p)) { dut =>
      initDut(dut, p)
      dut.clock.step()

      // Unit-stride has 8 transactions, strided has 32. Latency 12 uses up all transaction IDs
      for {
        op       <- Seq(LsuOp.VLOAD_UNIT, LsuOp.VLOAD_STRIDED, LsuOp.VSTORE_STRIDED)
        latency  <- Seq(1, 2, 4, 12)
        faultIdx <- Seq(0, 1, 3, 7)
      } runVectorFault(dut, op, latency, faultIdx)
    }
  }

  "LsuV3 reports finished stores, except those that a trap has flushed" in {
    val p = new Parameters()

    simulate(new LsuV3(p)) { dut =>
      initDut(dut, p)
      dut.clock.step()

      for (flushed <- Seq(false, true)) {
        dut.io.req(0).valid.poke(true.B)
        dut.io.req(0).bits.store.poke(true.B)
        dut.io.req(0).bits.op.poke(LsuOp.SW)
        dut.io.req(0).bits.pc.poke(0x100.U)
        dut.io.busPort.addr(0).poke(0xa0000000L.U)
        dut.clock.step()
        dut.io.req(0).valid.poke(false.B)
        while (!dut.io.tlul.a.valid.peek().litToBoolean) dut.clock.step()
        val source = dut.io.tlul.a.bits.source.peek()
        dut.clock.step()

        // The store is on the bus already, so it finishes also after the flush
        dut.io.pipelineFlush.poke(flushed.B)
        dut.clock.step()
        dut.io.pipelineFlush.poke(false.B)

        dut.io.tlul.d.valid.poke(true.B)
        dut.io.tlul.d.bits.source.poke(source)
        var completed = false
        while (dut.io.active.peek().litToBoolean) {
          completed = completed || dut.io.storeComplete.valid.peek().litToBoolean
          dut.clock.step()
          dut.io.tlul.d.valid.poke(false.B)
        }
        assert(completed == !flushed, s"flushed=$flushed")
      }
    }
  }

  "LsuV3 marks scalar and float writebacks faulted after a TL-UL bus error" in {
    val p = new Parameters()
    p.enableFloat = true

    simulate(new LsuV3(p)) { dut =>
      initDut(dut, p)
      dut.clock.step()

      // 1. Clean scalar LW leaves io.faulted deasserted during writeback.
      dut.io.req(0).valid.poke(true.B)
      dut.io.req(0).bits.store.poke(false.B)
      dut.io.req(0).bits.addr.poke(8.U)
      dut.io.req(0).bits.op.poke(LsuOp.LW)
      dut.io.req(0).bits.pc.poke(0x100.U)
      dut.io.busPort.addr(0).poke(0x10000.U)
      dut.clock.step()
      dut.io.req(0).valid.poke(false.B)

      while (!dut.io.tlul.a.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      val cleanSrc = dut.io.tlul.a.bits.source.peek().litValue
      dut.clock.step()

      dut.io.tlul.d.valid.poke(true.B)
      dut.io.tlul.d.bits.source.poke(cleanSrc.U)
      dut.io.tlul.d.bits.data.poke(0x12345678L.U)
      dut.io.tlul.d.bits.error.poke(false.B)
      dut.clock.step()
      dut.io.tlul.d.valid.poke(false.B)

      while (!dut.io.rd.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      dut.io.faulted.expect(false.B)
      dut.io.rd.bits.addr.expect(8.U)
      dut.io.rd.bits.data.expect(0x12345678L.U)
      dut.clock.step()

      // 2. Aligned scalar LW with bus error asserts io.faulted when io.rd.valid fires.
      dut.io.req(0).valid.poke(true.B)
      dut.io.req(0).bits.addr.poke(8.U)
      dut.io.req(0).bits.op.poke(LsuOp.LW)
      dut.io.req(0).bits.pc.poke(0x104.U)
      dut.io.busPort.addr(0).poke(0xa0000000L.U)
      dut.clock.step()
      dut.io.req(0).valid.poke(false.B)

      while (!dut.io.tlul.a.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      val scalarFaultSrc = dut.io.tlul.a.bits.source.peek().litValue
      dut.clock.step()

      dut.io.tlul.d.valid.poke(true.B)
      dut.io.tlul.d.bits.source.poke(scalarFaultSrc.U)
      dut.io.tlul.d.bits.data.poke(0xdeadbeefL.U)
      dut.io.tlul.d.bits.error.poke(true.B)
      dut.io.fault.valid.expect(true.B)
      dut.io.faulted.expect(true.B)
      dut.clock.step()
      dut.io.tlul.d.valid.poke(false.B)
      dut.io.tlul.d.bits.error.poke(false.B)

      while (!dut.io.rd.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      dut.io.faulted.expect(true.B)
      dut.clock.step()
      flushAndResetSlot(dut)

      // 3. Cross-line scalar LW (offset 14) with bus error keeps io.faulted high on writeback.
      dut.io.req(0).valid.poke(true.B)
      dut.io.req(0).bits.addr.poke(9.U)
      dut.io.req(0).bits.op.poke(LsuOp.LW)
      dut.io.req(0).bits.pc.poke(0x108.U)
      dut.io.busPort.addr(0).poke(0xa000000eL.U)
      dut.clock.step()
      dut.io.req(0).valid.poke(false.B)

      while (!dut.io.tlul.a.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      val crossSrc = dut.io.tlul.a.bits.source.peek().litValue
      dut.clock.step()

      dut.io.tlul.d.valid.poke(true.B)
      dut.io.tlul.d.bits.source.poke(crossSrc.U)
      dut.io.tlul.d.bits.error.poke(true.B)
      dut.io.fault.valid.expect(true.B)
      dut.clock.step()
      dut.io.tlul.d.valid.poke(false.B)
      dut.io.tlul.d.bits.error.poke(false.B)

      while (!dut.io.rd.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      dut.io.faulted.expect(true.B)
      dut.clock.step()
      flushAndResetSlot(dut)

      // 4. Floating-point load (FLW) with bus error asserts io.faulted when io.rd_flt.valid fires.
      dut.io.req(0).valid.poke(true.B)
      dut.io.req(0).bits.addr.poke(3.U)
      dut.io.req(0).bits.op.poke(LsuOp.FLOAT)
      dut.io.req(0).bits.pc.poke(0x10c.U)
      dut.io.busPort.addr(0).poke(0xa0000000L.U)
      dut.clock.step()
      dut.io.req(0).valid.poke(false.B)

      while (!dut.io.tlul.a.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      val floatSrc = dut.io.tlul.a.bits.source.peek().litValue
      dut.clock.step()

      dut.io.tlul.d.valid.poke(true.B)
      dut.io.tlul.d.bits.source.poke(floatSrc.U)
      dut.io.tlul.d.bits.data.poke(0x3f800000L.U)
      dut.io.tlul.d.bits.error.poke(true.B)
      dut.io.fault.valid.expect(true.B)
      dut.clock.step()
      dut.io.tlul.d.valid.poke(false.B)
      dut.io.tlul.d.bits.error.poke(false.B)

      while (!dut.io.rd_flt.get.valid.peek().litToBoolean) {
        dut.clock.step()
      }
      dut.io.faulted.expect(true.B)
      dut.clock.step()
      flushAndResetSlot(dut)
    }
  }
}
