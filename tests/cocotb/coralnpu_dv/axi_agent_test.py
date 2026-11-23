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
"""Directed tests for the AXI slave-port agent and the sequences."""

import cocotb
import random
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from cocotb.queue import Queue

from coralnpu_test_utils.sim_backends.verilator_test_fixture import VerilatorTestFixture
from tb.axi_slave_agent import AxiSlaveAgent
from tb.sequences import ReadBufferSequence, WriteBufferSequence, KickoffSequence, word_bytes
from tb.transaction import AxiTransaction, TxnKind, AxiResp
from tb.memory_scoreboard import AxiMemoryScoreboard
from tb.env import CoralNpuEnv, EnvConfig
from tb.halt_monitor import HaltMonitor

VWMUL_ELF = "coralnpu_hw/tests/cocotb/coralnpu_dv/vwmul.elf"
EXT_MEM_ELF = "coralnpu_hw/tests/cocotb/coralnpu_dv/ext_mem.elf"
BUFFER_BYTES = 32
RANDOM_WINDOW = (0x14000, 0x16000)
RANDOM_OPS = 60
MAX_ACCESS_BYTES = 64

TIMEOUT_CYCLES = 20000

CSR_RESET = 0x0
CSR_PC_START = 0x4
CSR_STATUS = 0x8
CSR_UNMAPPED = 0x200  # inside the 4 KB CSR region, but no register
STATUS_HALTED = 1 << 0

EXT_BASE = 0x20000000
EXT_WORDS = 16
EXT_SUM = 0x88888888  # 0x01010101 * (1 + 2 + ... + 16)


@cocotb.test()
async def axi_write_read_back(dut):
    """Two concurrent writes: read back, and seen exactly by the monitor."""
    fixture = await VerilatorTestFixture.Create(dut)
    await fixture.load_elf_and_lookup_symbols(
        runfiles.Create().Rlocation(VWMUL_ELF), ["input_a", "input_b"]
    )
    agent = AxiSlaveAgent("axi", dut, fixture.core_mini_axi)
    observed, observed_reads = Queue(), Queue()
    agent.monitor.write_ap.connect(observed)
    agent.monitor.read_ap.connect(observed_reads)
    agent.start()

    rng = np.random.default_rng(7)
    data = {
        fixture.symbols[name]:
        rng.integers(0, 256, BUFFER_BYTES, dtype=np.uint8)
        for name in ("input_a", "input_b")
    }

    tasks = [
        cocotb.start_soon(
            WriteBufferSequence(f"write_{addr:#x}", addr,
                                payload).start(agent.sequencer)
        ) for addr, payload in data.items()
    ]
    for task in tasks:
        await task

    for addr, expected in data.items():
        read = ReadBufferSequence(f"read_{addr:#x}", addr, BUFFER_BYTES)
        await read.start(agent.sequencer)
        assert np.array_equal(
            read.result, expected
        ), f"readback at {addr:#x}: {read.result} != {expected}"

    seen = [observed.get_nowait() for _ in range(observed.qsize())]
    assert len(seen) == len(
        data
    ), f"monitor saw {len(seen)} writes, expected {len(data)}"
    for txn in seen:
        assert txn.addr in data, f"unexpected write {txn}"
        sent = AxiTransaction(TxnKind.WRITE, txn.addr, data[txn.addr])
        assert txn.compare(sent), f"monitor saw {txn}, sequence sent {sent}"
        capacity = (txn.burst_len + 1) * (1 << txn.size)
        assert capacity >= len(
            txn.data
        ), f"burst too small for {txn}: len={txn.burst_len} size={txn.size}"
    text = str(seen[0])
    assert text.startswith(f"WRITE addr={seen[0].addr:#x} len=32 data="), text

    reads = [
        observed_reads.get_nowait() for _ in range(observed_reads.qsize())
    ]
    assert reads, "the read monitor saw no reads"
    for addr, payload in data.items():
        covering = [
            t for t in reads
            if t.addr <= addr and addr + len(payload) <= t.addr + len(t.data)
        ]
        assert covering, f"no observed read covers {addr:#x}"
        offset = addr - covering[0].addr
        assert np.array_equal(
            covering[0].data[offset:offset + len(payload)], payload
        ), f"read monitor saw {covering[0]}"
    assert all(t.resp == AxiResp.OKAY for t in seen + reads), \
        "a write or read did not get an OKAY response"
    agent.protocol.check_phase()
    dut._log.info(
        f"PASS: {len(seen)} writes seen by the monitor, all read back"
    )


@cocotb.test()
async def axi_slave_rw_random(dut):
    """Random writes and reads, every read checked by the memory scoreboard."""
    fixture = await VerilatorTestFixture.Create(dut)
    env = CoralNpuEnv(
        "env",
        dut,
        fixture.core_mini_axi,
        EnvConfig(cosim=False, memory_scoreboard=True),
    )
    env.build_phase()
    env.connect_phase()
    env.start_run_phase()
    sqr = env.sequencer

    seed = random.getrandbits(32)  # cocotb seeds `random` from RANDOM_SEED
    dut._log.info(f"stimulus seed {seed}")
    rng = np.random.default_rng(seed)
    start, end = RANDOM_WINDOW
    written = []
    for i in range(RANDOM_OPS):
        if written and rng.random() < 0.5:
            addr, length = written[int(rng.integers(len(written)))]
            await ReadBufferSequence(f"read_{i}", addr, length).start(sqr)
        else:
            length = int(rng.integers(1, MAX_ACCESS_BYTES + 1))
            addr = int(rng.integers(start, end - length))
            data = rng.integers(0, 256, length, dtype=np.uint8)
            await WriteBufferSequence(f"write_{i}", addr, data).start(sqr)
            written.append((addr, length))
    await ReadBufferSequence("sweep", start, end - start).start(sqr)

    env.check_phase()
    dut._log.info(
        f"PASS: {RANDOM_OPS} random accesses and a sweep, all checked"
    )


def _drain(queue) -> list:
    return [queue.get_nowait() for _ in range(queue.qsize())]


async def _read_word(sequencer, addr: int) -> int:
    read = ReadBufferSequence(f"read_{addr:#x}", addr, 4)
    await read.start(sequencer)
    return int(read.result.view(np.uint32)[0])


@cocotb.test()
async def axi_slave_csr(dut):
    """Control registers: reset values, read/write, status, error responses."""
    fixture = await VerilatorTestFixture.Create(dut)
    await fixture.load_elf_and_lookup_symbols(
        runfiles.Create().Rlocation(VWMUL_ELF), []
    )
    base = fixture.core_mini_axi.csr_base_addr
    agent = AxiSlaveAgent("axi", dut, fixture.core_mini_axi)
    halt = HaltMonitor("halt", dut)
    writes = Queue()
    agent.monitor.write_ap.connect(writes)
    agent.start()
    halt.start()
    sqr = agent.sequencer

    assert await _read_word(sqr, base + CSR_RESET) == 0b11
    assert await _read_word(sqr, base + CSR_STATUS) == 0
    await WriteBufferSequence("pc", base + CSR_PC_START,
                              word_bytes(0x1234)).start(sqr)
    assert await _read_word(sqr, base + CSR_PC_START) == 0x1234
    for offset in (CSR_STATUS, CSR_UNMAPPED):
        await WriteBufferSequence(
            f"bad_{offset:#x}", base + offset, word_bytes(0xFFFFFFFF)
        ).start(sqr)
    await KickoffSequence("kickoff", base, fixture.entry_point).start(sqr)
    await halt.wait_halted(TIMEOUT_CYCLES)
    assert await _read_word(sqr, base + CSR_RESET) == 0
    assert await _read_word(sqr, base + CSR_STATUS) == STATUS_HALTED

    seen = _drain(writes)
    got = [(txn.addr - base, txn.resp) for txn in seen]
    expected = [
        (CSR_PC_START, AxiResp.OKAY),
        (CSR_STATUS, AxiResp.SLVERR),
        (CSR_UNMAPPED, AxiResp.SLVERR),
        # KickoffSequence: entry PC, clock on with reset held, release reset
        (CSR_PC_START, AxiResp.OKAY),
        (CSR_RESET, AxiResp.OKAY),
        (CSR_RESET, AxiResp.OKAY),
    ]
    assert got == expected, f"CSR writes {got}, expected {expected}"
    halt.check_phase()
    agent.protocol.check_phase()
    dut._log.info(
        f"PASS: {len(seen)} CSR writes with the right responses, "
        f"status halted at cycle {halt.halted_cycle}"
    )


@cocotb.test()
async def axi_master_ext_mem(dut):
    """The core writes and reads external memory over the AXI master port."""
    fixture = await VerilatorTestFixture.Create(dut)
    await fixture.load_elf_and_lookup_symbols(
        runfiles.Create().Rlocation(EXT_MEM_ELF), ["ext_sum"]
    )
    bfm = fixture.core_mini_axi
    env = CoralNpuEnv(
        "env",
        dut,
        bfm,
        EnvConfig(cosim=False, halt_monitor=True, master_agent=True),
    )
    env.build_phase()
    master_monitor = env.axi_master.monitor
    memory = AxiMemoryScoreboard("master.memory", mmio_base=None)
    master_monitor.write_ap.connect(memory.analysis_export)
    master_monitor.read_ap.connect(memory.analysis_export)
    writes, reads = Queue(), Queue()
    master_monitor.write_ap.connect(writes)
    master_monitor.read_ap.connect(reads)
    env.connect_phase()
    env.start_run_phase()
    memory.start()

    await KickoffSequence("kickoff", bfm.csr_base_addr,
                          fixture.entry_point).start(env.sequencer)
    await env.halt.wait_halted(TIMEOUT_CYCLES)

    total = await _read_word(env.sequencer, fixture.symbols["ext_sum"])
    assert total == EXT_SUM, f"ext_sum {total:#x}, expected {EXT_SUM:#x}"
    words = bfm.memory[:4 * EXT_WORDS].view(np.uint32)
    expected = 0x01010101 * np.arange(1, EXT_WORDS + 1, dtype=np.uint32)
    assert np.array_equal(words, expected), f"external memory {words}"
    span = set(range(EXT_BASE, EXT_BASE + 4 * EXT_WORDS))
    for name, queue in (("written", writes), ("read", reads)):
        covered = {
            t.addr + i
            for t in _drain(queue)
            for i in range(len(t.data))
        }
        assert span <= covered, f"master monitor: not every word {name}"
    memory.check_phase()
    env.check_phase()
    dut._log.info(
        f"PASS: {EXT_WORDS} external words written and read back over the "
        f"master port, sum {total:#x}"
    )