# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from collections import deque
import cocotb
import itertools
import math
import numpy as np
import os
import random

from coralnpu_test_utils.backdoor import backdoor_load
from cocotb.clock import Clock
from cocotb.handle import LogicObject, LogicArrayObject, Immediate
from cocotb.queue import Queue
from cocotb.triggers import Timer, ClockCycles, RisingEdge, FallingEdge, First
from cocotb.utils import get_sim_steps, get_sim_time
from elftools.elf.elffile import ELFFile


class AxiResp:
    OKAY = 0
    EXOKAY = 1
    SLVERR = 2
    DECERR = 3


class AxiBurst:
    FIXED = 0
    INCR = 1
    WRAP = 2


class DmReqOp:
    NOP = 0
    READ = 1
    WRITE = 2
    RSVD = 3


class DmRspOp:
    SUCCESS = 0
    RSVD = 1
    FAILED = 2
    BUSY = 3


class DmCmdType:
    ACCESS_REGISTER = 0
    QUICK_ACCESS = 1
    ACCESS_MEMORY = 2


# See RISC-V Debug Specification v0.13.2
class DmAddress:
    DATA0 = 0x04
    DATA1 = 0x05
    DMCONTROL = 0x10
    DMSTATUS = 0x11
    HARTINFO = 0x12
    ABSTRACTCS = 0x16
    COMMAND = 0x17


class DebugCsrAddr:
    REQ_ADDR = 0x800
    REQ_DATA = 0x804
    REQ_OP = 0x808
    RSP_DATA = 0x80C
    RSP_OP = 0x810
    STATUS = 0x814


def format_line_from_word(word, addr):
    shift = addr % 16
    line = np.zeros([4], dtype=np.uint32)
    line[0] = word
    line = np.roll(line.view(np.uint8), shift)
    return convert_to_binary_value(line)


def pad_to_multiple(x, multiple):
    padding = multiple - (len(x) % multiple)
    if padding == multiple:
        return x
    return np.pad(x, (0, padding))


def get_strb(mask):
    val = 0
    for m in reversed(mask):
        val = val << 1
        if m:
            val += 1
    return val


def convert_to_binary_value(data):
    return cocotb.types.LogicArray.from_bytes(data, byteorder="little")


def set_x(signal):
    if isinstance(signal, LogicObject):
        signal.value = "X"
    elif isinstance(signal, LogicArrayObject):
        signal.value = "X" * len(signal.range)
    else:
        raise TypeError(f"Unsupported signal type for set_x: {type(signal)}")


class ReadyValidInterface:

    def __init__(self, dut, prefix):
        self.valid_signal = dut[f'{prefix}_valid']
        self.bits_signals = {}
        for k, v in dut._items():
            signal_prefix = f'{prefix}_bits_'
            if k.startswith(signal_prefix):
                self.bits_signals[k.removeprefix(signal_prefix)] = v
        self.ready_signal = dut[f'{prefix}_ready']

    def clear_valid(self):
        self.valid_signal.value = 0
        for _, s in self.bits_signals.items():
            set_x(s)

    def set_valid(self, bits):
        self.valid_signal.value = 1
        for k, v in bits.items():
            self.bits_signals[k].value = v


class _SafeClock:
    """Wrapper around cocotb.clock.Clock that is safe to start multiple times."""

    def __init__(self, signal, period, unit="ns"):
        self._clock = Clock(signal, period, unit=unit)
        self._started = False

    def start(self, *args, **kwargs):
        if not self._started:
            self._started = True
            return self._clock.start(*args, **kwargs)

        async def _noop():
            pass

        return _noop()


def _validate_axi_bus_config(
    read_delay_cycles=0,
    write_delay_cycles=0,
    max_tx=None,
    ext_bus_width_bits=None,
):
    """Validates AXI bus latency, concurrency, and width Python parameters."""
    if read_delay_cycles is None:
        read_delay_cycles = 0
    if write_delay_cycles is None:
        write_delay_cycles = 0

    if (isinstance(read_delay_cycles, bool)
            or not isinstance(read_delay_cycles, int)
            or read_delay_cycles < 0):
        raise ValueError(
            f"read_delay_cycles must be an int >= 0, got {read_delay_cycles!r}"
        )
    if (isinstance(write_delay_cycles, bool)
            or not isinstance(write_delay_cycles, int)
            or write_delay_cycles < 0):
        raise ValueError(
            "write_delay_cycles must be an int >= 0, "
            f"got {write_delay_cycles!r}"
        )
    if max_tx is not None and (isinstance(max_tx, bool)
                               or not isinstance(max_tx, int) or max_tx < 1):
        raise ValueError(f"max_tx must be an int >= 1 or None, got {max_tx!r}")
    if ext_bus_width_bits is not None and (
            isinstance(ext_bus_width_bits, bool)
            or not isinstance(ext_bus_width_bits, int)
            or ext_bus_width_bits < 8 or ext_bus_width_bits % 8 != 0):
        raise ValueError(
            "ext_bus_width_bits must be a positive multiple of 8 or None, "
            f"got {ext_bus_width_bits!r}"
        )

    return (
        read_delay_cycles,
        write_delay_cycles,
        max_tx,
        ext_bus_width_bits,
    )


def _compute_elapsed_cycles(delta_steps: int, period_steps: int) -> int:
    """Converts elapsed simulation steps between clock edges to cycle count."""
    if period_steps <= 0:
        return 1
    return max(1, (delta_steps + period_steps // 2) // period_steps)


def _compute_beat_cycles(
    size_code: int,
    ext_bus_width_bits: int | None,
    native_bus_bytes: int = 16,
) -> int:
    """Computes external-bus cycles needed to transfer one AXI beat."""
    ext_bytes = (
        native_bus_bytes if ext_bus_width_bits is None else
        (ext_bus_width_bits // 8)
    )
    tx_bytes = 1 << size_code
    return max(1, (tx_bytes + ext_bytes - 1) // ext_bytes)


def _compute_read_beat_span(
    start_addr: int,
    size: int,
    burst_len: int,
    burst: int,
    beat_idx: int,
) -> tuple[int, int] | None:
    """Computes (beat_addr, transfer_bytes) for one AXI read burst beat."""
    if beat_idx < 0 or size < 0 or burst_len < 0:
        return None
    beat_bytes = 1 << size
    aligned_start = (start_addr >> size) << size
    aligned_upper = ((start_addr >> size) + 1) << size
    if beat_idx == 0:
        if burst not in (AxiBurst.FIXED, AxiBurst.INCR, AxiBurst.WRAP):
            return None
        return start_addr, aligned_upper - start_addr
    if burst == AxiBurst.FIXED:
        return start_addr, aligned_upper - start_addr
    if burst == AxiBurst.INCR:
        return aligned_start + beat_idx * beat_bytes, beat_bytes
    if burst == AxiBurst.WRAP:
        total_bytes = beat_bytes * (burst_len + 1)
        wrap_base = (start_addr // total_bytes) * total_bytes
        offset_in_wrap = (
            aligned_start - wrap_base + beat_idx * beat_bytes
        ) % total_bytes
        return wrap_base + offset_in_wrap, beat_bytes
    return None


def _read_byte_masks(
    addr: int,
    size: int,
    burst_len: int = 0,
    bus_bytes: int = 16,
) -> dict[int, int]:
    """Returns per-line byte bitmasks accessed by an AXI INCR read."""
    beat_bytes = 1 << size
    line_mask = ~(bus_bytes - 1)
    lane_mask = bus_bytes - 1
    masks: dict[int, int] = {}
    cur = addr
    aligned_upper = ((addr >> size) + 1) << size
    for beat_idx in range(burst_len + 1):
        end = aligned_upper if beat_idx == 0 else cur + beat_bytes
        for byte_addr in range(cur, end):
            line = byte_addr & line_mask
            masks[line] = masks.get(line, 0) | (1 << (byte_addr & lane_mask))
        cur = end
    return masks


def _write_byte_masks(
    addr: int,
    strb_masks: list[int],
    bus_bytes: int = 16,
) -> dict[int, int]:
    """Returns per-line byte bitmasks written by an AXI write using WSTRB."""
    line_start = addr & ~(bus_bytes - 1)
    masks: dict[int, int] = {}
    for beat_idx, strb in enumerate(strb_masks):
        if strb:
            line = line_start + beat_idx * bus_bytes
            masks[line] = masks.get(line, 0) | strb
    return masks


def _find_byte_overlap(
    masks_a: dict[int, int],
    masks_b: dict[int, int],
) -> tuple[int, int] | None:
    """Returns (line_base, overlap_mask) if two byte-mask maps intersect."""
    for line, mask_a in masks_a.items():
        overlap = mask_a & masks_b.get(line, 0)
        if overlap:
            return (line, overlap)
    return None


class _AxiInFlightTracker:
    """Tracks in-flight AXI master transactions and computes READY backpressure."""

    def __init__(self, max_tx: int | None):
        self.max_tx = max_tx
        self.reset()

    def reset(self) -> None:
        self.inflight_reads = 0
        self.inflight_aw = 0
        self.inflight_w = 0
        self.w_burst_active = False
        self.rr_prefer_write = False
        # When max_tx == 1, start in wait-for-valid (READY=0) so simultaneous
        # ARVALID and AWVALID on cycle 0 cannot consume 2 slots at once.
        can_pre_accept_both = self.max_tx is None or self.max_tx >= 2
        self.ar_ready = can_pre_accept_both
        self.aw_ready = can_pre_accept_both
        self.w_ready = can_pre_accept_both

    @property
    def inflight_tx(self) -> int:
        return self.inflight_reads + max(self.inflight_aw, self.inflight_w)

    def on_r_complete(self, count: int) -> None:
        self.inflight_reads = max(0, self.inflight_reads - count)

    def on_b_complete(self, count: int) -> None:
        self.inflight_aw = max(0, self.inflight_aw - count)
        self.inflight_w = max(0, self.inflight_w - count)

    def on_ar_accept(self) -> None:
        self.inflight_reads += 1

    def on_aw_accept(self) -> None:
        self.inflight_aw += 1

    def on_w_accept(self, w_last: int) -> None:
        if not self.w_burst_active:
            self.inflight_w += 1
        self.w_burst_active = (w_last == 0)

    def update_ready(
        self,
        ar_valid: bool,
        aw_valid: bool,
        w_valid: bool,
    ) -> tuple[bool, bool, bool]:
        if self.max_tx is None:
            self.ar_ready = True
            self.aw_ready = True
            self.w_ready = True
            return (True, True, True)

        free_slots = self.max_tx - self.inflight_tx
        aw_completing = self.inflight_aw < self.inflight_w
        w_completing = (
            self.inflight_w < self.inflight_aw
        ) or self.w_burst_active

        if free_slots >= 2:
            ar_ready = True
            new_write_ready = True
        elif free_slots <= 0:
            ar_ready = False
            new_write_ready = False
        else:
            ar_req = ar_valid
            w_req = (not aw_completing
                     and aw_valid) or (not w_completing and w_valid)
            if ar_req and w_req:
                if self.rr_prefer_write:
                    ar_ready = False
                    new_write_ready = True
                else:
                    ar_ready = True
                    new_write_ready = False
                self.rr_prefer_write = not self.rr_prefer_write
            elif ar_req:
                ar_ready = True
                new_write_ready = False
            elif w_req:
                ar_ready = False
                new_write_ready = True
            else:
                # Pure wait-for-valid on the last free slot: symmetric and
                # costs 0 extra cycles for positive-edge registered VALID.
                ar_ready = False
                new_write_ready = False

        self.ar_ready = ar_ready
        self.aw_ready = aw_completing or new_write_ready
        self.w_ready = w_completing or new_write_ready
        return (self.ar_ready, self.aw_ready, self.w_ready)


class _AxiHazardTracker:
    """Detects overlapping in-flight R-W, W-R, and W-W byte hazards."""

    def __init__(self, enabled: bool = True, bus_bytes: int = 16):
        self.enabled = enabled
        self.bus_bytes = bus_bytes
        self.reset()

    def reset(self) -> None:
        self._active_reads: deque[tuple[int, int, dict[int, int]]] = deque()
        self._active_writes: deque[tuple[int, int, dict[int, int]]] = deque()
        self._pending_aw: deque[tuple[int, int]] = deque()
        self._current_w_strbs: list[int] = []
        self._pending_w: deque[list[int]] = deque()

    def on_r_complete(self, count: int) -> None:
        if not self.enabled:
            return
        for _ in range(min(count, len(self._active_reads))):
            self._active_reads.popleft()

    def on_b_complete(self, count: int) -> None:
        if not self.enabled:
            return
        for _ in range(min(count, len(self._active_writes))):
            self._active_writes.popleft()

    def on_ar_accept(
        self, axi_id: int, addr: int, size: int, burst_len: int
    ) -> None:
        if not self.enabled:
            return
        r_masks = _read_byte_masks(
            addr, size, burst_len, bus_bytes=self.bus_bytes
        )
        for w_id, w_addr, w_masks in self._active_writes:
            conflict = _find_byte_overlap(r_masks, w_masks)
            if conflict is not None:
                line, mask = conflict
                raise AssertionError(
                    f"AXI RAW/WAR hazard: in-flight read (id={axi_id}, "
                    f"addr=0x{addr:08x}) overlaps active write (id={w_id}, "
                    f"addr=0x{w_addr:08x}) at line 0x{line:08x} "
                    f"(byte_mask=0x{mask:04x})"
                )
        self._active_reads.append((axi_id, addr, r_masks))

    def on_aw_accept(self, axi_id: int, addr: int) -> None:
        if not self.enabled:
            return
        self._pending_aw.append((axi_id, addr))
        self._pair_pending_writes()

    def on_w_accept(self, strb_mask: int, w_last: int) -> None:
        if not self.enabled:
            return
        self._current_w_strbs.append(strb_mask)
        if w_last == 1:
            self._pending_w.append(self._current_w_strbs)
            self._current_w_strbs = []
            self._pair_pending_writes()

    def _pair_pending_writes(self) -> None:
        while self._pending_aw and self._pending_w:
            aw_id, aw_addr = self._pending_aw.popleft()
            strb_masks = self._pending_w.popleft()
            w_masks = _write_byte_masks(
                aw_addr, strb_masks, bus_bytes=self.bus_bytes
            )
            for r_id, r_addr, r_masks in self._active_reads:
                conflict = _find_byte_overlap(w_masks, r_masks)
                if conflict is not None:
                    line, mask = conflict
                    raise AssertionError(
                        f"AXI WAR/RAW hazard: in-flight write (id={aw_id}, "
                        f"addr=0x{aw_addr:08x}) overlaps active read "
                        f"(id={r_id}, addr=0x{r_addr:08x}) at line "
                        f"0x{line:08x} (byte_mask=0x{mask:04x})"
                    )
            for prev_id, prev_addr, prev_masks in self._active_writes:
                conflict = _find_byte_overlap(w_masks, prev_masks)
                if conflict is not None:
                    line, mask = conflict
                    raise AssertionError(
                        f"AXI WAW hazard: in-flight write (id={aw_id}, "
                        f"addr=0x{aw_addr:08x}) overlaps active write "
                        f"(id={prev_id}, addr=0x{prev_addr:08x}) at line "
                        f"0x{line:08x} (byte_mask=0x{mask:04x})"
                    )
            self._active_writes.append((aw_id, aw_addr, w_masks))


class _HalfDuplexBusScheduler:
    """Unified 1-port half-duplex scheduler for external AXI reads and writes."""

    def __init__(
        self,
        read_delay_cycles: int = 0,
        write_delay_cycles: int = 0,
        ext_bus_width_bits: int | None = None,
        native_bus_bytes: int = 16,
    ):
        self.read_delay_cycles = read_delay_cycles
        self.write_delay_cycles = write_delay_cycles
        self.ext_bus_width_bits = ext_bus_width_bits
        self.native_bus_bytes = native_bus_bytes
        self.reset()

    def reset(self) -> None:
        self._pending_reads: deque[dict] = deque()
        self._pending_aw: deque[dict] = deque()
        self._current_w_beats: list[dict] = []
        self._completed_w_bursts: deque[tuple[list[dict], int]] = deque()
        self._pending_writes: deque[dict] = deque()
        self._active_bus_op: dict | None = None
        self._b_delay_queue: deque[tuple[int, dict]] = deque()
        self._next_bus_cycle = 0
        self._rr_prefer_write = False

    @property
    def has_pending(self) -> bool:
        return bool(
            self._pending_reads or self._pending_aw or self._current_w_beats
            or self._completed_w_bursts or self._pending_writes
            or self._active_bus_op is not None or self._b_delay_queue
        )

    def enqueue_read(self, ardata: dict) -> None:
        entry = {
            "ardata": ardata,
            "ready_cycle": ardata["accept_cycle"] + self.read_delay_cycles,
            "next_beat": 0,
        }
        self._pending_reads.append(entry)

    def enqueue_aw(self, awdata: dict) -> None:
        self._pending_aw.append(awdata)
        self._pair_writes()

    def enqueue_w(self, wdata: dict) -> None:
        self._current_w_beats.append(wdata)
        if int(wdata["last"]) == 1:
            self._completed_w_bursts.append(
                (self._current_w_beats, wdata["accept_cycle"])
            )
            self._current_w_beats = []
            self._pair_writes()

    def _pair_writes(self) -> None:
        while self._pending_aw and self._completed_w_bursts:
            awdata = self._pending_aw.popleft()
            w_beats, last_w_cycle = self._completed_w_bursts.popleft()
            assert len(w_beats) == awdata["len"] + 1
            req_cycle = max(awdata["accept_cycle"], last_w_cycle)
            self._pending_writes.append({
                "awdata": awdata,
                "w_beats": w_beats,
                "req_cycle": req_cycle,
            })

    def _complete_bus_op(
        self,
        op: dict,
        cur_cycle: int,
        ready_reads: list[tuple[dict, int]],
    ) -> None:
        if op["kind"] == "read_beat":
            ready_reads.append((op["ardata"], op["beat_idx"]))
        else:
            b_done_cycle = cur_cycle + self.write_delay_cycles
            self._b_delay_queue.append((b_done_cycle, op["write_tx"]))

    def step(self,
             cur_cycle: int) -> tuple[list[tuple[dict, int]], list[dict]]:
        """Advances the shared bus by one cycle and returns ready R beats and W txs."""
        ready_reads: list[tuple[dict, int]] = []
        ready_writes: list[dict] = []

        # 1. Finish an in-progress multi-cycle narrow-bus transfer if due.
        if (self._active_bus_op is not None
                and cur_cycle >= self._active_bus_op["done_cycle"]):
            self._complete_bus_op(self._active_bus_op, cur_cycle, ready_reads)
            self._active_bus_op = None

        # 2. Arbitrate the shared half-duplex bus if free on cur_cycle.
        if (self._active_bus_op is None and cur_cycle >= self._next_bus_cycle):
            r_ready = (
                bool(self._pending_reads)
                and self._pending_reads[0]["ready_cycle"] <= cur_cycle
            )
            w_ready = (
                bool(self._pending_writes)
                and self._pending_writes[0]["req_cycle"] <= cur_cycle
            )
            chosen = None
            if r_ready and w_ready:
                r_cyc = self._pending_reads[0]["ready_cycle"]
                w_cyc = self._pending_writes[0]["req_cycle"]
                if r_cyc < w_cyc:
                    chosen = "read"
                elif w_cyc < r_cyc:
                    chosen = "write"
                else:
                    chosen = "write" if self._rr_prefer_write else "read"
                    self._rr_prefer_write = not self._rr_prefer_write
            elif r_ready:
                chosen = "read"
            elif w_ready:
                chosen = "write"

            if chosen == "read":
                entry = self._pending_reads[0]
                ardata = entry["ardata"]
                beat_idx = entry["next_beat"]
                entry["next_beat"] += 1
                if entry["next_beat"] > ardata["len"]:
                    self._pending_reads.popleft()
                cost = _compute_beat_cycles(
                    ardata["size"],
                    self.ext_bus_width_bits,
                    self.native_bus_bytes,
                )
                done_cycle = cur_cycle + cost - 1
                self._next_bus_cycle = cur_cycle + cost
                op = {
                    "kind": "read_beat",
                    "ardata": ardata,
                    "beat_idx": beat_idx,
                    "done_cycle": done_cycle,
                }
                if done_cycle == cur_cycle:
                    self._complete_bus_op(op, cur_cycle, ready_reads)
                else:
                    self._active_bus_op = op
            elif chosen == "write":
                write_tx = self._pending_writes.popleft()
                awdata = write_tx["awdata"]
                beat_cost = _compute_beat_cycles(
                    awdata["size"],
                    self.ext_bus_width_bits,
                    self.native_bus_bytes,
                )
                total_cost = beat_cost * (awdata["len"] + 1)
                done_cycle = cur_cycle + total_cost - 1
                self._next_bus_cycle = cur_cycle + total_cost
                op = {
                    "kind": "write",
                    "write_tx": write_tx,
                    "done_cycle": done_cycle,
                }
                if done_cycle == cur_cycle:
                    self._complete_bus_op(op, cur_cycle, ready_reads)
                else:
                    self._active_bus_op = op

        # 3. Drain completed writes whose write_delay_cycles has elapsed.
        while (self._b_delay_queue and self._b_delay_queue[0][0] <= cur_cycle):
            _, write_tx = self._b_delay_queue.popleft()
            ready_writes.append(write_tx)

        return (ready_reads, ready_writes)


# This class simulates a memory-mapped AXI interface. Programs compiled with
# the `coralnpu_v2_binary` rule will have access to TCM (Tightly-Coupled Memory)
# and simulated external memory (`EXTMEM`).
#
# The `EXTMEM` block is located at `0x20000000`.
#
# TCM sizes can be customized by setting `itcm_size_kbytes` or
# `dtcm_size_kbytes` in the `coralnpu_v2_binary` rule.
#
# For example:
#
# coralnpu_v2_binary(
#     name = "my_test.elf",
#     srcs = ["my_test.c"],
#     itcm_size_kbytes = 1024,
#     dtcm_size_kbytes = 1024,
# )
class CoreMiniAxiInterface:

    def __init__(
        self,
        dut,
        clock_ns=1.25,
        csr_base_addr=0x30000,
        ext_mem_base_addr=0x20000000,
        ext_mem_size=(4 * 1024 * 1024),
        read_delay_cycles=0,
        write_delay_cycles=0,
        max_tx=None,
        ext_bus_width_bits=None,
        check_hazards=True,
        **kwargs
    ):
        """Initializes the CoreMiniAxiInterface cocotb testbench bridge.

        External memory responses on ``io_axi_master`` pass through a unified
        1-port half-duplex bus scheduler with a 2-cycle baseline handshake
        pipeline (AR/AW+W at cycle E0 -> R/B latched by DUT at cycle E2).
        With delays and narrow-bus serialization, effective handshake latency
        is ``2 + delay_cycles + (beat_cycles - 1)``.
        """
        # Allow overriding clock_ns from plusargs or environment.
        if "CLOCK_NS" in cocotb.plusargs:
            clock_ns_raw = str(cocotb.plusargs["CLOCK_NS"]).strip()
            if clock_ns_raw:
                clock_ns = float(clock_ns_raw)
        elif "COCOTB_CLOCK_NS" in os.environ:
            clock_ns_raw = os.environ["COCOTB_CLOCK_NS"].strip()
            if clock_ns_raw:
                clock_ns = float(clock_ns_raw)

        (
            read_delay_cycles,
            write_delay_cycles,
            max_tx,
            ext_bus_width_bits,
        ) = _validate_axi_bus_config(
            read_delay_cycles=read_delay_cycles,
            write_delay_cycles=write_delay_cycles,
            max_tx=max_tx,
            ext_bus_width_bits=ext_bus_width_bits,
        )

        self.dut = dut
        self.dut.io_aclk.value = 0
        self.dut.io_irq.value = 0
        self.dut.io_timer_irq.value = 0
        self.dut.io_software_irq.value = 0
        self.dut.io_te.value = 0
        self.dut.io_boot_addr.value = 0
        # We drive the DM directly via the CSR route.
        self.dut.io_dm_req_valid.value = 0
        self.dut.io_dm_rsp_ready.value = 0
        self.axi_slave_read_addr = ReadyValidInterface(
            self.dut, "io_axi_slave_read_addr"
        )
        self.axi_slave_read_addr.clear_valid()
        self.dut.io_axi_slave_read_data_ready.value = 0
        self.axi_slave_write_addr = ReadyValidInterface(
            self.dut, "io_axi_slave_write_addr"
        )
        self.axi_slave_write_addr.clear_valid()
        self.axi_slave_write_data = ReadyValidInterface(
            self.dut, "io_axi_slave_write_data"
        )
        self.axi_slave_write_data.clear_valid()
        self.dut.io_axi_slave_write_resp_ready.value = 0
        self.axi_master_read_data = ReadyValidInterface(
            self.dut, "io_axi_master_read_data"
        )
        self.axi_master_read_data.clear_valid()
        self.axi_master_write_resp = ReadyValidInterface(
            self.dut, "io_axi_master_write_resp"
        )
        self.axi_master_write_resp.clear_valid()
        self.clock_ns = clock_ns
        self.clock = _SafeClock(dut.io_aclk, clock_ns, unit="ns")
        self.csr_base_addr = csr_base_addr
        self.memory_base_addr = ext_mem_base_addr
        self.memory = np.zeros([ext_mem_size], dtype=np.uint8)
        self.read_delay_cycles = read_delay_cycles
        self.write_delay_cycles = write_delay_cycles
        self.max_tx = max_tx
        self.ext_bus_width_bits = ext_bus_width_bits
        self.check_hazards = check_hazards
        self._inflight = _AxiInFlightTracker(self.max_tx)
        self._hazard_tracker = _AxiHazardTracker(enabled=self.check_hazards)
        self._bus_scheduler = _HalfDuplexBusScheduler(
            read_delay_cycles=self.read_delay_cycles,
            write_delay_cycles=self.write_delay_cycles,
            ext_bus_width_bits=self.ext_bus_width_bits,
        )
        self._reset_inflight_state()
        self.master_arfifo = Queue()
        self.master_awfifo = Queue()
        self.master_rfifo = Queue()
        self.master_wfifo = Queue()
        self.master_bfifo = Queue()
        self.slave_arfifo = Queue()
        self.slave_awfifo = Queue()
        self.slave_rfifo = Queue()
        self.slave_wfifo = Queue()
        self.slave_bfifo = Queue()
        self._agents = []

    def _reset_inflight_state(self):
        self._cycle = 0
        self._pending_r_complete = 0
        self._pending_b_complete = 0
        self._inflight.reset()
        self._hazard_tracker.reset()
        self._bus_scheduler.reset()

    def _start_agents(self):
        self._agents = [
            cocotb.start_soon(self._monitor_agent()),
            cocotb.start_soon(self.master_ragent()),
            cocotb.start_soon(self.master_bagent()),
            cocotb.start_soon(self.slave_awagent()),
            cocotb.start_soon(self.slave_wagent()),
            cocotb.start_soon(self.slave_aragent()),
        ]

    async def init(self):
        cocotb.start_soon(self.clock.start())
        self._start_agents()

    async def read_csr(self, addr):
        val = await self.read_word(self.csr_base_addr + addr)
        return val

    async def write_csr(self, addr, data):
        await self.write_word(self.csr_base_addr + addr, data)

    def _get_aamsize(self, size_bytes: int) -> int:
        # aamsize: 0=byte, 1=half-word, 2=word (corresponding to size_bytes 1, 2, 4)
        aamsize = 0
        if size_bytes == 1:
            aamsize = 0
        elif size_bytes == 2:
            aamsize = 1
        elif size_bytes == 4:
            aamsize = 2
        else:
            assert False, f"Unsupported memory access size: {size_bytes} bytes"
        return aamsize

    async def slave_awagent(self, timeout=4096):
        self.axi_slave_write_addr.clear_valid()
        while True:
            awdata = await self.slave_awfifo.get()
            await RisingEdge(self.dut.io_aclk)
            self.axi_slave_write_addr.set_valid(awdata)
            timeout_count = 0
            while True:
                await FallingEdge(self.dut.io_aclk)
                if self.axi_slave_write_addr.ready_signal.value == 1:
                    break
                timeout_count += 1
                if timeout_count >= timeout:
                    assert False, "timeout waiting for awready"
                await RisingEdge(self.dut.io_aclk)
            if self.slave_awfifo.empty():
                await RisingEdge(self.dut.io_aclk)
                self.axi_slave_write_addr.clear_valid()

    async def slave_wagent(self, timeout=4096):
        self.axi_slave_write_data.clear_valid()
        while True:
            wdata = await self.slave_wfifo.get()
            await RisingEdge(self.dut.io_aclk)
            self.axi_slave_write_data.set_valid(wdata)
            timeout_count = 0
            while True:
                await FallingEdge(self.dut.io_aclk)
                if self.axi_slave_write_data.ready_signal.value == 1:
                    break
                timeout_count += 1
                if timeout_count >= timeout:
                    assert False, "timeout waiting for wready"
                await RisingEdge(self.dut.io_aclk)
            if self.slave_wfifo.empty():
                await RisingEdge(self.dut.io_aclk)
                self.axi_slave_write_data.clear_valid()

    def _emit_read_beat(self, ardata: dict, beat_idx: int) -> None:
        data = self.read_memory(ardata, beat_idx=beat_idx)
        if data is None:
            rdata = {
                "id": ardata["id"],
                "data": 0,
                "resp": AxiResp.SLVERR,
                "last": 1 if (beat_idx == ardata["len"]) else 0,
            }
        else:
            rdata = {
                "id": ardata["id"],
                "data": convert_to_binary_value(data),
                "resp": AxiResp.OKAY,
                "last": 1 if (beat_idx == ardata["len"]) else 0,
            }
        self.master_rfifo.put_nowait(rdata)

    def _commit_write_tx(self, write_tx: dict) -> None:
        awdata = write_tx["awdata"]
        data = []
        strb = []
        for wdata in write_tx["w_beats"]:
            line = np.frombuffer(wdata["data"], dtype=np.uint8)
            data.append(list(reversed(line)))
            strb.append(list(reversed(wdata["strb"])))
        ret = self.write_memory({
            "addr": awdata["addr"],
            "size": awdata["size"],
            "len": awdata["len"],
            "data": data,
            "strb": strb,
        })
        bdata = {
            "id": awdata["id"],
            "resp": AxiResp.OKAY if ret else AxiResp.SLVERR,
        }
        self.master_bfifo.put_nowait(bdata)

    def _update_master_ready(self) -> None:
        ar_ready, aw_ready, w_ready = self._inflight.update_ready(
            ar_valid=(self.dut.io_axi_master_read_addr_valid.value == 1),
            aw_valid=(self.dut.io_axi_master_write_addr_valid.value == 1),
            w_valid=(self.dut.io_axi_master_write_data_valid.value == 1),
        )
        self.dut.io_axi_master_read_addr_ready.value = int(ar_ready)
        self.dut.io_axi_master_write_addr_ready.value = int(aw_ready)
        self.dut.io_axi_master_write_data_ready.value = int(w_ready)

    async def _monitor_agent(self):
        self._reset_inflight_state()
        self.dut.io_axi_slave_write_resp_ready.value = 1
        self.dut.io_axi_slave_read_data_ready.value = 1
        self.dut.io_axi_master_read_addr_ready.value = int(
            self._inflight.ar_ready
        )
        self.dut.io_axi_master_write_addr_ready.value = int(
            self._inflight.aw_ready
        )
        self.dut.io_axi_master_write_data_ready.value = int(
            self._inflight.w_ready
        )
        valid_signals = (
            self.dut.io_axi_slave_write_resp_valid,
            self.dut.io_axi_slave_read_data_valid,
            self.dut.io_axi_master_read_addr_valid,
            self.dut.io_axi_master_write_addr_valid,
            self.dut.io_axi_master_write_data_valid,
        )
        valid_edges = tuple(RisingEdge(sig) for sig in valid_signals)
        clk_rising = RisingEdge(self.dut.io_aclk)
        clk_falling = FallingEdge(self.dut.io_aclk)
        period_steps = get_sim_steps(self.clock_ns, "ns")
        idle_park_threshold = 32
        idle_cycles = 0
        park_rise_steps = 0
        park_rise_cycle = 0
        while True:
            if (idle_cycles >= idle_park_threshold
                    and self._pending_r_complete == 0
                    and self._pending_b_complete == 0
                    and not any(sig.value == 1 for sig in valid_signals)):
                await First(*valid_edges)
                if self.max_tx is not None:
                    if self.dut.io_aclk.value == 1:
                        await clk_falling
                    self._update_master_ready()
                idle_cycles = 0
                await clk_rising
                cur_cycle = park_rise_cycle + _compute_elapsed_cycles(
                    get_sim_time(unit="step") - park_rise_steps,
                    period_steps,
                )
                self._cycle = cur_cycle + 1
            else:
                if idle_cycles >= idle_park_threshold:
                    idle_cycles = 0
                await clk_rising
                cur_cycle = self._cycle
                self._cycle += 1

            if self._pending_r_complete > 0:
                self._inflight.on_r_complete(self._pending_r_complete)
                self._hazard_tracker.on_r_complete(self._pending_r_complete)
                self._pending_r_complete = 0
            if self._pending_b_complete > 0:
                self._inflight.on_b_complete(self._pending_b_complete)
                self._hazard_tracker.on_b_complete(self._pending_b_complete)
                self._pending_b_complete = 0

            any_valid = False
            # slave_bagent
            if self.dut.io_axi_slave_write_resp_valid.value == 1:
                any_valid = True
                try:
                    bdata = dict()
                    bdata["id"
                          ] = self.dut.io_axi_slave_write_resp_bits_id.value
                    bdata["resp"
                          ] = self.dut.io_axi_slave_write_resp_bits_resp.value
                    await self.slave_bfifo.put(bdata)
                except Exception as e:
                    print("X seen in slave_bagent: " + str(e))

            # slave_ragent
            if self.dut.io_axi_slave_read_data_valid.value == 1:
                any_valid = True
                try:
                    rdata = dict()
                    val = self.dut.io_axi_slave_read_data_bits_data.value
                    if val.is_resolvable:
                        rdata["data"] = np.frombuffer(
                            val.to_bytes(byteorder="big"), dtype=np.uint8
                        )
                    else:
                        nonx_data = val.binstr.replace("X",
                                                       "0").replace("z", "0")
                        rdata["data"] = np.array([
                            int(nonx_data[i:i + 8], 2)
                            for i in range(0, len(nonx_data), 8)
                        ],
                                                 dtype=np.uint8)
                    rdata["id"] = self.dut.io_axi_slave_read_data_bits_id.value
                    rdata["last"
                          ] = self.dut.io_axi_slave_read_data_bits_last.value
                    rdata["resp"
                          ] = self.dut.io_axi_slave_read_data_bits_resp.value
                    await self.slave_rfifo.put(rdata)
                except Exception as e:
                    print("X seen in slave_ragent: " + str(e))

            # master_aragent
            if self.dut.io_axi_master_read_addr_valid.value == 1:
                any_valid = True
                if self._inflight.ar_ready:
                    try:
                        ardata = {
                            "id":
                            self.dut.io_axi_master_read_addr_bits_id.value.
                            to_unsigned(),
                            "addr":
                            self.dut.io_axi_master_read_addr_bits_addr.value.
                            to_unsigned(),
                            "size":
                            self.dut.io_axi_master_read_addr_bits_size.value.
                            to_unsigned(),
                            "len":
                            self.dut.io_axi_master_read_addr_bits_len.value.
                            to_unsigned(),
                            "burst":
                            self.dut.io_axi_master_read_addr_bits_burst.value.
                            to_unsigned(),
                            "accept_cycle":
                            cur_cycle,
                        }
                    except Exception as e:
                        print("X seen in master_aragent: " + str(e))
                        raise
                    self._hazard_tracker.on_ar_accept(
                        ardata["id"], ardata["addr"], ardata["size"],
                        ardata["len"]
                    )
                    self._inflight.on_ar_accept()
                    self._bus_scheduler.enqueue_read(ardata)

            # master_awagent
            if self.dut.io_axi_master_write_addr_valid.value == 1:
                any_valid = True
                if self._inflight.aw_ready:
                    try:
                        awdata = {
                            "id":
                            self.dut.io_axi_master_write_addr_bits_id.value.
                            to_unsigned(),
                            "addr":
                            self.dut.io_axi_master_write_addr_bits_addr.value.
                            to_unsigned(),
                            "size":
                            self.dut.io_axi_master_write_addr_bits_size.value.
                            to_unsigned(),
                            "len":
                            self.dut.io_axi_master_write_addr_bits_len.value.
                            to_unsigned(),
                            "accept_cycle":
                            cur_cycle,
                        }
                    except Exception as e:
                        print("X seen in master_awagent: " + str(e))
                        raise
                    self._inflight.on_aw_accept()
                    self._hazard_tracker.on_aw_accept(
                        awdata["id"], awdata["addr"]
                    )
                    self._bus_scheduler.enqueue_aw(awdata)

            # master_wagent
            if self.dut.io_axi_master_write_data_valid.value == 1:
                any_valid = True
                if self._inflight.w_ready:
                    try:
                        strb_val = (
                            self.dut.io_axi_master_write_data_bits_strb.value
                        )
                        last_val = (
                            self.dut.io_axi_master_write_data_bits_last.value
                        )
                        strb_mask = strb_val.to_unsigned()
                        w_last = int(last_val)
                        wdata = {
                            "data":
                            self.dut.io_axi_master_write_data_bits_data.value.
                            to_bytes(byteorder="big"),
                            "strb":
                            strb_val,
                            "last":
                            w_last,
                            "accept_cycle":
                            cur_cycle,
                        }
                    except Exception as e:
                        print("X seen in master_wagent: " + str(e))
                        raise
                    self._inflight.on_w_accept(w_last)
                    self._hazard_tracker.on_w_accept(strb_mask, w_last)
                    self._bus_scheduler.enqueue_w(wdata)

            ready_reads, ready_writes = self._bus_scheduler.step(cur_cycle)
            for ardata, beat_idx in ready_reads:
                self._emit_read_beat(ardata, beat_idx)
            for write_tx in ready_writes:
                self._commit_write_tx(write_tx)

            if (any_valid or self._bus_scheduler.has_pending
                    or self._pending_r_complete > 0
                    or self._pending_b_complete > 0
                    or self._inflight.inflight_tx > 0
                    or not self.master_rfifo.empty()
                    or not self.master_bfifo.empty()):
                idle_cycles = 0
            else:
                idle_cycles += 1
                if idle_cycles >= idle_park_threshold:
                    park_rise_steps = get_sim_time(unit="step")
                    park_rise_cycle = cur_cycle

            if self.max_tx is not None:
                await clk_falling
                self._update_master_ready()

    async def slave_aragent(self, timeout=4096):
        self.axi_slave_read_addr.clear_valid()
        while True:
            ardata = await self.slave_arfifo.get()
            await RisingEdge(self.dut.io_aclk)
            self.axi_slave_read_addr.set_valid(ardata)
            timeout_count = 0
            while True:
                await FallingEdge(self.dut.io_aclk)
                if self.axi_slave_read_addr.ready_signal.value == 1:
                    break
                timeout_count += 1
                if timeout_count >= timeout:
                    assert False, "timeout waiting for arready"
                await RisingEdge(self.dut.io_aclk)
            if self.slave_arfifo.empty():
                await RisingEdge(self.dut.io_aclk)
                self.axi_slave_read_addr.clear_valid()

    async def master_ragent(self, timeout=4096):
        self.axi_master_read_data.clear_valid()
        while True:
            rdata = await self.master_rfifo.get()
            await RisingEdge(self.dut.io_aclk)
            self.axi_master_read_data.set_valid(rdata)
            timeout_count = 0
            while True:
                await FallingEdge(self.dut.io_aclk)
                if self.axi_master_read_data.ready_signal.value == 1:
                    if int(rdata["last"]) == 1:
                        self._pending_r_complete += 1
                    break
                timeout_count += 1
                if timeout_count >= timeout:
                    assert False, "timeout waiting for rready"
                await RisingEdge(self.dut.io_aclk)
            if self.master_rfifo.empty():
                await RisingEdge(self.dut.io_aclk)
                self.axi_master_read_data.clear_valid()

    async def master_bagent(self, timeout=4096):
        self.axi_master_write_resp.clear_valid()
        while True:
            bdata = await self.master_bfifo.get()
            await RisingEdge(self.dut.io_aclk)
            self.axi_master_write_resp.set_valid(bdata)
            timeout_count = 0
            while True:
                await FallingEdge(self.dut.io_aclk)
                if self.axi_master_write_resp.ready_signal.value == 1:
                    self._pending_b_complete += 1
                    break
                timeout_count += 1
                if timeout_count >= timeout:
                    assert False, "timeout waiting for bready"
                await RisingEdge(self.dut.io_aclk)
            if self.master_bfifo.empty():
                await RisingEdge(self.dut.io_aclk)
                self.axi_master_write_resp.clear_valid()

    async def reset(self, cycles: int = 10):
        # 1. Terminate all running agent tasks to abort any in-flight transactions
        for task in self._agents:
            task.kill()
        self._agents = []
        self._reset_inflight_state()

        # 2. Purge all Python AXI FIFO queues across the reset boundary
        for q in [
                self.master_arfifo,
                self.master_awfifo,
                self.master_rfifo,
                self.master_wfifo,
                self.master_bfifo,
                self.slave_arfifo,
                self.slave_awfifo,
                self.slave_rfifo,
                self.slave_wfifo,
                self.slave_bfifo,
        ]:
            while not q.empty():
                q.get_nowait()

        # 3. Clear driver valid signals
        self.axi_slave_read_addr.clear_valid()
        self.axi_slave_write_addr.clear_valid()
        self.axi_slave_write_data.clear_valid()
        self.axi_master_read_data.clear_valid()
        self.axi_master_write_resp.clear_valid()

        # 4. Assert hardware reset synchronously on falling edge
        await FallingEdge(self.dut.io_aclk)
        self.dut.io_aresetn.value = 0
        await ClockCycles(self.dut.io_aclk, cycles)
        await FallingEdge(self.dut.io_aclk)
        self.dut.io_aresetn.value = 1
        await ClockCycles(self.dut.io_aclk, 5)

        # 5. Restart fresh agent tasks
        self._start_agents()

    async def halt(self):
        coralnpu_reset_csr_addr = self.csr_base_addr
        await self.write_word(coralnpu_reset_csr_addr, 3)

    async def _poll_dm_status(self, bit, value, retries=100):
        while True:
            status = await self.read_csr(DebugCsrAddr.STATUS)
            if (status[0] & (1 << bit)) == value:
                break
            await ClockCycles(self.dut.io_aclk, 10)
            retries -= 1
            if retries == 0:
                assert False, "Failed to reach requested DMSTATUS"

    async def dm_read(self, addr):
        await self._poll_dm_status(0, 1)

        await self.write_csr(DebugCsrAddr.REQ_ADDR, addr)
        await self.write_csr(DebugCsrAddr.REQ_DATA, 0)
        await self.write_csr(DebugCsrAddr.REQ_OP, DmReqOp.READ)

        await self._poll_dm_status(1, 2)

        rsp = dict()
        rsp["data"] = int(
            (await self.read_csr(DebugCsrAddr.RSP_DATA)).view(np.uint32)[0]
        )
        rsp["op"] = (await
                     self.read_csr(DebugCsrAddr.RSP_OP)).view(np.uint32)[0]
        await self.write_csr(DebugCsrAddr.STATUS, 0)  # Acknowledge response.

        assert rsp["op"] == DmRspOp.SUCCESS
        return rsp["data"]

    async def dm_write(self, addr, data):
        await self._poll_dm_status(0, 1)

        await self.write_csr(DebugCsrAddr.REQ_ADDR, addr)
        await self.write_csr(DebugCsrAddr.REQ_DATA, data)
        await self.write_csr(DebugCsrAddr.REQ_OP, DmReqOp.WRITE)

        await self._poll_dm_status(1, 2)

        rsp = dict()
        rsp["data"] = int(
            (await self.read_csr(DebugCsrAddr.RSP_DATA)).view(np.uint32)[0]
        )
        rsp["op"] = (await
                     self.read_csr(DebugCsrAddr.RSP_OP)).view(np.uint32)[0]
        await self.write_csr(DebugCsrAddr.STATUS, 0)  # Acknowledge response.
        return rsp

    async def dm_read_mem(self, addr, size_bytes, expected_op=DmRspOp.SUCCESS):
        # Set data1 to the target address for memory access
        rsp = await self.dm_write(DmAddress.DATA1, addr)
        assert rsp["op"] == DmRspOp.SUCCESS

        # Construct the memory access command
        aamsize = self._get_aamsize(size_bytes)
        command = (DmCmdType.ACCESS_MEMORY << 24) | \
                  (aamsize << 20) | \
                  (1 << 17)
        rsp = await self.dm_write(DmAddress.COMMAND, command)
        assert rsp["op"] == expected_op
        if rsp["op"] != DmRspOp.SUCCESS:
            return 0

        data = await self.dm_read(DmAddress.DATA0)
        status = await self.dm_read(DmAddress.ABSTRACTCS)
        cmderr = (status >> 8) & 0b111
        assert (cmderr == 0)
        return data

    async def dm_write_mem(
        self, addr, data, size_bytes, expected_op=DmRspOp.SUCCESS
    ):
        # Set data1 to the target address for memory access
        rsp = await self.dm_write(DmAddress.DATA1, addr)
        assert rsp["op"] == DmRspOp.SUCCESS

        # Set data0 to the value to write
        rsp = await self.dm_write(DmAddress.DATA0, data)
        assert rsp["op"] == DmRspOp.SUCCESS

        # Construct the memory access command
        aamsize = self._get_aamsize(size_bytes)
        command = (DmCmdType.ACCESS_MEMORY << 24) | \
                  ((aamsize & 0b111) << 20) | \
                  (1 << 16) | \
                  (1 << 17)
        rsp = await self.dm_write(DmAddress.COMMAND, command)
        assert rsp["op"] == expected_op
        if rsp["op"] != DmRspOp.SUCCESS:
            return

        status = await self.dm_read(DmAddress.ABSTRACTCS)
        cmderr = (status >> 8) & 0b111
        assert (cmderr == 0)

    async def dm_read_reg(self, addr, expected_op=DmRspOp.SUCCESS):
        xlen = int(os.environ.get("TEST_XLEN", "32"))
        # Custom registers KISA (0xFC0) and KSCM (0xFC4..0xFD4) are 32-bit; other RV64 registers are 64-bit.
        is_custom_32bit = addr in (0xFC0, 0xFC4, 0xFC8, 0xFCC, 0xFD0, 0xFD4)
        aarsize = 2 if (xlen == 32 or is_custom_32bit) else 3
        command = (((DmCmdType.ACCESS_REGISTER & 0xFF) << 24) |
                   ((aarsize & 0x7) << 20) | (1 << 17) | (addr & 0xFFFF))
        rsp = await self.dm_write(DmAddress.COMMAND, command)
        assert rsp["op"] == expected_op
        if rsp["op"] != DmRspOp.SUCCESS:
            return 0

        data0 = await self.dm_read(DmAddress.DATA0)
        if aarsize == 3:
            data1 = await self.dm_read(DmAddress.DATA1)
            data = (data1 << 32) | data0
        else:
            data = data0
        status = await self.dm_read(DmAddress.ABSTRACTCS)
        cmderr = (status >> 8) & 0b111
        assert (cmderr == 0)
        return data

    async def dm_write_reg(self, addr, data):
        xlen = int(os.environ.get("TEST_XLEN", "32"))
        # Custom registers KISA (0xFC0) and KSCM (0xFC4..0xFD4) are 32-bit; other RV64 registers are 64-bit.
        is_custom_32bit = addr in (0xFC0, 0xFC4, 0xFC8, 0xFCC, 0xFD0, 0xFD4)
        aarsize = 2 if (xlen == 32 or is_custom_32bit) else 3
        rsp = await self.dm_write(DmAddress.DATA0, data & 0xFFFFFFFF)
        assert rsp["op"] == DmRspOp.SUCCESS
        if aarsize == 3:
            rsp = await self.dm_write(
                DmAddress.DATA1, (data >> 32) & 0xFFFFFFFF
            )
            assert rsp["op"] == DmRspOp.SUCCESS
        command = (((DmCmdType.ACCESS_REGISTER & 0xFF) << 24) |
                   ((aarsize & 0x7) << 20) | (1 << 17) | (1 << 16) |
                   (addr & 0xFFFF))
        rsp = await self.dm_write(DmAddress.COMMAND, command)
        assert rsp["op"] == DmRspOp.SUCCESS
        status = await self.dm_read(DmAddress.ABSTRACTCS)
        cmderr = (status >> 8) & 0b111
        assert (cmderr == 0)

    async def dm_request_halt(self):
        dmcontrol = await self.dm_read(DmAddress.DMCONTROL)
        dmcontrol = dmcontrol | (1 << 31) & ~(1 << 30)
        return await self.dm_write(DmAddress.DMCONTROL, dmcontrol)

    async def dm_check_for_halted(self):
        dmstatus = await self.dm_read(DmAddress.DMSTATUS)
        allhalted = dmstatus & (1 << 9)
        anyhalted = dmstatus & (1 << 8)
        if allhalted and anyhalted:
            return True
        return False

    async def dm_wait_for_halted(self, retry_count=100):
        retries = 0
        while True:
            dmstatus = await self.dm_read(DmAddress.DMSTATUS)
            allhalted = dmstatus & (1 << 9)
            anyhalted = dmstatus & (1 << 8)
            if allhalted and anyhalted:
                break
            retries += 1
            assert retries < retry_count

    async def dm_request_resume(self):
        dmcontrol = await self.dm_read(DmAddress.DMCONTROL)
        dmcontrol = dmcontrol | (1 << 30) & ~(1 << 31)
        await self.dm_write(DmAddress.DMCONTROL, dmcontrol)

    async def dm_wait_for_resumed(self, retry_count=100):
        retries = 0
        while True:
            dmstatus = await self.dm_read(DmAddress.DMSTATUS)
            allrunning = dmstatus & (1 << 11)
            anyrunning = dmstatus & (1 << 10)
            if allrunning and anyrunning:
                break
            retries += 1
            assert retries < retry_count

    async def _write_addr(
        self, addr, size, burst_len=1, axi_id=0, burst=AxiBurst.INCR
    ):
        awdata = dict()
        awdata["addr"] = addr
        awdata["id"] = axi_id
        awdata["len"] = burst_len - 1
        awdata["size"] = size
        awdata["burst"] = burst
        awdata["prot"] = 0
        awdata["lock"] = 0
        awdata["cache"] = 0
        awdata["qos"] = 0
        awdata["region"] = 0
        await self.slave_awfifo.put(awdata)

    async def _wait_write_response(self, delay_bready: int = 0):
        self.dut.io_axi_slave_write_resp_ready.value = 0
        if delay_bready:
            await ClockCycles(self.dut.io_aclk, delay_bready)
        self.dut.io_axi_slave_write_resp_ready.value = 1
        timeout_cycles = 100
        cyclesawaited = 0
        while self.dut.io_axi_slave_write_resp_valid.value != 1 and \
              timeout_cycles > 0:
            await ClockCycles(self.dut.io_aclk, 1)
            cyclesawaited += 1
            timeout_cycles = timeout_cycles - 1
        assert timeout_cycles > 0
        if cyclesawaited == 0:
            await ClockCycles(self.dut.io_aclk, 1)
        self.dut.io_axi_slave_write_resp_ready.value = 0

    async def _write_data_beat(self, data, mask, last):
        """Writes one beat to the write data line."""
        assert len(data) % 16 == 0
        assert len(mask) % 16 == 0
        wdata = dict()
        wdata["data"] = convert_to_binary_value(data)
        wdata["strb"] = get_strb(mask)
        wdata["last"] = last
        await self.slave_wfifo.put(wdata)

    def _determine_transaction_size(self, addr: int, data_len: int) -> int:
        # Transactions cannot cross 4k boundary
        offset4096 = addr % 4096
        remainder4096 = 4096 - offset4096
        # Max transaction size is 256 beats * 16 bytes, but cannot cross 4kB boundary
        max_transaction_size_bytes = min(4096, remainder4096)
        return min(data_len, max_transaction_size_bytes)

    async def _write_data(self, addr, data, masks, beats):
        beats_sent = 0
        while len(data) > 0:
            base_addr = (addr // 16) * 16
            sub_addr = addr - base_addr
            bytes_to_write = 16 - sub_addr
            bytes_to_write = min(len(data), bytes_to_write)
            local_data = data[0:bytes_to_write]
            local_data = np.pad(local_data, (sub_addr, 0))
            local_data = pad_to_multiple(local_data, 16)
            local_masks = masks[0:bytes_to_write]
            local_masks = np.pad(local_masks, (sub_addr, 0))
            local_masks = pad_to_multiple(local_masks, 16)
            data = data[bytes_to_write:]
            masks = masks[bytes_to_write:]
            last = (len(data) == 0)
            # TODO(derekjchow): Insert RNG delays
            await self._write_data_beat(local_data, local_masks, last)
            addr = addr + bytes_to_write
            beats_sent = beats_sent + 1
        assert beats_sent == beats

    async def _write_transaction(
        self,
        addr: int,
        data: np.array,
        masks: np.array,
        delay_bready: int = 0,
        axi_id: int = 0,
        burst: AxiBurst = AxiBurst.INCR
    ) -> None:
        # Compute number of beats
        start_addr = addr
        end_addr = addr + len(data) - 1  # Last address written
        start_line = start_addr // 16
        end_line = end_addr // 16
        beats = (end_line - start_line) + 1
        # Compute size of transaction
        # TODO(derekjchow): Fuzz element size?
        write_addr_size = math.ceil(math.log2(len(data)))
        write_addr_size = min(write_addr_size, 4)  # Size of 16 for increment
        write_addr_task = self._write_addr(
            addr, write_addr_size, beats, axi_id, burst
        )
        write_data_task = self._write_data(addr, data, masks, beats)
        await write_addr_task
        await write_data_task
        bdata = await self.slave_bfifo.get()
        assert bdata["id"] == axi_id

    async def _axi_valid_memory_addr(self, addr, data_len) -> bool:
        return (addr >= self.memory_base_addr) and (
            addr + data_len < self.memory_base_addr + len(self.memory)
        )

    async def write(
        self,
        addr: int,
        data: np.array,
        delay_bready: int = 0,
        masks: np.array = None,
        burst: AxiBurst = AxiBurst.INCR
    ) -> None:
        """Writes data into CoralNPU memory."""
        axi_id = random.randint(0, 63)
        data = data.view(np.uint8)
        if masks is None:
            masks = np.copy(np.ones_like(data, dtype=bool))
        while len(data) > 0:
            transaction_size = self._determine_transaction_size(
                addr, len(data)
            )
            local_data = data[0:transaction_size]
            local_masks = masks[0:transaction_size]
            if await self._axi_valid_memory_addr(addr, len(local_data)):
                for i in range(len(local_data)):
                    self.memory[addr - self.memory_base_addr +
                                i] = local_data[i]
            else:
                await self._write_transaction(
                    addr, local_data, local_masks, delay_bready, axi_id, burst
                )
            addr += len(local_data)
            data = data[transaction_size:]
            masks = masks[transaction_size:]

    async def write_word(self, addr: int, data: int) -> None:
        axi_id = random.randint(0, 63)
        await self.write(addr, np.array([data], dtype=np.uint32), axi_id)

    async def _read_addr(
        self,
        addr: int,
        size: int,
        beats: int = 1,
        axi_id: int = 0,
        burst: AxiBurst = AxiBurst.INCR
    ):
        ardata = dict()
        ardata["addr"] = addr
        ardata["id"] = axi_id
        ardata["len"] = beats - 1
        ardata["size"] = size
        ardata["burst"] = burst
        ardata["prot"] = 0
        ardata["lock"] = 0
        ardata["cache"] = 0
        ardata["qos"] = 0
        ardata["region"] = 0
        await self.slave_arfifo.put(ardata)

    async def _read_data(self, expected_resp=AxiResp.OKAY, axi_id=0):
        rdata = await self.slave_rfifo.get()
        data = rdata["data"]
        last = rdata["last"]
        assert rdata["resp"] == expected_resp
        assert rdata["id"] == axi_id

        return last, np.flip(data)

    async def _read_transaction(
        self,
        addr: int,
        bytes_to_read: int,
        expected_resp: AxiResp = AxiResp.OKAY,
        axi_id: int = 0,
        burst: AxiBurst = AxiBurst.INCR
    ):
        # Compute number of beats
        start_addr = addr
        end_addr = addr + bytes_to_read - 1  # Last address written
        start_line = start_addr // 16
        end_line = end_addr // 16
        beats = (end_line - start_line) + 1
        await self._read_addr(start_line * 16, 4, beats, axi_id, burst)
        data = []
        bytes_remaining = bytes_to_read
        for beat in range(beats):
            base_addr = (addr // 16) * 16
            sub_addr = addr - base_addr
            (last, beat_data) = await self._read_data(expected_resp, axi_id)
            beat_data = beat_data[sub_addr:]
            if len(beat_data) > bytes_remaining:
                beat_data = beat_data[0:bytes_remaining]
            data.append(beat_data)
            bytes_remaining = bytes_remaining - len(beat_data)
            addr = addr + len(beat_data)
            if beat == (beats - 1):
                assert last
        return np.concatenate(data)

    async def read(self, addr, bytes_to_read, burst: AxiBurst = AxiBurst.INCR):
        """Reads data from CoralNPU Memory."""
        axi_id = random.randint(0, 63)
        data = []
        while bytes_to_read > 0:
            transaction_size = self._determine_transaction_size(
                addr, bytes_to_read
            )
            if await self._axi_valid_memory_addr(addr, transaction_size):
                rel_addr = addr - self.memory_base_addr
                data.append(self.memory[rel_addr:rel_addr + transaction_size])
            else:
                data.append(
                    await self._read_transaction(
                        addr, transaction_size, 0, axi_id, burst
                    )
                )
            bytes_to_read -= transaction_size
            addr += transaction_size
        if len(data) == 0:
            return data
        return np.concatenate(data)

    async def read_word(self, addr, expected_resp=AxiResp.OKAY):
        axi_id = random.randint(0, 63)
        data = []
        offset = addr % 16
        await self._read_addr(addr, 4, 1, axi_id)
        (last, beat_data) = await self._read_data(expected_resp, axi_id)
        assert (last == True)
        data.append(beat_data[offset:offset + 4])
        return np.concatenate(data)

    async def load_elf(self, f, backdoor: bool = True):
        """Loads an ELF into DUT memory and returns the entry point.

    Defaults to the fast `load_elf_backdoor` path. Pass `backdoor=False` to
    force the classic AXI bus-write path (`load_elf_axi`) for tests that
    specifically exercise frontdoor loading.
    """
        # Check environment variable override
        if os.environ.get("COCOTB_USE_FRONTDOOR") == "1":
            backdoor = False

        if backdoor:
            return await self.load_elf_backdoor(f)
        return await self.load_elf_axi(f)

    async def load_elf_axi(self, f):
        """Loads an ELF file into DUT memory via AXI bus writes (frontdoor),
    and returns the entry point address."""
        elf_file = ELFFile(f)
        entry_point = elf_file.header["e_entry"]
        for segment in elf_file.iter_segments(type="PT_LOAD"):
            header = segment.header
            data = np.frombuffer(segment.data(), dtype=np.uint8)
            if self._axi_memory_contains(header["p_paddr"]) and \
               self._axi_memory_contains(header["p_paddr"] + len(data) -1):
                memory_start = header["p_paddr"] - self.memory_base_addr
                memory_end = memory_start + len(data)
                self.memory[memory_start:memory_end] = data
                continue
            await self.write(header["p_paddr"], data)
        return entry_point

    async def load_elf_backdoor(self, f):
        """Loads an ELF file into DUT memory via backdoor, and returns the entry point address.

    Segments landing in the testbench-side AXI slave region (`self.memory`)
    are written directly to that numpy array — matching `load_elf_axi`'s
    handling. The DPI `sram_backdoor_load_c` only reaches Chisel-emitted
    SRAMs inside the DUT, not the Python AxiSlave model.
    """
        elf_file = ELFFile(f)
        entry_point = elf_file.header["e_entry"]
        for segment in elf_file.iter_segments(type="PT_LOAD"):
            header = segment.header
            data = np.frombuffer(segment.data(), dtype=np.uint8)
            if len(data) == 0:
                continue
            if self._axi_memory_contains(header["p_paddr"]) and \
               self._axi_memory_contains(header["p_paddr"] + len(data) - 1):
                memory_start = header["p_paddr"] - self.memory_base_addr
                memory_end = memory_start + len(data)
                self.memory[memory_start:memory_end] = data
                continue
            self.dut._log.info(
                f"Backdoor loading {len(data)} bytes to 0x{header['p_paddr']:08x}"
            )
            backdoor_load(header["p_paddr"], data)
        return entry_point

    def _axi_memory_contains(self, x):
        """Checks if an address is contained in the AXI memory region"""
        return (x >= self.memory_base_addr) and \
            (x < (self.memory_base_addr + len(self.memory)))

    def lookup_symbol(self, f, symbol_name):
        elf_file = ELFFile(f)
        symtab_section = next(elf_file.iter_sections(type='SHT_SYMTAB'))
        i1 = symtab_section.get_symbol_by_name(symbol_name)
        if i1:
            return i1[0].entry['st_value']
        return None

    def write_memory(self, wdata):
        """Write `wdata` to memory."""
        addr = int(wdata["addr"])
        data = wdata["data"]
        strb = wdata["strb"]
        if addr < self.memory_base_addr or addr >= (self.memory_base_addr +
                                                    len(self.memory)):
            return False
        line_start = (addr - self.memory_base_addr) & 0xFFFFFFF0
        flat_data = list(itertools.chain(*data))
        flat_strb = list(itertools.chain(*strb))
        for i in range(0, len(flat_data)):
            if flat_strb[i] == 1:
                self.memory[line_start + i] = flat_data[i]
        return True

    def read_memory(self, raddr, beat_idx: int = 0):
        start_addr = int(raddr["addr"])
        size = int(raddr["size"])
        burst_len = int(raddr.get("len", 0))
        burst = int(raddr.get("burst", AxiBurst.INCR))
        span = _compute_read_beat_span(
            start_addr,
            size,
            burst_len,
            burst,
            beat_idx,
        )
        if span is None:
            return None
        beat_addr, transfer_bytes = span
        mem_end = self.memory_base_addr + len(self.memory)
        if (beat_addr < self.memory_base_addr
                or (beat_addr + transfer_bytes) > mem_end):
            return None
        offset = beat_addr - self.memory_base_addr
        data = self.memory[offset:offset + transfer_bytes]
        padded_data = pad_to_multiple(data, 16)
        line_shift = beat_addr % 16
        return np.roll(padded_data.view(np.uint8), line_shift)

    async def execute_from(self, start_pc):
        # Program starting address
        coralnpu_pc_csr_addr = self.csr_base_addr + 4
        await self.write_word(coralnpu_pc_csr_addr, start_pc)
        # Release clock gate
        coralnpu_reset_csr_addr = self.csr_base_addr
        await self.write_word(coralnpu_reset_csr_addr, 1)
        # Release reset
        await self.write_word(coralnpu_reset_csr_addr, 0)

    def _get_timeout_cycles(self, default_timeout_cycles: int) -> int:
        if "COCOTB_TIMEOUT_CYCLES" in os.environ:
            try:
                return int(os.environ["COCOTB_TIMEOUT_CYCLES"])
            except ValueError:
                pass
        return default_timeout_cycles

    async def wait_for_wfi(self):
        if self.dut.io_wfi.value != 1:
            await RisingEdge(self.dut.io_wfi)

    async def raise_irq(self, cycles=1):
        self.dut.io_irq.value = 1
        await ClockCycles(self.dut.io_aclk, cycles)
        self.dut.io_irq.value = 0

    async def _wait_for_signal_high(
        self, signal, name: str, timeout_cycles: int
    ) -> int:
        timeout_cycles = self._get_timeout_cycles(timeout_cycles)
        assert timeout_cycles > 0, (
            f"Simulation timed out waiting for {name} after 0 cycles"
        )
        if signal.value == 1:
            return 0
        period_steps = get_sim_steps(self.clock_ns, "ns")
        start_steps = get_sim_time(unit="step")
        deadline_steps = start_steps + timeout_cycles * period_steps
        while signal.value != 1:
            remaining = deadline_steps - get_sim_time(unit="step")
            if remaining <= 0:
                break
            await First(RisingEdge(signal), Timer(remaining, unit="step"))
        elapsed_steps = get_sim_time(unit="step") - start_steps
        cycle_count = ((elapsed_steps + period_steps - 1) //
                       period_steps if period_steps > 0 else 0)
        assert signal.value == 1, (
            f"Simulation timed out waiting for {name} after {cycle_count} cycles"
        )
        return cycle_count

    async def wait_for_halted(self, timeout_cycles=1000):
        return await self._wait_for_signal_high(
            self.dut.io_halted, "halted", timeout_cycles
        )

    async def wait_for_halted_semihost(self, elf, timeout_cycles=1000000):
        timeout_cycles = self._get_timeout_cycles(timeout_cycles)
        tohost = self.lookup_symbol(elf, "tohost")
        assert tohost != None
        initial_rv = await self.read_word(tohost)
        while True:
            await RisingEdge(self.dut.io_aclk)
            rv = await self.read_word(tohost)
            if not (rv == initial_rv).all():
                assert np.sum(rv) == 1
                break
            timeout_cycles = timeout_cycles - 1
            assert timeout_cycles > 0, "Simulation timed out waiting for semihosting tohost"

    async def wait_for_fault(self, timeout_cycles=1000):
        return await self._wait_for_signal_high(
            self.dut.io_fault, "fault", timeout_cycles
        )
