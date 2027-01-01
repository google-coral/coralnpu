// Copyright 2025 Google LLC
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
import chisel3.util._
import coralnpu.{
  MtypeWriteDataIO,
  Parameters,
  RegfileReadDataIO,
  RegfileWriteDataIO,
  TileWriteDataIO
}

class RvvConfigState(p: Parameters) extends Bundle {
  val vl     = Output(UInt(log2Ceil(p.rvvVlen + 1).W))
  val vstart = Output(UInt(log2Ceil(p.rvvVlen).W))
  val ma     = Output(Bool())
  val ta     = Output(Bool())
  val xrm    = Output(UInt(2.W))
  val sew    = Output(UInt(3.W))
  // This may be reduced according to vl.
  val lmul = Output(UInt(3.W))
  // This is the original one set in vset(i)vl(i)
  val lmul_orig = Output(UInt(3.W))
  val vill      = Output(Bool())
  val altfmt    = Option.when(p.enableVme)(Output(Bool()))
  // VME (Zvt) non-tile state. Packed mtype view assembled from {tm, tk,
  // mtwiden} per §12.1.1.2.
  // Note: The spec defines tk as tk[2:0] (3 bits, values 0-4) in bits 7:5.
  // tm is in [23:10] (14 bits), mtwiden is in [1:0] (2 bits).
  val mtype   = Option.when(p.enableVme)(Output(UInt(p.xlen.W)))
  val mtwiden = Option.when(p.enableVme)(Output(UInt(2.W)))
  val tm      = Option.when(p.enableVme)(Output(UInt(14.W)))
  val tk      = Option.when(p.enableVme)(Output(UInt(3.W)))

  /** Construct the vtype CSR value. See section 3.4 of the RISC-V Vector Specification v1.0, and
    * section 12.1.1.4 of the Zvt Specification (bit 8 = altfmt).
    */
  def vtype: UInt = {
    if (p.enableVme) {
      Cat(vill, 0.U((p.xlen - 10).W), altfmt.getOrElse(false.B), ma, ta, sew, lmul_orig)
    } else {
      Cat(vill, 0.U((p.xlen - 9).W), ma, ta, sew, lmul_orig)
    }
  }
}

class Lsu2Rvv(p: Parameters) extends Bundle {
  val addr          = UInt(p.rvvRegCountWidth.W)
  val data          = UInt(p.rvvVlen.W)
  val last          = Bool()
  val ff_tail_index = UInt(log2Ceil(p.rvvVlenb + 1).W)
}

class Rvv2Lsu(p: Parameters) extends Bundle {
  val idx = Valid(new Bundle {
    val addr = UInt(p.rvvRegCountWidth.W)
    val data = UInt(p.rvvVlen.W)
  })
  val vregfile = Valid(new Bundle {
    val addr = UInt(p.rvvRegCountWidth.W)
    val data = UInt(p.rvvVlen.W)
  })
  val mask = Valid(UInt(p.rvvVlenb.W))
}

class Vme2Lsu(p: Parameters) extends Bundle {
  val data = UInt(p.rvvVlen.W)
}

class Lsu2Vme(p: Parameters) extends Bundle {
  val data = UInt(p.rvvVlen.W)
}

class RvvCoreIO(p: Parameters) extends Bundle {
  // Decode Cycle.
  val inst = Vec(p.instructionLanes, Flipped(Decoupled(new RvvCompressedInstruction(p))))

  // Execute cycle.
  val rs  = Vec(p.instructionLanes * 2, Flipped(new RegfileReadDataIO(p)))
  val rd  = Vec(p.instructionLanes, Valid(new RegfileWriteDataIO(p)))
  val frs = Vec(p.instructionLanes, Input(UInt(32.W)))

  val rvv2lsu = Vec(2, Decoupled(new Rvv2Lsu(p)))
  val lsu2rvv = Vec(2, Flipped(Decoupled(new Lsu2Rvv(p))))

  val vme2lsu = Option.when(p.enableVme)(Decoupled(new Vme2Lsu(p)))
  val lsu2vme = Option.when(p.enableVme)(Flipped(Decoupled(new Lsu2Vme(p))))

  // Config state.
  val configState = Output(Valid(new RvvConfigState(p)))

  // Async scalar regfile writes.
  val async_rd  = Decoupled(new RegfileWriteDataIO(p))
  val async_frd = Decoupled(new RegfileWriteDataIO(p))

  // Async trap.
  val trap = Output(Valid(new RvvCompressedInstruction(p)))

  // Csr Interface.
  val csr = new RvvCsrIO(p)

  val rvv_idle       = Output(Bool())
  val queue_capacity = Output(UInt(4.W))
  val inst_illegal   = Output(Vec(p.instructionLanes, Bool()))
  val flush          = Input(Bool())
  val clear_vstart   = Input(Bool())
  val vl_update      = Input(Valid(UInt(log2Ceil(p.rvvVlen + 1).W)))

  // ROB to RT stage writes.
  val rd_rob2rt_o = Vec(p.rvvRetireLanes, new Rob2Rt(p))

  // VME matrix tile retirement
  val vmeRt      = Option.when(p.enableVme)(Valid(new TileWriteDataIO(p)))
  val vmeMtypeWb = Option.when(p.enableVme)(
    Vec(p.instructionLanes, Valid(new MtypeWriteDataIO(p)))
  )
}

class Rob2Rt(p: Parameters) extends Bundle {
  val valid          = Bool()
  val w_valid        = Bool()
  val w_index        = UInt(p.rvvRegCountWidth.W)
  val w_data         = Option.when(p.enableVerification)(UInt(p.rvvVlen.W))
  val w_type         = UInt(2.W)                // W_DATA_TYPE_e: 0=NOWRITE, 1=VRF, 2=XRF, 3=FRF
  val vd_type        = UInt((p.rvvVlenb * 2).W) // BYTE_TYPE_t: 2 bits per byte
  val trap_flag      = Bool()
  val vector_csr     = new RvvConfigState(p)
  val vxsaturate     = UInt(p.rvvVlenb.W)
  val uop_pc         = Option.when(p.enableVerification)(UInt(p.programCounterBits.W))
  val last_uop_valid = Bool()
  val rob_tag        = UInt(log2Ceil(p.retirementBufferSize).W)
}

class RvvCsrIO(p: Parameters) extends Bundle {
  val vstart       = Output(UInt(log2Ceil(p.rvvVlen).W))
  val vxrm         = Output(UInt(2.W))
  val vxsat        = Output(Bool())
  val frm          = Input(UInt(3.W))
  val vstart_write = Input(Valid(UInt(log2Ceil(p.rvvVlen).W)))
  val vxrm_write   = Input(Valid(UInt(2.W)))
  val vxsat_write  = Input(Valid(Bool()))
  val fflags       = Output(Valid(UInt(5.W)))
}
