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
import bus._

import coralnpu.rvv.RvvCore

object Core {
  def apply(p: Parameters): Core = {
    return Module(new Core(p, "Core"))
  }
  def apply(p: Parameters, moduleName: String): Core = {
    return Module(new Core(p, moduleName))
  }
}

class Core(p: Parameters, moduleName: String) extends Module with RequireAsyncReset {
  override val desiredName = moduleName
  val io                   = IO(new Bundle {
    val csr          = new CsrInOutIO(p)
    val halted       = Output(Bool())
    val fault        = Output(Bool())
    val wfi          = Output(Bool())
    val irq          = Input(Bool())
    val timer_irq    = Input(Bool())
    val software_irq = Input(Bool())
    val dm           = new CoreDMIO(p)

    // Bus between core and instruction memories.
    val tlul_fetch = new TLULHost2Device[NoUser, NoUser](p.tlParams)
    // Bus between core and data memories, external memories, or peripherals.
    val tlul_lsu = new TLULHost2Device[NoUser, NoUser](p.tlParams)

    val debug = Option.when(p.shouldExposeDebugPorts)(new DebugIO(p))
  })

  val score   = SCore(p)
  val rvvCore = Option.when(p.enableRvv)(RvvCore(p))
  if (p.enableRvv) {
    rvvCore.get.io <> score.io.rvvcore.get
  }

  // ---------------------------------------------------------------------------
  // Scalar Core outputs.
  io.csr <> score.io.csr
  io.tlul_fetch <> score.io.tlul_fetch
  io.tlul_lsu <> score.io.tlul_lsu
  io.halted             := score.io.halted
  io.fault              := score.io.fault
  io.wfi                := score.io.wfi
  score.io.irq          := io.irq
  score.io.timer_irq    := io.timer_irq
  score.io.software_irq := io.software_irq

  score.io.dm <> io.dm

  require(
    io.debug.isDefined == score.io.debug.isDefined,
    "Debug port presence mismatch between Core and SCore"
  )
  io.debug.zip(score.io.debug).foreach { case (ioDebug, scoreDebug) => ioDebug <> scoreDebug }
}

object EmitCore extends App {
  val p                    = new Parameters
  var moduleName           = "Core"
  var chiselArgs           = List[String]()
  var useAxi               = false
  var useTlul              = false
  var memoryMap: MemoryMap = MemoryMap.Default
  for (arg <- args) {
    if (arg.startsWith("--enableAxiInstructionFetch")) {
      p.enableAxiInstructionFetch = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableItcm")) {
      p.enableItcm = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableICache")) {
      p.enableICache = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--icacheSizeKBytes")) {
      p.icacheSizeKBytes = arg.split("=")(1).toInt
    } else if (arg.startsWith("--xlen")) {
      p.xlen = arg.split("=")(1).toInt
    } else if (arg.startsWith("--moduleName")) {
      moduleName = arg.split("=")(1)
    } else if (arg.startsWith("--fetchDataBits")) {
      p.fetchDataBits = arg.split("=")(1).toInt
    } else if (arg.startsWith("--enableRvv")) {
      p.enableRvv = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableDma")) {
      p.enableDma = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableVme")) {
      p.enableVme = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableFloat")) {
      p.enableFloat = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableZfbfmin")) {
      p.enableZfbfmin = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--enableVectorBf16")) {
      p.enableVectorBf16 = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--fpuPipeRegs")) {
      p.fpuPipeRegs = arg.split("=")(1).toInt
      require(p.fpuPipeRegs >= 0, s"--fpuPipeRegs must be non-negative: ${p.fpuPipeRegs}")
    } else if (arg.startsWith("--enableVerification")) {
      p.enableVerification = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--exposeDebugPorts")) {
      p.rawExposeDebugPorts = arg.split("=")(1).toBoolean
    } else if (arg.startsWith("--lsuDataBits")) {
      p.lsuDataBits = arg.split("=")(1).toInt
    } else if (arg.startsWith("--itcmSizeKBytes")) {
      p.itcmSizeKBytes = arg.split("=")(1).toInt
    } else if (arg.startsWith("--dtcmSizeKBytes")) {
      p.dtcmSizeKBytes = arg.split("=")(1).toInt
    } else if (arg.startsWith("--memoryMap=")) {
      memoryMap = MemoryMap.parse(arg.split("=")(1))
    } else if (arg.startsWith("--useAxi")) {
      useAxi = true
    } else if (arg.startsWith("--useTlul")) {
      useTlul = true
    } else {
      chiselArgs = chiselArgs :+ arg
    }
  }
  require(!(useAxi && useTlul))
  require(!p.enableVme || p.enableRvv, "--enableVme requires --enableRvv=True")
  require(
    p.enableItcm || p.enableAxiInstructionFetch,
    "At least one of --enableItcm=True or --enableAxiInstructionFetch=True is required"
  )
  require(
    !p.enableICache || p.enableAxiInstructionFetch,
    "--enableICache=True requires --enableAxiInstructionFetch=True"
  )
  require(
    !(p.enableItcm && p.enableICache),
    "--enableItcm=True and --enableICache=True cannot both be set"
  )
  require(
    !p.enableICache || (p.icacheSizeKBytes > 0 && chisel3.util.isPow2(p.icacheSizeKBytes)),
    s"--icacheSizeKBytes must be a positive power of two when --enableICache=True: ${p.icacheSizeKBytes}"
  )

  val isDefaultTcm =
    memoryMap == MemoryMap.Default &&
      (!p.enableItcm || p.itcmSizeKBytes == Parameters.itcmSizeKBytesDefault) &&
      p.dtcmSizeKBytes == Parameters.dtcmSizeKBytesDefault
  val isHighmemTcm =
    memoryMap == MemoryMap.Highmem &&
      (!p.enableItcm || p.itcmSizeKBytes == Parameters.itcmSizeKBytesHighmem) &&
      p.dtcmSizeKBytes == Parameters.dtcmSizeKBytesHighmem

  val finalModuleName =
    if (isDefaultTcm) {
      moduleName
    } else if (isHighmemTcm) {
      s"${moduleName}Highmem"
    } else if (!p.enableItcm) {
      s"${moduleName}_DTCM${p.dtcmSizeKBytes}KB"
    } else {
      s"${moduleName}_ITCM${p.itcmSizeKBytes}KB_DTCM${p.dtcmSizeKBytes}KB"
    }

  val memoryRegions = {
    val baseRegions = MemoryRegions.forMap(
      memoryMap,
      p.itcmSizeKBytes,
      p.dtcmSizeKBytes,
      includeItcm = p.enableItcm
    )
    if (p.enableDma) MemoryRegions.withDma(baseRegions) else baseRegions
  }

  // The core module must be created in the ChiselStage context. Use lazy here
  // so it's created in ChiselStage, but referencable afterwards.
  lazy val core = if (useAxi) {
    p.m = memoryRegions
    new CoreAxi(p, finalModuleName)
  } else if (useTlul) {
    p.m = memoryRegions
    new CoreTlul(p, finalModuleName)
  } else {
    // "Matcha" memory layout
    p.m = Seq(
      new MemoryRegion(0x0, 0x400000, MemoryRegionType.DMEM)
    )
    new Core(p, finalModuleName)
  }

  val defines = collection.mutable.ArrayBuffer[String]()
  if (p.enableRvv) {
    defines += s"+define+VLEN_${p.rvvVlen}"
    defines += "+define+TB_SUPPORT"
    if (p.enableFloat) {
      defines += "+define+ZVE32F_ON"
    }
  }
  if (p.enableVme) {
    defines += "+define+ZVT_ON"
    defines += "+define+ZVTBF16FMM_ON"
    defines += "+define+ZVTI16I32MM_ON"
  }
  if (p.fpuPipeRegs != 4) {
    defines += s"+define+FPU_PIPEREGS=${p.fpuPipeRegs}"
    defines += s"+define+FALU_PIPEREGS=${p.fpuPipeRegs}"
  }

  val headerStr = EmitParametersHeader(p)
  val jsonStr   = EmitParametersJson(p)
  val options   = common.ChiselEmitterOptions(
    defines = defines.toSeq,
    extraFilesGen = Some(name =>
      Map(
        s"V${name}_parameters.h"    -> headerStr,
        s"V${name}_parameters.json" -> jsonStr
      )
    )
  )

  common.ChiselEmitter.emit(core, chiselArgs.toArray, options)
}
