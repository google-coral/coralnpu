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

import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec

class CsrPmuHarness(p: Parameters) extends Module {
  val csr      = Module(new Csr(p))
  val pmu      = Module(new HartPmu(p))
  val io       = IO(chiselTypeOf(csr.io))
  val counters = IO(Input(new HartPmuEvents(p)))
  csr.io <> io
  csr.pmu <> pmu.io.csr
  pmu.io.events := counters
}

class CsrSpec extends AnyFreeSpec with ChiselSim {
  val p = new Parameters
  p.enableFloat = true
  p.enableRvv = true
  p.enableVerification = true

  def initDut(dut: CsrPmuHarness): Unit = {
    for (i <- 0 until p.csrInCount) {
      dut.io.csr.in.value(i).poke(0.U)
    }
    dut.io.irq.poke(false.B)
    dut.io.bru.in.mode.valid.poke(false.B)
    dut.io.bru.in.mode.bits.poke(CsrMode.Machine)
    dut.io.bru.in.mcause.valid.poke(false.B)
    dut.io.bru.in.mcause.bits.poke(0.U)
    dut.io.bru.in.mepc.valid.poke(false.B)
    dut.io.bru.in.mepc.bits.poke(0.U)
    dut.io.bru.in.mtval.valid.poke(false.B)
    dut.io.bru.in.mtval.bits.poke(0.U)
    dut.io.bru.in.halt.poke(false.B)
    dut.io.bru.in.fault.poke(false.B)
    dut.counters.nRetired.poke(0.U)
    dut.io.dm.debug_req.poke(false.B)
    dut.io.dm.resume_req.poke(false.B)
    dut.io.dm.current_pc.poke(0.U)
    dut.io.dm.next_pc.poke(4.U)
    dut.io.timer_irq.poke(false.B)
    dut.io.software_irq.poke(false.B)
    dut.io.float.get.in.fflags.valid.poke(false.B)
    dut.io.float.get.in.fflags.bits.poke(0.U)
    dut.io.float_dirty.get.poke(false.B)
    dut.io.rvv.get.vl.poke(0.U)
    dut.io.rvv.get.vtype.poke(0.U)
    dut.io.rvv.get.vxrm.poke(0.U)
    dut.io.rvv.get.vxsat.poke(false.B)
    dut.io.rvv.get.fflags.valid.poke(false.B)
    dut.io.rvv.get.fflags.bits.poke(0.U)
    dut.io.rvv.get.vstart.poke(0.U)
    dut.io.rvv_dirty.get.poke(false.B)
    dut.io.req.valid.poke(false.B)
    dut.io.req.bits.addr.poke(0.U)
    dut.io.req.bits.index.poke(0.U)
    dut.io.req.bits.rs1.poke(0.U)
    dut.io.req.bits.op.poke(CsrOp.CSRRW)
    dut.io.rs1.valid.poke(true.B)
    dut.io.rs1.data.poke(0.U)
  }

  // Reads use rs1=x0, writes return legalized trace data
  def accessCsr(
    dut: CsrPmuHarness,
    address: CsrAddress.Type,
    value: Option[BigInt] = None,
    op: CsrOp.Type = CsrOp.CSRRW
  ): BigInt = {
    dut.io.req.valid.poke(true.B)
    dut.io.req.bits.index.poke(address.litValue.U)
    dut.io.req.bits.op.poke(if (value.isDefined) op else CsrOp.CSRRS)
    dut.io.req.bits.rs1.poke((if (value.isDefined) 5 else 0).U)
    dut.io.rs1.data.poke(value.getOrElse(BigInt(0)).U)
    dut.clock.step()
    dut.io.trace.valid.expect(value.isDefined.B)
    val result =
      if (value.isDefined) dut.io.trace.data.peek().litValue
      else dut.io.rd.bits.data.peek().litValue
    dut.io.req.valid.poke(false.B)
    dut.clock.step()
    result
  }

  "CSR Operations" in {
    simulate(new CsrPmuHarness(p)) { dut =>
      initDut(dut)
      dut.clock.step()

      // 1. Trace valid gating and data legalization
      {
        // Writes to read-only CSRs (vl = 0xc20, vlenb = 0xc22) must suppress trace.valid
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.index.poke(0xc20.U) // vl
        dut.io.req.bits.addr.poke(0.U)      // rd = x0
        dut.io.req.bits.rs1.poke(5.U)       // rs1 = x5 (t0)
        dut.io.rs1.data.poke(2.U)
        dut.clock.step()
        assert(
          !dut.io.trace.valid.peek().litToBoolean,
          "vl is read-only: trace.valid must be false"
        )

        dut.io.req.bits.index.poke(0xc22.U) // vlenb
        dut.clock.step()
        assert(
          !dut.io.trace.valid.peek().litToBoolean,
          "vlenb is read-only: trace.valid must be false"
        )

        // Writes to WARL CSRs in R/W space (mstatush = 0x310) must legalize trace data
        dut.io.req.bits.index.poke(0x310.U) // mstatush
        dut.io.rs1.data.poke(0xcafe.U)
        dut.clock.step()
        assert(dut.io.trace.valid.peek().litToBoolean, "mstatush is in R/W space (WARL)")
        assert(dut.io.trace.data.peek().litValue == 0, "mstatush trace data must legalize to 0")

        // Writes to partially-writable CSRs (mstatus = 0x300) must legalize trace data
        dut.io.req.bits.index.poke(0x300.U) // mstatus
        dut.io.rs1.data.poke("hffffffff".U)
        dut.clock.step()
        assert(dut.io.trace.valid.peek().litToBoolean, "mstatus is in R/W space")
        assert(
          dut.io.trace.data.peek().litValue != BigInt("ffffffff", 16),
          "mstatus trace data must not output raw 0xffffffff"
        )

        // Writes to mepc (0x341) must clear bits 1:0 (WARL, IALIGN=32)
        dut.io.req.bits.index.poke(0x341.U) // mepc
        dut.io.rs1.data.poke("hffffffff".U)
        dut.clock.step()
        assert(dut.io.trace.valid.peek().litToBoolean, "mepc is in R/W space")
        assert(
          dut.io.trace.data.peek().litValue == BigInt("fffffffc", 16),
          s"mepc trace data must mask bits 1:0 to zero, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )

        // Deassert request and verify readback of read-only registers is unchanged
        dut.io.req.valid.poke(false.B)
        dut.clock.step()

        // Read mepc (0x341) - bits 1:0 must read back zero
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(0x341.U)
        dut.io.req.bits.addr.poke(5.U)
        dut.io.req.bits.rs1.poke(0.U) // csrr
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("fffffffc", 16),
          s"mepc readback must have bits 1:0 as zero, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Read vl (0xc20) - must remain 0
        dut.io.req.bits.index.poke(0xc20.U)
        dut.clock.step()
        assert(dut.io.rd.bits.data.peek().litValue == 0, "vl must remain 0")

        // Read vl (0xc20) at VLMAX = rvvVlen (128) - must not truncate bit 7
        dut.io.rvv.get.vl.poke(p.rvvVlen.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == p.rvvVlen,
          s"vl at VLMAX must read back ${p.rvvVlen}, got ${dut.io.rd.bits.data.peek().litValue}"
        )
        dut.io.rvv.get.vl.poke(0.U)

        // Read vlenb (0xc22) - must remain 16 (0x10)
        dut.io.req.bits.index.poke(0xc22.U)
        dut.clock.step()
        assert(dut.io.rd.bits.data.peek().litValue == 16, "vlenb must remain 16")

        dut.io.req.valid.poke(false.B)
        dut.clock.step()
      }

      // 2. mstatus dirty bits (FS, VS, SD) full state model and write precedence
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        // Initial reset value: FS=1 (Initial), VS=1 (Initial), MPP=3, SD=0 -> 0x00003a00
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(0x300.U) // mstatus
        dut.io.req.bits.addr.poke(5.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("3a00", 16),
          s"Initial mstatus must be 0x00003a00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Software write Clean (FS=2, VS=2) -> 0x5c00 (SD=0)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00005c00".U)
        dut.clock.step()
        assert(
          dut.io.trace.data.peek().litValue == BigInt("5c00", 16),
          s"mstatus trace data after write 0x5c00 must be 0x00005c00, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )

        // Verify readback of Clean mstatus
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("5c00", 16),
          s"mstatus readback after Clean write must be 0x00005c00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Hardware float dirty trigger -> FS transitions Clean(2) -> Dirty(3), VS remains Clean(2), SD=1 -> 0x80007c00
        dut.io.req.valid.poke(false.B)
        dut.io.float_dirty.get.poke(true.B)
        dut.clock.step()
        dut.io.float_dirty.get.poke(false.B)

        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80007c00", 16),
          s"mstatus after float_dirty must be 0x80007c00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Clean again (FS=2, VS=2) -> 0x5c00 (SD=0)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00005c00".U)
        dut.clock.step()
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("5c00", 16),
          s"mstatus after second Clean write must be 0x00005c00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Hardware vector dirty trigger -> VS transitions Clean(2) -> Dirty(3), FS remains Clean(2), SD=1 -> 0x80005e00
        dut.io.req.valid.poke(false.B)
        dut.io.rvv_dirty.get.poke(true.B)
        dut.clock.step()
        dut.io.rvv_dirty.get.poke(false.B)

        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80005e00", 16),
          s"mstatus after rvv_dirty must be 0x80005e00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Direct software write to Dirty (FS=3, VS=3) -> 0x80007e00
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00007e00".U)
        dut.clock.step()
        assert(
          dut.io.trace.data.peek().litValue == BigInt("80007e00", 16),
          s"mstatus trace data after write 0x7e00 must be 0x80007e00, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80007e00", 16),
          s"mstatus readback after Dirty write must be 0x80007e00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Write Off (FS=0, VS=0) -> legalizes to Dirty (FS=3, VS=3, SD=1) -> 0x80007e00
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00001800".U)
        dut.clock.step()
        assert(
          dut.io.trace.data.peek().litValue == BigInt("80007e00", 16),
          s"mstatus trace data after Off write must legalize to 0x80007e00, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80007e00", 16),
          s"mstatus after Off write must legalize to 0x80007e00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Write Initial (FS=1, VS=1) -> 0x3a00 (SD=0)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00003a00".U)
        dut.clock.step()
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("3a00", 16),
          s"mstatus after Initial write must be 0x00003a00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Precedence / ORing test: Concurrent software write Clean (FS=2, VS=2) + hardware float_dirty
        // Dirty pulse must NOT be masked -> FS becomes 3, VS becomes 2, SD=1 -> 0x80007c00
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00005c00".U)
        dut.clock.step()
        dut.io.float_dirty.get.poke(true.B)
        assert(
          dut.io.trace.data.peek().litValue == BigInt("80007c00", 16),
          s"mstatus trace data during concurrent Clean write + float_dirty must be 0x80007c00, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        dut.io.float_dirty.get.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80007c00", 16),
          s"mstatus readback after concurrent Clean write + float_dirty must be 0x80007c00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Precedence / ORing test: Concurrent software write Clean (FS=2, VS=2) + hardware rvv_dirty
        // Dirty pulse must NOT be masked -> FS becomes 2, VS becomes 3, SD=1 -> 0x80005e00
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.rs1.poke(5.U)
        dut.io.rs1.data.poke("h00005c00".U)
        dut.clock.step()
        dut.io.rvv_dirty.get.poke(true.B)
        assert(
          dut.io.trace.data.peek().litValue == BigInt("80005e00", 16),
          s"mstatus trace data during concurrent Clean write + rvv_dirty must be 0x80005e00, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
        )
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.rs1.poke(0.U)
        dut.clock.step()
        dut.io.rvv_dirty.get.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("80005e00", 16),
          s"mstatus readback after concurrent Clean write + rvv_dirty must be 0x80005e00, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        dut.io.req.valid.poke(false.B)
        dut.clock.step()
      }

      // 3. mcountinhibit (0x320) WARL legalization and counter gating
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        def csrWrite(index: Int, data: BigInt, checkTrace: Option[BigInt] = None): Unit = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRW)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(0.U)
          dut.io.req.bits.rs1.poke(5.U)
          dut.clock.step()
          dut.io.req.valid.poke(false.B)
          dut.io.rs1.data.poke(data.U)
          checkTrace.foreach { expected =>
            assert(
              dut.io.trace.valid.peek().litToBoolean,
              s"CSR 0x${index.toHexString} write must assert trace.valid"
            )
            assert(
              dut.io.trace.data.peek().litValue == expected,
              s"CSR 0x${index.toHexString} trace data expected 0x${expected.toString(16)}, got 0x${dut.io.trace.data.peek().litValue.toString(16)}"
            )
          }
          dut.clock.step()
        }

        def csrRead(index: Int): BigInt = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRS)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(5.U)
          dut.io.req.bits.rs1.poke(0.U)
          dut.io.rs1.data.poke(0.U)
          dut.clock.step()
          val res = dut.io.rd.bits.data.peek().litValue
          dut.io.req.valid.poke(false.B)
          dut.clock.step()
          res
        }

        // Reset value of mcountinhibit (0x320) must be 0
        val resetInhibit = csrRead(0x320)
        assert(
          resetInhibit == 0,
          s"mcountinhibit reset value must be 0, got 0x${resetInhibit.toString(16)}"
        )

        // Write all ones -> WARL legalizes to 0x5 (CY bit 0 and IR bit 2 only; bit 1 and HPM3..31 zero)
        csrWrite(0x320, BigInt("ffffffff", 16), checkTrace = Some(BigInt(5)))
        val warlInhibit = csrRead(0x320)
        assert(
          warlInhibit == 5,
          s"mcountinhibit readback must be 0x5, got 0x${warlInhibit.toString(16)}"
        )

        // Inhibit CY only (0x1): mcycle freezes (even on explicit write at wrap boundary), minstret advances
        csrWrite(0x320, BigInt(1))
        csrWrite(0xb00, BigInt("ffffffff", 16)) // mcycle
        csrWrite(0xb80, BigInt(7))              // mcycleh

        dut.counters.nRetired.poke(2.U)
        dut.clock.step(4)
        dut.counters.nRetired.poke(0.U)

        val frozenMcycle  = csrRead(0xb00)
        val frozenMcycleh = csrRead(0xb80)
        assert(
          frozenMcycle == BigInt("ffffffff", 16),
          s"mcycle must stay frozen at 0xffffffff when CY=1, got 0x${frozenMcycle.toString(16)}"
        )
        assert(
          frozenMcycleh == 7,
          s"mcycleh must stay frozen at 7 when CY=1, got 0x${frozenMcycleh.toString(16)}"
        )
        val instretAfterCyInhibit = csrRead(0xb02)
        assert(
          instretAfterCyInhibit >= 8,
          s"minstret must advance when IR=0, got $instretAfterCyInhibit"
        )

        // Inhibit IR only (0x4): the csrw instruction's own delayed retirement pulse (1 cycle after
        // Execute) still counts under the pre-write IR=0 state, then subsequent retirements freeze
        // while mcycle advances and wraps mcycleh -> 8.
        val beforeIrInhibitWrite = csrRead(0xb02)
        csrWrite(0x320, BigInt(4))
        // Cycle 1 after Execute: RetirementBuffer deqReady_reg for the csrw itself arrives (must count)
        dut.counters.nRetired.poke(1.U)
        dut.clock.step()
        // Cycles 2..5 after Execute: subsequent instructions must be inhibited while IR=1
        dut.counters.nRetired.poke(3.U)
        dut.clock.step(4)
        dut.counters.nRetired.poke(0.U)

        val frozenMinstret = csrRead(0xb02)
        assert(
          frozenMinstret == beforeIrInhibitWrite + 1,
          s"minstret must count pre-write retirement (+1) then freeze at ${beforeIrInhibitWrite + 1} when IR=1, got $frozenMinstret"
        )
        val wrappedMcycleh = csrRead(0xb80)
        assert(
          wrappedMcycleh == 8,
          s"mcycleh must wrap to 8 when CY=0, got $wrappedMcycleh"
        )
      }

      // 4. dcsr.stopcount (bit 10) gating on mcycle in Debug Mode
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        def csrWrite(index: Int, data: BigInt): Unit = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRW)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(0.U)
          dut.io.req.bits.rs1.poke(5.U)
          dut.clock.step()
          dut.io.req.valid.poke(false.B)
          dut.io.rs1.data.poke(data.U)
          dut.clock.step()
        }

        def csrRead(index: Int): BigInt = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRS)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(5.U)
          dut.io.req.bits.rs1.poke(0.U)
          dut.io.rs1.data.poke(0.U)
          dut.clock.step()
          val res = dut.io.rd.bits.data.peek().litValue
          dut.io.req.valid.poke(false.B)
          dut.clock.step()
          res
        }

        // Enter Debug Mode via external debug_req
        dut.io.dm.debug_req.poke(true.B)
        dut.clock.step()
        assert(dut.io.dm.debug_mode.peek().litToBoolean, "Expected core to enter Debug Mode")

        // With stopcount=0 (default), mcycle continues incrementing in Debug Mode
        val cyDebugRunning0 = csrRead(0xb00)
        dut.clock.step(6)
        val cyDebugRunning1 = csrRead(0xb00)
        assert(
          cyDebugRunning1 > cyDebugRunning0,
          s"mcycle must advance in Debug Mode when dcsr.stopcount=0 ($cyDebugRunning0 -> $cyDebugRunning1)"
        )

        // Set dcsr.stopcount (bit 10) while in Debug Mode and test wrap boundary freeze
        val dcsrInit = csrRead(0x7b0)
        csrWrite(0x7b0, dcsrInit | (BigInt(1) << 10))
        csrWrite(0xb00, BigInt("ffffffff", 16))
        csrWrite(0xb80, BigInt(3))

        dut.clock.step(8)
        val cyDebugFrozenLo = csrRead(0xb00)
        val cyDebugFrozenHi = csrRead(0xb80)
        assert(
          cyDebugFrozenLo == BigInt("ffffffff", 16) && cyDebugFrozenHi == 3,
          s"mcycle must freeze in Debug Mode when dcsr.stopcount=1, got 0x${cyDebugFrozenHi.toString(16)}_${cyDebugFrozenLo.toString(16)}"
        )

        // Exit Debug Mode with dcsr.stopcount still set: mcycle must resume in Machine Mode
        dut.io.dm.debug_req.poke(false.B)
        dut.io.dm.resume_req.poke(true.B)
        dut.clock.step()
        dut.io.dm.resume_req.poke(false.B)
        assert(!dut.io.dm.debug_mode.peek().litToBoolean, "Expected core to exit Debug Mode")

        dut.clock.step(6)
        val cyMachineHi = csrRead(0xb80)
        assert(
          cyMachineHi == 4,
          s"mcycleh must wrap to 4 after resuming Machine Mode with stopcount=1, got $cyMachineHi"
        )

        // Re-enter Debug Mode via hardware PC trigger (tdata1 type 6, m=1, execute=1) with stopcount=1:
        // mcycle must freeze immediately on the entering_debug_mode cycle (zero phantom cycles).
        csrWrite(0x7a2, BigInt("00000100", 16)) // tdata2 = 0x100
        csrWrite(0x7a1, BigInt("60000044", 16)) // tdata1: type=6, m=1, execute=1
        csrWrite(0xb00, BigInt("00001000", 16))
        dut.io.dm.current_pc.poke("h00000100".U)
        dut.clock.step()
        assert(
          dut.io.dm.debug_mode.peek().litToBoolean,
          "Expected trigger_match to enter Debug Mode"
        )
        dut.clock.step(6)
        val cyTrigFrozen = csrRead(0xb00)
        assert(
          cyTrigFrozen == BigInt("00001000", 16),
          s"mcycle must freeze at 0x1000 on entering_debug_mode cycle without +1 skew, got 0x${cyTrigFrozen.toString(16)}"
        )

        // Clearing dcsr.stopcount (1 -> 0) while remaining in Debug Mode must immediately resume mcycle
        csrWrite(0x7b0, csrRead(0x7b0) & ~(BigInt(1) << 10))
        dut.clock.step(6)
        val cyTrigResumed = csrRead(0xb00)
        assert(
          cyTrigResumed > cyTrigFrozen,
          s"mcycle must resume in Debug Mode once stopcount is cleared ($cyTrigFrozen -> $cyTrigResumed)"
        )
      }

      // 5. Read-only shadow CSRs: cycle (0xc00), cycleh (0xc80), instret (0xc02), instreth (0xc82)
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        def csrWrite(index: Int, data: BigInt, expectTraceValid: Boolean = true): Unit = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRW)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(0.U)
          dut.io.req.bits.rs1.poke(5.U)
          dut.clock.step()
          dut.io.req.valid.poke(false.B)
          dut.io.rs1.data.poke(data.U)
          assert(
            dut.io.trace.valid.peek().litToBoolean == expectTraceValid,
            s"CSR 0x${index.toHexString} trace.valid expected $expectTraceValid"
          )
          dut.clock.step()
        }

        def csrRead(index: Int): BigInt = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(CsrOp.CSRRS)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(5.U)
          dut.io.req.bits.rs1.poke(0.U)
          dut.io.rs1.data.poke(0.U)
          dut.clock.step()
          val res = dut.io.rd.bits.data.peek().litValue
          dut.io.req.valid.poke(false.B)
          dut.clock.step()
          res
        }

        // Freeze counters via mcountinhibit (0x5) to verify exact 64-bit shadow aliasing
        csrWrite(0x320, BigInt(5))
        csrWrite(0xb00, BigInt("55667788", 16))
        csrWrite(0xb80, BigInt("11223344", 16))
        csrWrite(0xb02, BigInt("ddeeff00", 16))
        csrWrite(0xb82, BigInt("99aabbcc", 16))

        assert(csrRead(0xc00) == BigInt("55667788", 16), "cycle (0xc00) must alias mcycle[31:0]")
        assert(csrRead(0xc80) == BigInt("11223344", 16), "cycleh (0xc80) must alias mcycle[63:32]")
        assert(
          csrRead(0xc02) == BigInt("ddeeff00", 16),
          "instret (0xc02) must alias minstret[31:0]"
        )
        assert(
          csrRead(0xc82) == BigInt("99aabbcc", 16),
          "instreth (0xc82) must alias minstret[63:32]"
        )

        // Direct writes to read-only shadows must suppress trace.valid and leave counters intact
        csrWrite(0xc00, BigInt(0), expectTraceValid = false)
        csrWrite(0xc80, BigInt(0), expectTraceValid = false)
        csrWrite(0xc02, BigInt(0), expectTraceValid = false)
        csrWrite(0xc82, BigInt(0), expectTraceValid = false)

        assert(csrRead(0xc00) == BigInt("55667788", 16), "cycle write must not mutate mcycle")
        assert(csrRead(0xc80) == BigInt("11223344", 16), "cycleh write must not mutate mcycleh")
        assert(csrRead(0xc02) == BigInt("ddeeff00", 16), "instret write must not mutate minstret")
        assert(csrRead(0xc82) == BigInt("99aabbcc", 16), "instreth write must not mutate minstreth")
      }

      // 6. Debug CSR read/write handling (dpc, dcsr, and debug_pc)
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.io.dm.current_pc.poke("h20000100".U)
        dut.clock.step()

        // Enter debug mode via haltreq; dpc should capture current_pc
        dut.io.dm.debug_req.poke(true.B)
        dut.clock.step()
        dut.io.dm.debug_req.poke(false.B)
        assert(dut.io.dm.debug_mode.peek().litToBoolean, "Must enter debug mode")

        // CSRRC with rs1=0 (DM read of dpc = 0x7b1) must return dpc and NOT assert debug_pc.valid
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRC)
        dut.io.req.bits.index.poke(0x7b1.U) // dpc
        dut.io.req.bits.addr.poke(0.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(dut.io.rd.valid.peek().litToBoolean)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("20000100", 16),
          s"dpc read must return 0x20000100, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )
        assert(
          !dut.io.dm.debug_pc.valid.peek().litToBoolean,
          "dpc read (CSRRC rs1=0) must NOT assert io.dm.debug_pc.valid"
        )

        // CSRRW with rs1!=0 (DM write of dpc = 0x7b1) in debug mode must update dpc and assert debug_pc.valid
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.index.poke(0x7b1.U)
        dut.io.req.bits.rs1.poke(1.U)
        dut.io.rs1.data.poke("h20000240".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(
          dut.io.dm.debug_pc.valid.peek().litToBoolean,
          "dpc write in debug mode must assert io.dm.debug_pc.valid"
        )
        assert(
          dut.io.dm.debug_pc.bits.peek().litValue == BigInt("20000240", 16),
          s"debug_pc.bits must be 0x20000240, got 0x${dut.io.dm.debug_pc.bits.peek().litValue.toString(16)}"
        )
        dut.clock.step()
        // Read back dpc via CSRRS rs1=0 to confirm update
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(0x7b1.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("20000240", 16),
          s"updated dpc readback must be 0x20000240, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )
        assert(!dut.io.dm.debug_pc.valid.peek().litToBoolean)

        // Write dcsr (0x7b0) with upper fields set: debugver=4, extcause=3, ebreakm=1, step=1, prv=3 -> 0x43008007
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.index.poke(0x7b0.U) // dcsr
        dut.io.req.bits.rs1.poke(1.U)
        dut.io.rs1.data.poke("h43008007".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.clock.step()

        // First CSRRC rs1=0 read of dcsr must return 0x43008007
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRC)
        dut.io.req.bits.index.poke(0x7b0.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("43008007", 16),
          s"dcsr first readback must be 0x43008007, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )
        // Step so any accidental register write would settle, then read again
        dut.clock.step()
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRC)
        dut.io.req.bits.index.poke(0x7b0.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("43008007", 16),
          s"dcsr second readback must remain 0x43008007, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Reset and check that a CSRRS rs1=0 read of dpc coinciding with entering_debug_mode still captures current_pc
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.io.dm.current_pc.poke("h00001234".U)
        // Issue CSRRS rs1=0 on dpc so it sits in req during the cycle debug_req is asserted
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(0x7b1.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.dm.debug_req.poke(true.B)
        dut.clock.step()
        dut.io.dm.debug_req.poke(false.B)
        assert(dut.io.dm.debug_mode.peek().litToBoolean)
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(0x7b1.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(
          dut.io.rd.bits.data.peek().litValue == BigInt("00001234", 16),
          s"dpc read coinciding with entering_debug_mode must still capture 0x00001234, got 0x${dut.io.rd.bits.data.peek().litValue.toString(16)}"
        )

        // Reset and verify debug_req suppresses bru.out.interrupt while still keeping wfi_wakeup
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()
        // Set mstatus.MIE (bit 3) and mie.MEIE (bit 11); rs1.data is read 1 cycle after req.valid
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.index.poke(0x300.U) // mstatus
        dut.io.req.bits.rs1.poke(1.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.rs1.data.poke("h8".U)
        dut.clock.step()

        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.index.poke(0x304.U) // mie
        dut.io.req.bits.rs1.poke(1.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.rs1.data.poke("h800".U)
        dut.clock.step()
        dut.io.irq.poke(true.B)
        assert(dut.io.bru.out.wfi_wakeup.peek().litToBoolean)
        assert(dut.io.bru.out.interrupt.peek().litToBoolean)
        dut.io.dm.debug_req.poke(true.B)
        assert(
          dut.io.bru.out.wfi_wakeup.peek().litToBoolean,
          "wfi_wakeup must stay asserted when debug_req coincides with irq"
        )
        assert(
          !dut.io.bru.out.interrupt.peek().litToBoolean,
          "interrupt must stay suppressed when debug_req is asserted"
        )
        dut.io.dm.debug_req.poke(false.B)
        dut.io.irq.poke(false.B)
      }

      // 7. RVV vcsr (0x00f) combined read/write, aliasing, and mstatus.VS dirtying
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        case class VcsrOpResult(
          rd: BigInt,
          vstartValid: Boolean,
          vxrmValid: Boolean,
          vxrm: BigInt,
          vxsatValid: Boolean,
          vxsat: BigInt,
          traceValid: Boolean,
          traceData: BigInt
        )

        def issueVcsrOp(
          op: CsrOp.Type,
          index: Int,
          rs1Idx: Int,
          rs1Data: BigInt
        ): VcsrOpResult = {
          dut.io.req.valid.poke(true.B)
          dut.io.req.bits.op.poke(op)
          dut.io.req.bits.index.poke(index.U)
          dut.io.req.bits.addr.poke(5.U)
          dut.io.req.bits.rs1.poke(rs1Idx.U)
          dut.clock.step()
          dut.io.req.valid.poke(false.B)
          dut.io.rs1.data.poke(rs1Data.U)
          val result = VcsrOpResult(
            rd = dut.io.rd.bits.data.peek().litValue,
            vstartValid = dut.io.rvv.get.vstart_write.valid.peek().litToBoolean,
            vxrmValid = dut.io.rvv.get.vxrm_write.valid.peek().litToBoolean,
            vxrm = dut.io.rvv.get.vxrm_write.bits.peek().litValue,
            vxsatValid = dut.io.rvv.get.vxsat_write.valid.peek().litToBoolean,
            vxsat = dut.io.rvv.get.vxsat_write.bits.peek().litValue,
            traceValid = dut.io.trace.valid.peek().litToBoolean,
            traceData = dut.io.trace.data.peek().litValue
          )
          dut.clock.step()
          result
        }

        // Set mstatus to Clean (FS=2, VS=2, MPP=3, SD=0 -> 0x5c00)
        issueVcsrOp(CsrOp.CSRRW, 0x300, 5, BigInt("5c00", 16))

        // Poke vstart=3, vxrm=2, vxsat=1 -> pure reads (CSRRS rs1=0) must not pulse writes
        dut.io.rvv.get.vstart.poke(3.U)
        dut.io.rvv.get.vxrm.poke(2.U)
        dut.io.rvv.get.vxsat.poke(true.B)
        for (
          (addr, expectedRd, name) <- Seq(
            (0x008, BigInt(3), "vstart"),
            (0x009, BigInt(1), "vxsat"),
            (0x00a, BigInt(2), "vxrm"),
            (0x00f, BigInt(5), "vcsr")
          )
        ) {
          val r = issueVcsrOp(CsrOp.CSRRS, addr, 0, BigInt(0))
          assert(r.rd == expectedRd, s"$name readback expected $expectedRd, got ${r.rd}")
          assert(!r.vstartValid, s"read-only CSRRS rs1=0 on $name must not assert vstart_write")
          assert(!r.vxrmValid, s"read-only CSRRS rs1=0 on $name must not assert vxrm_write")
          assert(!r.vxsatValid, s"read-only CSRRS rs1=0 on $name must not assert vxsat_write")
          assert(!r.traceValid, s"read-only CSRRS rs1=0 on $name must not assert trace.valid")
        }

        // Verify mstatus.VS stayed Clean (0x5c00) after pure reads
        val mstatusClean = issueVcsrOp(CsrOp.CSRRS, 0x300, 0, BigInt(0)).rd
        assert(
          mstatusClean == BigInt("5c00", 16),
          s"read-only RVV CSR accesses must leave mstatus Clean (0x5c00), got 0x${mstatusClean.toString(16)}"
        )

        // CSRRS on vcsr with rs1 != x0 and rs1Data == 0 is still a write (Zicsr 7.1)
        val rZeroReg = issueVcsrOp(CsrOp.CSRRS, 0x00f, 5, BigInt(0))
        assert(rZeroReg.rd == 5, s"vcsr CSRRS rs1=x5(0) expected rd=5, got ${rZeroReg.rd}")
        assert(rZeroReg.vxrmValid && rZeroReg.vxrm == 2)
        assert(rZeroReg.vxsatValid && rZeroReg.vxsat == 1)
        assert(rZeroReg.traceValid && rZeroReg.traceData == 5)
        val mstatusDirtyZeroReg = issueVcsrOp(CsrOp.CSRRS, 0x300, 0, BigInt(0)).rd
        assert(
          mstatusDirtyZeroReg == BigInt("80005e00", 16),
          s"vcsr CSRRS rs1!=x0 (val 0) must dirty mstatus.VS (0x80005e00), got 0x${mstatusDirtyZeroReg.toString(16)}"
        )

        // Reset mstatus to Clean before testing CSRRW dirtying
        issueVcsrOp(CsrOp.CSRRW, 0x300, 5, BigInt("5c00", 16))

        // CSRRW vcsr = 0xfffffff6 -> vxrm=3, vxsat=0, upper bits masked in trace_data (0x6)
        val r1 = issueVcsrOp(CsrOp.CSRRW, 0x00f, 5, BigInt("fffffff6", 16))
        assert(r1.rd == 5, s"vcsr CSRRW must return previous value 5, got ${r1.rd}")
        assert(
          r1.vxrmValid && r1.vxrm == 3,
          s"vcsr=0x6 must drive vxrm_write=3, got valid=${r1.vxrmValid} bits=${r1.vxrm}"
        )
        assert(
          r1.vxsatValid && r1.vxsat == 0,
          s"vcsr=0x6 must drive vxsat_write=0, got valid=${r1.vxsatValid} bits=${r1.vxsat}"
        )
        assert(
          r1.traceValid && r1.traceData == 6,
          s"vcsr trace must be valid with legalized data 0x6, got valid=${r1.traceValid} data=0x${r1.traceData.toString(16)}"
        )

        // Verify mstatus.VS transitioned to Dirty (0x80005e00) after vcsr write
        val mstatusDirty = issueVcsrOp(CsrOp.CSRRS, 0x300, 0, BigInt(0)).rd
        assert(
          mstatusDirty == BigInt("80005e00", 16),
          s"vcsr write must dirty mstatus.VS (0x80005e00), got 0x${mstatusDirty.toString(16)}"
        )

        // Simulate RvvCore latching vxrm=3, vxsat=0, then CSRRS vcsr with 0x1 -> 0x7
        dut.io.rvv.get.vxrm.poke(3.U)
        dut.io.rvv.get.vxsat.poke(false.B)
        val r2 = issueVcsrOp(CsrOp.CSRRS, 0x00f, 1, BigInt(1))
        assert(r2.rd == 6, s"vcsr before CSRRS must read 6, got ${r2.rd}")
        assert(
          r2.vxrmValid && r2.vxrm == 3,
          s"vcsr CSRRS 0x1 must keep vxrm=3, got valid=${r2.vxrmValid} bits=${r2.vxrm}"
        )
        assert(
          r2.vxsatValid && r2.vxsat == 1,
          s"vcsr CSRRS 0x1 must set vxsat=1, got valid=${r2.vxsatValid} bits=${r2.vxsat}"
        )
        assert(
          r2.traceValid && r2.traceData == 7,
          s"vcsr CSRRS 0x1 trace must be 0x7, got valid=${r2.traceValid} data=0x${r2.traceData.toString(16)}"
        )

        // Simulate RvvCore latching vxrm=3, vxsat=1, then CSRRC vcsr with 0x2 -> 0x5 (vxrm=2, vxsat=1)
        dut.io.rvv.get.vxrm.poke(3.U)
        dut.io.rvv.get.vxsat.poke(true.B)
        val r3 = issueVcsrOp(CsrOp.CSRRC, 0x00f, 2, BigInt(2))
        assert(r3.rd == 7, s"vcsr before CSRRC must read 7, got ${r3.rd}")
        assert(
          r3.vxrmValid && r3.vxrm == 2,
          s"vcsr CSRRC 0x2 must set vxrm=2, got valid=${r3.vxrmValid} bits=${r3.vxrm}"
        )
        assert(
          r3.vxsatValid && r3.vxsat == 1,
          s"vcsr CSRRC 0x2 must keep vxsat=1, got valid=${r3.vxsatValid} bits=${r3.vxsat}"
        )
        assert(
          r3.traceValid && r3.traceData == 5,
          s"vcsr CSRRC 0x2 trace must be 0x5, got valid=${r3.traceValid} data=0x${r3.traceData.toString(16)}"
        )

        // Direct vxrm (0x00a) write exercises the non-vcsr localWdata arm without pulsing vxsat
        val rDirectVxrm = issueVcsrOp(CsrOp.CSRRW, 0x00a, 5, BigInt("fffffff1", 16))
        assert(rDirectVxrm.rd == 3)
        assert(rDirectVxrm.vxrmValid && rDirectVxrm.vxrm == 1)
        assert(!rDirectVxrm.vxsatValid)
        assert(rDirectVxrm.traceValid && rDirectVxrm.traceData == 1)
      }

      // 8. mcountinhibit CY and IR without programmable counters
      {
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.reset.poke(false.B)
        initDut(dut)
        dut.clock.step()

        // Check reset value, writable-bit masking, and inhibition of both counters
        assert(accessCsr(dut, CsrAddress.MCOUNTINHIBIT) == 0)
        assert(accessCsr(dut, CsrAddress.MCOUNTINHIBIT, Some(BigInt("ffffffff", 16))) == 5)
        val cycles = accessCsr(dut, CsrAddress.MCYCLE)
        dut.counters.nRetired.poke(2.U)
        dut.clock.step(3)
        dut.counters.nRetired.poke(0.U)
        assert(accessCsr(dut, CsrAddress.MCYCLE) == cycles)
        assert(accessCsr(dut, CsrAddress.MINSTRET) == 0)

        // Counter writes remain effective while counting is inhibited
        accessCsr(dut, CsrAddress.MCYCLE, Some(10))
        accessCsr(dut, CsrAddress.MINSTRET, Some(20))
        assert(accessCsr(dut, CsrAddress.MCYCLE) == 10)
        assert(accessCsr(dut, CsrAddress.MINSTRET) == 20)

        // Clear CY independently while IR keeps retirement count frozen
        accessCsr(dut, CsrAddress.MCOUNTINHIBIT, Some(4))
        dut.counters.nRetired.poke(2.U)
        dut.clock.step(3)
        dut.counters.nRetired.poke(0.U)
        assert(accessCsr(dut, CsrAddress.MCYCLE) > 10)
        assert(accessCsr(dut, CsrAddress.MINSTRET) == 20)

        // Unfreezing instruction is excluded from retirement
        accessCsr(dut, CsrAddress.MCOUNTINHIBIT, Some(1))
        dut.counters.nRetired.poke(1.U)
        dut.clock.step()
        dut.io.csr.out.value(6).expect(20.U)
        dut.counters.nRetired.poke(2.U)
        dut.clock.step()
        dut.counters.nRetired.poke(0.U)
        assert(accessCsr(dut, CsrAddress.MINSTRET) == 22)
        val frozenCycles = accessCsr(dut, CsrAddress.MCYCLE)

        // Freezing instruction still retires under previous IR setting
        accessCsr(dut, CsrAddress.MCOUNTINHIBIT, Some(5))
        dut.counters.nRetired.poke(1.U)
        dut.clock.step()
        dut.counters.nRetired.poke(2.U)
        dut.clock.step(3)
        dut.counters.nRetired.poke(0.U)
        assert(accessCsr(dut, CsrAddress.MINSTRET) == 23)
        assert(accessCsr(dut, CsrAddress.MCYCLE) == frozenCycles)
      }
    }
  }

  "CSR Operations (RV64)" in {
    val p64 = new Parameters(xlen = 64)
    p64.enableFloat = false
    p64.enableRvv = false
    p64.enableVme = false
    simulate(new CsrPmuHarness(p64)) { dut =>
      dut.io.csr.in.value.foreach(_.poke(0.U))
      dut.io.req.valid.poke(false.B)
      dut.io.req.bits.addr.poke(0.U)
      dut.io.req.bits.index.poke(CsrAddress.RESERVED.asUInt)
      dut.io.req.bits.op.poke(CsrOp.CSRRW)
      dut.io.req.bits.rs1.poke(0.U)
      dut.io.rs1.valid.poke(true.B)
      dut.io.rs1.data.poke(0.U)
      dut.io.bru.in.mode.valid.poke(false.B)
      dut.io.bru.in.mode.bits.poke(CsrMode.Machine)
      dut.io.bru.in.mcause.valid.poke(false.B)
      dut.io.bru.in.mcause.bits.poke(0.U)
      dut.io.bru.in.mepc.valid.poke(false.B)
      dut.io.bru.in.mepc.bits.poke(0.U)
      dut.io.bru.in.mtval.valid.poke(false.B)
      dut.io.bru.in.mtval.bits.poke(0.U)
      dut.io.bru.in.halt.poke(false.B)
      dut.io.bru.in.fault.poke(false.B)
      dut.counters.nRetired.poke(0.U)
      dut.io.irq.poke(false.B)
      dut.io.dm.debug_req.poke(false.B)
      dut.io.dm.resume_req.poke(false.B)
      dut.io.dm.current_pc.poke(0.U)
      dut.io.dm.next_pc.poke(0.U)
      dut.io.timer_irq.poke(false.B)
      dut.io.software_irq.poke(false.B)
      dut.clock.step()

      def csrWrite64(index: Int, data: BigInt): Unit = {
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRW)
        dut.io.req.bits.index.poke(index.U)
        dut.io.req.bits.addr.poke(0.U)
        dut.io.req.bits.rs1.poke(5.U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.rs1.data.poke(data.U)
        dut.clock.step()
      }

      def csrRead64(index: Int): BigInt = {
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(CsrOp.CSRRS)
        dut.io.req.bits.index.poke(index.U)
        dut.io.req.bits.addr.poke(5.U)
        dut.io.req.bits.rs1.poke(0.U)
        dut.io.rs1.data.poke(0.U)
        dut.clock.step()
        val res = dut.io.rd.bits.data.peek().litValue
        dut.io.req.valid.poke(false.B)
        dut.clock.step()
        res
      }

      csrWrite64(0x320, BigInt("ffffffffffffffff", 16))
      assert(csrRead64(0x320) == 5, "RV64 mcountinhibit must WARL-mask to 0x5")

      val fullCy = BigInt("1122334455667788", 16)
      val fullIr = BigInt("99aabbccddeeff00", 16)
      csrWrite64(0xb00, fullCy)
      csrWrite64(0xb02, fullIr)
      dut.counters.nRetired.poke(2.U)
      dut.clock.step(4)
      dut.counters.nRetired.poke(0.U)
      assert(csrRead64(0xb00) == fullCy, "RV64 mcycle must freeze when CY=1")
      assert(csrRead64(0xb02) == fullIr, "RV64 minstret must freeze when IR=1")
    }
  }

  "BRU Operations" in {
    simulate(new Bru(p, first = true)) { dut =>
      def resetBru(): Unit = {
        dut.reset.poke(true.B)
        dut.io.req.valid.poke(false.B)
        dut.io.req.bits.fwd.poke(false.B)
        dut.io.req.bits.op.poke(BruOp.JAL)
        dut.io.req.bits.pc.poke(0.U)
        dut.io.req.bits.target.poke(0.U)
        dut.io.req.bits.link.poke(0.U)
        dut.io.req.bits.inst.poke(0.U)
        dut.io.csr.get.out.mode.poke(CsrMode.Machine)
        dut.io.csr.get.out.mepc.poke(0.U)
        dut.io.csr.get.out.mtvec.poke("h00000100".U)
        dut.io.csr.get.out.interrupt.poke(false.B)
        dut.io.csr.get.out.interrupt_cause.poke(0.U)
        dut.io.csr.get.out.wfi_wakeup.poke(false.B)
        dut.io.rs1.valid.poke(true.B)
        dut.io.rs1.data.poke(0.U)
        dut.io.rs2.valid.poke(true.B)
        dut.io.rs2.data.poke(0.U)
        dut.io.target.data.poke(0.U)
        dut.io.fault_manager.get.valid.poke(false.B)
        dut.io.fault_manager.get.bits.mepc.poke(0.U)
        dut.io.fault_manager.get.bits.mcause.poke(0.U)
        dut.io.fault_manager.get.bits.mtval.poke(0.U)
        dut.io.fault_manager.get.bits.decode.poke(false.B)
        dut.io.fault_manager.get.bits.is_rvv.get.poke(false.B)
        dut.io.fault_manager.get.bits.rob_tag.get.poke(0.U)
        dut.io.fault_manager.get.bits.vstart.get.valid.poke(false.B)
        dut.io.fault_manager.get.bits.vstart.get.bits.poke(0.U)
        dut.io.interrupt.get.valid.poke(false.B)
        dut.io.interrupt.get.bits.poke(0.U)
        dut.clock.step()
        dut.reset.poke(false.B)
        dut.clock.step()
      }

      // Trap mtval behavior
      {
        resetBru()

        // 1. ECALL must write 0 to mtval
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(BruOp.ECALL)
        dut.io.req.bits.pc.poke("h00000200".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(dut.io.csr.get.in.mcause.valid.peek().litToBoolean)
        assert(dut.io.csr.get.in.mcause.bits.peek().litValue == 11)
        assert(
          dut.io.csr.get.in.mtval.valid.peek().litToBoolean,
          "ECALL must assert mtval.valid"
        )
        assert(
          dut.io.csr.get.in.mtval.bits.peek().litValue == 0,
          s"ECALL must write 0 to mtval, got 0x${dut.io.csr.get.in.mtval.bits.peek().litValue.toString(16)}"
        )

        // 2. EBREAK must write 0 to mtval
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(BruOp.EBREAK)
        dut.io.req.bits.pc.poke("h00000204".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        assert(dut.io.csr.get.in.mcause.valid.peek().litToBoolean)
        assert(dut.io.csr.get.in.mcause.bits.peek().litValue == 25)
        assert(
          dut.io.csr.get.in.mtval.valid.peek().litToBoolean,
          "EBREAK must assert mtval.valid"
        )
        assert(
          dut.io.csr.get.in.mtval.bits.peek().litValue == 0,
          s"EBREAK must write 0 to mtval, got 0x${dut.io.csr.get.in.mtval.bits.peek().litValue.toString(16)}"
        )

        // 3. Dispatch-injected BruOp.INTERRUPT traps with latched cause, mepc, mtval = 0, no rd write
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(BruOp.JAL)
        dut.io.req.bits.link.poke(1.U)
        dut.io.req.bits.pc.poke("h00000208".U)
        dut.io.req.bits.target.poke("h00000220".U)
        dut.io.interrupt.get.valid.poke(true.B)
        dut.io.interrupt.get.bits.poke("h0000020c".U)
        dut.io.csr.get.out.interrupt_cause.poke("h80000007".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.interrupt.get.valid.poke(false.B)
        dut.io.csr.get.out.interrupt_cause.poke(0.U)
        dut.io.interlock.get.expect(true.B)
        dut.io.taken.valid.expect(true.B)
        dut.io.taken.bits.expect("h00000100".U)
        dut.io.rd.valid.expect(false.B)
        dut.io.csr.get.in.mepc.valid.expect(true.B)
        dut.io.csr.get.in.mepc.bits.expect("h0000020c".U)
        assert(dut.io.csr.get.in.mcause.valid.peek().litToBoolean)
        assert(dut.io.csr.get.in.mcause.bits.peek().litValue == BigInt("80000007", 16))
        assert(
          dut.io.csr.get.in.mtval.valid.peek().litToBoolean,
          "Interrupt entry must assert mtval.valid"
        )
        assert(
          dut.io.csr.get.in.mtval.bits.peek().litValue == 0,
          s"Interrupt entry must write 0 to mtval, got 0x${dut.io.csr.get.in.mtval.bits.peek().litValue.toString(16)}"
        )
        dut.clock.step()

        // 4. FaultManager exception must forward fault_manager.mtval
        dut.io.fault_manager.get.valid.poke(true.B)
        dut.io.fault_manager.get.bits.mepc.poke("h00000300".U)
        dut.io.fault_manager.get.bits.mcause.poke(2.U)
        dut.io.fault_manager.get.bits.mtval.poke("hdeadbeef".U)
        assert(dut.io.csr.get.in.mtval.valid.peek().litToBoolean)
        assert(dut.io.csr.get.in.mtval.bits.peek().litValue == BigInt("deadbeef", 16))
        dut.io.fault_manager.get.valid.poke(false.B)
      }

      // WFI entry and non-interrupt vs interrupt wakeup
      {
        resetBru()

        // 1. WFI entry interlocks dispatch without taking a branch on entry, then latches wfi
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(BruOp.WFI)
        dut.io.req.bits.link.poke(0.U)
        dut.io.req.bits.pc.poke("h00000200".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.io.wfi.get.valid.expect(false.B)
        dut.io.interlock.get.expect(true.B)
        dut.io.taken.valid.expect(false.B)

        // Next cycle: wfi state is latched in Bru with pc + 4
        dut.clock.step()
        dut.io.wfi.get.valid.expect(true.B)
        dut.io.wfi.get.bits.expect("h00000204".U)
        dut.io.taken.valid.expect(false.B)

        // 2. Non-interrupt wakeup from WFI resumes at pc + 4 with no CSR writes
        dut.io.csr.get.out.wfi_wakeup.poke(true.B)
        dut.io.taken.valid.expect(true.B)
        dut.io.taken.bits.expect("h00000204".U)
        dut.io.csr.get.in.mepc.valid.expect(false.B)
        dut.io.csr.get.in.mcause.valid.expect(false.B)
        dut.clock.step()
        dut.io.csr.get.out.wfi_wakeup.poke(false.B)
        dut.io.wfi.get.valid.expect(false.B)
        dut.io.taken.valid.expect(false.B)

        // 3. Wakeup from WFI with interrupt emits no wakeup branch on cycle T,
        //    and takes a single BruOp.INTERRUPT branch to mtvec on cycle T+1
        dut.io.req.valid.poke(true.B)
        dut.io.req.bits.op.poke(BruOp.WFI)
        dut.io.req.bits.pc.poke("h00000210".U)
        dut.clock.step()
        dut.io.req.valid.poke(false.B)
        dut.clock.step()
        dut.io.wfi.get.valid.expect(true.B)
        dut.io.wfi.get.bits.expect("h00000214".U)

        dut.io.csr.get.out.wfi_wakeup.poke(true.B)
        dut.io.csr.get.out.interrupt.poke(true.B)
        dut.io.csr.get.out.interrupt_cause.poke("h8000000b".U)
        dut.io.interrupt.get.valid.poke(true.B)
        dut.io.interrupt.get.bits.poke("h00000214".U)
        dut.io.taken.valid.expect(false.B)
        dut.clock.step()

        dut.io.csr.get.out.wfi_wakeup.poke(false.B)
        dut.io.csr.get.out.interrupt.poke(false.B)
        dut.io.csr.get.out.interrupt_cause.poke(0.U)
        dut.io.interrupt.get.valid.poke(false.B)
        dut.io.wfi.get.valid.expect(false.B)
        dut.io.taken.valid.expect(true.B)
        dut.io.taken.bits.expect("h00000100".U)
        dut.io.csr.get.in.mepc.valid.expect(true.B)
        dut.io.csr.get.in.mepc.bits.expect("h00000214".U)
        dut.io.csr.get.in.mcause.valid.expect(true.B)
        dut.io.csr.get.in.mcause.bits.expect("h8000000b".U)
        dut.io.csr.get.in.mtval.valid.expect(true.B)
        dut.io.csr.get.in.mtval.bits.expect(0.U)
        dut.clock.step()
        dut.io.taken.valid.expect(false.B)
      }
    }
  }
}
