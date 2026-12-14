// Copyright 2023 Google LLC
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
import chisel3.util._
import scala.collection.mutable.StringBuilder

import bus.TLULParameters

object MemoryRegionType extends ChiselEnum {
  val IMEM       = Value
  val DMEM       = Value
  val Peripheral = Value
  val External   = Value
  val Dma        = Value
}

class MemoryRegion(
  val memStart: Int,
  val memSize: Int,
  val memType: MemoryRegionType.Type
) {

  def contains(addr: UInt): Bool = {
    val addrWidth = addr.getWidth.W
    (addr >= memStart.U(addrWidth)) && (addr < memStart.U(addrWidth) + memSize.U(addrWidth))
  }

}

sealed trait MemoryMap {
  def name: String
}

object MemoryMap {
  case object Default extends MemoryMap {
    val name = "default"
  }
  case object Highmem extends MemoryMap {
    val name = "highmem"
  }

  def parse(s: String): MemoryMap = s.toLowerCase match {
    case "default" => Default
    case "highmem" => Highmem
    case other     =>
      throw new IllegalArgumentException(
        s"Invalid memory map '$other'. Valid values are 'default' or 'highmem'."
      )
  }
}

object MemoryRegions {
  val defaultItcmBase      = 0x00000000
  val defaultDtcmBase      = 0x00010000
  val defaultCsrBase       = 0x00030000
  val defaultItcmMaxKBytes = 64
  val defaultDtcmMaxKBytes = 128

  // The DTCM and CSR base addresses are deliberately offset in `highmem`
  // to allow for varying size up to 1MB without affecting existing memory base addresses.
  val highmemItcmBase      = 0x00000000
  val highmemDtcmBase      = 0x00100000
  val highmemCsrBase       = 0x00200000
  val highmemItcmMaxKBytes = 1024
  val highmemDtcmMaxKBytes = 1024

  val csrSizeBytes = 0x00001000

  def forMap(
    memoryMap: MemoryMap,
    itcmSizeKBytes: Int,
    dtcmSizeKBytes: Int,
    includeItcm: Boolean = true
  ): Seq[MemoryRegion] = {
    val (itcmBase, dtcmBase, csrBase, itcmMaxKBytes, dtcmMaxKBytes) = memoryMap match {
      case MemoryMap.Default =>
        (
          defaultItcmBase,
          defaultDtcmBase,
          defaultCsrBase,
          defaultItcmMaxKBytes,
          defaultDtcmMaxKBytes
        )
      case MemoryMap.Highmem =>
        (
          highmemItcmBase,
          highmemDtcmBase,
          highmemCsrBase,
          highmemItcmMaxKBytes,
          highmemDtcmMaxKBytes
        )
    }
    require(
      !includeItcm || (itcmSizeKBytes > 0 && itcmSizeKBytes <= itcmMaxKBytes),
      s"itcmSizeKBytes ($itcmSizeKBytes) must be in 1..$itcmMaxKBytes for memory map ${memoryMap.name}"
    )
    require(
      dtcmSizeKBytes > 0 && dtcmSizeKBytes <= dtcmMaxKBytes,
      s"dtcmSizeKBytes ($dtcmSizeKBytes) must be in 1..$dtcmMaxKBytes for memory map ${memoryMap.name}"
    )
    Option
      .when(includeItcm)(
        new MemoryRegion(itcmBase, itcmSizeKBytes * 1024, MemoryRegionType.IMEM)
      )
      .toSeq ++ Seq(
      new MemoryRegion(dtcmBase, dtcmSizeKBytes * 1024, MemoryRegionType.DMEM),
      new MemoryRegion(csrBase, csrSizeBytes, MemoryRegionType.Peripheral)
    )
  }

  val default: Seq[MemoryRegion] =
    forMap(MemoryMap.Default, Parameters.itcmSizeKBytesDefault, Parameters.dtcmSizeKBytesDefault)

  def highmem(itcmSizeKBytes: Int, dtcmSizeKBytes: Int): Seq[MemoryRegion] =
    forMap(MemoryMap.Highmem, itcmSizeKBytes, dtcmSizeKBytes)

  def withDma(regions: Seq[MemoryRegion]): Seq[MemoryRegion] = {
    val csrRegion = regions.find(_.memType == MemoryRegionType.Peripheral).get
    regions :+ new MemoryRegion(csrRegion.memStart + 0x2000, 0x00001000, MemoryRegionType.Dma)
  }
}

object Parameters {
  val itcmSizeKBytesDefault   = 8  // default itcm size for current IP design
  val dtcmSizeKBytesDefault   = 32 // default dtcm size for current IP design
  val icacheSizeKBytesDefault = 2
  val itcmSizeKBytesHighmem   = 1024
  val dtcmSizeKBytesHighmem   = 1024
  def apply(): Parameters     = {
    return new Parameters()
  }
  def apply(m: Seq[MemoryRegion]): Parameters = {
    return new Parameters(m)
  }
}

class Parameters(var m: Seq[MemoryRegion] = Seq(), val hartId: Int = 0, var xlen: Int = 32) {
  require(xlen == 32 || xlen == 64, s"Invalid xlen: $xlen. Only 32 or 64 are supported.")

  // Machine.
  def programCounterBits = xlen
  val instructionBits    = 32
  val instructionLanes   = 4

  // Enable extra logic for verification purposes.
  var enableVerification = false

  // TODO: It might seem intuitive to couple exposeDebugPorts and
  // enableVerification, as debug ports are only needed for verification.
  // However, coupling them is not trivial because enableVerification also
  // enables the full Retirement Buffer (ROB) tracking mode (mini = false).
  // Under configurations with RVV disabled but Float enabled (like core_mini_axi_sim),
  // the full ROB mode has hardware bugs/hangs (e.g. vector store waits and reset
  // oscillations). We still need the debug ports exposed for these targets to
  // generate instruction traces for riscv-dv co-simulation, but we must run
  // the ROB in mini mode (enableVerification = false) to avoid the hangs.
  // Thus, we keep these parameters decoupled.
  // Expose the debug/trace ports at the module boundary.
  var rawExposeDebugPorts = false

  // Expose ports if explicitly requested, or automatically if full verification is enabled.
  def shouldExposeDebugPorts: Boolean = { rawExposeDebugPorts || enableVerification }

  // Enable RVV. This conforms to the RVV1.0 specification.
  var enableRvv     = false
  val rvvVlen       = 128
  def rvvVlenb: Int = { rvvVlen / 8 }
  // indexing a single byte within one vector register
  def rvvByteIndexWidth: Int = log2Ceil(rvvVlenb)
  // Number of retirement lanes from RVV core (4 from ROB + 2 from decoder retirement)
  def rvvRetireLanes: Int = instructionLanes + 2

  // Enable VME (Zvt) non-tile state and mset* instructions. Requires enableRvv.
  var enableVme           = false
  val vmeTeRatio          = 8
  def vmeTe: Int          = { rvvVlen / vmeTeRatio }
  val vmeSubtileBytes     = 16
  def vmeSubtileBits: Int = { vmeSubtileBytes * 8 }
  def vmeNumSubtiles: Int = { (vmeTe * vmeTe) / vmeSubtileBytes }
  def vmeTileBits: Int    = { vmeNumSubtiles * vmeSubtileBits }
  // Maximum number of destination tiles written by a single VME instruction
  // (determined by the maximum tile widening factor mtwiden = 4).
  val vmeMaxTileWrites = 4

  def useRetirementBuffer: Boolean = { enableVerification }

  // Scalar Floating point
  var enableFloat      = false
  var enableZfbfmin    = false
  var enableVectorBf16 = false

  var enableDma = false
  // Pipeline stages for FPU (default 4 stages; set to 5 for ultra-high-frequency/1GHz targets)
  var fpuPipeRegs: Int = 4
  // Use the Div/Sqrt module from PULP instead of E906.
  // It is smaller, but has small rounding errors.
  val floatPulpDivsqrt = 0

  val scalarRegCount                = 32
  val scalarRegCountWidth           = log2Ceil(scalarRegCount)
  val floatRegCount                 = 32
  val floatRegfileBaseAddr          = 32
  val floatRegCountWidth            = log2Ceil(floatRegCount)
  val rvvRegfileBaseAddr            = 64
  val rvvRegCount                   = 32
  val rvvRegCountWidth              = log2Ceil(rvvRegCount)
  val vmeRegCount                   = 16
  val vmeRegCountWidth              = log2Ceil(vmeRegCount)
  val retirementBufferSize          = 16
  val retirementLanes               = 8
  def retirementBufferIdxWidth: Int = {
    val activeFloatRegCount = (if (enableFloat) { floatRegCount }
                               else { 0 })
    // +2 is for the "no write" and "store" dummy registers.
    log2Ceil(scalarRegCount + activeFloatRegCount + rvvRegCount + 2)
  }

  // Enable instruction fetch via AXI master port (fallback for execution outside ITCM)
  var enableAxiInstructionFetch = true

  // Enable BankedItcm in CoreAxi (mutually exclusive with enableICache;
  // setting both false uses uncached external AXI instruction fetch).
  var enableItcm       = true
  var enableICache     = false
  var icacheSizeKBytes = Parameters.icacheSizeKBytesDefault

  // Scalar Core Fetch bus.
  def fetchAddrBits             = programCounterBits // do not change
  var fetchDataBits             = 256                // do not change
  var fetchMaxConcurrentTx: Int = 2
  def fetchInstrSlots: Int      = {
    require(fetchDataBits   % 32 == 0)
    require(instructionBits % 32 == 0)
    require(fetchDataBits   % instructionBits == 0)
    fetchDataBits / instructionBits
  }

  // Scalar Core Load Store Unit bus.
  def lsuAddrBits       = programCounterBits // do not change
  var lsuDataBits       = 256
  def lsuDataBytes: Int = { lsuDataBits / 8 }
  // When increasing bus width, this can be limited to improve timing.
  val lsuStrictWindowBytes    = lsuDataBytes
  def dbusSize                = log2Ceil(lsuDataBytes + 1)
  def dbusOffsetBits          = log2Ceil(lsuDataBytes)
  def dbusRowAddrBits         = lsuAddrBits - dbusOffsetBits
  val lsuSlotTxidEntries: Int = 8
  def lsuSlotTxidWidth: Int   = log2Ceil(lsuSlotTxidEntries)
  def lsuTxidWidth: Int       = lsuSlotTxidWidth + 1

  // TCM Size Configuration
  var itcmSizeKBytes = Parameters.itcmSizeKBytesDefault
  var dtcmSizeKBytes = Parameters.dtcmSizeKBytesDefault
  val itcmNumBanks   = 1
  val dtcmNumBanks   = 2

  // [Internal] TCM[Vector,Scalar] interface.
  var axi2IdBits         = 6
  def axi2AddrBits       = xlen
  def axi2DataBits: Int  = { lsuDataBits } // vectorBits
  def axi2DataBytes: Int = { axi2DataBits / 8 }

  // internal tlul interface
  def tlParams: TLULParameters = toTLUL()

  // If set, itcmMemoryFile should contain a path to a Verilog mem file.
  // NB: Only used by CoreAxi
  val itcmMemoryFile = ""

  val csrInCount  = 13
  val csrOutCount = 9

  val tlul2AxiMaxReadTx: Int  = lsuSlotTxidEntries
  val tlul2AxiMaxWriteTx: Int = lsuSlotTxidEntries

  def toTLUL(): TLULParameters = {
    new TLULParameters(
      dataBits = axi2DataBits,
      addrBits = axi2AddrBits,
      idBits = axi2IdBits
    )
  }

  def augmentId(extraBits: Int): Parameters = {
    val newP = new Parameters(m, hartId, xlen)
    newP.enableVerification = this.enableVerification
    newP.rawExposeDebugPorts = this.rawExposeDebugPorts
    newP.enableRvv = this.enableRvv
    newP.enableFloat = this.enableFloat
    newP.enableZfbfmin = this.enableZfbfmin
    newP.enableVectorBf16 = this.enableVectorBf16
    newP.enableDma = this.enableDma
    newP.enableAxiInstructionFetch = this.enableAxiInstructionFetch
    newP.enableItcm = this.enableItcm
    newP.enableICache = this.enableICache
    newP.icacheSizeKBytes = this.icacheSizeKBytes
    newP.fetchDataBits = this.fetchDataBits
    newP.fetchMaxConcurrentTx = this.fetchMaxConcurrentTx
    newP.lsuDataBits = this.lsuDataBits
    newP.itcmSizeKBytes = this.itcmSizeKBytes
    newP.dtcmSizeKBytes = this.dtcmSizeKBytes
    newP.axi2IdBits = this.axi2IdBits + extraBits
    newP
  }
}

import scala.collection.mutable.ArrayBuffer
import scala.reflect.runtime.{universe => ru}

private[coralnpu] case class ParamEntry(
  name: String,
  rawName: String,
  value: Any,
  hex: Boolean = false
)

object EmitParameters {
  def collect(p: Parameters): Seq[ParamEntry] = {
    val mirror         = ru.runtimeMirror(ru.getClass.getClassLoader)
    val instanceMirror = mirror.reflect(p)
    val symbol         = instanceMirror.symbol
    val typeSym        = symbol.toType
    val fields         = typeSym.decls.collect {
      case t: (ru.TermSymbol @unchecked) if t.isVal || t.isVar => t
    }

    val entries = ArrayBuffer[ParamEntry]()
    fields.foreach { x =>
      val fieldMirror = instanceMirror.reflectField(x.asTerm)
      val fieldType   = x.asTerm.typeSignature
      val value       = fieldMirror.get
      val supported   = fieldType =:= ru.typeOf[Int] || fieldType =:= ru.typeOf[Boolean]
      if (supported) {
        val rawName = x.name.toString
        entries += ParamEntry(rawName.trim, rawName, value)
      }
    }
    val dynamicDefines = Seq(
      ("programCounterBits", p.programCounterBits),
      ("fetchAddrBits", p.fetchAddrBits),
      ("lsuAddrBits", p.lsuAddrBits),
      ("axi2AddrBits", p.axi2AddrBits),
      ("dbusSize", p.dbusSize),
      ("useRetirementBuffer", p.useRetirementBuffer),
      ("retirementBufferIdxWidth", p.retirementBufferIdxWidth),
      ("exposeDebugPorts", p.shouldExposeDebugPorts)
    )
    dynamicDefines.foreach { case (name, value) =>
      entries += ParamEntry(name, name, value)
    }
    Option.when(p.enableItcm)(p.m.find(_.memType == MemoryRegionType.IMEM)).flatten.foreach { r =>
      entries += ParamEntry("itcmBaseAddr", "itcmBaseAddr", r.memStart, hex = true)
      entries += ParamEntry("itcmSizeBytes", "itcmSizeBytes", r.memSize, hex = true)
    }
    p.m.find(_.memType == MemoryRegionType.DMEM).foreach { r =>
      entries += ParamEntry("dtcmBaseAddr", "dtcmBaseAddr", r.memStart, hex = true)
      entries += ParamEntry("dtcmSizeBytes", "dtcmSizeBytes", r.memSize, hex = true)
    }
    entries.toSeq
  }
}

object EmitParametersHeader {
  def apply(p: Parameters): String = {
    val builder = new StringBuilder()
    builder.append("#ifndef CORALNPU_PARAMETERS_H_\n")
    builder.append("#define CORALNPU_PARAMETERS_H_\n")
    builder.append("\n")
    builder.append("#include <stdbool.h>\n")
    builder.append("\n")
    EmitParameters.collect(p).foreach { entry =>
      val valStr = entry.value match {
        case i: Int if entry.hex => f"0x${i}%x"
        case other               => other.toString
      }
      builder.append(s"#define KP_${entry.rawName} ${valStr}\n")
    }
    builder.append("#endif\n")
    builder.result()
  }
}

object EmitParametersJson {
  def apply(p: Parameters): String = {
    val entries = EmitParameters.collect(p).map { entry =>
      s"""  "${entry.name}": ${entry.value}"""
    }
    entries.mkString("{\n", ",\n", "\n}\n")
  }
}
