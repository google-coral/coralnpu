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
"""Cocotb testbench for DmaCore.

Structure mirrors the flow the DMA will be driven with from C:

    1. set CTRL.enable over the TL-UL device port
    2. push a descriptor into W0..W7; the write of W7 submits it
    3. a memory agent on the host port serves Gets and absorbs Puts
    4. poll STATUS until done
    5. compare the agent's memory against the expected result
"""

import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

# DLENB in bytes. p.w = dataBits / 8.
N = 16
GMAX = N.bit_length() - 1  # 4
BUF_BYTES = N * N  # 256; one strided pass = N beats of N bytes

CLK_PERIOD_NS = 10

CTRL = 0x00
STATUS = 0x04
DONE_COUNT = 0x08
PASS_REM = 0x0C
SRC_ADDR_HI = 0x10
DST_ADDR_HI = 0x14
RSVD_18 = 0x18
RSVD_1C = 0x1C
DESC_BASE = 0x20  # W0..W7: SRC_ADDR, DST_ADDR, SRC_STRIDE, DST_STRIDE,
#                 ROW_BYTES, ROWS, PLANE_STRIDE, CFG
CFG = DESC_BASE + 7 * 4

CTRL_ENABLE = 1 << 0
CTRL_CLEAR_ERR = 1 << 3

MODE_COPY = 0
MODE_DEINT = 1

STATUS_BUSY = 1 << 0
STATUS_DONE = 1 << 1
STATUS_ERROR = 1 << 2
STATUS_ALIGN_ERR = 1 << 3
STATUS_CFG_ERR = 1 << 4
STATUS_XFER_ERR = 1 << 5

# If DmaCsr places read data at the LSBs of the beat (as CoreTlulCSR does)
# rather than in the lane implied by the address, set this False.
CSR_READ_DATA_IN_LANE = True

OP_A_PUT_FULL = 0
OP_A_PUT_PARTIAL = 1
OP_A_GET = 4

OP_D_ACCESS_ACK = 0
OP_D_ACCESS_ACK_DATA = 1

SRC_BASE = 0x8000_0000
DST_BASE = 0x2000_0000


def make_cfg(mode, xfer_width=0, n_channels=0):
    """Pack W7 (CFG / SUBMIT): MODE [1:0], XFER_WIDTH [4:2], N_CHANNELS [9:5]."""
    return (mode
            & 0x3) | ((xfer_width & 0x7) << 2) | ((n_channels & 0x1F) << 5)


def round_up(n, m=N):
    return (n + m - 1) // m * m


def copy_descriptor(src, dst, row_bytes, rows=1, src_stride=0, dst_stride=0):
    """W0..W7 for a COPY of rows x row_bytes."""
    return [
        src, dst, src_stride, dst_stride, row_bytes, rows, 0,
        make_cfg(MODE_COPY)
    ]


def deint_descriptor(src, dst, area_size, n_channels, elem_size):
    """W0..W7 for a 1-D de-interleave into n_channels planes of area_size bytes."""
    return [
        src, dst, 0, 0, area_size, 1,
        round_up(area_size),
        make_cfg(MODE_DEINT,
                 elem_size.bit_length() - 1, n_channels)
    ]


def golden_planes(src_bytes, n_areas, elem_size):
    """Return a list of n_areas plane byte-strings."""
    if n_areas == 1:
        return [bytes(src_bytes)]
    dtype = {1: np.uint8, 2: np.uint16, 4: np.uint32, 8: np.uint64}[elem_size]
    elems = np.frombuffer(src_bytes, dtype=dtype)
    planes = elems.reshape(-1, n_areas).T
    return [planes[j].tobytes() for j in range(n_areas)]


async def tl_device_access(dut, opcode, addr, size, mask, data=0):
    """One A beat on the device port and its D response.

    Returns (d_data, d_error, stall_cycles), where stall_cycles counts the
    cycles the beat was offered with a_ready low.
    """
    await RisingEdge(dut.clock)
    dut.io_tl_device_a_valid.value = 1
    dut.io_tl_device_a_bits_opcode.value = opcode
    dut.io_tl_device_a_bits_param.value = 0
    dut.io_tl_device_a_bits_size.value = size
    dut.io_tl_device_a_bits_source.value = 0
    dut.io_tl_device_a_bits_address.value = addr
    dut.io_tl_device_a_bits_mask.value = mask
    dut.io_tl_device_a_bits_data.value = data

    stall_cycles = 0
    while True:
        await FallingEdge(dut.clock)
        if dut.io_tl_device_a_ready.value == 1:
            break
        stall_cycles += 1
    await RisingEdge(dut.clock)
    dut.io_tl_device_a_valid.value = 0

    d_data, d_error = await _await_csr_response(dut)
    return d_data, d_error, stall_cycles


async def csr_write(dut, addr, value):
    """32-bit register write. One PutPartialData beat with a 4-byte mask.

    The byte offset inside the aligned N-byte beat selects the lane that
    carries the data, the same way CoreTlulCSR does.
    """
    byte_off = addr % N
    _, err, _ = await tl_device_access(
        dut, OP_A_PUT_PARTIAL, addr, 2, 0xF << byte_off,
        (value & 0xFFFFFFFF) << (8 * byte_off)
    )
    assert err == 0, f"CSR write to 0x{addr:02x} returned error"


async def csr_read(dut, addr):
    """32-bit register read. One Get beat."""
    byte_off = addr % N
    data, err, _ = await tl_device_access(
        dut, OP_A_GET, addr, 2, 0xF << byte_off
    )
    assert err == 0, f"CSR read of 0x{addr:02x} returned error (unmapped address?)"
    if CSR_READ_DATA_IN_LANE:
        return (data >> (8 * byte_off)) & 0xFFFFFFFF
    return data & 0xFFFFFFFF


async def csr_read_error(dut, addr):
    """Read addr and return only the D-channel error bit."""
    _, err, _ = await tl_device_access(
        dut, OP_A_GET, addr, 2, 0xF << (addr % N)
    )
    return err


async def push_scalar(dut, words):
    """Push W0..W7 as eight 32-bit Puts; the last one, W7, submits."""
    for i, word in enumerate(words):
        await csr_write(dut, DESC_BASE + 4 * i, word)


async def push_vector(dut, words):
    """Push W0..W7 as two full 128-bit Puts, like a vector segmented store.

    Beat A carries W0..W3 at 0x20, beat B carries W4..W7 at 0x30 and submits.
    Returns the stall cycles of (beat A, beat B).
    """
    stalls = []
    for beat in range(2):
        data = 0
        for i, word in enumerate(words[4 * beat:4 * beat + 4]):
            data |= (word & 0xFFFFFFFF) << (32 * i)
        _, err, stall = await tl_device_access(
            dut, OP_A_PUT_FULL, DESC_BASE + N * beat, GMAX, (1 << N) - 1, data
        )
        assert err == 0, f"descriptor beat {beat} returned error"
        stalls.append(stall)
    return tuple(stalls)


async def _await_csr_response(dut):
    """Wait for the D beat and return (data, error)."""
    dut.io_tl_device_d_ready.value = 1
    while True:
        await FallingEdge(dut.clock)
        if dut.io_tl_device_d_valid.value == 1:
            data = int(dut.io_tl_device_d_bits_data.value)
            err = int(dut.io_tl_device_d_bits_error.value)
            await RisingEdge(dut.clock)
            dut.io_tl_device_d_ready.value = 0
            return data, err


class TlulMemoryAgent:
    """Device-side TL-UL responder backed by a sparse byte dict.

    Serves Get with AccessAckData and PutFullData/PutPartialData with
    AccessAck. Response latency and ordering are configurable so the DUT is
    exercised with several requests in flight and, optionally, with responses
    returned out of order.
    """

    def __init__(
        self,
        dut,
        prefix="io_tl_host",
        data_bytes=N,
        min_latency=1,
        max_latency=1,
        reorder=False,
        p_a_ready=1.0,
        max_outstanding=64,
    ):
        self.dut = dut
        self.prefix = prefix
        self.data_bytes = data_bytes
        self.min_latency = min_latency
        self.max_latency = max_latency
        self.reorder = reorder
        self.p_a_ready = p_a_ready
        self.max_outstanding = max_outstanding

        self.mem = {}  # addr -> byte
        self.pending = []  # queued responses
        self.cycle = 0
        self.gets = 0
        self.puts = 0
        self.puts_with_gets_pending = 0  # Puts accepted while a Get response was still owed
        self.error_addrs = set()

    # ------------------------------------------------------------- signals

    def _sig(self, suffix):
        return getattr(self.dut, f"{self.prefix}_{suffix}")

    def _has(self, suffix):
        return hasattr(self.dut, f"{self.prefix}_{suffix}")

    # ---------------------------------------------------------- memory API

    def preload(self, addr, data):
        for i, b in enumerate(bytes(data)):
            self.mem[addr + i] = b

    def preload_random(self, addr, n_bytes):
        data = np.random.randint(0, 256, size=n_bytes, dtype=np.uint8)
        self.preload(addr, data.tobytes())
        return data

    def read(self, addr, n_bytes):
        return np.array([self.mem.get(addr + i, 0) for i in range(n_bytes)],
                        dtype=np.uint8)

    def touched(self, addr, n_bytes):
        """True if any byte in the range has ever been written."""
        return any((addr + i) in self.mem for i in range(n_bytes))

    # ----------------------------------------------------------- internals

    def _read_word(self, addr):
        word = 0
        for i in range(self.data_bytes):
            word |= self.mem.get(addr + i, 0) << (8 * i)
        return word

    def _write_word(self, addr, data, mask):
        for i in range(self.data_bytes):
            if (mask >> i) & 1:
                self.mem[addr + i] = (data >> (8 * i)) & 0xFF

    def _accept(self):
        opcode = int(self._sig("a_bits_opcode").value)
        size = int(self._sig("a_bits_size").value)
        source = int(self._sig("a_bits_source").value)
        addr = int(self._sig("a_bits_address").value)
        mask = int(self._sig("a_bits_mask").value)

        expected_size = self.data_bytes.bit_length() - 1
        assert size == expected_size, (
            f"expected full-beat size={expected_size}, got {size} "
            f"at addr 0x{addr:08x}"
        )
        assert addr % self.data_bytes == 0, (
            f"unaligned bus address 0x{addr:08x}"
        )

        error = addr in self.error_addrs
        latency = random.randint(self.min_latency, self.max_latency)

        if opcode == OP_A_GET:
            self.gets += 1
            self.pending.append({
                "source": source,
                "opcode": OP_D_ACCESS_ACK_DATA,
                "size": size,
                "data": self._read_word(addr),
                "error": error,
                "ready_at": self.cycle + latency,
            })
        elif opcode in (OP_A_PUT_FULL, OP_A_PUT_PARTIAL):
            self.puts += 1
            if any(r["opcode"] == OP_D_ACCESS_ACK_DATA for r in self.pending):
                self.puts_with_gets_pending += 1
            data = int(self._sig("a_bits_data").value)
            if opcode == OP_A_PUT_FULL:
                full = (1 << self.data_bytes) - 1
                assert mask == full, (
                    f"PutFullData with partial mask 0x{mask:x} "
                    f"at addr 0x{addr:08x}"
                )
            if not error:
                self._write_word(addr, data, mask)
            self.pending.append({
                "source": source,
                "opcode": OP_D_ACCESS_ACK,
                "size": size,
                "data": 0,
                "error": error,
                "ready_at": self.cycle + latency,
            })
        else:
            raise AssertionError(f"unsupported A opcode {opcode}")

    def _pick(self):
        eligible = [r for r in self.pending if r["ready_at"] <= self.cycle]
        if not eligible:
            return None
        if self.reorder:
            return random.choice(eligible)
        oldest = self.pending[0]
        return oldest if oldest in eligible else None

    def _drive_d(self, resp):
        if resp is None:
            self._sig("d_valid").value = 0
            return
        self._sig("d_valid").value = 1
        self._sig("d_bits_opcode").value = resp["opcode"]
        self._sig("d_bits_param").value = 0
        self._sig("d_bits_size").value = resp["size"]
        self._sig("d_bits_source").value = resp["source"]
        self._sig("d_bits_data").value = resp["data"]
        self._sig("d_bits_error").value = 1 if resp["error"] else 0
        if self._has("d_bits_sink"):
            self._sig("d_bits_sink").value = 0

    # ---------------------------------------------------------------- main

    async def run(self):
        self._sig("a_ready").value = 0
        self._drive_d(None)
        offered = None

        while True:
            await FallingEdge(self.dut.clock)

            if (int(self._sig("a_valid").value) == 1
                    and int(self._sig("a_ready").value) == 1):
                self._accept()

            if (int(self._sig("d_valid").value) == 1
                    and int(self._sig("d_ready").value) == 1):
                assert offered is not None, "d fired with no offer"
                self.pending.remove(offered)
                offered = None

            await RisingEdge(self.dut.clock)
            self.cycle += 1

            room = len(self.pending) < self.max_outstanding
            self._sig("a_ready").value = (
                1 if (room and random.random() < self.p_a_ready) else 0
            )

            offered = self._pick()
            self._drive_d(offered)

    # ----------------------------------------------------------- diagnostics

    def assert_quiescent(self):
        assert not self.pending, (
            f"{len(self.pending)} responses still pending: "
            f"{[r['source'] for r in self.pending]}"
        )


async def reset_dut(dut):
    dut.reset.value = 1
    dut.io_tl_device_a_valid.value = 0
    dut.io_tl_device_d_ready.value = 0
    await ClockCycles(dut.clock, 5)
    dut.reset.value = 0
    await ClockCycles(dut.clock, 2)


async def wait_done(dut, timeout_cycles):
    """Poll STATUS until done or error. Returns the status word."""
    polls = 0
    while True:
        status = await csr_read(dut, STATUS)
        if status & (STATUS_DONE | STATUS_ERROR):
            return status
        polls += 1
        assert polls * 8 < timeout_cycles, (
            f"DMA did not complete within {timeout_cycles} cycles "
            f"(last status 0x{status:02x})"
        )


def timeout_for(length, agent, n_areas=1):
    """Generous cycle bound: beats * worst-case latency, plus slack."""
    if n_areas == 1:
        beats = (length + N - 1) // N
    else:
        area = length // n_areas
        beats = ((area + N - 1) // N) * n_areas
    return beats * (agent.max_latency + 16) + 1000


async def submit(dut, words, push=push_vector):
    """Enable and clear errors, then push one descriptor."""
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    return await push(dut, words)


async def dma_transfer(
    dut, agent, src, dst, length, n_areas=1, elem_size=None, push=push_vector
):
    """Drive one full 1-D transfer the way the C library will.

    n_areas=1 is a COPY of length bytes; otherwise a de-interleave into n_areas
    planes. Returns the STATUS word at completion.
    """
    if elem_size is None:
        elem_size = N if n_areas == 1 else 1

    if n_areas == 1:
        words = copy_descriptor(src, dst, length)
    else:
        words = deint_descriptor(
            src, dst, length // n_areas, n_areas, elem_size
        )
    await submit(dut, words, push)
    return await wait_done(dut, timeout_for(length, agent, n_areas))


async def run_and_check(
    dut, agent, length, src=SRC_BASE, dst=DST_BASE, n_areas=1, elem_size=None
):
    """Preload, transfer, verify. The common body of most tests."""
    if elem_size is None:
        elem_size = N if n_areas == 1 else 1

    src_bytes = agent.preload_random(src, length).tobytes()
    status = await dma_transfer(
        dut, agent, src, dst, length, n_areas, elem_size
    )

    assert status & STATUS_DONE, f"expected done, got status 0x{status:02x}"
    assert not (
        status & STATUS_ERROR
    ), f"unexpected error, status 0x{status:02x}"

    # Planes are padded to a whole number of beats, so the destination has gaps.
    area_size = length // n_areas
    row_pitch = ((area_size + N - 1) // N) * N

    for j, plane in enumerate(golden_planes(src_bytes, n_areas, elem_size)):
        plane_dst = dst + j * row_pitch
        actual = agent.read(plane_dst, area_size).tobytes()
        if actual != plane:
            diff = next(i for i in range(area_size) if actual[i] != plane[i])
            dut._log.error(
                f"len={length} n_areas={n_areas} elem={elem_size}: "
                f"plane {j} first diff at byte {diff}"
            )
            dut._log.error(f"  expected {list(plane[diff:diff+8])}")
            dut._log.error(f"  actual   {list(actual[diff:diff+8])}")
            assert False, f"plane {j} mismatch"

        # The gap after each plane must be untouched: proves maskAll works.
        gap = row_pitch - area_size
        if n_areas > 1 and gap:
            assert not agent.touched(plane_dst + area_size, gap), (
                f"plane {j}: drain wrote into the {gap}-byte gap after the plane"
            )

    agent.assert_quiescent()
    assert dut.io_busy.value == 0, "busy still asserted after done"


async def setup(dut, **agent_kwargs):
    """Start the clock, reset, launch the memory agent."""
    cocotb.start_soon(Clock(dut.clock, CLK_PERIOD_NS, unit="ns").start())
    agent = TlulMemoryAgent(dut, **agent_kwargs)
    cocotb.start_soon(agent.run())
    await reset_dut(dut)
    return agent


@cocotb.test()
async def test_dma_smoke(dut):
    """Single beat, single chunk. If this fails nothing else matters."""
    agent = await setup(dut)
    await run_and_check(dut, agent, length=N)
    dut._log.info("smoke PASSED")


@cocotb.test()
async def test_dma_single_chunk(dut):
    """Multiple beats, still one chunk. Exercises one fill-drain cycle."""
    agent = await setup(dut)
    for beats in (2, 4, N // 2, N):
        await run_and_check(dut, agent, length=beats * N)
        dut._log.info(f"single chunk, {beats} beats PASSED")


@cocotb.test()
async def test_dma_partial_tail(dut):
    """len not a multiple of N. Proves lastMask on the final Put."""
    agent = await setup(dut)
    for length in (1, 2, N - 1, N + 1, 3 * N + 7):
        dst = DST_BASE + 0x1000 * length  # fresh region each time
        expected = agent.preload_random(SRC_BASE, length)
        status = await dma_transfer(dut, agent, SRC_BASE, dst, length)
        assert status & STATUS_DONE

        actual = agent.read(dst, length)
        assert np.array_equal(actual, expected), f"data mismatch, len={length}"

        # Bytes past len inside the final beat must not have been written.
        tail = (N - (length % N)) % N
        if tail:
            assert not agent.touched(dst + length, tail), (
                f"drain wrote {tail} bytes past len={length}"
            )
        agent.assert_quiescent()
        dut._log.info(f"partial tail len={length} PASSED")


@cocotb.test()
async def test_dma_multi_chunk(dut):
    """len > buffer capacity. Proves the chunk loop and the done condition.

    This is the test that catches a done condition gated only on the drain
    engine: remaining hits zero when fill ACCEPTS the last chunk, at which
    point drain has not started and is therefore idle.
    """
    agent = await setup(dut)
    for chunks in (2, 3, 5):
        length = chunks * BUF_BYTES
        await run_and_check(dut, agent, length=length)
        dut._log.info(f"multi chunk, {chunks} chunks PASSED")


@cocotb.test()
async def test_dma_multi_chunk_partial(dut):
    """Multiple chunks with a ragged tail. Both paths at once."""
    agent = await setup(dut)
    for length in (BUF_BYTES + 1, 2 * BUF_BYTES + N + 5, 3 * BUF_BYTES - 1):
        dst = DST_BASE + 0x10000 * (length % 7)
        expected = agent.preload_random(SRC_BASE, length)
        status = await dma_transfer(dut, agent, SRC_BASE, dst, length)
        assert status & STATUS_DONE
        assert np.array_equal(agent.read(dst, length),
                              expected), (f"data mismatch, len={length}")
        agent.assert_quiescent()
        dut._log.info(f"multi chunk partial len={length} PASSED")


@cocotb.test()
async def test_dma_back_to_back(dut):
    """Several transfers with no reset between. Proves counters clear."""
    agent = await setup(dut)
    for i in range(8):
        length = random.choice([N, 3 * N, BUF_BYTES, BUF_BYTES + N + 3])
        src = SRC_BASE + i * 0x10000
        dst = DST_BASE + i * 0x10000
        await run_and_check(dut, agent, length=length, src=src, dst=dst)
    dut._log.info("back to back PASSED")


@cocotb.test()
async def test_dma_align_error(dut):
    """Misaligned src or dst sets align_error and issues no bus traffic."""
    agent = await setup(dut)

    for src, dst in ((SRC_BASE + 1, DST_BASE), (SRC_BASE, DST_BASE + 4)):
        gets_before, puts_before = agent.gets, agent.puts
        status = await dma_transfer(dut, agent, src, dst, N)

        assert status & STATUS_ERROR, "expected error"
        assert status & STATUS_ALIGN_ERR, "expected align_error bit"
        assert not (status & STATUS_DONE), "done set on a rejected transfer"
        assert agent.gets == gets_before and agent.puts == puts_before, (
            "rejected transfer still issued bus traffic"
        )
        dut._log.info(f"align error src=0x{src:x} dst=0x{dst:x} PASSED")


@cocotb.test()
async def test_dma_cfg_error(dut):
    """Unsupported descriptor configurations set cfg_error."""
    agent = await setup(dut)

    cases = [
        ("ROW_BYTES == 0", copy_descriptor(SRC_BASE, DST_BASE, 0)),
        (
            "XFER_WIDTH > gMax", [
                SRC_BASE, DST_BASE, 0, 0, 48, 1, 48,
                make_cfg(MODE_DEINT, GMAX + 1, 3)
            ]
        ),
        (
            "N_CHANNELS > N", [
                SRC_BASE, DST_BASE, 0, 0, 48, 1, 48,
                make_cfg(MODE_DEINT, 0, N + 1)
            ]
        ),
    ]

    for name, words in cases:
        gets_before, puts_before = agent.gets, agent.puts
        await submit(dut, words)
        status = await wait_done(dut, 500)

        assert status & STATUS_ERROR, f"{name}: expected error"
        assert status & STATUS_CFG_ERR, f"{name}: expected cfg_error bit"
        assert agent.gets == gets_before and agent.puts == puts_before, (
            f"{name}: rejected transfer still issued bus traffic"
        )
        dut._log.info(f"cfg error [{name}] PASSED")


@cocotb.test()
async def test_dma_cfg_error_area_size_zero(dut):
    """A de-interleave with ROW_BYTES == 0 sets cfg_error and issues no traffic."""
    agent = await setup(dut)
    gets_before, puts_before = agent.gets, agent.puts

    await submit(dut, deint_descriptor(SRC_BASE, DST_BASE, 0, 3, 1))
    status = await wait_done(dut, 500)

    assert status & STATUS_ERROR, f"expected error, got 0x{status:02x}"
    assert status & STATUS_CFG_ERR, f"expected cfg_error, got 0x{status:02x}"
    assert agent.gets == gets_before and agent.puts == puts_before, (
        "rejected transfer still issued bus traffic"
    )
    dut._log.info("cfg error [area_size == 0] PASSED")


@cocotb.test()
async def test_dma_source_integrity(dut):
    """The source region is unchanged after a transfer."""
    agent = await setup(dut)
    length = 2 * BUF_BYTES + N + 9
    expected = agent.preload_random(SRC_BASE, length)

    status = await dma_transfer(dut, agent, SRC_BASE, DST_BASE, length)
    assert status & STATUS_DONE

    assert np.array_equal(agent.read(SRC_BASE, length),
                          expected), ("source region was modified")
    dut._log.info("source integrity PASSED")


@cocotb.test()
async def test_dma_randomized(dut):
    """Random lengths and addresses, latency and reordering enabled."""
    agent = await setup(
        dut,
        min_latency=4,
        max_latency=40,
        reorder=True,
        p_a_ready=0.7,
    )

    num_iterations = 30
    for i in range(num_iterations):
        length = random.randint(1, 4 * BUF_BYTES)
        src = SRC_BASE + random.randint(0, 64) * N
        dst = DST_BASE + (i + 1) * 0x20000

        dut._log.info(
            f"[{i+1:02d}/{num_iterations}] len={length} "
            f"src=0x{src:08x} dst=0x{dst:08x}"
        )
        await run_and_check(dut, agent, length=length, src=src, dst=dst)

    dut._log.info("randomized PASSED")


@cocotb.test()
async def test_dma_strided_smoke(dut):
    """RGB de-interleave, one pass, no ragged tail."""
    agent = await setup(dut)
    await run_and_check(dut, agent, length=48, n_areas=3, elem_size=1)
    dut._log.info("strided smoke PASSED")


@cocotb.test()
async def test_dma_strided_tail(dut):
    """Ragged tail: exercises the mask on every beat of the final pass."""
    agent = await setup(dut)
    for length in (120, 96, 72, 24):
        dst = DST_BASE + 0x10000 * length
        await run_and_check(
            dut,
            agent,
            length=length,
            src=SRC_BASE,
            dst=dst,
            n_areas=3,
            elem_size=1
        )
        dut._log.info(f"strided tail len={length} PASSED")


@cocotb.test()
async def test_dma_error_gate(dut):
    """A submit is dropped while an error is sticky; after CLEAR_ERROR it works."""
    agent = await setup(dut)

    # Misaligned src -> align_error, and no bus traffic.
    status = await dma_transfer(dut, agent, SRC_BASE + 1, DST_BASE, N)
    assert status & STATUS_ALIGN_ERR, f"expected align_err, got 0x{status:02x}"

    # Fix the address but do NOT clear: the submit must be dropped.
    gets_before, puts_before = agent.gets, agent.puts
    await push_vector(dut, copy_descriptor(SRC_BASE, DST_BASE, N))
    await ClockCycles(dut.clock, 50)
    assert agent.gets == gets_before and agent.puts == puts_before, (
        "transfer started while an error was still set"
    )
    status = await csr_read(dut, STATUS)
    assert status & STATUS_ALIGN_ERR and not (status & STATUS_BUSY), (
        f"dropped submit changed STATUS: 0x{status:02x}"
    )

    # Clear (run_and_check goes through dma_transfer, which clears) -> it works.
    await run_and_check(dut, agent, length=N)
    dut._log.info("error gate PASSED")


@cocotb.test()
async def test_dma_strided_randomized(dut):
    """Random stride, element size and length, with latency and backpressure."""
    agent = await setup(
        dut, min_latency=4, max_latency=40, reorder=True, p_a_ready=0.7
    )

    for i in range(30):
        n_areas = random.randint(1, N)
        elem_size = N if n_areas == 1 else random.choice([1, 2, 4, 8])
        unit = n_areas * elem_size
        length = unit * random.randint(1, 4096 // unit)

        src = SRC_BASE + random.randint(0, 64) * N
        dst = DST_BASE + (i + 1) * 0x20000

        dut._log.info(
            f"[{i+1:02d}/30] n_areas={n_areas} elem={elem_size} len={length}"
        )
        await run_and_check(
            dut,
            agent,
            length=length,
            src=src,
            dst=dst,
            n_areas=n_areas,
            elem_size=elem_size
        )

    dut._log.info("strided randomized PASSED")


@cocotb.test()
async def test_dma_bypass_used(dut):
    """Memcopy overlaps Gets and Puts, which the pass-by-pass path never does."""
    agent = await setup(dut, min_latency=10, max_latency=10)
    await run_and_check(dut, agent, length=1024)
    assert agent.puts_with_gets_pending > 0, (
        "no Put was accepted while a Get was outstanding: bypass not in use"
    )
    dut._log.info(
        f"bypass used PASSED ({agent.puts_with_gets_pending} of {agent.puts} Puts "
        f"overlapped outstanding Gets)"
    )


@cocotb.test()
async def test_dma_bypass_bus_error(dut):
    """A Get error mid-stream aborts cleanly; a retry after CLEAR_ERROR succeeds."""
    agent = await setup(dut, min_latency=5, max_latency=15)
    length = 1024
    agent.preload_random(SRC_BASE, length)
    agent.error_addrs.add(SRC_BASE + 20 * N)

    await submit(dut, copy_descriptor(SRC_BASE, DST_BASE, length))
    status = await wait_done(dut, timeout_for(length, agent))

    assert status & STATUS_ERROR, f"expected error, got 0x{status:02x}"
    assert status & STATUS_XFER_ERR, f"expected xfer_error, got 0x{status:02x}"
    assert not (
        status & STATUS_DONE
    ), f"done set on a failed transfer, 0x{status:02x}"

    busy_drop_limit = 200
    for _ in range(busy_drop_limit):
        if int(dut.io_busy.value) == 0:
            break
        await RisingEdge(dut.clock)
    assert int(dut.io_busy.value) == 0, (
        f"busy still high {busy_drop_limit} cycles after the error was reported"
    )
    await ClockCycles(dut.clock, 2)
    agent.assert_quiescent()

    agent.error_addrs.clear()
    await run_and_check(dut, agent, length=length, dst=DST_BASE + 0x10000)
    dut._log.info("bypass bus error PASSED")


@cocotb.test()
async def test_dma_mode_switch(dut):
    """Memcopy, strided, memcopy back to back: the switch between buffers is clean."""
    agent = await setup(dut, min_latency=4, max_latency=40, reorder=True)
    await run_and_check(dut, agent, length=1000, src=SRC_BASE, dst=DST_BASE)
    await run_and_check(
        dut,
        agent,
        length=120,
        src=SRC_BASE + 0x4000,
        dst=DST_BASE + 0x10000,
        n_areas=3,
        elem_size=1
    )
    await run_and_check(
        dut, agent, length=777, src=SRC_BASE + 0x8000, dst=DST_BASE + 0x20000
    )
    dut._log.info("mode switch PASSED")


def preload_rows(agent, src, rows, row_bytes, src_stride):
    """Random source covering every row, including each row's last-beat over-read."""
    return agent.preload_random(
        src, (rows - 1) * src_stride + round_up(row_bytes)
    )


async def copy_2d(dut, agent, words, push=push_vector):
    """Submit a COPY descriptor and wait for it; returns the STATUS word."""
    rows, row_bytes = words[5], words[4]
    await submit(dut, words, push)
    beats = rows * (round_up(row_bytes) // N)
    return await wait_done(dut, beats * (agent.max_latency + 16) + 1000)


def check_rows(dut, agent, src_bytes, words):
    """dst row r == src row r, and the bytes after each dst row are untouched."""
    _, dst, src_stride, dst_stride, row_bytes, rows, _, _ = words
    for r in range(rows):
        expected = src_bytes[r * src_stride:r * src_stride + row_bytes]
        actual = agent.read(dst + r * dst_stride, row_bytes)
        if not np.array_equal(actual, expected):
            bad = int(np.flatnonzero(actual != expected)[0])
            dut._log.error(
                f"row {r} byte {bad}: expected {list(expected[bad:bad + 8])}"
            )
            dut._log.error(
                f"row {r} byte {bad}: actual   {list(actual[bad:bad + 8])}"
            )
            assert False, f"row {r} mismatch, descriptor {words}"
        last = r == rows - 1
        gap = (round_up(row_bytes) if last else dst_stride) - row_bytes
        if gap:
            assert not agent.touched(dst + r * dst_stride + row_bytes, gap), (
                f"row {r}: drain wrote into the {gap}-byte gap after the row"
            )


async def run_2d_copy(
    dut, agent, src, dst, rows, row_bytes, src_stride, dst_stride
):
    src_bytes = preload_rows(agent, src, rows, row_bytes, src_stride)
    words = copy_descriptor(src, dst, row_bytes, rows, src_stride, dst_stride)
    status = await copy_2d(dut, agent, words)
    assert status & STATUS_DONE, f"expected done, got 0x{status:02x}, {words}"
    assert not (
        status & STATUS_ERROR
    ), f"unexpected error 0x{status:02x}, {words}"
    check_rows(dut, agent, src_bytes, words)
    agent.assert_quiescent()
    assert dut.io_busy.value == 0, "busy still asserted after done"


@cocotb.test()
async def test_dma_2d_copy(dut):
    """Strided-row COPY over a grid of strides, row counts and row sizes."""
    agent = await setup(dut)
    case = 0
    for stride in (16, 48, 64, 304):
        for rows in (1, 2, 16):
            for row_bytes in (16, 40, 48, 100):
                # Destination rows must not overlap; source rows may.
                dst_stride = stride if stride >= round_up(
                    row_bytes
                ) else round_up(row_bytes)
                case += 1
                await run_2d_copy(
                    dut, agent, SRC_BASE, DST_BASE + case * 0x10000, rows,
                    row_bytes, stride, dst_stride
                )
                dut._log.info(
                    f"2d copy rows={rows} row_bytes={row_bytes} "
                    f"src_stride={stride} dst_stride={dst_stride} PASSED"
                )


@cocotb.test()
async def test_dma_2d_copy_randomized(dut):
    """Random 2-D COPY descriptors with reordering, latency and backpressure."""
    agent = await setup(
        dut, min_latency=4, max_latency=40, reorder=True, p_a_ready=0.7
    )
    for i in range(30):
        rows = random.randint(1, 16)
        row_bytes = random.randint(1, 200)
        src_stride = N * random.randint(0, 24)
        dst_stride = round_up(row_bytes) + N * random.randint(0, 8)
        src = SRC_BASE + random.randint(0, 64) * N
        dst = DST_BASE + (i + 1) * 0x20000
        dut._log.info(
            f"[{i + 1:02d}/30] rows={rows} row_bytes={row_bytes} "
            f"src_stride={src_stride} dst_stride={dst_stride}"
        )
        await run_2d_copy(
            dut, agent, src, dst, rows, row_bytes, src_stride, dst_stride
        )
    dut._log.info("2d copy randomized PASSED")


@cocotb.test()
async def test_dma_push_scalar_vs_vector(dut):
    """The same descriptor pushed word by word or as two beats gives the same copy."""
    agent = await setup(dut)
    rows, row_bytes, src_stride, dst_stride = 5, 40, 64, 48
    src_bytes = preload_rows(agent, SRC_BASE, rows, row_bytes, src_stride)

    results = []
    for k, push in enumerate((push_scalar, push_vector)):
        dst = DST_BASE + k * 0x10000
        words = copy_descriptor(
            SRC_BASE, dst, row_bytes, rows, src_stride, dst_stride
        )
        status = await copy_2d(dut, agent, words, push)
        assert status & STATUS_DONE and not (status & STATUS_ERROR), (
            f"{push.__name__}: status 0x{status:02x}"
        )
        check_rows(dut, agent, src_bytes, words)
        results.append([
            agent.read(dst + r * dst_stride, row_bytes) for r in range(rows)
        ])

    assert all(np.array_equal(a, b) for a, b in zip(*results)
               ), ("push_scalar and push_vector produced different results")
    dut._log.info("push scalar vs vector PASSED")


@cocotb.test()
async def test_dma_submit_backpressure(dut):
    """A submit while busy stalls beat B until the job ends; beat A is never stalled."""
    agent = await setup(dut, min_latency=20, max_latency=20)
    len1, len2 = 4096, 512
    src1, src2 = SRC_BASE, SRC_BASE + 0x10000
    dst1, dst2 = DST_BASE, DST_BASE + 0x10000
    data1 = agent.preload_random(src1, len1)
    data2 = agent.preload_random(src2, len2)
    done_before = await csr_read(dut, DONE_COUNT)
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)

    busy_fall = []

    async def first_busy_fall():
        while int(dut.io_busy.value) == 0:
            await RisingEdge(dut.clock)
        while int(dut.io_busy.value) == 1:
            await RisingEdge(dut.clock)
        busy_fall.append(agent.cycle)

    watcher = cocotb.start_soon(first_busy_fall())
    stalls1 = await push_vector(dut, copy_descriptor(src1, dst1, len1))
    assert stalls1 == (0, 0), f"first submit stalled while idle: {stalls1}"

    stall_a, stall_b = await push_vector(
        dut, copy_descriptor(src2, dst2, len2)
    )
    accepted_b = agent.cycle
    await watcher
    assert stall_a == 0, f"beat A (W0..W3) stalled {stall_a} cycles"
    assert stall_b > 0, "beat B (W4..W7) was accepted while job 1 was running"
    assert accepted_b > busy_fall[0], (
        f"beat B accepted at cycle {accepted_b}, before job 1 ended at {busy_fall[0]}"
    )

    status = await wait_done(dut, timeout_for(len2, agent))
    assert status & STATUS_DONE and not (
        status & STATUS_ERROR
    ), f"status 0x{status:02x}"
    assert np.array_equal(agent.read(dst1, len1), data1), "job 1 data mismatch"
    assert np.array_equal(agent.read(dst2, len2), data2), "job 2 data mismatch"
    agent.assert_quiescent()

    done_after = await csr_read(dut, DONE_COUNT)
    assert (done_after - done_before) & 0xFF == 2, (
        f"DONE_COUNT went from {done_before} to {done_after}, expected +2"
    )
    dut._log.info(
        f"submit backpressure PASSED (beat B stalled {stall_b} cycles)"
    )


@cocotb.test()
async def test_dma_submit_disabled(dut):
    """With ENABLE=0 a submit is dropped with cfg_err, without stalling or traffic."""
    agent = await setup(dut)
    await csr_write(dut, CTRL, CTRL_CLEAR_ERR)  # ENABLE stays 0
    gets_before, puts_before = agent.gets, agent.puts

    stalls = await push_vector(dut, copy_descriptor(SRC_BASE, DST_BASE, 64))
    assert stalls == (0, 0), f"disabled submit stalled: {stalls}"
    await ClockCycles(dut.clock, 20)

    status = await csr_read(dut, STATUS)
    assert status & STATUS_CFG_ERR and status & STATUS_ERROR, (
        f"expected cfg_err, got 0x{status:02x}"
    )
    assert not (
        status & (STATUS_BUSY | STATUS_DONE)
    ), f"job ran: 0x{status:02x}"
    assert agent.gets == gets_before and agent.puts == puts_before, (
        "disabled submit issued bus traffic"
    )

    await run_and_check(dut, agent, length=64)
    dut._log.info("submit disabled PASSED")


@cocotb.test()
async def test_dma_submit_rejects(dut):
    """Invalid descriptors are rejected with no traffic; ROWS == 1 ignores strides."""
    agent = await setup(dut)

    deint = lambda rows, n_ch: [
        SRC_BASE, DST_BASE, 0, 0, 48, rows, 48,
        make_cfg(MODE_DEINT, 0, n_ch)
    ]
    cases = [
        (
            "MODE=2", [SRC_BASE, DST_BASE, 0, 0, 64, 1, 0,
                       make_cfg(2)], STATUS_CFG_ERR
        ),
        (
            "MODE=3", [SRC_BASE, DST_BASE, 0, 0, 64, 1, 0,
                       make_cfg(3)], STATUS_CFG_ERR
        ),
        ("DE-INTERLEAVE ROWS=2", deint(2, 3), STATUS_CFG_ERR),
        ("DE-INTERLEAVE N_CHANNELS=1", deint(1, 1), STATUS_CFG_ERR),
        (
            "ROWS=0", copy_descriptor(SRC_BASE, DST_BASE, 64,
                                      rows=0), STATUS_CFG_ERR
        ),
        (
            "ROW_BYTES=0", copy_descriptor(SRC_BASE, DST_BASE,
                                           0), STATUS_CFG_ERR
        ),
        (
            "unaligned SRC_STRIDE",
            copy_descriptor(
                SRC_BASE, DST_BASE, 64, rows=2, src_stride=72, dst_stride=64
            ),
            STATUS_ALIGN_ERR,
        ),
    ]
    # submit() writes CTRL = ENABLE | CLEAR_ERROR first, so each case starts error-free.
    for name, words, bit in cases:
        gets_before, puts_before = agent.gets, agent.puts
        await submit(dut, words)
        status = await wait_done(dut, 500)
        assert status & STATUS_ERROR and status & bit, f"{name}: got 0x{status:02x}"
        assert agent.gets == gets_before and agent.puts == puts_before, (
            f"{name}: rejected descriptor issued bus traffic"
        )
        dut._log.info(f"reject [{name}] PASSED")

    # A Put that enables only part of a 32-bit lane is a bus error: no lane is written,
    # nothing is submitted, nothing stalls, and no sticky DMA error is set.
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    w_dst = DESC_BASE + 4
    dst_before = await csr_read(dut, w_dst)
    gets_before, puts_before = agent.gets, agent.puts
    _, err, _ = await tl_device_access(
        dut, OP_A_PUT_PARTIAL, w_dst, 0, 1 << (w_dst % N), 0xAB <<
        (8 * (w_dst % N))
    )
    assert err == 1, "byte Put to DST_ADDR did not return d_error"
    assert await csr_read(
        dut, w_dst
    ) == dst_before, "byte Put changed DST_ADDR"

    words = copy_descriptor(SRC_BASE, DST_BASE + 0x20000, 64)
    for i, word in enumerate(words[:7]):
        await csr_write(dut, DESC_BASE + 4 * i, word)
    _, err, stall = await tl_device_access(
        dut, OP_A_PUT_PARTIAL, CFG, 2, 0x3 << (CFG % N), words[7] <<
        (8 * (CFG % N))
    )
    assert err == 1, "partial-mask Put to W7 did not return d_error"
    assert stall == 0, f"partial-mask Put to W7 stalled {stall} cycles"
    await ClockCycles(dut.clock, 50)
    status = await csr_read(dut, STATUS)
    assert not (status & (STATUS_BUSY | STATUS_ERROR)), (
        f"partial-mask Put submitted or set an error: 0x{status:02x}"
    )
    assert agent.gets == gets_before and agent.puts == puts_before, (
        "partial-mask Put to W7 issued bus traffic"
    )
    dut._log.info("reject [partial-lane Put] PASSED")

    # With one row the strides are ignored, so unaligned ones must not be rejected.
    await run_2d_copy(dut, agent, SRC_BASE, DST_BASE + 0x10000, 1, 40, 7, 9)
    dut._log.info("ROWS == 1 with unaligned strides PASSED")


@cocotb.test()
async def test_dma_csr_readback(dut):
    """W0..W7 read back staged values; reserved words read 0; beyond 0x3F errors."""
    agent = await setup(dut)
    await csr_write(
        dut, CTRL, CTRL_CLEAR_ERR
    )  # ENABLE=0: the W7 write only stages

    written = [
        0x11223340, 0x55667780, 0x00000120, 0x00000450, 0xFFFFFFFF, 0xFFFFFFFF,
        0x89ABCDE0, 0xFFFFFFFF
    ]
    expected = written[:4] + [0x00FFFFFF, 0x0000FFFF, written[6], 0x000003FF]
    await push_scalar(dut, written)
    for i, value in enumerate(expected):
        got = await csr_read(dut, DESC_BASE + 4 * i)
        assert got == value, f"W{i}: read 0x{got:08x}, expected 0x{value:08x}"

    for addr in (SRC_ADDR_HI, DST_ADDR_HI, RSVD_18, RSVD_1C):
        await csr_write(dut, addr, 0xFFFFFFFF)
        got = await csr_read(dut, addr)
        assert got == 0, f"reserved 0x{addr:02x} read 0x{got:08x}"

    for addr in (0x40, 0x100):
        assert await csr_read_error(
            dut, addr
        ) == 1, f"0x{addr:02x} did not error"

    assert agent.gets == 0 and agent.puts == 0, "register accesses issued bus traffic"
    dut._log.info("csr readback PASSED")
