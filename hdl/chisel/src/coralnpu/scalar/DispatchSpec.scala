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

class DispatchSpec extends AnyFreeSpec with ChiselSim {
  private def resetDut(dut: DispatchV2, p: Parameters): Unit = {
    dut.io.halted.poke(false.B)
    dut.io.wfi.valid.poke(false.B)
    dut.io.wfi.bits.poke(0.U)
    dut.io.interrupt.poke(false.B)
    dut.io.interlock.poke(false.B)
    dut.io.lsuActive.poke(false.B)
    dut.io.fetchActive.poke(false.B)
    dut.io.branchTaken.poke(false.B)
    dut.io.scoreboard.regd.poke(0.U)
    dut.io.scoreboard.comb.poke(0.U)
    dut.io.lsuQueueCapacity.poke(p.instructionLanes.U)
    dut.io.retirement_buffer_nSpace.poke(p.retirementBufferSize.U)
    dut.io.retirement_buffer_empty.poke(true.B)
    dut.io.retirement_buffer_trap_pending.poke(false.B)
    dut.io.single_step.poke(false.B)
    dut.io.debug_mode.poke(false.B)
    for (i <- 0 until p.instructionLanes) {
      dut.io.jalrTarget(i).data.poke(0.U)
      dut.io.inst(i).valid.poke(false.B)
      dut.io.inst(i).bits.addr.poke((4 * i).U)
      dut.io.inst(i).bits.inst.poke(0x00000013L.U)
      dut.io.inst(i).bits.brchFwd.poke(false.B)
      dut.io.lsu(i).ready.poke(true.B)
      dut.io.mlu(i).ready.poke(true.B)
      dut.io.dvu(i).ready.poke(true.B)
    }
    dut.io.rvv.foreach(_.foreach(_.ready.poke(true.B)))
    dut.io.rvvIdle.foreach(_.poke(true.B))
    dut.io.rvvQueueCapacity.foreach(_.poke(p.instructionLanes.U))
    dut.io.lsuFfLoadActive.foreach(_.poke(false.B))
    dut.io.mstatusMs.foreach(_.poke(1.U))
    dut.io.float.foreach(_.ready.poke(true.B))
    dut.io.csrFrm.foreach(_.poke(0.U))
    dut.io.fscoreboard.foreach(_.poke(0.U))
    dut.io.rvvState.foreach { state =>
      state.valid.poke(true.B)
      state.bits.vl.poke(4.U)
      state.bits.vstart.poke(0.U)
      state.bits.ma.poke(false.B)
      state.bits.ta.poke(false.B)
      state.bits.xrm.poke(0.U)
      state.bits.sew.poke(0.U)
      state.bits.lmul.poke(0.U)
      state.bits.lmul_orig.poke(0.U)
      state.bits.vill.poke(false.B)
      state.bits.altfmt.foreach(_.poke(false.B))
      state.bits.mtype.foreach(_.poke(0.U))
      state.bits.mtwiden.foreach(_.poke(3.U))
      state.bits.tm.foreach(_.poke(0.U))
      state.bits.tk.foreach(_.poke(0.U))
    }
    dut.reset.poke(true.B)
    dut.clock.step()
    dut.reset.poke(false.B)
  }

  "DispatchV2 Default Operations" in {
    val p = new Parameters()
    simulate(new DispatchV2(p)) { dut =>
      // Conditional branch with misaligned target dispatches to Bru without a decode fault.
      {
        resetDut(dut, p)

        // Lane 0: beq x0, x0, .+2 (0x00000163). With the ROB empty it dispatches to Bru, which
        // decides whether the branch is taken and therefore whether it traps.
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(0x00000163L.U)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.bxxFault(0).expect(false.B)
        dut.io.bru(0).valid.expect(true.B)

        // The branch waits while the ROB still holds older instructions.
        dut.io.retirement_buffer_empty.poke(false.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.bru(0).valid.expect(false.B)

        // The branch dispatches from lane 0 only: behind a nop in lane 0 it waits in lane 1.
        dut.io.retirement_buffer_empty.poke(true.B)
        dut.io.inst(0).bits.inst.poke(0x13.U) // addi x0, x0, 0
        dut.io.inst(1).valid.poke(true.B)
        dut.io.inst(1).bits.inst.poke(0x00000163L.U)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(false.B)
        dut.io.bxxFault(1).expect(false.B)
      }

      // LSU capacity gates only memory instructions.
      {
        resetDut(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.lsuQueueCapacity.poke(0.U)
        dut.io.inst(0).ready.expect(true.B)

        // Scalar lane can follow final load admission; next load must wait.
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

      // fetchActive gates mpause, ebreak, and wfi but not fence.i.
      {
        resetDut(dut, p)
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

      // io.jump reports only jal and jalr.
      {
        resetDut(dut, p)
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

      // Scalar scoreboard ignores x0 dependencies.
      {
        resetDut(dut, p)
        dut.io.inst.foreach { inst =>
          inst.valid.poke(true.B)
          inst.bits.inst.poke(0x13.U) // addi x0, x0, 0
        }
        dut.io.inst.foreach(_.ready.expect(true.B))
        dut.io.inst.last.bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.inst.last.ready.expect(true.B)

        // Even if bit 0 of scoreboard inputs were driven high, x0 reads do not stall.
        dut.io.scoreboard.regd.poke(1.U)
        dut.io.scoreboard.comb.poke(1.U)
        dut.io.inst(0).bits.inst.poke(0x00002103L.U) // lw x2, 0(x0)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst.last.ready.expect(true.B)
      }

      // Pending interrupt blocks dispatch, waits for drain, and injects interruptReq.
      {
        resetDut(dut, p)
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

        // Multi-cycle x0-destination DVU ops still busy block interruptReq
        // even with scoreboards clear and ROB empty.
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

      // WFI waits for coreIdle and retirement_buffer_empty before dispatching.
      {
        resetDut(dut, p)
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

        dut.io.retirement_buffer_empty.poke(false.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.retirement_buffer_empty.poke(true.B)
        dut.io.inst(0).ready.expect(true.B)
      }
    }
  }

  "DispatchV2 RV64 Operations" in {
    val p64 = new Parameters(xlen = 64)
    p64.enableFloat = false
    p64.enableRvv = false
    p64.enableVme = false
    simulate(new DispatchV2(p64)) { dut =>
      // Reject all RV32-only high-half CSRs when xlen is 64.
      {
        resetDut(dut, p64)

        def csrrsX1X0(csr: Int): Long =
          ((csr.toLong & 0xfffL) << 20) | (2L << 12) | (1L << 7) | 0x73L

        // RV64 valid base CSRs: mstatus, mcycle, minstret, cycle, instret.
        for (csr <- Seq(0x300, 0xb00, 0xb02, 0xc00, 0xc02)) {
          dut.io.inst(0).valid.poke(true.B)
          dut.io.inst(0).bits.inst.poke(csrrsX1X0(csr).U(32.W))
          assert(
            dut.io.csr.valid.peek().litToBoolean && !dut.io.csrFault(0).peek().litToBoolean,
            s"CSR 0x${csr.toHexString} must be valid on RV64"
          )
        }

        // RV32-only high-half CSRs must fault on RV64: mstatush, mcycleh, minstreth, cycleh,
        // instreth.
        for (csr <- Seq(0x310, 0xb80, 0xb82, 0xc80, 0xc82)) {
          dut.io.inst(0).valid.poke(true.B)
          dut.io.inst(0).bits.inst.poke(csrrsX1X0(csr).U(32.W))
          assert(
            !dut.io.csr.valid.peek().litToBoolean && dut.io.csrFault(0).peek().litToBoolean,
            s"RV32-only CSR 0x${csr.toHexString} must raise csrFault on RV64"
          )
        }
      }
    }
  }

  "DispatchV2 RVV VME and Float Operations" in {
    val p = new Parameters()
    p.enableRvv = true
    p.enableVme = true
    p.enableFloat = true
    simulate(new DispatchV2(p)) { dut =>
      // RVV capacity gates only vector instructions.
      {
        resetDut(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.rvvQueueCapacity.get.poke(0.U)
        dut.io.inst(0).ready.expect(true.B)

        // Scalar lane can follow final vector admission; next vector must wait.
        dut.io.inst(0).bits.inst.poke(0x02000157.U) // vadd.vv v2, v0, v0
        dut.io.inst(1).valid.poke(true.B)
        dut.io.inst(1).bits.inst.poke(0x93.U)
        dut.io.inst(2).valid.poke(true.B)
        dut.io.inst(2).bits.inst.poke(0x020001d7.U) // vadd.vv v3, v0, v0
        dut.io.inst(0).ready.expect(false.B)
        dut.io.inst(1).ready.expect(false.B)
        dut.io.rvvQueueCapacity.get.poke(1.U)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(true.B)
        dut.io.inst(2).ready.expect(false.B)
        dut.io.rvvQueueCapacity.get.poke(2.U)
        dut.io.inst(2).ready.expect(true.B)
      }

      // Vector, matrix, and float non-scalar-rd ops do not cause false scalar stalls.
      {
        resetDut(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(1).valid.poke(true.B)

        // Tile op vtzero mt4 (inst[11:7] = 8) followed by scalar WAW/RAW on x8 dual-issues.
        dut.io.inst(0).bits.inst.poke(0x43e06457L.U) // vtzero mt4 (encoded rd = 8)
        dut.io.inst(1).bits.inst.poke(0x02a00413L.U) // addi x8, x0, 42 (WAW on x8)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(true.B)

        dut.io.inst(1).bits.inst.poke(0x00140293L.U) // addi x5, x8, 1 (RAW on x8)
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(true.B)

        // Vector op vadd.vv v8, v0, v0 (inst[11:7] = 8) followed by scalar WAW/RAW on x8
        // dual-issues.
        dut.io.inst(0).bits.inst.poke(0x02000457L.U) // vadd.vv v8, v0, v0
        dut.io.inst(1).bits.inst.poke(0x02a00413L.U) // addi x8, x0, 42
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(true.B)

        // Vector op writing scalar rd (vmv.x.s x8, v2) must still stall scalar WAW/RAW on x8.
        dut.io.inst(0).bits.inst.poke(0x42202457L.U) // vmv.x.s x8, v2
        dut.io.inst(1).bits.inst.poke(0x02a00413L.U) // addi x8, x0, 42
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(false.B)

        dut.io.inst(1).bits.inst.poke(0x00140293L.U) // addi x5, x8, 1
        dut.io.inst(0).ready.expect(true.B)
        dut.io.inst(1).ready.expect(false.B)

        // Float op writing frd (fadd.s f8, f1, f2) does not WAW-stall when scalar x8 is in-flight,
        // whereas fmv.x.w x8, f1 (scalar_rd = true) does stall.
        dut.io.inst(1).valid.poke(false.B)
        dut.io.scoreboard.comb.poke((1 << 8).U)
        dut.io.inst(0).bits.inst.poke(0x00208453L.U) // fadd.s f8, f1, f2
        dut.io.inst(0).ready.expect(true.B)

        dut.io.inst(0).bits.inst.poke(0xe0008453L.U) // fmv.x.w x8, f1
        dut.io.inst(0).ready.expect(false.B)
      }

      // Busy FPU blocks interrupt injection and WFI dispatch even with scoreboards and ROB clear.
      {
        resetDut(dut, p)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.addr.poke("h00000200".U)
        dut.io.inst(0).bits.inst.poke(0x93.U) // addi x1, x0, 0
        dut.io.interrupt.poke(true.B)
        dut.io.interruptReq.valid.expect(true.B)

        dut.io.float.get.ready.poke(false.B)
        dut.io.interruptReq.valid.expect(false.B)
        dut.io.float.get.ready.poke(true.B)
        dut.io.interruptReq.valid.expect(true.B)

        dut.io.interrupt.poke(false.B)
        dut.io.inst(0).bits.inst.poke("h10500073".U) // wfi
        dut.io.inst(0).ready.expect(true.B)
        dut.io.float.get.ready.poke(false.B)
        dut.io.inst(0).ready.expect(false.B)
        dut.io.float.get.ready.poke(true.B)
        dut.io.inst(0).ready.expect(true.B)
      }
    }
  }
}
