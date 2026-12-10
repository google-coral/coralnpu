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

      // Pending interrupt blocks dispatch, waits for drain, and injects interruptReq
      {
        DispatchTestUtils.initialize(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.addr.poke("h00000200".U)
        dut.io.inst(0).bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.lsuActive.poke(true.B)
        dut.io.retirement_buffer_empty.poke(false.B)

        // Straight-line instruction is stalled and interrupt waits while in-flight work drains.
        dut.io.interrupt.poke(true.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.alu(0).valid.expect(false.B)
        dut.io.interruptReq.valid.expect(false.B)

        dut.io.lsuActive.poke(false.B)
        dut.io.interruptReq.valid.expect(false.B)

        // Once drained, interruptReq fires with the next unexecuted instruction PC.
        dut.io.retirement_buffer_empty.poke(true.B)
        dut.io.interruptReq.valid.expect(true.B)
        dut.io.interruptReq.bits.expect("h00000200".U)

        // Multi-cycle x0-destination Float / DVU ops still busy block interruptReq
        // even with scoreboards clear and ROB empty.
        dut.io.float.foreach { flt =>
          flt.ready.poke(false.B)
          dut.io.interruptReq.valid.expect(false.B)
          flt.ready.poke(true.B)
        }
        dut.io.dvu(0).ready.poke(false.B)
        dut.io.interruptReq.valid.expect(false.B)
        dut.io.dvu(0).ready.poke(true.B)
        dut.io.interruptReq.valid.expect(true.B)

        // WFI wakeup injects interruptReq at wfi.bits without requiring inst(0).valid.
        dut.io.inst(0).valid.poke(false.B)
        dut.io.wfi.valid.poke(true.B)
        dut.io.wfi.bits.poke("h00000204".U)
        dut.io.interruptReq.valid.expect(true.B)
        dut.io.interruptReq.bits.expect("h00000204".U)

        // Debug/core halt blocks interruptReq.
        dut.io.halted.poke(true.B)
        dut.io.interruptReq.valid.expect(false.B)
      }

      // WFI waits for coreIdle and retirement_buffer_empty before dispatching
      {
        DispatchTestUtils.initialize(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke("h10500073".U) // wfi
        dut.io.inst(0).ready.expect(true.B)

        dut.io.scoreboard.regd.poke(1.U)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.scoreboard.regd.poke(0.U)

        dut.io.lsuActive.poke(true.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.lsuActive.poke(false.B)

        dut.io.dvu(0).ready.poke(false.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.dvu(0).ready.poke(true.B)

        dut.io.float.foreach { flt =>
          flt.ready.poke(false.B)
          dut.io.inst(0).ready.expect(false.B)
          flt.ready.poke(true.B)
        }

        dut.io.retirement_buffer_empty.poke(false.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.retirement_buffer_empty.poke(true.B)
        dut.io.inst(0).ready.expect(true.B)
      }
    }
  }
}
