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

import bus.{TLULOpcodesA, TLULOpcodesD}
import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec
import scala.annotation.nowarn

class LsuSpec extends AnyFreeSpec with ChiselSim {
  private def initInputs(dut: LsuV3): Unit = {
    for (i <- 0 until dut.io.req.length) {
      dut.io.req(i).valid.poke(false.B)
      dut.io.req(i).bits.store.poke(false.B)
      dut.io.req(i).bits.addr.poke(0.U)
      dut.io.req(i).bits.op.poke(LsuOp.LW)
      dut.io.req(i).bits.pc.poke(0.U)
      dut.io.busPort.addr(i).poke(0.U)
      dut.io.busPort.data(i).poke(0.U)
    }
    dut.io.tlul.a.ready.poke(true.B)
    dut.io.tlul.d.valid.poke(false.B)
    dut.io.tlul.d.bits.opcode.poke(TLULOpcodesD.AccessAckData.asUInt)
    dut.io.tlul.d.bits.param.poke(0.U)
    dut.io.tlul.d.bits.size.poke(0.U)
    dut.io.tlul.d.bits.source.poke(0.U)
    dut.io.tlul.d.bits.sink.poke(0.U)
    dut.io.tlul.d.bits.data.poke(0.U)
    dut.io.tlul.d.bits.error.poke(false.B)
    dut.io.flush.ready.poke(true.B)
    dut.io.pipelineFlush.poke(false.B)
  }

  private def runScalarLoad(
    dut: LsuV3,
    addr: BigInt,
    rd: Int,
    memWords: Map[BigInt, BigInt],
    rowBytes: Int
  ): BigInt = {
    dut.io.req(0).valid.poke(true.B)
    dut.io.req(0).bits.store.poke(false.B)
    dut.io.req(0).bits.addr.poke(rd.U)
    dut.io.req(0).bits.op.poke(LsuOp.LW)
    dut.io.req(0).bits.pc.poke(0x100.U)
    dut.io.busPort.addr(0).poke(addr.U)
    dut.clock.step()
    dut.io.req(0).valid.poke(false.B)

    var pendingResp: Option[(BigInt, BigInt, BigInt)] = None // (source, size, data)
    var result: Option[BigInt]                        = None
    var cycles                                        = 0

    while (result.isEmpty && cycles < 32) {
      pendingResp match {
        case Some((src, sz, data)) =>
          dut.io.tlul.d.valid.poke(true.B)
          dut.io.tlul.d.bits.opcode.poke(TLULOpcodesD.AccessAckData.asUInt)
          dut.io.tlul.d.bits.source.poke(src.U)
          dut.io.tlul.d.bits.size.poke(sz.U)
          dut.io.tlul.d.bits.data.poke(data.U)
          dut.io.tlul.d.bits.error.poke(false.B)
        case None =>
          dut.io.tlul.d.valid.poke(false.B)
      }

      if (dut.io.rd.valid.peek().litToBoolean) {
        assert(dut.io.rd.bits.addr.peek().litValue == rd)
        result = Some(dut.io.rd.bits.data.peek().litValue)
      }

      val nextResp = if (dut.io.tlul.a.valid.peek().litToBoolean) {
        assert(dut.io.tlul.a.bits.opcode.peek().litValue == TLULOpcodesA.Get.asUInt.litValue)
        val reqAddr = dut.io.tlul.a.bits.address.peek().litValue
        val rowBase = (reqAddr / rowBytes) * rowBytes
        val src     = dut.io.tlul.a.bits.source.peek().litValue
        val sz      = dut.io.tlul.a.bits.size.peek().litValue
        Some((src, sz, memWords.getOrElse(rowBase, BigInt(0))))
      } else {
        None
      }

      dut.clock.step()
      pendingResp = nextResp
      cycles += 1
    }
    dut.io.tlul.d.valid.poke(false.B)
    assert(result.isDefined, s"Timed out waiting for LW writeback from 0x${addr.toString(16)}")
    result.get
  }

  "LsuV3" - {
    "handles aligned and cross-row unaligned loads on a 32-bit bus" in {
      val p = new Parameters()
      p.lsuDataBits = 32
      simulate(new LsuV3(p)) { dut =>
        dut.reset.poke(true.B)
        initInputs(dut)
        dut.clock.step()
        dut.reset.poke(false.B)

        val mem = Map(
          BigInt(0x1000) -> BigInt("11223344", 16),
          BigInt(0x1004) -> BigInt("55667788", 16)
        )
        // Aligned 4-byte LW at offset 0.
        assert(runScalarLoad(dut, 0x1000, rd = 5, mem, rowBytes = 4) == BigInt("11223344", 16))
        // Cross-row unaligned 4-byte LW at offset 2 (bytes [3:2] of 0x1000 and [1:0] of 0x1004).
        assert(runScalarLoad(dut, 0x1002, rd = 6, mem, rowBytes = 4) == BigInt("77881122", 16))
      }
    }

    "handles aligned and cross-row unaligned loads with lsuSlotTxidEntries = 1" in {
      val p = (new {
        override val lsuSlotTxidEntries: Int = 1
      } with Parameters()): @nowarn("cat=deprecation")
      p.lsuDataBits = 32
      simulate(new LsuV3(p)) { dut =>
        dut.reset.poke(true.B)
        initInputs(dut)
        dut.clock.step()
        dut.reset.poke(false.B)

        val mem = Map(
          BigInt(0x2000) -> BigInt("aabbccdd", 16),
          BigInt(0x2004) -> BigInt("12345678", 16)
        )
        // Aligned 4-byte LW with a single txid.
        assert(runScalarLoad(dut, 0x2000, rd = 7, mem, rowBytes = 4) == BigInt("aabbccdd", 16))
        // Cross-row unaligned 4-byte LW serialized across two txns using the single txid.
        assert(runScalarLoad(dut, 0x2002, rd = 8, mem, rowBytes = 4) == BigInt("5678aabb", 16))
      }
    }

    "elaborates cleanly with xlen = 64 and lsuDataBits = 64" in {
      val p = new Parameters()
      p.xlen = 64
      p.lsuDataBits = 64
      val chirrtl = _root_.circt.stage.ChiselStage.emitCHIRRTL(new LsuV3(p))
      assert(chirrtl.nonEmpty)
    }
  }
}
