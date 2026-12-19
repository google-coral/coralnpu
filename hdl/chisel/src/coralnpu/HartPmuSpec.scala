package coralnpu

import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec

class HartPmuSpec extends AnyFreeSpec with ChiselSim {
  private def initDut(dut: HartPmu): Unit = {
    dut.io.csr.request.valid.poke(false.B)
    dut.io.csr.request.bits.address.poke(0.U)
    dut.io.csr.request.bits.op.poke(CsrOp.CSRRW)
    dut.io.csr.request.bits.operand.poke(0.U)
    dut.io.csr.request.bits.write.poke(false.B)
    dut.io.csr.stopCycle.poke(false.B)
    dut.io.events.nRetired.poke(0.U)
    dut.clock.step()
  }

  // Writes commit directly at PMU boundary
  private def writeCsr(
    dut: HartPmu,
    address: CsrAddress.Type,
    value: BigInt
  ): Unit = {
    dut.io.csr.request.valid.poke(true.B)
    dut.io.csr.request.bits.address.poke(address.litValue.U)
    dut.io.csr.request.bits.op.poke(CsrOp.CSRRW)
    dut.io.csr.request.bits.operand.poke(value.U)
    dut.io.csr.request.bits.write.poke(true.B)
    dut.clock.step()
    dut.io.csr.request.bits.write.poke(false.B)
  }

  for (xlen <- Seq(32, 64)) {
    s"RV$xlen PMU retirement forwarding and reset" in {
      val p = new Parameters(xlen = xlen)
      simulate(new HartPmu(p)) { dut =>
        initDut(dut)

        // A counter write wins over the concurrent cycle increment
        writeCsr(dut, CsrAddress.MCYCLE, 99)
        dut.io.csr.status.cycle.expect(99.U)
        dut.clock.step()
        dut.io.csr.status.cycle.expect(100.U)
        writeCsr(dut, CsrAddress.MCOUNTINHIBIT, 1)

        // Counter writes suppress retirement of the writing instruction
        writeCsr(dut, CsrAddress.MINSTRET, 64)
        dut.io.events.nRetired.poke(1.U)
        dut.clock.step()
        dut.io.csr.status.instret.expect(64.U)

        // RMW uses forwarded retirement, host status still exposes stored count
        dut.io.events.nRetired.poke(2.U)
        dut.io.csr.request.bits.address.poke(CsrAddress.MINSTRET.litValue.U)
        dut.io.csr.request.bits.op.poke(CsrOp.CSRRS)
        dut.io.csr.request.bits.operand.poke(8.U)
        dut.io.csr.request.bits.write.poke(true.B)
        dut.io.csr.status.instret.expect(64.U)
        dut.io.csr.response.readData.expect(66.U)
        dut.io.csr.response.writeData.expect(74.U)
        dut.clock.step()
        dut.io.csr.status.instret.expect(74.U)
        dut.io.csr.request.bits.write.poke(false.B)
        dut.io.events.nRetired.poke(1.U)
        dut.clock.step()
        dut.io.csr.status.instret.expect(74.U)

        if (xlen == 32) {
          // Partial writes preserve retirement from older instructions in untouched half
          dut.io.events.nRetired.poke(0.U)
          writeCsr(dut, CsrAddress.MINSTRETH, 0)
          writeCsr(dut, CsrAddress.MINSTRET, BigInt("ffffffff", 16))
          dut.clock.step()
          dut.io.events.nRetired.poke(1.U)
          writeCsr(dut, CsrAddress.MINSTRET, 7)
          dut.io.csr.status.instret.expect(((BigInt(1) << 32) | 7).U)
          dut.clock.step()
          dut.io.csr.status.instret.expect(((BigInt(1) << 32) | 7).U)

          dut.io.events.nRetired.poke(2.U)
          writeCsr(dut, CsrAddress.MINSTRETH, 3)
          dut.io.csr.status.instret.expect(((BigInt(3) << 32) | 9).U)
          dut.clock.step()
          dut.io.csr.status.instret.expect(((BigInt(3) << 32) | 9).U)
        }

        // Reset overrides writes and retirement, clearing delayed controls too
        dut.io.csr.request.bits.write.poke(true.B)
        dut.io.events.nRetired.poke(3.U)
        dut.reset.poke(true.B)
        dut.clock.step()
        dut.io.csr.status.cycle.expect(0.U)
        dut.io.csr.status.instret.expect(0.U)
        dut.io.csr.request.bits.write.poke(false.B)
        dut.io.events.nRetired.poke(1.U)
        dut.reset.poke(false.B)
        dut.clock.step()
        dut.io.csr.status.cycle.expect(1.U)
        dut.io.csr.status.instret.expect(1.U)
      }
    }
  }
}
