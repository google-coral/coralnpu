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
  private def csrInst(csr: Int, rs1: Int, funct3: Int, rd: Int): Long =
    ((csr.toLong & 0xfffL) << 20) | ((rs1.toLong & 0x1fL) << 15) |
      ((funct3.toLong & 0x7L) << 12) | ((rd.toLong & 0x1fL) << 7) | 0x73L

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

  private def checkPmuCsrs(dut: DispatchV2, p: Parameters): Unit = {
    resetDut(dut, p)
    dut.io.inst(0).valid.poke(true.B)

    def check(address: Int, funct3: Int, source: Int, supported: Boolean): Unit = {
      dut.io.inst(0).bits.inst.poke(csrInst(address, source, funct3, 1).U(32.W))
      dut.io.csr.valid.expect(supported.B)
      dut.io.csrFault(0).expect((!supported).B)
    }

    // Check range boundaries, alias permissions and XLEN-dependent high halves
    val registers = Seq(
      (CsrAddress.MCYCLE, false, false),
      (CsrAddress.MINSTRET, false, false),
      (CsrAddress.CYCLE, true, false),
      (CsrAddress.INSTRET, true, false),
      (CsrAddress.MCYCLEH, false, true),
      (CsrAddress.MINSTRETH, false, true),
      (CsrAddress.CYCLEH, true, true),
      (CsrAddress.INSTRETH, true, true),
      (CsrAddress.MCOUNTINHIBIT, false, false)
    )
    for {
      (address, readOnly, high) <- registers
      funct3                    <- Seq(1, 2)
    } {
      val supported = (!high || p.xlen == 32) && (!readOnly || funct3 == 2)
      check(address.litValue.toInt, funct3, 0, supported)
    }

    // Source-zero suppression depends on instruction form, not CSR address
    for {
      funct3 <- Seq(1, 2, 3, 5, 6, 7)
      source <- Seq(0, 5)
    } {
      val writes = funct3 == 1 || funct3 == 5 || source != 0
      check(CsrAddress.CYCLE.litValue.toInt, funct3, source, !writes)
    }

    // Reserved time slots and holes between PMU register banks remain illegal
    for (address <- Seq(0xb01, 0xb81, 0xc01, 0xc81, 0xb20, 0xb7f, 0xc7f, 0x321, 0x322)) {
      check(address, 2, 0, false)
    }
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

      // With RVV disabled, vlenb stays on the serializing CSR path rather than the ALU fast path.
      {
        resetDut(dut, p)
        dut.io.retirement_buffer_empty.poke(false.B)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(csrInst(0xc22, 0, 2, 1).U(32.W))
        assert(
          !dut.io.inst(0).ready.peek().litToBoolean && !dut.io.alu(0).valid.peek().litToBoolean,
          "vlenb must wait for ROB empty when RVV is disabled"
        )
        dut.io.retirement_buffer_empty.poke(true.B)
        assert(
          dut.io.csr.valid.peek().litToBoolean && !dut.io.alu(0).valid.peek().litToBoolean,
          "vlenb must use CSR path when RVV is disabled"
        )
      }

      // CSR 0x000 and, with RVV disabled, vcsr (0x00f) raise csrFault(0) and do not dispatch.
      {
        resetDut(dut, p)
        val illegalOps = Seq(
          csrInst(0x000, 0, 2, 5), // csrrs x5, 0x000, x0
          csrInst(0x00f, 0, 2, 5), // csrrs x5, vcsr, x0
          csrInst(0x00f, 6, 1, 0)  // csrrw x0, vcsr, x6
        )
        for (word <- illegalOps) {
          dut.io.inst(0).valid.poke(true.B)
          dut.io.inst(0).bits.inst.poke(word.U(32.W))
          dut.io.csrFault(0).expect(true.B)
          dut.io.csr.valid.expect(false.B)
          dut.io.inst(0).ready.expect(false.B)
          dut.io.rdMark(0).valid.expect(false.B)
        }
      }

      // Debug-mode CSRs (0x7b0..0x7b3) fault in M-mode and dispatch in debug_mode.
      {
        resetDut(dut, p)

        val debugCsrAddrs = Seq(0x7b0, 0x7b1, 0x7b2, 0x7b3)
        for (csrIdx <- debugCsrAddrs) {
          // csrrs x5, csr, x0 (read) and csrrw x0, csr, x6 (write)
          val csrrInst = csrInst(csrIdx, 0, 2, 5).U(32.W)
          val csrwInst = csrInst(csrIdx, 6, 1, 0).U(32.W)

          for (inst <- Seq(csrrInst, csrwInst)) {
            // Outside debug_mode (M-mode): must raise csrFault(0) without dispatching or marking rd.
            dut.io.debug_mode.poke(false.B)
            dut.io.inst(0).valid.poke(true.B)
            dut.io.inst(0).bits.inst.poke(inst)
            dut.io.csrFault(0).expect(true.B)
            dut.io.csr.valid.expect(false.B)
            dut.io.inst(0).ready.expect(false.B)
            dut.io.rdMark(0).valid.expect(false.B)

            // Inside debug_mode: allowed to dispatch cleanly without csrFault(0).
            dut.io.debug_mode.poke(true.B)
            dut.io.csrFault(0).expect(false.B)
            dut.io.csr.valid.expect(true.B)
            dut.io.inst(0).ready.expect(true.B)
          }
        }

        // Trigger CSRs (0x7a0..0x7a2, 0x7a4) remain accessible in M-mode.
        dut.io.debug_mode.poke(false.B)
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(csrInst(0x7a1, 0, 2, 5).U(32.W)) // csrrs x5, tdata1, x0
        dut.io.csrFault(0).expect(false.B)
        dut.io.csr.valid.expect(true.B)
        dut.io.inst(0).ready.expect(true.B)
      }

      // PMU CSR permissions
      checkPmuCsrs(dut, p)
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

        // RV64 valid base CSRs: mstatus, mcycle, minstret, cycle, instret.
        for (csr <- Seq(0x300, 0xb00, 0xb02, 0xc00, 0xc02)) {
          dut.io.inst(0).valid.poke(true.B)
          dut.io.inst(0).bits.inst.poke(csrInst(csr, 0, 2, 1).U(32.W))
          assert(
            dut.io.csr.valid.peek().litToBoolean && !dut.io.csrFault(0).peek().litToBoolean,
            s"CSR 0x${csr.toHexString} must be valid on RV64"
          )
        }

        // RV32-only high-half CSRs must fault on RV64: mstatush, mcycleh, minstreth, cycleh,
        // instreth.
        for (csr <- Seq(0x310, 0xb80, 0xb82, 0xc80, 0xc82)) {
          dut.io.inst(0).valid.poke(true.B)
          dut.io.inst(0).bits.inst.poke(csrInst(csr, 0, 2, 1).U(32.W))
          assert(
            !dut.io.csr.valid.peek().litToBoolean && dut.io.csrFault(0).peek().litToBoolean,
            s"RV32-only CSR 0x${csr.toHexString} must raise csrFault on RV64"
          )
        }
      }

      // PMU CSR permissions
      checkPmuCsrs(dut, p64)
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

      // Pure vlenb reads dispatch to ALU on any lane without draining ROB when RVV is enabled.
      {
        resetDut(dut, p)
        dut.io.retirement_buffer_empty.poke(false.B)

        // All four non-writing vlenb read encodings dispatch to ALU in any lane with ROB non-empty.
        val readFunct3s = Seq(2, 3, 6, 7) // csrrs, csrrc, csrrsi, csrrci
        for (lane <- 0 until p.instructionLanes) {
          for (j <- 0 until p.instructionLanes) {
            dut.io.inst(j).valid.poke(true.B)
            dut.io.inst(j).bits.addr.poke((4 * j).U)
            // Independent addi x(j+1), x0, 0 in other lanes to verify multi-issue.
            dut.io.inst(j).bits.inst.poke((((j + 1) << 7) | 0x13).U(32.W))
          }
          val rd = lane + 10
          for (f3 <- readFunct3s) {
            dut.io.inst(lane).bits.inst.poke(csrInst(0xc22, 0, f3, rd).U(32.W))
            assert(
              dut.io.inst(lane).ready.peek().litToBoolean,
              s"vlenb read (funct3=$f3) must dispatch in lane $lane with ROB non-empty"
            )
            assert(
              dut.io.alu(lane).valid.peek().litToBoolean,
              s"vlenb read (funct3=$f3) must dispatch to ALU in lane $lane"
            )
            assert(
              dut.io.alu(lane).bits.op.peekValue().asBigInt == AluOp.LUI.litValue,
              s"vlenb read must use AluOp.LUI in lane $lane"
            )
            assert(
              dut.io.alu(lane).bits.addr.peek().litValue == rd,
              s"vlenb read rd mismatch in lane $lane"
            )
            assert(
              dut.io.rs2Set(lane).valid.peek().litToBoolean &&
                dut.io.rs2Set(lane).value.peek().litValue == p.rvvVlenb,
              s"vlenb read must drive rs2Set = ${p.rvvVlenb} in lane $lane"
            )
            assert(
              !dut.io.csr.valid.peek().litToBoolean && !dut.io.csrFault(lane).peek().litToBoolean,
              s"vlenb read must not fire csr.valid or csrFault in lane $lane"
            )
          }
        }

        // RAW hazard: consumer of vlenb rd in lane 1 must stall.
        for (j <- 0 until p.instructionLanes) {
          dut.io.inst(j).valid.poke(false.B)
        }
        dut.io.inst(0).valid.poke(true.B)
        dut.io.inst(0).bits.inst.poke(csrInst(0xc22, 0, 2, 15).U(32.W)) // csrrs x15, vlenb, x0
        dut.io.inst(1).valid.poke(true.B)
        dut.io.inst(1).bits.inst.poke(0x00178813L.U(32.W)) // addi x16, x15, 1
        assert(dut.io.inst(0).ready.peek().litToBoolean)
        assert(
          !dut.io.inst(1).ready.peek().litToBoolean,
          "RAW consumer behind vlenb read must stall in same cycle"
        )

        // Illegal writes to read-only vlenb must still serialize on ROB empty and raise csrFault.
        dut.io.inst(1).valid.poke(false.B)
        val illegalWrites = Seq(
          csrInst(0xc22, 0, 1, 15), // csrrw  x15, vlenb, x0
          csrInst(0xc22, 0, 5, 15), // csrrwi x15, vlenb, 0
          csrInst(0xc22, 1, 2, 15), // csrrs  x15, vlenb, x1
          csrInst(0xc22, 1, 3, 15), // csrrc  x15, vlenb, x1
          csrInst(0xc22, 1, 6, 15), // csrrsi x15, vlenb, 1
          csrInst(0xc22, 1, 7, 15)  // csrrci x15, vlenb, 1
        )
        for (word <- illegalWrites) {
          dut.io.inst(0).bits.inst.poke(word.U(32.W))
          dut.io.retirement_buffer_empty.poke(false.B)
          assert(
            !dut.io.alu(0).valid.peek().litToBoolean && !dut.io.csrFault(0).peek().litToBoolean,
            s"Illegal vlenb write 0x${word.toHexString} must wait for ROB empty"
          )
          dut.io.retirement_buffer_empty.poke(true.B)
          assert(
            !dut.io.alu(0).valid.peek().litToBoolean &&
              !dut.io.csr.valid.peek().litToBoolean &&
              dut.io.csrFault(0).peek().litToBoolean,
            s"Illegal vlenb write 0x${word.toHexString} must raise csrFault(0)"
          )
        }
      }
    }
  }
}
