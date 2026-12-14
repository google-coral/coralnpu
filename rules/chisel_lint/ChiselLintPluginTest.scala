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

package coralnpu.lint

import java.nio.file.Files
import org.scalatest.freespec.AnyFreeSpec
import scala.reflect.internal.util.BatchSourceFile
import scala.tools.nsc.{Global, Settings}
import scala.tools.nsc.reporters.StoreReporter

class ChiselLintPluginTest extends AnyFreeSpec {

  private def compileWithPlugin(
    code: String,
    pluginOpts: List[String] = Nil
  ): (List[String], List[String]) = {
    val outDir   = Files.createTempDirectory("chisel_lint_plugin_test_")
    val settings = new Settings()
    settings.usejavacp.value = true
    settings.outputDirs.setSingleOutput(outDir.toString)

    val reporter = new StoreReporter(settings)
    val compiler = new Global(settings, reporter) {
      override protected def loadRoughPluginsList() = {
        val plugin = new ChiselLintPlugin(this)
        plugin.init(pluginOpts, msg => this.reporter.error(NoPosition, msg))
        List(plugin)
      }
    }

    val run = new compiler.Run()
    run.compileSources(List(new BatchSourceFile("Example.scala", code)))
    val infos = reporter.infos.toList
    val errs  = infos.filter(_.severity == reporter.ERROR).map(_.msg)
    val warns = infos.filter(_.severity == reporter.WARNING).map(_.msg)
    (errs, warns)
  }

  private def extractRules(msgs: List[String]): List[String] = {
    val ruleRe = """\[chisel-lint\] \[([a-z0-9-]+)\]""".r
    msgs.flatMap(msg => ruleRe.findFirstMatchIn(msg).map(_.group(1)))
  }

  "ChiselLintPlugin" - {
    "catches MuxUpTo1H with register default and allows combinational defaults" in {
      val (errors, _) = compileWithPlugin(
        """
        |import chisel3._
        |import chisel3.util._
        |import common._
        |
        |class Demo extends Module {
        |  val io = IO(new Bundle {
        |    val s0 = Input(Bool())
        |    val s1 = Input(Bool())
        |    val v0 = Input(UInt(8.W))
        |    val v1 = Input(UInt(8.W))
        |    val outBad = Output(UInt(8.W))
        |    val outGood = Output(UInt(8.W))
        |    val outComb = Output(UInt(8.W))
        |  })
        |  val badReg = RegInit(0.U(8.W))
        |  badReg := MuxUpTo1H(badReg, Seq(io.s0 -> io.v0, io.s1 -> io.v1))
        |
        |  val goodReg = RegInit(0.U(8.W))
        |  val sels = Seq(io.s0, io.s1)
        |  val vals = Seq(io.v0, io.v1)
        |  goodReg := Mux(sels.reduce(_ || _), Mux1H(sels, vals), goodReg)
        |
        |  io.outComb := MuxUpTo1H(0.U(8.W), Seq(io.s0 -> io.v0, io.s1 -> io.v1))
        |  io.outBad := badReg
        |  io.outGood := goodReg
        |}
        """.stripMargin
      )
      assert(extractRules(errors) == List("mux-up-to-1h-reg"), s"Got errors: $errors")
    }

    "catches direct Cat(Mux(...)) updates and allows gated Cat updates" in {
      val (errors, _) = compileWithPlugin(
        """
        |import chisel3._
        |import chisel3.util._
        |
        |class Demo extends Module {
        |  val io = IO(new Bundle {
        |    val en = Input(Bool())
        |    val din = Input(UInt(8.W))
        |    val sBad = Output(UInt(32.W))
        |    val sGood = Output(UInt(32.W))
        |  })
        |  val s1 = RegInit(0.U(32.W))
        |  s1 := Cat(Mux(io.en, s1(23, 0), s1(31, 8)), Mux(io.en, io.din, s1(7, 0)))
        |
        |  val s2 = RegInit(0.U(32.W))
        |  s2 := Mux(io.en, Cat(s2(23, 0), io.din), s2)
        |
        |  io.sBad := s1
        |  io.sGood := s2
        |}
        """.stripMargin
      )
      assert(extractRules(errors) == List("concat-mux-reg"), s"Got: $errors")
    }

    "separates uninit-vec for Reg(Vec(...)) from uninit-reg for bare Reg and 1-arg RegNext" in {
      val (errors, _) = compileWithPlugin(
        """
        |import chisel3._
        |
        |class Demo extends Module {
        |  val io = IO(new Bundle {
        |    val in = Input(UInt(8.W))
        |    val vecOut = Output(Vec(4, UInt(8.W)))
        |    val out1 = Output(UInt(8.W))
        |    val out2 = Output(UInt(8.W))
        |    val outOk = Output(UInt(8.W))
        |  })
        |  val badVec = Reg(Vec(4, UInt(8.W)))
        |  val goodVec = RegInit(VecInit.fill(4)(0.U(8.W)))
        |  val badReg = Reg(UInt(8.W))
        |  val badNext = RegNext(io.in)
        |  val goodNext = RegNext(io.in, 0.U(8.W))
        |
        |  badVec(0) := io.in
        |  badReg := io.in
        |  io.vecOut := Mux(io.in(0), badVec, goodVec)
        |  io.out1 := badReg
        |  io.out2 := badNext
        |  io.outOk := goodNext
        |}
        """.stripMargin
      )
      assert(
        extractRules(errors) == List("uninit-vec", "uninit-reg", "uninit-reg"),
        s"Got: $errors"
      )
    }

    "catches Predef.assert(Boolean) in RTL while allowing require and Chisel assert(Bool)" in {
      val (errors, _) = compileWithPlugin(
        """
        |import chisel3._
        |
        |class Demo(w: Int) extends Module {
        |  require(w > 0)
        |  assert(w == 8)
        |  val io = IO(new Bundle {
        |    val a = Input(Bool())
        |    val b = Output(Bool())
        |  })
        |  assert(io.a)
        |  io.b := io.a
        |}
        """.stripMargin
      )
      assert(extractRules(errors) == List("predef-assert-in-rtl"), s"Got: $errors")
    }

    "supports warn-only mode and targeted inline/annotation suppressions" in {
      val code =
        """
        |import chisel3._
        |import chisel3.util._
        |
        |class Demo extends Module {
        |  val io = IO(new Bundle {
        |    val en = Input(Bool())
        |    val din = Input(UInt(8.W))
        |    val o1 = Output(UInt(32.W))
        |    val o2 = Output(UInt(32.W))
        |    val o3 = Output(UInt(32.W))
        |  })
        |  val ok1 = RegInit(0.U(32.W))
        |  ok1 := Cat(Mux(io.en, ok1(23, 0), ok1(31, 8)), Mux(io.en, io.din, ok1(7, 0))) // chisel-lint: allow(concat-mux-reg)
        |
        |  val ok2 = RegInit(0.U(32.W))
        |  @SuppressWarnings(Array("chisel-lint:concat-mux-reg"))
        |  def updateOk2(): Unit = {
        |    ok2 := Cat(Mux(io.en, ok2(23, 0), ok2(31, 8)), Mux(io.en, io.din, ok2(7, 0)))
        |  }
        |  updateOk2()
        |
        |  val warnMe = RegInit(0.U(32.W))
        |  warnMe := Cat(Mux(io.en, warnMe(23, 0), warnMe(31, 8)), Mux(io.en, io.din, warnMe(7, 0)))
        |
        |  io.o1 := ok1
        |  io.o2 := ok2
        |  io.o3 := warnMe
        |}
        """.stripMargin
      val (errors, warnings) = compileWithPlugin(code, List("warn-only"))
      assert(errors.isEmpty, s"Expected no errors in warn-only mode, got: $errors")
      assert(extractRules(warnings) == List("concat-mux-reg"), s"Got warnings: $warnings")
    }

    "catches aliased Cat(Mux(...)) and no-hold outer Mux concat patterns (Csr style)" in {
      val (errors, _) = compileWithPlugin(
        """
        |import chisel3._
        |import chisel3.util._
        |
        |class Demo extends Module {
        |  val io = IO(new Bundle {
        |    val wr = Input(Bool())
        |    val hiEn = Input(Bool())
        |    val loEn = Input(Bool())
        |    val wdata = Input(UInt(32.W))
        |    val inc = Input(UInt(64.W))
        |    val outBad = Output(UInt(64.W))
        |    val outAlias = Output(UInt(32.W))
        |    val outGated = Output(UInt(64.W))
        |  })
        |  val mcycle = RegInit(0.U(64.W))
        |  val mcycle_th = Mux(io.hiEn, io.wdata, mcycle(63, 32))
        |  val mcycle_tl = Mux(io.loEn, io.wdata, mcycle(31, 0))
        |  val mcycle_t = Cat(mcycle_th, mcycle_tl)
        |  mcycle := Mux(io.wr, mcycle_t, mcycle + io.inc)
        |
        |  val shift = RegInit(0.U(32.W))
        |  val hi = Mux(io.wr, shift(23, 0), shift(31, 8))
        |  val lo = Mux(io.wr, io.wdata(7, 0), shift(7, 0))
        |  val nextShift = Cat(hi, lo)
        |  shift := nextShift
        |
        |  // Valid: outer Mux holds `gated`, so Cat(Mux(...)) is inside a gated arm.
        |  val gated = RegInit(0.U(64.W))
        |  val gHi = Mux(io.hiEn, io.wdata, gated(63, 32))
        |  val gLo = Mux(io.loEn, io.wdata, gated(31, 0))
        |  gated := Mux(io.wr, Cat(gHi, gLo), gated)
        |
        |  io.outBad := mcycle
        |  io.outAlias := shift
        |  io.outGated := gated
        |}
        """.stripMargin
      )
      assert(
        extractRules(errors) == List("concat-mux-reg", "concat-mux-reg"),
        s"Got errors: $errors"
      )
    }
  }
}
