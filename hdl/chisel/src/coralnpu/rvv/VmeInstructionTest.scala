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

package coralnpu.rvv

import chisel3._
import chisel3.simulator.scalatest.ChiselSim
import chisel3.util.BitPat
import org.scalatest.freespec.AnyFreeSpec
import org.scalatest.matchers.should.Matchers
import scala.util.Random

import coralnpu.DecodeInstruction
import coralnpu.Parameters
import coralnpu.float.FloatInstruction

class VmeInstructionSpec extends AnyFreeSpec with Matchers with ChiselSim {
  val p = {
    val params = new Parameters()
    params.enableRvv = true
    params.enableFloat = true
    params.enableZfbfmin = true
    params.enableVme = true
    params
  }

  private def overlaps(a: BitPat, b: BitPat): Boolean = {
    ((a.value ^ b.value) & (a.mask & b.mask)) == 0
  }

  private def generateSampleWord(pat: BitPat, rand: Random): Long = {
    var word = pat.value.toLong
    val mask = pat.mask.toLong
    for (i <- 0 until pat.width) {
      if ((mask & (1L << i)) == 0) {
        if (rand.nextBoolean()) {
          word |= (1L << i)
        }
      }
    }
    word & 0xffffffffL
  }

  class VmeDecodeTester(p: Parameters) extends Module {
    val io = IO(new Bundle {
      val inst         = Input(UInt(32.W))
      val valid        = Output(Bool())
      val isMsetmtype  = Output(Bool())
      val isMsettn     = Output(Bool())
      val isMsettm     = Output(Bool())
      val isMsettk     = Output(Bool())
      val isMsetmtypei = Output(Bool())
      val isVtzero     = Output(Bool())
      val isVtdiscard  = Output(Bool())
      val isVtmvVT     = Output(Bool())
      val isVtmvTV     = Output(Bool())
      val isVtle       = Output(Bool())
      val isVtse       = Output(Bool())
      val isVtxmm      = Output(Bool())
    })

    val comp = RvvCompressedInstruction.from_uncompressed(p, io.inst, 0.U)
    io.valid        := comp.valid
    io.isMsetmtype  := comp.valid && comp.bits.isMsetmtype()
    io.isMsettn     := comp.valid && comp.bits.isMsettn()
    io.isMsettm     := comp.valid && comp.bits.isMsettm()
    io.isMsettk     := comp.valid && comp.bits.isMsettk()
    io.isMsetmtypei := comp.valid && comp.bits.isMsetmtypei()
    io.isVtzero     := comp.valid && comp.bits.isVtzero()
    io.isVtdiscard  := comp.valid && comp.bits.isVtdiscard()
    io.isVtmvVT     := comp.valid && comp.bits.isVtmvVT()
    io.isVtmvTV     := comp.valid && comp.bits.isVtmvTV()
    io.isVtle       := comp.valid && comp.bits.isVtle()
    io.isVtse       := comp.valid && comp.bits.isVtse()
    io.isVtxmm      := comp.valid && comp.bits.isVtxmm()
  }

  "VmeInstruction" - {
    "should define the complete 19-instruction table when float is enabled" in {
      val tbl = VmeInstruction.table(p)
      tbl.length shouldBe 19
      for ((name, pat) <- tbl) {
        pat.width shouldBe 32
      }
    }

    "should omit floating-point matmul instructions when float is disabled" in {
      val noFloatParams = {
        val params = new Parameters()
        params.enableRvv = true
        params.enableFloat = false
        params.enableVme = true
        params
      }
      val tbl = VmeInstruction.table(noFloatParams)
      tbl.length shouldBe 17
      tbl.map(_._1) should not contain "vtfmm.tvv"
      tbl.map(_._1) should not contain "vtfmm.alt.tvv"
    }

    "should have no pairwise overlaps among VME instructions" in {
      val tbl = VmeInstruction.table(p)
      for (i <- 0 until tbl.length) {
        for (j <- (i + 1) until tbl.length) {
          val (nameA, patA) = tbl(i)
          val (nameB, patB) = tbl(j)
          assert(
            !overlaps(patA, patB),
            s"VME instruction $nameA overlaps with $nameB"
          )
        }
      }
    }

    "should have no overlaps between VME instructions and RVV instructions" in {
      val vmeTbl = VmeInstruction.table(p)
      val rvvTbl = RvvInstruction.table(p)
      for ((vmeName, vmePat) <- vmeTbl) {
        for ((rvvName, rvvPat) <- rvvTbl) {
          assert(
            !overlaps(vmePat, rvvPat),
            s"VME instruction $vmeName overlaps with RVV instruction $rvvName"
          )
        }
      }
    }

    "should have no overlaps between VME instructions and scalar / float instructions" in {
      val vmeTbl    = VmeInstruction.table(p)
      val scalarTbl = DecodeInstruction.table(p)
      val floatTbl  = FloatInstruction.table(p)
      for ((vmeName, vmePat) <- vmeTbl) {
        for ((scalarName, scalarPat) <- scalarTbl) {
          assert(
            !overlaps(vmePat, scalarPat),
            s"VME instruction $vmeName overlaps with scalar instruction $scalarName"
          )
        }
        for ((floatName, floatPat) <- floatTbl) {
          assert(
            !overlaps(vmePat, floatPat),
            s"VME instruction $vmeName overlaps with float instruction $floatName"
          )
        }
      }
    }

    "should decode all VME instructions consistently in RvvCompressedInstruction" in {
      simulate(new VmeDecodeTester(p)) { dut =>
        val rand = new Random(42)
        val tbl  = VmeInstruction.table(p)

        for ((name, pat) <- tbl) {
          for (_ <- 0 until 50) {
            val word = generateSampleWord(pat, rand)
            dut.io.inst.poke(word.U(32.W))
            dut.clock.step()

            assert(
              dut.io.valid.peek().litValue == 1,
              s"Instruction $name (0x${word.toHexString}) decoded as invalid"
            )

            val expectedPred = name match {
              case "msetmtype"                                     => dut.io.isMsetmtype
              case "msettn"                                        => dut.io.isMsettn
              case "msettm"                                        => dut.io.isMsettm
              case "msettk"                                        => dut.io.isMsettk
              case "msetmtypei"                                    => dut.io.isMsetmtypei
              case "vtzero"                                        => dut.io.isVtzero
              case "vtdiscard"                                     => dut.io.isVtdiscard
              case "vtmv.v.t"                                      => dut.io.isVtmvVT
              case "vtmv.t.v"                                      => dut.io.isVtmvTV
              case s if s.startsWith("vtle")                       => dut.io.isVtle
              case s if s.startsWith("vtse")                       => dut.io.isVtse
              case s if s.startsWith("vtm") || s.startsWith("vtf") => dut.io.isVtxmm
            }

            assert(
              expectedPred.peek().litValue == 1,
              s"Instruction $name (0x${word.toHexString}) did not fire expected predicate"
            )
          }
        }
      }
    }
  }
}
