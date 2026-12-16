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

class TLUL2AxiTest extends AnyFreeSpec with ChiselSim {

  private def driveGet(
    dut: TLUL2Axi[OpenTitanTileLink_A_User, OpenTitanTileLink_D_User],
    addr: BigInt,
    source: Int,
    size: Int
  ): Unit = {
    dut.io.tl_a.valid.poke(true.B)
    dut.io.tl_a.bits.opcode.poke(TLULOpcodesA.Get.asUInt)
    dut.io.tl_a.bits.param.poke(0.U)
    dut.io.tl_a.bits.size.poke(size.U)
    dut.io.tl_a.bits.source.poke(source.U)
    dut.io.tl_a.bits.address.poke(addr.U)
    dut.io.tl_a.bits.mask.poke(((BigInt(1) << (1 << size)) - 1).U)
    dut.io.tl_a.bits.data.poke(0.U)
    while (dut.io.tl_a.ready.peek().litValue == 0) {
      dut.clock.step()
    }
    dut.clock.step()
    dut.io.tl_a.valid.poke(false.B)
  }

  private def drivePut(
    dut: TLUL2Axi[OpenTitanTileLink_A_User, OpenTitanTileLink_D_User],
    addr: BigInt,
    source: Int,
    size: Int,
    data: BigInt
  ): Unit = {
    dut.io.tl_a.valid.poke(true.B)
    dut.io.tl_a.bits.opcode.poke(TLULOpcodesA.PutFullData.asUInt)
    dut.io.tl_a.bits.param.poke(0.U)
    dut.io.tl_a.bits.size.poke(size.U)
    dut.io.tl_a.bits.source.poke(source.U)
    dut.io.tl_a.bits.address.poke(addr.U)
    dut.io.tl_a.bits.mask.poke(((BigInt(1) << (1 << size)) - 1).U)
    dut.io.tl_a.bits.data.poke(data.U)
    while (dut.io.tl_a.ready.peek().litValue == 0) {
      dut.clock.step()
    }
    dut.clock.step()
    dut.io.tl_a.valid.poke(false.B)
  }

  private def waitResp(
    dut: TLUL2Axi[OpenTitanTileLink_A_User, OpenTitanTileLink_D_User],
    maxCycles: Int = 30
  ): (BigInt, BigInt, BigInt, BigInt) = {
    dut.io.tl_d.ready.poke(true.B)
    var cycles = 0
    while (dut.io.tl_d.valid.peek().litValue == 0 && cycles < maxCycles) {
      dut.clock.step()
      cycles += 1
    }
    assert(dut.io.tl_d.valid.peek().litValue == 1, "Timeout waiting for tl_d.valid")
    val opcode = dut.io.tl_d.bits.opcode.peek().litValue
    val source = dut.io.tl_d.bits.source.peek().litValue
    val size   = dut.io.tl_d.bits.size.peek().litValue
    val error  = dut.io.tl_d.bits.error.peek().litValue
    dut.clock.step()
    dut.io.tl_d.ready.poke(false.B)
    (opcode, source, size, error)
  }

  "TxSizeTable enforces live shift-down compaction, same-ID FIFO, and simultaneous enq/deq" in {
    simulate(new TxSizeTable(entries = 4, idWidth = 6, sizeWidth = 5)) { dut =>
      dut.reset.poke(true.B)
      dut.io.enq.valid.poke(false.B)
      dut.io.enq.bits.id.poke(0.U)
      dut.io.enq.bits.size.poke(0.U)
      dut.io.lookup_id.poke(0.U)
      dut.io.deq_ready.poke(false.B)
      dut.clock.step(2)
      dut.reset.poke(false.B)
      dut.clock.step()

      // Fill all 4 entries with repeated ID=3 (sizes 4, 0, 5) and middle ID=7 (size 2).
      val initEntries = Seq((3, 4), (7, 2), (3, 0), (3, 5))
      for ((id, sz) <- initEntries) {
        dut.io.enq.ready.expect(true.B)
        dut.io.enq.valid.poke(true.B)
        dut.io.enq.bits.id.poke(id.U)
        dut.io.enq.bits.size.poke(sz.U)
        dut.clock.step()
      }
      dut.io.enq.valid.poke(false.B)
      // Full table must backpressure enqueue.
      dut.io.enq.ready.expect(false.B)

      // Lookup unknown ID misses cleanly.
      dut.io.lookup_id.poke(9.U)
      dut.io.deq_valid.expect(false.B)

      // Retire middle slot 1 (id=7, size=2): live slots 2..3 must shift down into 1..2.
      dut.io.lookup_id.poke(7.U)
      dut.io.deq_valid.expect(true.B)
      dut.io.deq_size.expect(2.U)
      dut.io.deq_ready.poke(true.B)
      dut.clock.step()
      dut.io.deq_ready.poke(false.B)
      dut.io.enq.ready.expect(true.B)

      // Table is now [(3,4), (3,0), (3,5)]. Simultaneously retire oldest ID=3 (size=4)
      // at slot 0 AND enqueue (id=11, size=1) at enq_slot = count - 1 = 2.
      dut.io.lookup_id.poke(3.U)
      dut.io.deq_valid.expect(true.B)
      dut.io.deq_size.expect(4.U)
      dut.io.deq_ready.poke(true.B)
      dut.io.enq.valid.poke(true.B)
      dut.io.enq.bits.id.poke(11.U)
      dut.io.enq.bits.size.poke(1.U)
      dut.clock.step()
      dut.io.enq.valid.poke(false.B)
      dut.io.deq_ready.poke(false.B)

      // Table is now [(3,0), (3,5), (11,1)]. Simultaneously retire middle slot 1?
      // First verify ID=3 returns size=0 (FIFO oldest) while enqueuing (id=12, size=3).
      dut.io.lookup_id.poke(3.U)
      dut.io.deq_valid.expect(true.B)
      dut.io.deq_size.expect(0.U)
      dut.io.deq_ready.poke(true.B)
      dut.io.enq.valid.poke(true.B)
      dut.io.enq.bits.id.poke(12.U)
      dut.io.enq.bits.size.poke(3.U)
      dut.clock.step()
      dut.io.enq.valid.poke(false.B)
      dut.io.deq_ready.poke(false.B)

      // Table is now [(3,5), (11,1), (12,3)]. Retire middle slot 1 (id=11, size=1)
      // while enqueuing (id=13, size=2) to verify write_enq wins at count - 1.
      dut.io.lookup_id.poke(11.U)
      dut.io.deq_valid.expect(true.B)
      dut.io.deq_size.expect(1.U)
      dut.io.deq_ready.poke(true.B)
      dut.io.enq.valid.poke(true.B)
      dut.io.enq.bits.id.poke(13.U)
      dut.io.enq.bits.size.poke(2.U)
      dut.clock.step()
      dut.io.enq.valid.poke(false.B)
      dut.io.deq_ready.poke(false.B)

      // Drain remaining [(3,5), (12,3), (13,2)] in out-of-order sequence: 12 -> 3 -> 13.
      for ((id, expectedSz) <- Seq((12, 3), (3, 5), (13, 2))) {
        dut.io.lookup_id.poke(id.U)
        dut.io.deq_valid.expect(true.B)
        dut.io.deq_size.expect(expectedSz.U)
        dut.io.deq_ready.poke(true.B)
        dut.clock.step()
        dut.io.deq_ready.poke(false.B)
      }

      // Table must now be empty.
      for (id <- Seq(3, 7, 11, 12, 13)) {
        dut.io.lookup_id.poke(id.U)
        dut.io.deq_valid.expect(false.B)
      }
      dut.io.enq.ready.expect(true.B)
    }
  }

  "TLUL2Axi 128-bit preserves per-ID d_size on out-of-order RID and BID" in {
    val tlulP = new TLULParameters(dataBits = 128, addrBits = 32, idBits = 6)
    simulate(
      new TLUL2Axi(
        tlulP,
        axiDataBits = 128,
        axiAddrBits = 32,
        axiIdBits = 6,
        userAGen = () => new OpenTitanTileLink_A_User,
        userDGen = () => new OpenTitanTileLink_D_User,
        maxReadTx = 8,
        maxWriteTx = 8
      )
    ) { dut =>
      dut.reset.poke(true.B)
      dut.io.tl_a.valid.poke(false.B)
      dut.io.tl_d.ready.poke(false.B)
      dut.io.axi.read.addr.ready.poke(true.B)
      dut.io.axi.write.addr.ready.poke(true.B)
      dut.io.axi.write.data.ready.poke(true.B)
      dut.io.axi.read.data.valid.poke(false.B)
      dut.io.axi.write.resp.valid.poke(false.B)
      dut.clock.step(2)
      dut.reset.poke(false.B)
      dut.clock.step()

      // Issue 3 reads with distinct IDs and distinct sizes (0, 2, 4).
      val readCases = Seq((3, 0), (11, 2), (27, 4))
      for (((src, sz), idx) <- readCases.zipWithIndex) {
        driveGet(dut, 0x1000 + idx * 0x40, src, sz)
      }
      dut.clock.step(3)

      // Return RID responses out-of-order starting from middle slot (11 -> 27 -> 3).
      for ((src, expectedSz) <- Seq((11, 2), (27, 4), (3, 0))) {
        dut.io.axi.read.data.valid.poke(true.B)
        dut.io.axi.read.data.bits.id.poke(src.U)
        dut.io.axi.read.data.bits.data.poke((0xaa00 + src).U)
        dut.io.axi.read.data.bits.resp.poke(0.U)
        dut.io.axi.read.data.bits.last.poke(true.B)
        while (dut.io.axi.read.data.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.read.data.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAckData.asUInt.litValue)
        assert(gotSrc == src)
        assert(gotSz == expectedSz, s"128b OoO read src=$src expected size=$expectedSz got $gotSz")
        assert(err == 0)
      }

      // Issue 3 writes with distinct IDs and distinct sizes (1, 3, 4).
      val writeCases = Seq((4, 1), (19, 3), (50, 4))
      for (((src, sz), idx) <- writeCases.zipWithIndex) {
        drivePut(dut, 0x2000 + idx * 0x40, src, sz, 0x5500 + src)
      }
      dut.clock.step(4)

      // Return BID responses out-of-order starting from middle slot (19 -> 4 -> 50).
      for ((src, expectedSz) <- Seq((19, 3), (4, 1), (50, 4))) {
        dut.io.axi.write.resp.valid.poke(true.B)
        dut.io.axi.write.resp.bits.id.poke(src.U)
        dut.io.axi.write.resp.bits.resp.poke(0.U)
        while (dut.io.axi.write.resp.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.write.resp.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAck.asUInt.litValue)
        assert(gotSrc == src)
        assert(gotSz == expectedSz, s"128b OoO write src=$src expected size=$expectedSz got $gotSz")
        assert(err == 0)
      }
    }
  }

  "TLUL2Axi 256-bit with 1-bit AXI ID remapper preserves narrow d_size" in {
    // Matches CoralNPUChiselSubsystem ddr_mem_axi_conv (10b TL ID -> 1b AXI ID, maxTx=8).
    val tlulP = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 10)
    simulate(
      new TLUL2Axi(
        tlulP,
        axiDataBits = 256,
        axiAddrBits = 32,
        axiIdBits = 1,
        userAGen = () => new OpenTitanTileLink_A_User,
        userDGen = () => new OpenTitanTileLink_D_User,
        maxReadTx = 8,
        maxWriteTx = 8
      )
    ) { dut =>
      dut.reset.poke(true.B)
      dut.io.tl_a.valid.poke(false.B)
      dut.io.tl_d.ready.poke(false.B)
      dut.io.axi.read.addr.ready.poke(true.B)
      dut.io.axi.write.addr.ready.poke(true.B)
      dut.io.axi.write.data.ready.poke(true.B)
      dut.io.axi.read.data.valid.poke(false.B)
      dut.io.axi.write.resp.valid.poke(false.B)
      dut.clock.step(2)
      dut.reset.poke(false.B)
      dut.clock.step()

      // Launch 2 reads mapping to remapped AXI IDs 0 and 1 with sizes 2 and 4.
      driveGet(dut, 0x3000, source = 0x100, size = 2) // remaps to AXI ID 0
      driveGet(dut, 0x3040, source = 0x201, size = 4) // remaps to AXI ID 1
      dut.clock.step(4)

      // Return AXI ID 1 ahead of AXI ID 0.
      for ((axiId, origSrc, expectedSz) <- Seq((1, 0x201, 4), (0, 0x100, 2))) {
        dut.io.axi.read.data.valid.poke(true.B)
        dut.io.axi.read.data.bits.id.poke(axiId.U)
        dut.io.axi.read.data.bits.data.poke(0x1234.U)
        dut.io.axi.read.data.bits.resp.poke(0.U)
        dut.io.axi.read.data.bits.last.poke(true.B)
        while (dut.io.axi.read.data.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.read.data.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAckData.asUInt.litValue)
        assert(gotSrc == origSrc, s"Remapped source mismatch: expected $origSrc got $gotSrc")
        assert(
          gotSz == expectedSz,
          s"Remapped 256b d_size mismatch: expected $expectedSz got $gotSz"
        )
        assert(err == 0)
      }

      // Launch 2 narrow writes mapping to remapped AXI IDs 0 and 1 with sizes 0 and 3.
      drivePut(dut, 0x3080, source = 0x102, size = 0, data = 0xaa) // remaps to AXI ID 0
      drivePut(dut, 0x30c0, source = 0x203, size = 3, data = 0xbb) // remaps to AXI ID 1
      dut.clock.step(5)

      // Return AXI ID 0 first (head compaction), then AXI ID 1.
      for ((axiId, origSrc, expectedSz) <- Seq((0, 0x102, 0), (1, 0x203, 3))) {
        dut.io.axi.write.resp.valid.poke(true.B)
        dut.io.axi.write.resp.bits.id.poke(axiId.U)
        dut.io.axi.write.resp.bits.resp.poke(0.U)
        while (dut.io.axi.write.resp.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.write.resp.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAck.asUInt.litValue)
        assert(gotSrc == origSrc, s"Remapped write source mismatch: expected $origSrc got $gotSrc")
        assert(
          gotSz == expectedSz,
          s"Remapped 256b write d_size mismatch: expected $expectedSz got $gotSz"
        )
        assert(err == 0)
      }
    }
  }

  "TLUL2Axi 256-bit supports 16 outstanding reads and writes with scrambled retirement" in {
    val tlulP = new TLULParameters(dataBits = 256, addrBits = 32, idBits = 6)
    simulate(
      new TLUL2Axi(
        tlulP,
        axiDataBits = 256,
        axiAddrBits = 32,
        axiIdBits = 6,
        userAGen = () => new OpenTitanTileLink_A_User,
        userDGen = () => new OpenTitanTileLink_D_User,
        maxReadTx = 16,
        maxWriteTx = 16
      )
    ) { dut =>
      dut.reset.poke(true.B)
      dut.io.tl_a.valid.poke(false.B)
      dut.io.tl_d.ready.poke(false.B)
      dut.io.axi.read.addr.ready.poke(true.B)
      dut.io.axi.write.addr.ready.poke(true.B)
      dut.io.axi.write.data.ready.poke(true.B)
      dut.io.axi.read.data.valid.poke(false.B)
      dut.io.axi.write.resp.valid.poke(false.B)
      dut.clock.step(2)
      dut.reset.poke(false.B)
      dut.clock.step()

      val cases = (0 until 16).map(i => (i * 3 + 1, i % 6))
      for (((src, sz), idx) <- cases.zipWithIndex) {
        driveGet(dut, 0x4000 + idx * 0x40, src, sz)
      }
      dut.clock.step(4)

      // Retire odd indices first, then even indices (forces live compaction on every beat).
      val readOrder = cases.zipWithIndex.filter(_._2 % 2 == 1).map(_._1) ++
        cases.zipWithIndex.filter(_._2 % 2 == 0).map(_._1)
      for ((src, expectedSz) <- readOrder) {
        dut.io.axi.read.data.valid.poke(true.B)
        dut.io.axi.read.data.bits.id.poke(src.U)
        dut.io.axi.read.data.bits.data.poke(src.U)
        dut.io.axi.read.data.bits.resp.poke(0.U)
        dut.io.axi.read.data.bits.last.poke(true.B)
        while (dut.io.axi.read.data.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.read.data.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAckData.asUInt.litValue)
        assert(gotSrc == src)
        assert(gotSz == expectedSz, s"16-O/S read src=$src expected size=$expectedSz got $gotSz")
        assert(err == 0)
      }

      // Issue 16 concurrent writes with distinct IDs and sizes, then retire scrambled.
      val writeCases = (0 until 16).map(i => (i * 3 + 2, 5 - (i % 6)))
      for (((src, sz), idx) <- writeCases.zipWithIndex) {
        drivePut(dut, 0x5000 + idx * 0x40, src, sz, 0x7700 + src)
      }
      dut.clock.step(6)

      val writeOrder = writeCases.zipWithIndex.filter(_._2 % 2 == 0).map(_._1) ++
        writeCases.zipWithIndex.filter(_._2 % 2 == 1).map(_._1).reverse
      for ((src, expectedSz) <- writeOrder) {
        dut.io.axi.write.resp.valid.poke(true.B)
        dut.io.axi.write.resp.bits.id.poke(src.U)
        dut.io.axi.write.resp.bits.resp.poke(0.U)
        while (dut.io.axi.write.resp.ready.peek().litValue == 0) {
          dut.clock.step()
        }
        dut.clock.step()
        dut.io.axi.write.resp.valid.poke(false.B)

        val (op, gotSrc, gotSz, err) = waitResp(dut)
        assert(op == TLULOpcodesD.AccessAck.asUInt.litValue)
        assert(gotSrc == src)
        assert(gotSz == expectedSz, s"16-O/S write src=$src expected size=$expectedSz got $gotSz")
        assert(err == 0)
      }
    }
  }
}
