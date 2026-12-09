package coralnpu

import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import org.scalatest.freespec.AnyFreeSpec

class DispatchLsuInterlockSpec extends AnyFreeSpec with ChiselSim {
  "DispatchV2 Interlocks" in {
    val p = new Parameters()
    simulate(new DispatchV2(p)) { dut =>
      // LSU capacity gates only memory instructions
      {
        DispatchTestUtils.initialize(dut, p)
        dut.io.lsuActive.poke(false.B)
        dut.io.fetchActive.poke(false.B)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.lsuQueueCapacity.poke(0.U)
        dut.io.inst(0).ready.expect(true.B)

        // Scalar lane can follow final load admission, next load must wait.
        dut.io.inst(0).bits.inst.poke(0x52083.U) // lw x1, 0(x10)
        dut.io.inst(1).valid.poke(true.B)
        dut.io.inst(1).bits.inst.poke(0x113.U) // addi x2, x0, 0
        dut.io.inst(2).valid.poke(true.B)
        dut.io.inst(2).bits.inst.poke(0x52183.U) // lw x3, 0(x10)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.inst(1).ready.expect(false.B)
        dut.io.lsuQueueCapacity.poke(1.U)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(true.B)
        dut.io.inst(2).ready.expect(false.B)
        dut.io.lsuQueueCapacity.poke(2.U)
        dut.io.inst(2).ready.expect(true.B)
      }

      // fetchActive gates mpause, ebreak, and wfi but not fence.i
      {
        DispatchTestUtils.initialize(dut, p)
        dut.io.lsuActive.poke(false.B)
        dut.io.fetchActive.poke(false.B)
        dut.io.inst(0).valid.poke(true.B)

        for (inst <- Seq("h08000073".U, "h00100073".U, "h10500073".U)) {
          dut.io.inst(0).bits.inst.poke(inst)
          dut.io.fetchActive.poke(true.B)
          dut.io.inst(0).ready.expect(false.B)
          dut.io.fetchActive.poke(false.B)
          dut.io.inst(0).ready.expect(true.B)
        }

        // fence.i drains LSU/ROB via lsuActive/lsu.io.flush, not fetchActive.
        dut.io.inst(0).bits.inst.poke("h0000100f".U)
        dut.io.fetchActive.poke(true.B)
        dut.io.inst(0).ready.expect(true.B)
      }

      // io.jump reports only jal and jalr
      {
        DispatchTestUtils.initialize(dut, p)
        dut.io.lsuActive.poke(false.B)
        dut.io.fetchActive.poke(false.B)
        dut.io.inst(0).valid.poke(true.B)

        // mpause, ebreak, ecall, mret, wfi, fence.i must not mark io.jump for ROB continuity check.
        for (
          inst <- Seq(
            "h08000073".U, // mpause
            "h00100073".U, // ebreak
            "h00000073".U, // ecall
            "h30200073".U, // mret
            "h10500073".U, // wfi
            "h0000100f".U  // fence.i
          )
        ) {
          dut.io.inst(0).bits.inst.poke(inst)
          dut.io.jump(0).expect(false.B)
        }

        // jal and jalr must report io.jump.
        for (
          inst <- Seq(
            "h0000006f".U, // jal x0, 0
            "h00000067".U  // jalr x0, 0(x0)
          )
        ) {
          dut.io.inst(0).bits.inst.poke(inst)
          dut.io.jump(0).expect(true.B)
        }
      }
    }
  }
}
