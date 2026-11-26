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
from numpy.lib.stride_tricks import as_strided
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
ROW_REM = 0x18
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
STATUS_QUEUE_FULL = 1 << 6
STATUS_QUEUE_EMPTY = 1 << 7

# Descriptors that can wait while one job runs in the engines.
QUEUE_CAPACITY = 2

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


def expected_dst_image(before, planes, words):
    """before (the pattern over the destination extent) with the golden rows written in.

    planes is (n_channels, rows, row_bytes) for DE-INTERLEAVE, (rows, row_bytes) for COPY.
    """
    dst_stride, plane_stride = words[3], words[6]
    strides = (plane_stride, dst_stride,
               1) if planes.ndim == 3 else (dst_stride, 1)
    image = before.copy()
    view = as_strided(
        image, shape=planes.shape, strides=strides, writeable=True
    )
    view[...] = planes
    return image


def locate(off, words, n_planes):
    """Decode a destination offset as (plane, row, byte), or "padding"."""
    dst_stride, row_bytes, rows, plane_stride = words[3:7]
    for j in range(n_planes):
        for r in range(rows):
            byte = off - j * plane_stride - r * dst_stride
            if 0 <= byte < row_bytes:
                return f"plane {j}, row {r}, byte {byte}"
    return "padding"


def assert_dst_image(dut, agent, words, expected, n_planes):
    """Read the whole destination extent once and compare it with the expected image."""
    actual = agent.read(words[1], len(expected))
    if not np.array_equal(actual, expected):
        off = int(np.flatnonzero(actual != expected)[0])
        where = locate(off, words, n_planes)
        dut._log.error(
            f"first mismatch at dst+{off} ({where}): expected "
            f"{list(expected[off:off + 8])}, actual {list(actual[off:off + 8])}"
        )
        assert False, f"destination mismatch at dst+{off} ({where}), {words}"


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
        self.accesses = [
        ]  # (opcode, addr, mask, cycle) of every accepted A beat
        self.read_region = None  # (lo, hi): when set, every Get must lie inside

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

    def fill_pattern(self, addr, n_bytes, pattern=None):
        """Fill a destination with a random non-zero pattern; returns it."""
        if pattern is None:
            pattern = np.random.randint(1, 256, size=n_bytes, dtype=np.uint8)
        self.preload(addr, pattern.tobytes())
        return pattern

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
        self.accesses.append((opcode, addr, mask, self.cycle))

        if opcode == OP_A_GET:
            if self.read_region is not None:
                lo, hi = self.read_region
                assert lo <= addr and addr + self.data_bytes <= hi, (
                    f"Get at 0x{addr:08x} outside the allowed read region "
                    f"[0x{lo:08x}, 0x{hi:08x})"
                )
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
            else:
                assert mask != 0, (
                    f"PutPartialData with zero mask at addr 0x{addr:08x}"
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

    if n_areas == 1:
        words = copy_descriptor(src, dst, length)
        before = agent.fill_pattern(dst, copy_extent(words))
    else:
        words = deint_descriptor(
            src, dst, length // n_areas, n_areas, elem_size
        )
        before = agent.fill_pattern(dst, deint2d_extent(words))
    src_bytes = agent.preload_random(src, length)
    status = await dma_transfer(
        dut, agent, src, dst, length, n_areas, elem_size
    )

    assert status & STATUS_DONE, f"expected done, got status 0x{status:02x}"
    assert not (
        status & STATUS_ERROR
    ), f"unexpected error, status 0x{status:02x}"

    if n_areas == 1:
        check_rows(dut, agent, src_bytes, words, before)
    else:
        check_tile_planes(dut, agent, src_bytes, words, before)

    agent.assert_quiescent()
    assert dut.io_busy.value == 0, "busy still asserted after done"


async def setup(dut, **agent_kwargs):
    """Start the clock, reset, launch the memory agent. Seeds and logs the random seed."""
    seed = getattr(cocotb, "RANDOM_SEED", None)
    if seed is None:
        seed = random.SystemRandom().randrange(1 << 32)
    random.seed(seed)
    np.random.seed(seed & 0xFFFFFFFF)
    dut._log.info(f"random seed {seed} (reproduce with RANDOM_SEED={seed})")
    cocotb.start_soon(Clock(dut.clock, CLK_PERIOD_NS, unit="ns").start())
    agent = TlulMemoryAgent(dut, **agent_kwargs)
    cocotb.start_soon(agent.run())
    await reset_dut(dut)
    return agent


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
        await run_and_check(dut, agent, length=length, dst=dst)
        dut._log.info(f"partial tail len={length} PASSED")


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


def copy_extent(words):
    """Destination bytes a COPY may touch, including each row's last-beat padding."""
    dst_stride, row_bytes, rows = words[3], words[4], words[5]
    return (rows - 1) * dst_stride + round_up(row_bytes)


def check_rows(dut, agent, src_bytes, words, before):
    """The COPY destination extent equals before with the source rows written in."""
    src_stride, row_bytes, rows = words[2], words[4], words[5]
    src_rows = as_strided(
        np.asarray(src_bytes, dtype=np.uint8),
        shape=(rows, row_bytes),
        strides=(src_stride, 1)
    )
    expected = expected_dst_image(before, src_rows, words)
    assert_dst_image(dut, agent, words, expected, 1)


def prep_copy(agent, src, dst, rows, row_bytes, src_stride, dst_stride):
    """Preload a COPY's source and fill its destination; returns (words, src_bytes, before)."""
    src_bytes = preload_rows(agent, src, rows, row_bytes, src_stride)
    words = copy_descriptor(src, dst, row_bytes, rows, src_stride, dst_stride)
    return words, src_bytes, agent.fill_pattern(dst, copy_extent(words))


async def run_2d_copy(
    dut, agent, src, dst, rows, row_bytes, src_stride, dst_stride
):
    words, src_bytes, before = prep_copy(
        agent, src, dst, rows, row_bytes, src_stride, dst_stride
    )
    agent.read_region = (src, src + len(src_bytes))
    status = await copy_2d(dut, agent, words)
    agent.read_region = None
    assert status & STATUS_DONE, f"expected done, got 0x{status:02x}, {words}"
    assert not (
        status & STATUS_ERROR
    ), f"unexpected error 0x{status:02x}, {words}"
    check_rows(dut, agent, src_bytes, words, before)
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
        before = agent.fill_pattern(dst, copy_extent(words))
        status = await copy_2d(dut, agent, words, push)
        assert status & STATUS_DONE and not (status & STATUS_ERROR), (
            f"{push.__name__}: status 0x{status:02x}"
        )
        check_rows(dut, agent, src_bytes, words, before)
        results.append([
            agent.read(dst + r * dst_stride, row_bytes) for r in range(rows)
        ])

    assert all(np.array_equal(a, b) for a, b in zip(*results)
               ), ("push_scalar and push_vector produced different results")
    dut._log.info("push scalar vs vector PASSED")


def copy_beats(words):
    return words[5] * (round_up(words[4]) // N)


def bus_accesses(agent, puts, lo, hi):
    """(addr, cycle) of every accepted Put (or Get) whose address lies in [lo, hi)."""
    return [(a, c)
            for op, a, _, c in agent.accesses
            if (op != OP_A_GET) == puts and lo <= a < hi]


def status_bits(status):
    return {
        "busy": bool(status & STATUS_BUSY),
        "done": bool(status & STATUS_DONE),
        "queue_full": bool(status & STATUS_QUEUE_FULL),
        "queue_empty": bool(status & STATUS_QUEUE_EMPTY),
    }


async def expect_status(dut, step, **want):
    got = status_bits(await csr_read(dut, STATUS))
    assert got == want, f"{step}: STATUS {got}, expected {want}"


async def done_delta(dut, done_before):
    return (await csr_read(dut, DONE_COUNT) - done_before) & 0xFF


async def wait_done_count(dut, done_before, n, max_reads=20000):
    for _ in range(max_reads):
        if await done_delta(dut, done_before) >= n:
            return
    assert False, f"DONE_COUNT did not advance by {n}"


async def wait_not_busy(dut, timeout_cycles):
    for _ in range(timeout_cycles):
        if int(dut.io_busy.value) == 0:
            return
        await RisingEdge(dut.clock)
    assert False, f"busy still high after {timeout_cycles} cycles"


@cocotb.test()
async def test_dma_submit_backpressure(dut):
    """While job 1 runs, QUEUE_CAPACITY more descriptors queue; the next one's CFG beat stalls.

    STATUS is checked at every step as the queue fills and drains.
    """
    agent = await setup(dut, min_latency=20, max_latency=20)
    n_jobs = QUEUE_CAPACITY + 2  # one running, QUEUE_CAPACITY waiting, one stalled
    jobs = [
        prep_copy(
            agent, SRC_BASE + k * 0x10000, DST_BASE + k * 0x10000, 16, 256,
            256, 256
        ) for k in range(n_jobs)
    ]
    first, queued, last = jobs[0], jobs[1:-1], jobs[-1]
    done_before = await csr_read(dut, DONE_COUNT)
    await expect_status(
        dut,
        "idle",
        busy=False,
        done=False,
        queue_full=False,
        queue_empty=True
    )
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    agent.accesses.clear()

    first_stalls = await push_vector(dut, first[0])
    await expect_status(
        dut,
        "job 1 running",
        busy=True,
        done=False,
        queue_full=False,
        queue_empty=True
    )
    queued_stalls, queued_at = [], []
    for k, (words, _, _) in enumerate(queued, start=1):
        queued_stalls.append(await push_vector(dut, words))
        queued_at.append(agent.cycle)
        await expect_status(
            dut,
            f"{k} waiting",
            busy=True,
            done=False,
            queue_full=(k == QUEUE_CAPACITY),
            queue_empty=False
        )

    # The stalled push holds the device port, so STATUS is read just before it starts.
    await expect_status(
        dut,
        "before the stalled push",
        busy=True,
        done=False,
        queue_full=True,
        queue_empty=False
    )
    last_stall_a, last_stall_b = await push_vector(dut, last[0])
    last_at = agent.cycle
    await expect_status(
        dut,
        "job 1 done, stalled push accepted",
        busy=True,
        done=False,
        queue_full=True,
        queue_empty=False
    )

    for n_done in range(2, n_jobs):
        await wait_done_count(dut, done_before, n_done)
        waiting = n_jobs - 1 - n_done
        await expect_status(
            dut,
            f"{n_done} done, {waiting} waiting",
            busy=True,
            done=False,
            queue_full=False,
            queue_empty=(waiting == 0)
        )

    timeout = sum(copy_beats(w) for w, _, _ in jobs) * 40 + 2000
    status = await wait_done(dut, timeout)
    assert status & STATUS_DONE and not (
        status & STATUS_ERROR
    ), f"status 0x{status:02x}"
    await wait_not_busy(dut, 200)
    await expect_status(
        dut,
        "all done",
        busy=False,
        done=True,
        queue_full=False,
        queue_empty=True
    )
    for words, src_bytes, before in jobs:
        check_rows(dut, agent, src_bytes, words, before)
    agent.assert_quiescent()

    job1_end = max(
        c for _, c in
        bus_accesses(agent, True, DST_BASE, DST_BASE + copy_extent(first[0]))
    )
    assert first_stalls == (
        0, 0
    ), f"first submit stalled while idle: {first_stalls}"
    assert all(s == (0, 0) for s in queued_stalls
               ), (f"queued submits stalled with free slots: {queued_stalls}")
    assert all(t < job1_end for t in queued_at), (
        f"queued submits accepted at {queued_at}, not while job 1 ran (ended {job1_end})"
    )
    assert last_stall_a == 0, f"W0..W3 beat stalled {last_stall_a} cycles"
    assert last_stall_b > 0, "CFG beat was accepted with no free slot"
    assert last_at > job1_end, (
        f"last descriptor accepted at cycle {last_at}, before job 1 ended at {job1_end}"
    )
    assert await done_delta(
        dut, done_before
    ) == len(jobs), (f"DONE_COUNT did not rise by {len(jobs)}")
    dut._log.info(
        f"submit backpressure PASSED (next descriptor stalled "
        f"{last_stall_a} + {last_stall_b} cycles)"
    )


@cocotb.test()
async def test_dma_queue_back_to_back(dut):
    """Two descriptors pushed back to back both complete; done only after the second."""
    agent = await setup(dut, min_latency=10, max_latency=30, reorder=True)
    a = prep_copy(agent, SRC_BASE, DST_BASE, 8, 200, 208, 208)
    b = prep_deint2d(
        agent, SRC_BASE + 0x10000, DST_BASE + 0x10000, 4, 40, 3, 1, 128, 48,
        4 * 48
    )
    done_before = await csr_read(dut, DONE_COUNT)
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    for words in (a[0], b[0]):
        assert await push_vector(dut, words) == (0, 0), "submit stalled"

    polls = 0
    while True:
        status = await csr_read(dut, STATUS)
        delta = await done_delta(dut, done_before)
        assert not (status & STATUS_ERROR), f"unexpected error 0x{status:02x}"
        if status & STATUS_DONE:
            break
        polls += 1
        assert polls < 5000, "jobs did not finish"
    assert delta == 2, f"done set after {delta} of 2 jobs"

    check_rows(dut, agent, a[1], a[0], a[2])
    check_tile_planes(dut, agent, b[1], b[0], b[2])
    agent.assert_quiescent()
    dut._log.info("queue back to back PASSED")


@cocotb.test()
async def test_dma_queue_error_flush(dut):
    """A bus error in the running job flushes the waiting descriptors; they never run."""
    agent = await setup(dut, min_latency=20, max_latency=20)
    running = prep_copy(agent, SRC_BASE, DST_BASE, 16, 256, 256, 256)
    agent.error_addrs.add(SRC_BASE + 10 * 256)  # first beat of row 10
    waiting = [
        prep_copy(
            agent, SRC_BASE + (k + 1) * 0x10000, DST_BASE + (k + 1) * 0x10000,
            4, 128, 128, 128
        ) for k in range(QUEUE_CAPACITY)
    ]
    done_before = await csr_read(dut, DONE_COUNT)
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    agent.accesses.clear()

    await push_vector(dut, running[0])
    for words, _, _ in waiting:
        assert await push_vector(dut, words) == (0, 0), "submit stalled"
    status = await csr_read(dut, STATUS)
    assert not (status & STATUS_QUEUE_EMPTY), "descriptors were not queued"

    status = await wait_done(dut, copy_beats(running[0]) * 40 + 2000)
    assert status & STATUS_XFER_ERR, f"expected xfer_error, got 0x{status:02x}"
    assert not (
        status & STATUS_DONE
    ), f"done set after an error: 0x{status:02x}"
    await wait_not_busy(dut, 2000)
    await ClockCycles(dut.clock, 2)
    agent.assert_quiescent()
    status = await csr_read(dut, STATUS)
    assert status & STATUS_QUEUE_EMPTY and not (status & STATUS_BUSY), (
        f"waiting descriptors not flushed: 0x{status:02x}"
    )

    for words, src_bytes, before in waiting:
        src, dst = words[0], words[1]
        assert not bus_accesses(agent, False, src, src + len(src_bytes)), (
            f"flushed descriptor read its source at 0x{src:08x}"
        )
        assert not bus_accesses(agent, True, dst, dst + len(before)), (
            f"flushed descriptor wrote its destination at 0x{dst:08x}"
        )
        assert np.array_equal(
            agent.read(dst, len(before)), before
        ), (f"flushed descriptor's destination at 0x{dst:08x} changed")
    assert await done_delta(dut, done_before) == 0, "DONE_COUNT changed"

    # submit() writes CTRL = ENABLE | CLEAR_ERROR first, so the next job runs.
    agent.error_addrs.clear()
    await run_2d_copy(
        dut, agent, SRC_BASE + 0x80000, DST_BASE + 0x80000, 4, 64, 64, 64
    )
    dut._log.info("queue error flush PASSED")


@cocotb.test()
async def test_dma_queue_bad_submit_while_running(dut):
    """An invalid submit while a job runs sets an error; the job still completes correctly."""
    agent = await setup(dut, min_latency=20, max_latency=20)
    running = prep_copy(agent, SRC_BASE, DST_BASE, 16, 256, 256, 256)
    bad_src, bad_dst = SRC_BASE + 0x10000 + 4, DST_BASE + 0x10000
    bad_before = agent.fill_pattern(bad_dst, 64)
    done_before = await csr_read(dut, DONE_COUNT)
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    agent.accesses.clear()

    await push_vector(dut, running[0])
    stalls = await push_vector(dut, copy_descriptor(bad_src, bad_dst, 64))
    assert stalls == (
        0, 0
    ), f"invalid submit stalled with a free slot: {stalls}"
    status = await csr_read(dut, STATUS)
    assert status & STATUS_ALIGN_ERR, f"expected align_err, got 0x{status:02x}"
    assert status & STATUS_BUSY, "the running job was aborted by a bad submit"

    await wait_not_busy(dut, copy_beats(running[0]) * 40 + 2000)
    check_rows(dut, agent, running[1], running[0], running[2])
    agent.assert_quiescent()
    assert not bus_accesses(agent, False, bad_src & ~(N - 1), bad_src +
                            64), ("the bad descriptor read its source")
    assert not bus_accesses(agent, True, bad_dst, bad_dst +
                            64), ("the bad descriptor wrote its destination")
    assert np.array_equal(agent.read(bad_dst, 64), bad_before)
    assert await done_delta(
        dut, done_before
    ) == 1, ("the running job did not count as completed")

    status = await csr_read(dut, STATUS)
    assert status & STATUS_ERROR and not (status & STATUS_DONE), (
        f"done set while an error is pending: 0x{status:02x}"
    )
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    status = await csr_read(dut, STATUS)
    assert status & STATUS_DONE and not (status & STATUS_ERROR), (
        f"done not set after CLEAR_ERROR: 0x{status:02x}"
    )
    dut._log.info("queue bad submit while running PASSED")


@cocotb.test()
async def test_dma_window_any_order(dut):
    """W0..W6 written as scalar stores in reverse order, then CFG, submit normally."""
    agent = await setup(dut)
    words, src_bytes, before = prep_copy(
        agent, SRC_BASE, DST_BASE, 4, 64, 64, 64
    )
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    for i in reversed(range(7)):
        await csr_write(dut, DESC_BASE + 4 * i, words[i])
    await csr_write(dut, CFG, words[7])
    status = await wait_done(
        dut,
        copy_beats(words) * (agent.max_latency + 16) + 1000
    )
    assert status & STATUS_DONE and not (status & STATUS_ERROR), (
        f"reverse-order submit: got 0x{status:02x}"
    )
    check_rows(dut, agent, src_bytes, words, before)
    agent.assert_quiescent()
    dut._log.info("window any order PASSED")


@cocotb.test()
async def test_dma_error_while_running(dut):
    """A bad submit while job A runs: A completes, the waiting job is flushed, cfg_error is set."""
    agent = await setup(dut, min_latency=20, max_latency=20)
    running = prep_copy(agent, SRC_BASE, DST_BASE, 16, 256, 256, 256)
    waiting = prep_copy(
        agent, SRC_BASE + 0x10000, DST_BASE + 0x10000, 4, 128, 128, 128
    )
    bad = copy_descriptor(SRC_BASE + 0x20000, DST_BASE + 0x20000, 64, rows=0)
    done_before = await csr_read(dut, DONE_COUNT)
    await csr_write(dut, CTRL, CTRL_ENABLE | CTRL_CLEAR_ERR)
    agent.accesses.clear()

    await push_vector(dut, running[0])
    await push_vector(dut, waiting[0])
    await push_vector(dut, bad)
    status = await csr_read(dut, STATUS)
    assert status & STATUS_CFG_ERR, f"expected cfg_err, got 0x{status:02x}"
    assert status & STATUS_BUSY, "the running job was aborted by a bad submit"

    await wait_not_busy(dut, copy_beats(running[0]) * 40 + 2000)
    check_rows(dut, agent, running[1], running[0], running[2])
    agent.assert_quiescent()

    words, src_bytes, before = waiting
    src, dst = words[0], words[1]
    assert not bus_accesses(agent, False, src, src + len(src_bytes)), (
        "flushed descriptor read its source"
    )
    assert not bus_accesses(agent, True, dst, dst + len(before)), (
        "flushed descriptor wrote its destination"
    )
    assert np.array_equal(agent.read(dst, len(before)), before)
    assert await done_delta(
        dut, done_before
    ) == 1, "only job A should complete"
    status = await csr_read(dut, STATUS)
    assert status & STATUS_CFG_ERR and status & STATUS_QUEUE_EMPTY, (
        f"expected cfg_err with an empty queue, got 0x{status:02x}"
    )
    dut._log.info("error while running PASSED")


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
        ("DE-INTERLEAVE N_CHANNELS=1", deint(1, 1), STATUS_CFG_ERR),
        (
            "ROW_BYTES not a multiple of element size",
            [SRC_BASE, DST_BASE, 0, 0, 47, 1, 48,
             make_cfg(MODE_DEINT, 1, 3)], STATUS_CFG_ERR
        ),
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
        (
            "unaligned DST",
            copy_descriptor(SRC_BASE, DST_BASE + 4, 64),
            STATUS_ALIGN_ERR,
        ),
        (
            "XFER_WIDTH > gMax",
            [
                SRC_BASE, DST_BASE, 0, 0, 48, 1, 48,
                make_cfg(MODE_DEINT, GMAX + 1, 3)
            ],
            STATUS_CFG_ERR,
        ),
        (
            "N_CHANNELS > N",
            [
                SRC_BASE, DST_BASE, 0, 0, 48, 1, 48,
                make_cfg(MODE_DEINT, 0, N + 1)
            ],
            STATUS_CFG_ERR,
        ),
        (
            "DE-INTERLEAVE ROW_BYTES=0",
            deint_descriptor(SRC_BASE, DST_BASE, 0, 3, 1),
            STATUS_CFG_ERR,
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

    # W0..W6 are still staged, so a full-lane W7 completes that submit.
    src_bytes = agent.preload_random(SRC_BASE, 64)
    await csr_write(dut, CFG, words[7])
    status = await wait_done(dut, 500)
    assert status & STATUS_DONE and not (status & STATUS_ERROR), (
        f"W7 after a partial-mask Put: got 0x{status:02x}"
    )
    assert np.array_equal(
        agent.read(DST_BASE + 0x20000, 64), src_bytes
    ), "W7 after a partial-mask Put: data mismatch"
    dut._log.info("full-lane W7 after partial-lane Put PASSED")

    # With one row the strides are ignored, so unaligned ones must not be rejected.
    await run_2d_copy(dut, agent, SRC_BASE, DST_BASE + 0x10000, 1, 40, 7, 9)
    dut._log.info("ROWS == 1 with unaligned strides PASSED")


@cocotb.test()
async def test_dma_csr_readback(dut):
    """The W0..W7 window is write-only (reads 0); reserved words read 0; beyond 0x3F errors."""
    agent = await setup(dut)
    await csr_write(
        dut, CTRL, CTRL_CLEAR_ERR
    )  # ENABLE=0: the window writes are dropped, nothing is submitted

    written = [
        0x11223340, 0x55667780, 0x00000120, 0x00000450, 0xFFFFFFFF, 0xFFFFFFFF,
        0x89ABCDE0, 0xFFFFFFFF
    ]
    await push_scalar(dut, written)
    for i in range(len(written)):
        got = await csr_read(dut, DESC_BASE + 4 * i)
        assert got == 0, f"W{i}: read 0x{got:08x}, window must read 0"

    for addr in (SRC_ADDR_HI, DST_ADDR_HI, ROW_REM, RSVD_1C):
        await csr_write(dut, addr, 0xFFFFFFFF)
        got = await csr_read(dut, addr)
        assert got == 0, f"reserved 0x{addr:02x} read 0x{got:08x}"

    for addr in (0x40, 0x100):
        assert await csr_read_error(
            dut, addr
        ) == 1, f"0x{addr:02x} did not error"

    assert agent.gets == 0 and agent.puts == 0, "register accesses issued bus traffic"
    dut._log.info("csr readback PASSED")


def deint2d_descriptor(
    src, dst, rows, row_bytes, n_channels, elem_size, src_stride, dst_stride,
    plane_stride
):
    """W0..W7 for a 2-D de-interleave: rows of n_channels x row_bytes source bytes."""
    return [
        src, dst, src_stride, dst_stride, row_bytes, rows, plane_stride,
        make_cfg(MODE_DEINT,
                 elem_size.bit_length() - 1, n_channels)
    ]


def deint2d_src_span(rows, row_bytes, n_channels, src_stride):
    """Source bytes the fill reads: whole passes of n_channels beats on every row."""
    return (rows - 1) * src_stride + round_up(row_bytes) * n_channels


def golden_tile_planes(src_bytes, words):
    """Cut the tile, reshape to (rows, pixels, channels), transpose to (channels, rows, pixels)."""
    _, _, src_stride, _, row_bytes, rows, _, cfg = words
    n_channels = (cfg >> 5) & 0x1F
    elem_size = 1 << ((cfg >> 2) & 0x7)
    dtype = {1: np.uint8, 2: np.uint16, 4: np.uint32, 8: np.uint64}[elem_size]
    tile = as_strided(
        np.asarray(src_bytes, dtype=np.uint8),
        shape=(rows, n_channels * row_bytes),
        strides=(src_stride, 1)
    )
    pixels = row_bytes // elem_size
    elems = np.ascontiguousarray(tile).view(dtype).reshape(
        rows, pixels, n_channels
    )
    planes = np.ascontiguousarray(elems.transpose(2, 0, 1))
    return planes.view(np.uint8).reshape(n_channels, rows, row_bytes)


def deint2d_extent(words):
    """Destination bytes a 2-D de-interleave may touch, including beat padding."""
    dst_stride, row_bytes, rows, plane_stride, cfg = words[3:8]
    n_channels = (cfg >> 5) & 0x1F
    return ((n_channels - 1) * plane_stride + (rows - 1) * dst_stride +
            round_up(row_bytes))


def check_tile_planes(dut, agent, src_bytes, words, before):
    """The destination extent equals before with plane j row r at j*PLANE_STRIDE + r*DST_STRIDE."""
    planes = golden_tile_planes(src_bytes, words)
    expected = expected_dst_image(before, planes, words)
    assert_dst_image(dut, agent, words, expected, planes.shape[0])


def deint2d_timeout(words, agent):
    rows, row_bytes, cfg = words[5], words[4], words[7]
    n_channels = (cfg >> 5) & 0x1F
    beats = rows * (round_up(row_bytes) // N) * n_channels
    return 2 * beats * (agent.max_latency + 16) + 1000


async def deint2d(dut, agent, words, push=push_vector):
    """Submit a DE-INTERLEAVE descriptor and wait for it; returns the STATUS word."""
    await submit(dut, words, push)
    return await wait_done(dut, deint2d_timeout(words, agent))


def prep_deint2d(
    agent, src, dst, rows, row_bytes, n_channels, elem_size, src_stride,
    dst_stride, plane_stride
):
    """Preload a DE-INTERLEAVE's source and fill its destination; returns (words, src_bytes, before)."""
    src_bytes = agent.preload_random(
        src, deint2d_src_span(rows, row_bytes, n_channels, src_stride)
    )
    words = deint2d_descriptor(
        src, dst, rows, row_bytes, n_channels, elem_size, src_stride,
        dst_stride, plane_stride
    )
    return words, src_bytes, agent.fill_pattern(dst, deint2d_extent(words))


async def run_deint2d(
    dut, agent, src, dst, rows, row_bytes, n_channels, elem_size, src_stride,
    dst_stride, plane_stride
):
    words, src_bytes, before = prep_deint2d(
        agent, src, dst, rows, row_bytes, n_channels, elem_size, src_stride,
        dst_stride, plane_stride
    )
    agent.read_region = (
        src, src + deint2d_src_span(rows, row_bytes, n_channels, src_stride)
    )
    status = await deint2d(dut, agent, words)
    agent.read_region = None
    assert status & STATUS_DONE, f"expected done, got 0x{status:02x}, {words}"
    assert not (
        status & STATUS_ERROR
    ), f"unexpected error 0x{status:02x}, {words}"
    check_tile_planes(dut, agent, src_bytes, words, before)
    agent.assert_quiescent()
    assert dut.io_busy.value == 0, "busy still asserted after done"
    return words, src_bytes


def puts_of(agent):
    return [(op, a, m) for op, a, m, _ in agent.accesses if op != OP_A_GET]


@cocotb.test()
async def test_dma_deint2d_worked_example(dut):
    """RGB tile, 4 rows x 16 px from column 32 of a 100 px image with 304-byte rows."""
    agent = await setup(dut)
    await run_deint2d(
        dut, agent, SRC_BASE + 96, DST_BASE, 4, 16, 3, 1, 304, 16, 64
    )
    dut._log.info("2-D de-interleave worked example PASSED")


@cocotb.test()
async def test_dma_deint2d_ragged(dut):
    """Ragged and exact plane rows: the last pass of every row masks all of its beats."""
    agent = await setup(dut)
    for k, (row_bytes, rows) in enumerate(
        ((10, 4), (16, 3), (40, 3), (48, 2))):
        passes = round_up(row_bytes) // N
        dst_stride = round_up(row_bytes)
        agent.accesses.clear()
        await run_deint2d(
            dut, agent, SRC_BASE, DST_BASE + k * 0x10000, rows, row_bytes, 3,
            1, 304, dst_stride, rows * dst_stride
        )
        dut._log.info(
            f"ragged ROW_BYTES={row_bytes}: {passes} pass(es)/row PASSED"
        )


@cocotb.test()
async def test_dma_deint2d_rgba_16bit(dut):
    """RGBA (4 channels) and 16-bit channels (XFER_WIDTH=1)."""
    agent = await setup(dut)
    cases = [(4, 1, 32, 6), (3, 2, 32, 4), (4, 2, 24, 3)]
    for k, (n_channels, elem_size, row_bytes, rows) in enumerate(cases):
        src_stride = round_up(n_channels * row_bytes) + 32
        dst_stride = round_up(row_bytes)
        await run_deint2d(
            dut, agent, SRC_BASE, DST_BASE + k * 0x10000, rows, row_bytes,
            n_channels, elem_size, src_stride, dst_stride, rows * dst_stride
        )
        dut._log.info(
            f"N_CHANNELS={n_channels} elem={elem_size} ROW_BYTES={row_bytes} "
            f"ROWS={rows} PASSED"
        )


@cocotb.test()
async def test_dma_deint2d_row_interleaved(dut):
    """PLANE_STRIDE=16, DST_STRIDE=48: R0 G0 B0 R1 G1 B1 ... in the destination."""
    agent = await setup(dut)
    rows = 4
    await run_deint2d(
        dut, agent, SRC_BASE, DST_BASE, rows, 16, 3, 1, 304, 48, 16
    )

    await run_deint2d(
        dut, agent, SRC_BASE, DST_BASE + 0x10000, rows, 10, 3, 1, 304, 48, 16
    )
    dut._log.info("row-interleaved planes PASSED")


@cocotb.test()
async def test_dma_deint2d_rows1_matches_1d(dut):
    """ROWS=1 through the 2-D descriptor writes the same bytes as the 1-D path."""
    agent = await setup(dut)
    for k, (length, n_channels, elem_size) in enumerate(
        ((120, 3, 1), (96, 4, 2), (200, 5, 8))):
        area = length // n_channels
        pitch = round_up(area)
        span = n_channels * pitch
        dst_1d = DST_BASE + k * 0x20000
        dst_2d = dst_1d + 0x10000
        # Same random pattern in both destinations, padding included.
        pattern = agent.fill_pattern(dst_1d, span)
        agent.fill_pattern(dst_2d, span, pattern)
        src_bytes = agent.preload_random(SRC_BASE, length)

        status = await dma_transfer(
            dut, agent, SRC_BASE, dst_1d, length, n_channels, elem_size
        )
        assert status & STATUS_DONE and not (status & STATUS_ERROR), (
            f"1-D status 0x{status:02x}"
        )
        # Strides are ignored with one row, so unaligned values must not matter.
        words = deint2d_descriptor(
            SRC_BASE, dst_2d, 1, area, n_channels, elem_size, 7, 9, pitch
        )
        status = await deint2d(dut, agent, words)
        assert status & STATUS_DONE and not (status & STATUS_ERROR), (
            f"2-D status 0x{status:02x}"
        )

        got_1d = agent.read(dst_1d, span)
        got_2d = agent.read(dst_2d, span)
        assert np.array_equal(
            got_1d, got_2d
        ), (f"len={length} n={n_channels}: 2-D ROWS=1 differs from 1-D")
        expected = expected_dst_image(
            pattern, golden_tile_planes(src_bytes, words), words
        )
        assert np.array_equal(
            got_2d, expected
        ), (f"len={length} n={n_channels}: span != golden planes + pattern")
        agent.assert_quiescent()
        dut._log.info(
            f"ROWS=1 len={length} n={n_channels} elem={elem_size} PASSED"
        )


@cocotb.test()
async def test_dma_deint2d_randomized(dut):
    """Random 2-D de-interleave descriptors with reordering, latency and backpressure."""
    agent = await setup(
        dut, min_latency=4, max_latency=40, reorder=True, p_a_ready=0.7
    )
    for i in range(30):
        n_channels = random.randint(2, N)
        elem_size = random.choice([1, 2, 4, 8])
        row_bytes = elem_size * random.randint(1, 96 // elem_size)
        rows = random.randint(1, 8)
        # Source rows may overlap; only the destination must not.
        src_stride = N * random.randint(
            0,
            round_up(n_channels * row_bytes) // N + 4
        )
        packed = random.random() < 0.5
        if packed:
            dst_stride = round_up(row_bytes) + N * random.randint(0, 2)
            plane_stride = rows * dst_stride + N * random.randint(0, 2)
        else:
            plane_stride = round_up(row_bytes) + N * random.randint(0, 2)
            dst_stride = n_channels * plane_stride + N * random.randint(0, 2)
        src = SRC_BASE + random.randint(0, 64) * N
        dst = DST_BASE + (i + 1) * 0x40000
        dut._log.info(
            f"[{i + 1:02d}/30] n={n_channels} elem={elem_size} "
            f"row_bytes={row_bytes} rows={rows} src_stride={src_stride} "
            f"dst_stride={dst_stride} plane_stride={plane_stride} "
            f"{'packed' if packed else 'row-interleaved'}"
        )
        await run_deint2d(
            dut, agent, src, dst, rows, row_bytes, n_channels, elem_size,
            src_stride, dst_stride, plane_stride
        )
    dut._log.info("2-D de-interleave randomized PASSED")


async def wait_idle(dut):
    for _ in range(200):
        if int(dut.io_busy.value) == 0:
            return
        await RisingEdge(dut.clock)
    assert False, "busy still high 200 cycles after the job ended"


@cocotb.test()
async def test_dma_deint2d_bus_error(dut):
    """A Get error mid-tile aborts cleanly; after CLEAR_ERROR a clean job succeeds."""
    agent = await setup(dut, min_latency=5, max_latency=15)
    rows, row_bytes, n_channels, src_stride = 6, 48, 3, 160
    agent.preload_random(
        SRC_BASE, deint2d_src_span(rows, row_bytes, n_channels, src_stride)
    )
    # Row 3, pass 1, beat 1.
    agent.error_addrs.add(SRC_BASE + 3 * src_stride + n_channels * N + N)
    words = deint2d_descriptor(
        SRC_BASE, DST_BASE, rows, row_bytes, n_channels, 1, src_stride, 48,
        rows * 48
    )
    status = await deint2d(dut, agent, words)
    assert status & STATUS_XFER_ERR, f"expected xfer_error, got 0x{status:02x}"
    assert not (
        status & STATUS_DONE
    ), f"done set on a failed transfer, 0x{status:02x}"

    await wait_idle(dut)
    await ClockCycles(dut.clock, 2)
    agent.assert_quiescent()
    assert await csr_read(dut, PASS_REM) == 0, "PASS_REM not 0 after abort"
    assert await csr_read(dut, ROW_REM) == 0, "ROW_REM not 0 after abort"

    agent.error_addrs.clear()
    await run_deint2d(
        dut, agent, SRC_BASE, DST_BASE + 0x10000, rows, row_bytes, n_channels,
        1, src_stride, 48, rows * 48
    )
    dut._log.info("2-D de-interleave bus error PASSED")


@cocotb.test()
async def test_dma_mode_switch_2d(dut):
    """COPY -> 2-D DE-INTERLEAVE -> COPY back to back."""
    agent = await setup(dut, min_latency=4, max_latency=40, reorder=True)
    await run_2d_copy(dut, agent, SRC_BASE, DST_BASE, 5, 40, 64, 48)
    await run_deint2d(
        dut, agent, SRC_BASE + 0x4000, DST_BASE + 0x10000, 4, 40, 3, 1, 304,
        48, 4 * 48
    )
    await run_2d_copy(
        dut, agent, SRC_BASE + 0x8000, DST_BASE + 0x20000, 7, 100, 112, 112
    )
    dut._log.info("2-D mode switch PASSED")


async def sample_remaining(dut):
    """Poll STATUS until done or error, sampling (PASS_REM, ROW_REM) each round."""
    samples = []
    while True:
        status = await csr_read(dut, STATUS)
        if status & (STATUS_DONE | STATUS_ERROR):
            return status, samples
        pass_rem = await csr_read(dut, PASS_REM)
        row_rem = await csr_read(dut, ROW_REM)
        samples.append((pass_rem, row_rem))
        assert len(samples) < 5000, "job did not finish"


async def assert_rem_idle(dut):
    await wait_idle(dut)
    assert await csr_read(dut, PASS_REM) == 0, "PASS_REM not 0 when idle"
    assert await csr_read(dut, ROW_REM) == 0, "ROW_REM not 0 when idle"


@cocotb.test()
async def test_dma_pass_row_rem(dut):
    """PASS_REM and ROW_REM count down during a slow job and read 0 when idle."""
    agent = await setup(dut, min_latency=40, max_latency=40)
    await assert_rem_idle(dut)

    rows, row_bytes, n_channels = 4, 48, 3
    passes = round_up(row_bytes) // N
    agent.preload_random(
        SRC_BASE, deint2d_src_span(rows, row_bytes, n_channels, 160)
    )
    await submit(
        dut,
        deint2d_descriptor(
            SRC_BASE, DST_BASE, rows, row_bytes, n_channels, 1, 160, 48,
            rows * 48
        )
    )
    status, samples = await sample_remaining(dut)
    assert status & STATUS_DONE and not (status & STATUS_ERROR)
    pass_rem = [p for p, _ in samples]
    row_rem = [r for _, r in samples]
    dut._log.info(f"DE-INTERLEAVE samples (PASS_REM, ROW_REM): {samples}")
    assert all(a >= b for a, b in zip(row_rem, row_rem[1:])
               ), (f"ROW_REM went up: {row_rem}")
    assert len(set(row_rem) - {0}
               ) >= 2, (f"ROW_REM did not count down: {sorted(set(row_rem))}")
    assert len(set(pass_rem) - {0}) >= 2, (
        f"PASS_REM did not count down: {sorted(set(pass_rem))}"
    )
    assert max(pass_rem) <= passes and max(row_rem) <= rows
    await assert_rem_idle(dut)

    # COPY: ROW_REM counts down too, PASS_REM stays 0.
    copy_rows = 8
    preload_rows(agent, SRC_BASE, copy_rows, 64, 64)
    await submit(
        dut,
        copy_descriptor(SRC_BASE, DST_BASE + 0x10000, 64, copy_rows, 64, 64)
    )
    status, samples = await sample_remaining(dut)
    assert status & STATUS_DONE and not (status & STATUS_ERROR)
    row_rem = [r for _, r in samples]
    dut._log.info(f"COPY samples (PASS_REM, ROW_REM): {samples}")
    assert all(p == 0 for p, _ in samples), "PASS_REM non-zero in COPY"
    assert all(a >= b for a, b in zip(row_rem, row_rem[1:])
               ), (f"ROW_REM went up: {row_rem}")
    assert max(row_rem) <= copy_rows and len(
        set(row_rem)
    ) >= 2, (f"ROW_REM did not count down in COPY: {row_rem}")
    await assert_rem_idle(dut)
    dut._log.info("PASS_REM / ROW_REM PASSED")
