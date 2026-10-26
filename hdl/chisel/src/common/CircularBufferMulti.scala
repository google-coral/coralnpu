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

package common

import chisel3._
import chisel3.util._

class CircularBufferMulti[T <: Data](t: T, n: Int, capacity: Int) extends Module {
  // For the time being, restrict to powers of 2
  require(isPow2(n))
  require(isPow2(capacity))
  val io = IO(new Bundle {
    val enqValid = Input(UInt(unsignedBitLength(n).W))
    val enqData  = Input(Vec(n, t))

    val nEnqueued = Output(UInt(unsignedBitLength(capacity).W))
    val nSpace    = Output(UInt(unsignedBitLength(capacity).W))

    val dataOut  = Output(Vec(n, t))
    val deqReady = Input(UInt(unsignedBitLength(n).W))

    val flush = Input(Bool())
  })
  dontTouch(io)

  // Note first assert below should be sufficient it allows enqueueing items when buffer
  // is full or close to full provided deqReady >= enqValid.
  // The second assert is more conservative, and will never allow enqueueing more items
  // than there is space in the buffer, under any circumstances. May be removed if
  // desire for more is greater than the need to be more conservative.
  assert(io.nEnqueued +& io.enqValid -& io.deqReady <= capacity.U)
  assert(io.enqValid <= (capacity.U -& io.nEnqueued))

  assert(io.deqReady <= io.nEnqueued)

  val buffer = RegInit(VecInit.fill(capacity)(0.U.asTypeOf(t)))
  val enqPtr = RegInit(0.U(log2Ceil(capacity).W))
  val deqPtr = RegInit(0.U(log2Ceil(capacity).W))

  for (i <- 0 until capacity) {
    val matches = VecInit((0 until n).map { j =>
      val isTargetSlot =
        if (capacity > 1) enqPtr === ((i - j + capacity) % capacity).U else true.B
      (j.U < io.enqValid) && isTargetSlot
    })
    val writeEnable = matches.asUInt.orR
    val writeData   = suppressEnumCastWarning { Mux1H(matches, io.enqData) }
    buffer(i) := Mux(writeEnable, writeData, buffer(i))
  }

  var nEnqueued = RegInit(0.U(io.nEnqueued.getWidth.W))
  enqPtr    := Mux(io.flush, 0.U, enqPtr + io.enqValid)
  deqPtr    := Mux(io.flush, 0.U, deqPtr + io.deqReady)
  nEnqueued := Mux(io.flush, 0.U, nEnqueued + io.enqValid - io.deqReady)

  io.nEnqueued := nEnqueued
  io.nSpace    := capacity.U - nEnqueued

  io.dataOut := (if (capacity > 1) {
                   VectorWindow.circularMux4(buffer, deqPtr, n)
                 } else {
                   buffer
                 })
}
