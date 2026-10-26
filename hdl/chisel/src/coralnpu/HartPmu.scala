package coralnpu

import chisel3._
import chisel3.util._
import common.{MuxOR, MuxUpTo1H}

class HartPmuEvents(p: Parameters) extends Bundle {
  val nRetired = UInt(unsignedBitLength(p.retirementLanes).W)
}

class PmuCsrRequest(p: Parameters) extends Bundle {
  val address = UInt(12.W)
  val op      = CsrOp()
  val operand = UInt(p.xlen.W)
  val write   = Bool() // Caller suppresses CSRRS/CSRRC with rs1=x0
}

class PmuCsrResponse(p: Parameters) extends Bundle {
  val readData  = UInt(p.xlen.W)
  val writeData = UInt(p.xlen.W)
}

class PmuCounterStatus extends Bundle {
  val cycle   = UInt(64.W)
  val instret = UInt(64.W)
}

/** Execute-stage access, viewed from Csr, with no handshake or additional pipeline stage
  *
  * Request carries registered command and live execute-stage operand. Read data is combinational,
  * including forwarded retirement. Write data is the effective XLEN word after RMW/legalization,
  * zero unless a valid writable request writes. Writes commit at closing edge, with reset taking
  * priority. Status exposes stored counts without forwarding
  */
class PmuCsrIO(p: Parameters) extends Bundle {
  val request  = Output(Valid(new PmuCsrRequest(p)))
  val response = Input(new PmuCsrResponse(p))
  val status   = Input(new PmuCounterStatus)
  // In or entering Debug Mode with dcsr.stopcount, freezes mcycle only so stepped instructions
  // still retire into minstret
  val stopCycle = Output(Bool())
}

// Events and counters share hart clock/reset
class HartPmu(p: Parameters) extends Module {
  val io = IO(new Bundle {
    val csr    = Flipped(new PmuCsrIO(p))
    val events = Input(new HartPmuEvents(p))
  })

  val request = io.csr.request
  val address = PmuCsrAddress.decode(request.bits.address, p.xlen)
  val write   = request.valid && request.bits.write && address.writable

  val counterSlots     = Seq(PmuCsrAddress.cycleSlot, PmuCsrAddress.instretSlot)
  val counters         = Seq.fill(counterSlots.size)(RegInit(0.U(64.W)))
  val mcycle           = counters(0)
  val minstret         = counters(1)
  val mcountinhibit    = RegInit(0.U(32.W))
  val countinhibitMask =
    counterSlots.foldLeft(BigInt(0))((mask, slot) => mask.setBit(slot)).U(32.W)

  val counterSelect      = counterSlots.map(slot => address.counter && address.slot === slot.U)
  val anyCounterSelected = counterSelect.reduce(_ || _)

  val minstretWritten = write && address.counter && address.slot === PmuCsrAddress.instretSlot.U
  // Retirement arrives one cycle after CSR commit, including inhibit-writing instruction
  val minstretWrittenDelayed = RegNext(minstretWritten, false.B)
  val minstretInhibitDelayed = RegNext(mcountinhibit(PmuCsrAddress.instretSlot), false.B)
  val nRetired = MuxOR(!minstretWrittenDelayed && !minstretInhibitDelayed, io.events.nRetired)

  private def readWord(value: UInt): UInt =
    if (p.xlen == 32) Mux(address.high, value(63, 32), value(31, 0)) else value

  private def replaceWord(value: UInt, data: UInt): UInt =
    if (p.xlen == 32)
      Mux(address.high, Cat(data, value(31, 0)), Cat(value(63, 32), data))
    else data

  val counterValues = counterSlots.zip(counters).map { case (slot, value) =>
    if (slot == PmuCsrAddress.instretSlot) value + nRetired else value
  }
  val readData = MuxUpTo1H(
    0.U(p.xlen.W),
    counterSelect.zip(counterValues.map(readWord)) ++
      Seq(address.inhibit -> mcountinhibit.pad(p.xlen))
  )
  io.csr.response.readData := MuxOR(address.supported, readData)

  val rawWriteData = CsrOp.writeData(request.bits.op, readData, request.bits.operand)
  val writeData    = MuxUpTo1H(
    0.U(p.xlen.W),
    Seq(
      anyCounterSelected -> rawWriteData,
      address.inhibit    -> (rawWriteData & countinhibitMask.pad(p.xlen))
    )
  )
  io.csr.response.writeData := MuxOR(write, writeData)

  mcountinhibit := Mux(write && address.inhibit, writeData(31, 0), mcountinhibit)
  for ((slot, i) <- counterSlots.zipWithIndex) {
    val increment = slot match {
      case PmuCsrAddress.cycleSlot =>
        Mux(mcountinhibit(slot) || io.csr.stopCycle, 0.U, 1.U)
      case PmuCsrAddress.instretSlot =>
        nRetired
    }

    // RV32 writes preserve untouched half, including retirement from older instructions
    counters(i) := MuxCase(
      counters(i),
      Seq(
        (write && counterSelect(i)) -> replaceWord(counterValues(i), writeData),
        increment.orR               -> (counters(i) + increment)
      )
    )
  }

  io.csr.status.cycle   := mcycle
  io.csr.status.instret := minstret
}
