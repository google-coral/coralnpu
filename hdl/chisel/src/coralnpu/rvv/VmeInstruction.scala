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

import chisel3.util.BitPat
import coralnpu.Parameters

object VmeInstruction {
  def table(p: Parameters): Seq[(String, BitPat)] = {
    // 1. Configuration (OPCFG, funct3 = 111, opcode = 1010111)
    val cfg = Seq(
      "msetmtype"  -> BitPat("b1000010_?????_?????_111_00000_1010111"),
      "msettn"     -> BitPat("b1000100_00000_?????_111_?????_1010111"),
      "msettm"     -> BitPat("b1000100_00001_?????_111_?????_1010111"),
      "msettk"     -> BitPat("b1000100_00010_?????_111_?????_1010111"),
      "msetmtypei" -> BitPat("b100?100_??100_000??_111_00000_1010111")
    )

    // 2. Tile Operations & Moves (OPMVX, funct3 = 110, opcode = 1010111)
    val tile = Seq(
      "vtzero"    -> BitPat("b010000_1_11110_00000_110_????0_1010111"),
      "vtdiscard" -> BitPat("b010000_1_11100_00000_110_00000_1010111"),
      "vtmv.v.t"  -> BitPat("b010000_1_11111_?????_110_?????_1010111"),
      "vtmv.t.v"  -> BitPat("b010111_1_?????_?????_110_00000_1010111")
    )

    // 3. Tile Loads & Stores (LOAD-FP / STORE-FP, funct3 = 111, mop = 100, mew = 1, vm = 1, opcode = 0000111 / 0100111)
    val ldst = for {
      (w, nf) <- Seq(8 -> "000", 16 -> "001", 32 -> "010")
      (d, op) <- Seq("vtle" -> "0000111", "vtse" -> "0100111")
    } yield s"$d$w" -> BitPat(s"b${nf}1001_?????_?????_111_00000_$op")

    // 4. Matrix Multiplication (OP-VE, funct6 = 111100, vm = 1, opcode = 1110111)
    val mm = Seq(
      "vtmmu.tvv" -> BitPat("b111100_1_??00?_??00?_000_??000_1110111"),
      "vtmms.tvv" -> BitPat("b111100_1_??00?_??00?_000_??001_1110111")
    ) ++ (if (p.enableFloat)
            Seq(
              "vtfmm.tvv"     -> BitPat("b111100_1_????0_????0_001_??000_1110111"),
              "vtfmm.alt.tvv" -> BitPat("b111100_1_????0_????0_001_??001_1110111")
            )
          else Seq())

    cfg ++ tile ++ ldst ++ mm
  }
}
