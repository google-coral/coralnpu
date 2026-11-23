# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import cocotb
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from cocotb.queue import Queue

from coralnpu_test_utils.sim_backends.verilator_test_fixture import VerilatorTestFixture
from tb.env import CoralNpuEnv, EnvConfig
from tb.irq import MCAUSE, MIE_BIT
from tb.irq_agent import IrqPulseSequence
from tb.sequences import (
    KickoffSequence,
    ReadBufferSequence,
    WriteBufferSequence,
    word_bytes,
)

IRQ_ELF = "coralnpu_hw/tests/cocotb/coralnpu_dv/irq_smoke.elf"
SYMBOLS = ["irq_enable", "irq_count", "irq_cause"]
HOLD_CYCLES = 100
TIMEOUT_CYCLES = 5000


async def _read_word(sequencer, addr: int) -> int:
    read = ReadBufferSequence(f"read_{addr:#x}", addr, 4)
    await read.start(sequencer)
    return int(read.result.view(np.uint32)[0])


async def _take_one_interrupt(dut, irq: str):
    fixture = await VerilatorTestFixture.Create(dut)
    await fixture.load_elf_and_lookup_symbols(
        runfiles.Create().Rlocation(IRQ_ELF), SYMBOLS
    )
    sym = fixture.symbols
    # No cosim: the ISS can't know when the RTL takes an interrupt.
    env = CoralNpuEnv(
        "env",
        dut,
        fixture.core_mini_axi,
        EnvConfig(cosim=False, halt_monitor=True, irq_agent=True),
    )
    env.build_phase()
    edges = Queue()
    env.irq.monitor.irq_ap.connect(edges)
    env.connect_phase()
    env.start_run_phase()

    await WriteBufferSequence(
        "arm", sym["irq_enable"], word_bytes(MIE_BIT[irq])
    ).start(env.sequencer)
    await KickoffSequence(
        "kickoff", fixture.core_mini_axi.csr_base_addr, fixture.entry_point
    ).start(env.sequencer)
    await env.halt.wait_wfi(TIMEOUT_CYCLES)
    await IrqPulseSequence(f"pulse_{irq}", irq,
                           HOLD_CYCLES).start(env.irq.sequencer)
    await env.halt.wait_halted(TIMEOUT_CYCLES)

    count = await _read_word(env.sequencer, sym["irq_count"])
    cause = await _read_word(env.sequencer, sym["irq_cause"])
    assert count == 1, f"{irq}: handler ran {count} times, expected once"
    assert cause == MCAUSE[irq], \
        f"{irq}: mcause {cause:#x}, expected {MCAUSE[irq]:#x}"
    seen = [edges.get_nowait() for _ in range(edges.qsize())]
    assert [(e.name, e.level) for e in seen] == [(irq, 1), (irq, 0)], seen
    env.check_phase()  # slave-port protocol, clean halt
    dut._log.info(
        f"PASS: {irq} interrupt taken once, mcause={cause:#x}, "
        f"halted at cycle {env.halt.halted_cycle}"
    )


@cocotb.test()
async def irq_external(dut):
    await _take_one_interrupt(dut, "external")


@cocotb.test()
async def irq_software(dut):
    await _take_one_interrupt(dut, "software")


@cocotb.test()
async def irq_timer(dut):
    await _take_one_interrupt(dut, "timer")
