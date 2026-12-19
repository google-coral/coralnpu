#!/usr/bin/env python3
# Copyright 2026 Google LLC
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
"""Unit tests for CoreMiniAxiInterface bus timing, limits, and hazard checks."""

from collections import deque
import unittest
from unittest import mock

import numpy as np

import coralnpu_test_utils.core_mini_axi_interface as cmai
from coralnpu_test_utils.core_mini_axi_interface import (
    AxiBurst,
    AxiResp,
    CoreMiniAxiInterface,
    _AxiHazardTracker,
    _AxiInFlightTracker,
    _HalfDuplexBusScheduler,
    _compute_beat_cycles,
    _compute_elapsed_cycles,
    _validate_axi_bus_config,
)


def _make_ar(axi_id, addr, accept_cycle, size=4, burst_len=0):
    return {
        "id": axi_id,
        "addr": addr,
        "size": size,
        "len": burst_len,
        "burst": 1,
        "accept_cycle": accept_cycle,
    }


def _make_aw(axi_id, addr, accept_cycle, size=4, burst_len=0):
    return {
        "id": axi_id,
        "addr": addr,
        "size": size,
        "len": burst_len,
        "accept_cycle": accept_cycle,
    }


def _make_w(accept_cycle, strb_mask=0xFFFF, last=1):
    return {
        "data": bytes(16),
        "strb": strb_mask,
        "last": last,
        "accept_cycle": accept_cycle,
    }


class AxiBusConfigTest(unittest.TestCase):
    """Tests AXI bus parameter defaults and validation."""

    def test_defaults(self):
        self.assertEqual(_validate_axi_bus_config(), (0, 0, None, None))
        self.assertEqual(
            _validate_axi_bus_config(
                read_delay_cycles=None, write_delay_cycles=None
            ),
            (0, 0, None, None),
        )

    def test_explicit_kwargs(self):
        cfg = _validate_axi_bus_config(
            read_delay_cycles=10,
            write_delay_cycles=20,
            max_tx=32,
            ext_bus_width_bits=256,
        )
        self.assertEqual(cfg, (10, 20, 32, 256))

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(read_delay_cycles=-1)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(write_delay_cycles=-1)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(read_delay_cycles=True)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(write_delay_cycles="10")
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(max_tx=0)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(max_tx=-2)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(max_tx=True)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(ext_bus_width_bits=0)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(ext_bus_width_bits=12)
        with self.assertRaises(ValueError):
            _validate_axi_bus_config(ext_bus_width_bits=False)


class BeatCyclesTest(unittest.TestCase):
    """Tests width-aware beat cycle calculations."""

    def test_width_scaling(self):
        for size in range(5):
            self.assertEqual(_compute_beat_cycles(size, None), 1)
            self.assertEqual(_compute_beat_cycles(size, 128), 1)
            self.assertEqual(_compute_beat_cycles(size, 256), 1)

        # 64-bit external bus (8 B/cycle)
        self.assertEqual(_compute_beat_cycles(4, 64), 2)
        self.assertEqual(_compute_beat_cycles(3, 64), 1)
        self.assertEqual(_compute_beat_cycles(2, 64), 1)

        # 32-bit external bus (4 B/cycle)
        self.assertEqual(_compute_beat_cycles(4, 32), 4)
        self.assertEqual(_compute_beat_cycles(3, 32), 2)
        self.assertEqual(_compute_beat_cycles(2, 32), 1)
        self.assertEqual(_compute_beat_cycles(1, 32), 1)
        self.assertEqual(_compute_beat_cycles(0, 32), 1)

        # 16-bit and 8-bit external buses
        self.assertEqual(_compute_beat_cycles(4, 16), 8)
        self.assertEqual(_compute_beat_cycles(2, 16), 2)
        self.assertEqual(_compute_beat_cycles(1, 16), 1)
        self.assertEqual(_compute_beat_cycles(4, 8), 16)
        self.assertEqual(_compute_beat_cycles(0, 8), 1)


class ElapsedCyclesTest(unittest.TestCase):
    """Tests simulation-step to cycle-count conversion across idle parking."""

    def test_exact_and_rounded_periods(self):
        self.assertEqual(_compute_elapsed_cycles(1250, 1250), 1)
        self.assertEqual(_compute_elapsed_cycles(1250 * 5001, 1250), 5001)
        # Rounds to nearest integer cycle for non-exact step deltas.
        self.assertEqual(_compute_elapsed_cycles(2501, 1250), 2)
        self.assertEqual(_compute_elapsed_cycles(2499, 1250), 2)
        # Clamps non-positive deltas or zero periods to at least 1 cycle.
        self.assertEqual(_compute_elapsed_cycles(0, 1250), 1)
        self.assertEqual(_compute_elapsed_cycles(5000, 0), 1)


class InFlightTrackerTest(unittest.TestCase):
    """Tests max_tx credit accounting and READY backpressure."""

    def test_max_tx_one_initial_and_wait_for_valid(self):
        tracker = _AxiInFlightTracker(max_tx=1)
        # Cycle 0 must not pre-assert both ARREADY and AW/WREADY.
        self.assertFalse(tracker.ar_ready)
        self.assertFalse(tracker.aw_ready)
        self.assertFalse(tracker.w_ready)

        # Idle stays parked low (symmetric wait-for-valid).
        self.assertEqual(
            tracker.update_ready(False, False, False), (False, False, False)
        )

        # Single read request gets granted immediately.
        self.assertEqual(
            tracker.update_ready(True, False, False), (True, False, False)
        )
        tracker.on_ar_accept()
        self.assertEqual(tracker.inflight_tx, 1)
        self.assertEqual(
            tracker.update_ready(True, True, True), (False, False, False)
        )

        # Release slot and verify round-robin fairness on simultaneous R + W.
        tracker.on_r_complete(1)
        self.assertEqual(tracker.inflight_tx, 0)
        self.assertEqual(
            tracker.update_ready(True, True, True), (True, False, False)
        )
        tracker.on_ar_accept()
        tracker.on_r_complete(1)
        self.assertEqual(
            tracker.update_ready(True, True, True), (False, True, True)
        )

    def test_split_aw_w_and_multibeat_burst_no_deadlock(self):
        tracker = _AxiInFlightTracker(max_tx=1)
        # Accept AW only; W must remain ready to finish the partial write.
        self.assertEqual(
            tracker.update_ready(False, True, False), (False, True, True)
        )
        tracker.on_aw_accept()
        self.assertEqual(tracker.inflight_tx, 1)
        self.assertEqual(
            tracker.update_ready(True, True, True), (False, False, True)
        )

        # First beat of a 2-beat W burst keeps WREADY high until WLAST.
        tracker.on_w_accept(w_last=0)
        self.assertTrue(tracker.w_burst_active)
        self.assertEqual(
            tracker.update_ready(True, True, True), (False, False, True)
        )
        tracker.on_w_accept(w_last=1)
        self.assertFalse(tracker.w_burst_active)
        self.assertEqual(
            tracker.update_ready(True, True, True), (False, False, False)
        )

        tracker.on_b_complete(1)
        self.assertEqual(tracker.inflight_tx, 0)

    def test_reset_restores_state(self):
        tracker = _AxiInFlightTracker(max_tx=2)
        self.assertTrue(tracker.ar_ready)
        tracker.on_ar_accept()
        tracker.on_aw_accept()
        tracker.update_ready(True, True, True)
        self.assertFalse(tracker.ar_ready)

        tracker.reset()
        self.assertEqual(tracker.inflight_tx, 0)
        self.assertTrue(tracker.ar_ready)
        self.assertTrue(tracker.aw_ready)
        self.assertTrue(tracker.w_ready)


class HazardTrackerTest(unittest.TestCase):
    """Tests byte-level overlapping transaction hazard checking."""

    def test_allows_rr_and_disjoint_same_row(self):
        tracker = _AxiHazardTracker(enabled=True)
        # Parallel reads to the same address are legal.
        tracker.on_ar_accept(axi_id=0, addr=0x20000000, size=2, burst_len=0)
        tracker.on_ar_accept(axi_id=1, addr=0x20000000, size=2, burst_len=0)
        # Disjoint write to bytes 4..7 on the same 16 B row is legal.
        tracker.on_aw_accept(axi_id=2, addr=0x20000004)
        tracker.on_w_accept(strb_mask=0x00F0, w_last=1)
        # Second disjoint write to bytes 8..11 on the same row is legal.
        tracker.on_aw_accept(axi_id=3, addr=0x20000008)
        tracker.on_w_accept(strb_mask=0x0F00, w_last=1)
        # Zero-strobe write overlapping an active read does not write any byte.
        tracker.on_aw_accept(axi_id=4, addr=0x20000000)
        tracker.on_w_accept(strb_mask=0x0000, w_last=1)

    def test_catches_rw_wr_ww_hazards(self):
        # RAW/WAR: write active, then overlapping read arrives.
        tracker = _AxiHazardTracker(enabled=True)
        tracker.on_aw_accept(axi_id=0, addr=0x20000004)
        tracker.on_w_accept(strb_mask=0x00F0, w_last=1)
        with self.assertRaises(AssertionError):
            tracker.on_ar_accept(
                axi_id=1, addr=0x20000000, size=4, burst_len=0
            )

        # WAR/RAW: read active, then overlapping write arrives (W before AW).
        tracker.reset()
        tracker.on_ar_accept(axi_id=0, addr=0x20000004, size=2, burst_len=0)
        tracker.on_w_accept(strb_mask=0x0080, w_last=1)
        with self.assertRaises(AssertionError):
            tracker.on_aw_accept(axi_id=1, addr=0x20000000)

        # WAW: two overlapping writes in flight simultaneously.
        tracker.reset()
        tracker.on_aw_accept(axi_id=0, addr=0x20000000)
        tracker.on_w_accept(strb_mask=0x000F, w_last=1)
        tracker.on_aw_accept(axi_id=1, addr=0x20000000)
        with self.assertRaises(AssertionError):
            tracker.on_w_accept(strb_mask=0x0001, w_last=1)

    def test_allows_sequential_reuse_after_completion(self):
        tracker = _AxiHazardTracker(enabled=True)
        tracker.on_aw_accept(axi_id=0, addr=0x20000000)
        tracker.on_w_accept(strb_mask=0xFFFF, w_last=1)
        tracker.on_b_complete(1)
        # Same address read after B completes must succeed.
        tracker.on_ar_accept(axi_id=1, addr=0x20000000, size=4, burst_len=0)
        tracker.on_r_complete(1)
        # Same address write after R completes must succeed.
        tracker.on_aw_accept(axi_id=2, addr=0x20000000)
        tracker.on_w_accept(strb_mask=0xFFFF, w_last=1)


class HalfDuplexBusSchedulerTest(unittest.TestCase):
    """Tests pipelined delays, narrow bus serialization, and half-duplex sharing."""

    def test_full_width_default_matches_128bit(self):
        for width in (None, 128):
            sched = _HalfDuplexBusScheduler(
                read_delay_cycles=0,
                write_delay_cycles=0,
                ext_bus_width_bits=width,
            )
            r_cycles = []
            for cyc in range(3):
                sched.enqueue_read(_make_ar(cyc, 0x20000000 + cyc * 16, cyc))
                reads, writes = sched.step(cyc)
                self.assertEqual(writes, [])
                self.assertEqual(len(reads), 1)
                r_cycles.append(cyc)
            self.assertEqual(r_cycles, [0, 1, 2])
            self.assertFalse(sched.has_pending)

    def test_pipelined_read_and_write_delays(self):
        sched = _HalfDuplexBusScheduler(
            read_delay_cycles=20, write_delay_cycles=15
        )
        for i in range(4):
            sched.enqueue_read(
                _make_ar(i, 0x20000000 + i * 16, accept_cycle=i)
            )
        r_done = []
        for cyc in range(30):
            reads, _ = sched.step(cyc)
            for ardata, _ in reads:
                r_done.append((ardata["id"], cyc))
        self.assertEqual(r_done, [(0, 20), (1, 21), (2, 22), (3, 23)])

        sched.reset()
        # Split AW/W on write 0 (AW at 2, W at 5 -> req_cycle = 5)
        sched.enqueue_aw(_make_aw(0, 0x20000000, accept_cycle=2))
        sched.enqueue_w(_make_w(accept_cycle=5))
        sched.enqueue_aw(_make_aw(1, 0x20000010, accept_cycle=6))
        sched.enqueue_w(_make_w(accept_cycle=6))
        w_done = []
        for cyc in range(30):
            _, writes = sched.step(cyc)
            for wtx in writes:
                w_done.append((wtx["awdata"]["id"], cyc))
        self.assertEqual(w_done, [(0, 20), (1, 21)])

    def test_narrow_32bit_serialization_and_scalar_size(self):
        sched = _HalfDuplexBusScheduler(
            read_delay_cycles=20,
            write_delay_cycles=10,
            ext_bus_width_bits=32,
        )
        # 3 streaming 16 B reads at cycles 0, 1, 2 -> done at 23, 27, 31.
        for i in range(3):
            sched.enqueue_read(
                _make_ar(i, 0x20000000 + i * 16, accept_cycle=i, size=4)
            )
        # 1 scalar 4 B read at cycle 3 -> ready at 23, starts at 32, C=1 -> done at 32.
        sched.enqueue_read(_make_ar(3, 0x20000100, accept_cycle=3, size=2))

        r_done = []
        for cyc in range(40):
            reads, _ = sched.step(cyc)
            for ardata, _ in reads:
                r_done.append((ardata["id"], cyc))
        self.assertEqual(r_done, [(0, 23), (1, 27), (2, 31), (3, 32)])

        # Streaming 16 B writes: write_delay_cycles must not block narrow bus.
        sched.reset()
        for i in range(3):
            sched.enqueue_aw(
                _make_aw(i, 0x20000000 + i * 16, accept_cycle=i, size=4)
            )
            sched.enqueue_w(_make_w(accept_cycle=i))
        w_done = []
        for cyc in range(30):
            _, writes = sched.step(cyc)
            for wtx in writes:
                w_done.append((wtx["awdata"]["id"], cyc))
        # Narrow bus transfers [0..3], [4..7], [8..11] -> B at +10 = 13, 17, 21.
        self.assertEqual(w_done, [(0, 13), (1, 17), (2, 21)])

    def test_half_duplex_shared_rw_contention(self):
        sched = _HalfDuplexBusScheduler(
            read_delay_cycles=20,
            write_delay_cycles=10,
            ext_bus_width_bits=32,
        )
        # R0 arrives at 0 (wants bus at 20). W0 arrives at 0 (wants bus at 0).
        # W0 uses idle bus [0..3] (B at 13); R0 is unaffected and starts at 20.
        sched.enqueue_read(_make_ar(0, 0x20000000, accept_cycle=0, size=4))
        sched.enqueue_aw(_make_aw(10, 0x20000100, accept_cycle=0, size=4))
        sched.enqueue_w(_make_w(accept_cycle=0))
        # W1 arrives at 20 (collides with R0 at cycle 20 -> R0 [20..23], W1 [24..27]).
        sched.enqueue_aw(_make_aw(11, 0x20000110, accept_cycle=20, size=4))
        sched.enqueue_w(_make_w(accept_cycle=20))

        events = []
        for cyc in range(45):
            reads, writes = sched.step(cyc)
            for ardata, _ in reads:
                events.append(("R", ardata["id"], cyc))
            for wtx in writes:
                events.append(("W", wtx["awdata"]["id"], cyc))
        self.assertEqual(
            events,
            [
                ("W", 10, 13),  # bus [0..3] + 10
                ("R", 0, 23),  # bus [20..23] (rr prefers read first)
                ("W", 11, 37),  # bus [24..27] + 10
            ],
        )

    def test_integrated_cycle_simulation_respects_max_tx(self):
        """Runs tracker + hazard checker + narrow scheduler end-to-end."""
        for max_tx in (1, 2):
            inflight = _AxiInFlightTracker(max_tx=max_tx)
            hazards = _AxiHazardTracker(enabled=True)
            sched = _HalfDuplexBusScheduler(
                read_delay_cycles=6,
                write_delay_cycles=4,
                ext_bus_width_bits=32,
            )
            pending_ar = deque([(i, 0x20000000 + i * 16) for i in range(4)])
            pending_wr = deque([(10 + i, 0x20001000 + i * 16)
                                for i in range(4)])
            # Models the 2-cycle baseline master_ragent/master_bagent pipeline.
            r_retire_at = deque()
            b_retire_at = deque()
            completed_r = 0
            completed_w = 0

            for cyc in range(300):
                # Top of RisingEdge: retire completed R/B handshakes.
                r_done = 0
                while r_retire_at and r_retire_at[0] <= cyc:
                    r_retire_at.popleft()
                    r_done += 1
                if r_done:
                    inflight.on_r_complete(r_done)
                    hazards.on_r_complete(r_done)
                    completed_r += r_done

                b_done = 0
                while b_retire_at and b_retire_at[0] <= cyc:
                    b_retire_at.popleft()
                    b_done += 1
                if b_done:
                    inflight.on_b_complete(b_done)
                    hazards.on_b_complete(b_done)
                    completed_w += b_done

                # Accept ready channels on RisingEdge.
                if pending_ar and inflight.ar_ready:
                    rid, raddr = pending_ar.popleft()
                    hazards.on_ar_accept(rid, raddr, size=4, burst_len=0)
                    inflight.on_ar_accept()
                    sched.enqueue_read(_make_ar(rid, raddr, cyc, size=4))

                if pending_wr and inflight.aw_ready and inflight.w_ready:
                    wid, waddr = pending_wr.popleft()
                    inflight.on_aw_accept()
                    inflight.on_w_accept(w_last=1)
                    hazards.on_aw_accept(wid, waddr)
                    hazards.on_w_accept(0xFFFF, w_last=1)
                    sched.enqueue_aw(_make_aw(wid, waddr, cyc, size=4))
                    sched.enqueue_w(_make_w(cyc, strb_mask=0xFFFF, last=1))

                self.assertLessEqual(
                    inflight.inflight_tx,
                    max_tx,
                    f"max_tx={max_tx} exceeded at cycle {cyc}",
                )

                reads, writes = sched.step(cyc)
                for _ in reads:
                    r_retire_at.append(cyc + 2)
                for _ in writes:
                    b_retire_at.append(cyc + 2)

                # FallingEdge: update READY for next RisingEdge.
                inflight.update_ready(
                    ar_valid=bool(pending_ar),
                    aw_valid=bool(pending_wr),
                    w_valid=bool(pending_wr),
                )

                if completed_r == 4 and completed_w == 4:
                    break

            self.assertEqual(completed_r, 4)
            self.assertEqual(completed_w, 4)
            self.assertEqual(inflight.inflight_tx, 0)
            self.assertFalse(sched.has_pending)


class _AwaitableTrigger:
    """Minimal awaitable that yields itself back to a manual coroutine driver."""

    def __init__(self, kind, payload):
        self.kind = kind
        self.payload = payload

    def __await__(self):
        return (yield self)


class _MockUnsignedValue(int):

    def to_unsigned(self):
        return int(self)


class _MockSignal:

    def __init__(self, name, value=0):
        self.name = name
        self.value = _MockUnsignedValue(value)


class _MockQueue:

    def __init__(self):
        self.items = deque()

    def empty(self):
        return not self.items

    def put_nowait(self, item):
        self.items.append(item)

    async def put(self, item):
        self.items.append(item)


class _MockDut:

    def __init__(self):
        self.io_aclk = _MockSignal("io_aclk", 0)
        self.io_halted = _MockSignal("io_halted", 0)
        self.io_fault = _MockSignal("io_fault", 0)
        self.io_axi_slave_write_resp_ready = _MockSignal("slave_b_ready", 0)
        self.io_axi_slave_read_data_ready = _MockSignal("slave_r_ready", 0)
        self.io_axi_slave_write_resp_valid = _MockSignal("slave_b_valid", 0)
        self.io_axi_slave_read_data_valid = _MockSignal("slave_r_valid", 0)
        self.io_axi_master_read_addr_ready = _MockSignal("master_ar_ready", 0)
        self.io_axi_master_write_addr_ready = _MockSignal("master_aw_ready", 0)
        self.io_axi_master_write_data_ready = _MockSignal("master_w_ready", 0)
        self.io_axi_master_read_addr_valid = _MockSignal("master_ar_valid", 0)
        self.io_axi_master_write_addr_valid = _MockSignal("master_aw_valid", 0)
        self.io_axi_master_write_data_valid = _MockSignal("master_w_valid", 0)
        self.io_axi_master_read_addr_bits_id = _MockSignal("ar_id", 3)
        self.io_axi_master_read_addr_bits_addr = _MockSignal(
            "ar_addr", 0x20000000
        )
        self.io_axi_master_read_addr_bits_size = _MockSignal("ar_size", 4)
        self.io_axi_master_read_addr_bits_len = _MockSignal("ar_len", 0)
        self.io_axi_master_read_addr_bits_burst = _MockSignal("ar_burst", 1)


def _make_stub_interface(max_tx=None, read_delay_cycles=0):
    iface = CoreMiniAxiInterface.__new__(CoreMiniAxiInterface)
    iface.dut = _MockDut()
    iface.clock_ns = 1.25
    iface.read_delay_cycles = read_delay_cycles
    iface.write_delay_cycles = 0
    iface.max_tx = max_tx
    iface.ext_bus_width_bits = None
    iface.check_hazards = True
    iface._inflight = _AxiInFlightTracker(max_tx)
    iface._hazard_tracker = _AxiHazardTracker(enabled=True)
    iface._bus_scheduler = _HalfDuplexBusScheduler(
        read_delay_cycles=read_delay_cycles
    )
    iface.master_rfifo = _MockQueue()
    iface.master_bfifo = _MockQueue()
    iface.slave_rfifo = _MockQueue()
    iface.slave_bfifo = _MockQueue()
    iface.emitted = []
    iface._emit_read_beat = (
        lambda ardata, beat_idx: iface.emitted.append((ardata, beat_idx))
    )
    iface._commit_write_tx = lambda write_tx: None
    iface._reset_inflight_state()
    return iface


class MonitorIdleParkingAndWaitTest(unittest.TestCase):
    """Tests _monitor_agent idle parking and event-driven signal waits."""

    def _patch_cocotb(self, sim_time_box, period_steps=1250):
        return mock.patch.multiple(
            cmai,
            RisingEdge=lambda sig: _AwaitableTrigger("rise", sig),
            FallingEdge=lambda sig: _AwaitableTrigger("fall", sig),
            First=lambda *trigs: _AwaitableTrigger("first", trigs),
            Timer=lambda t, unit="step": _AwaitableTrigger("timer", t),
            get_sim_steps=lambda val, unit: period_steps,
            get_sim_time=lambda unit="step": sim_time_box[0],
        )

    def test_monitor_parks_and_advances_cycle_count_without_max_tx(self):
        iface = _make_stub_interface(max_tx=None, read_delay_cycles=0)
        sim_time = [0]
        period = 1250
        with self._patch_cocotb(sim_time, period):
            coro = iface._monitor_agent()
            trig = coro.send(None)
            # Step 32 idle rising edges (cycles 0..31); should then park.
            for cyc in range(32):
                self.assertEqual(trig.kind, "rise")
                self.assertIs(trig.payload, iface.dut.io_aclk)
                sim_time[0] = cyc * period
                iface.dut.io_aclk.value = _MockUnsignedValue(1)
                trig = coro.send(None)

            self.assertEqual(trig.kind, "first")
            # Stay parked across 500 idle cycles; ARVALID rises at cycle 531.
            sim_time[0] = (31 + 500) * period
            iface.dut.io_aclk.value = _MockUnsignedValue(1)
            iface.dut.io_axi_master_read_addr_valid.value = (
                _MockUnsignedValue(1)
            )
            trig = coro.send(None)
            self.assertEqual(trig.kind, "rise")
            self.assertIs(trig.payload, iface.dut.io_aclk)

            # Accept beat on the next RisingEdge (cycle 532).
            sim_time[0] = (31 + 501) * period
            trig = coro.send(None)
            self.assertEqual(len(iface.emitted), 1)
            ardata, beat_idx = iface.emitted[0]
            self.assertEqual(ardata["accept_cycle"], 532)
            self.assertEqual(beat_idx, 0)
            self.assertEqual(iface._inflight.inflight_tx, 1)
            coro.close()

    def test_monitor_parks_and_grants_ready_with_max_tx_one(self):
        iface = _make_stub_interface(max_tx=1, read_delay_cycles=0)
        sim_time = [0]
        period = 1250
        with self._patch_cocotb(sim_time, period):
            coro = iface._monitor_agent()
            trig = coro.send(None)
            # Step 32 idle cycles (each has RisingEdge + FallingEdge).
            for cyc in range(32):
                self.assertEqual(trig.kind, "rise")
                sim_time[0] = cyc * period
                iface.dut.io_aclk.value = _MockUnsignedValue(1)
                trig = coro.send(None)
                self.assertEqual(trig.kind, "fall")
                sim_time[0] = cyc * period + period // 2
                iface.dut.io_aclk.value = _MockUnsignedValue(0)
                trig = coro.send(None)

            self.assertEqual(trig.kind, "first")
            self.assertEqual(
                int(iface.dut.io_axi_master_read_addr_ready.value), 0
            )

            # ARVALID rises post-eval on cycle 531 while io_aclk == 1.
            sim_time[0] = (31 + 500) * period
            iface.dut.io_aclk.value = _MockUnsignedValue(1)
            iface.dut.io_axi_master_read_addr_valid.value = (
                _MockUnsignedValue(1)
            )
            trig = coro.send(None)
            # Must await FallingEdge to assert ARREADY before next RisingEdge.
            self.assertEqual(trig.kind, "fall")
            sim_time[0] = (31 + 500) * period + period // 2
            iface.dut.io_aclk.value = _MockUnsignedValue(0)
            trig = coro.send(None)
            self.assertEqual(
                int(iface.dut.io_axi_master_read_addr_ready.value), 1
            )
            self.assertEqual(trig.kind, "rise")

            # Accept beat on cycle 532.
            sim_time[0] = (31 + 501) * period
            iface.dut.io_aclk.value = _MockUnsignedValue(1)
            trig = coro.send(None)
            self.assertEqual(len(iface.emitted), 1)
            self.assertEqual(iface.emitted[0][0]["accept_cycle"], 532)
            self.assertEqual(iface._inflight.inflight_tx, 1)
            coro.close()

    def test_monitor_does_not_park_if_valid_rises_at_park_boundary(self):
        iface = _make_stub_interface(max_tx=1, read_delay_cycles=0)
        sim_time = [0]
        period = 1250
        with self._patch_cocotb(sim_time, period):
            coro = iface._monitor_agent()
            trig = coro.send(None)
            for cyc in range(32):
                self.assertEqual(trig.kind, "rise")
                sim_time[0] = cyc * period
                iface.dut.io_aclk.value = _MockUnsignedValue(1)
                trig = coro.send(None)
                self.assertEqual(trig.kind, "fall")
                sim_time[0] = cyc * period + period // 2
                iface.dut.io_aclk.value = _MockUnsignedValue(0)
                if cyc == 31:
                    # ARVALID rises on cycle 31 right as idle_cycles hits 32.
                    iface.dut.io_axi_master_read_addr_valid.value = (
                        _MockUnsignedValue(1)
                    )
                trig = coro.send(None)

            # Must skip First() park and go straight to RisingEdge on cycle 32.
            self.assertEqual(trig.kind, "rise")
            self.assertEqual(
                int(iface.dut.io_axi_master_read_addr_ready.value), 1
            )
            sim_time[0] = 32 * period
            iface.dut.io_aclk.value = _MockUnsignedValue(1)
            trig = coro.send(None)
            self.assertEqual(len(iface.emitted), 1)
            self.assertEqual(iface.emitted[0][0]["accept_cycle"], 32)
            coro.close()

    def test_wait_for_signal_high_events_and_timeout(self):
        iface = _make_stub_interface()
        sim_time = [1000]
        period = 1250
        with self._patch_cocotb(sim_time, period):
            # Already high returns 0 without yielding.
            iface.dut.io_halted.value = _MockUnsignedValue(1)
            coro = iface.wait_for_halted(timeout_cycles=10)
            with self.assertRaises(StopIteration) as ctx:
                coro.send(None)
            self.assertEqual(ctx.exception.value, 0)

            # Wakes on RisingEdge after 7 cycles.
            iface.dut.io_halted.value = _MockUnsignedValue(0)
            coro = iface.wait_for_halted(timeout_cycles=10)
            trig = coro.send(None)
            self.assertEqual(trig.kind, "first")
            sim_time[0] += 7 * period
            iface.dut.io_halted.value = _MockUnsignedValue(1)
            with self.assertRaises(StopIteration) as ctx:
                coro.send(None)
            self.assertEqual(ctx.exception.value, 7)

            # Times out cleanly after deadline expires.
            iface.dut.io_fault.value = _MockUnsignedValue(0)
            coro = iface.wait_for_fault(timeout_cycles=5)
            trig = coro.send(None)
            self.assertEqual(trig.kind, "first")
            sim_time[0] += 5 * period
            with self.assertRaises(AssertionError):
                coro.send(None)


class ReadBurstAddressingTest(unittest.TestCase):
    """Tests multi-beat AXI read burst addressing in read_memory / _emit_read_beat."""

    def _make_mem_iface(self, size_bytes=256):
        iface = _make_stub_interface()
        iface.memory_base_addr = 0x20000000
        iface.memory = np.arange(size_bytes, dtype=np.uint8)
        # Restore real _emit_read_beat instead of the stub recorder.
        del iface._emit_read_beat
        return iface

    def _collect_beats(self, iface, ardata):
        sched = _HalfDuplexBusScheduler(read_delay_cycles=0)
        sched.enqueue_read(ardata)
        for cyc in range(ardata["len"] + 2):
            reads, _ = sched.step(cyc)
            for req, beat_idx in reads:
                iface._emit_read_beat(req, beat_idx)
        return list(iface.master_rfifo.items)

    def test_incr_full_width_burst_reads_distinct_beats(self):
        iface = self._make_mem_iface(256)
        ardata = {
            "id": 2,
            "addr": 0x20000010,
            "size": 4,
            "len": 3,
            "burst": AxiBurst.INCR,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 4)
        self.assertEqual([b["last"] for b in beats], [0, 0, 0, 1])
        self.assertTrue(all(b["resp"] == AxiResp.OKAY for b in beats))
        self.assertTrue(all(b["id"] == 2 for b in beats))
        for beat_idx, beat in enumerate(beats):
            expected = bytes(range(16 * (beat_idx + 1), 16 * (beat_idx + 2)))
            self.assertEqual(
                beat["data"].to_bytes(byteorder="little"), expected
            )

    def test_incr_narrow_burst_places_lanes_across_bus(self):
        iface = self._make_mem_iface(64)
        ardata = {
            "id": 1,
            "addr": 0x20000000,
            "size": 2,
            "len": 3,
            "burst": AxiBurst.INCR,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 4)
        for beat_idx, beat in enumerate(beats):
            raw = beat["data"].to_bytes(byteorder="little")
            lane_start = 4 * beat_idx
            self.assertEqual(
                raw[lane_start:lane_start + 4],
                bytes(range(lane_start, lane_start + 4)),
            )

    def test_incr_unaligned_first_beat_stays_within_first_container(self):
        iface = self._make_mem_iface(64)
        ardata = {
            "id": 0,
            "addr": 0x20000004,
            "size": 3,
            "len": 1,
            "burst": AxiBurst.INCR,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 2)
        raw0 = beats[0]["data"].to_bytes(byteorder="little")
        raw1 = beats[1]["data"].to_bytes(byteorder="little")
        self.assertEqual(raw0[:4], bytes(4))
        self.assertEqual(raw0[4:8], bytes(range(4, 8)))
        self.assertEqual(raw0[8:], bytes(8))
        self.assertEqual(raw1[:8], bytes(8))
        self.assertEqual(raw1[8:16], bytes(range(8, 16)))

    def test_fixed_burst_repeats_start_beat(self):
        iface = self._make_mem_iface(64)
        ardata = {
            "id": 4,
            "addr": 0x20000010,
            "size": 4,
            "len": 2,
            "burst": AxiBurst.FIXED,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 3)
        self.assertEqual([b["last"] for b in beats], [0, 0, 1])
        expected = bytes(range(16, 32))
        for beat in beats:
            self.assertEqual(
                beat["data"].to_bytes(byteorder="little"), expected
            )

    def test_wrap_burst_wraps_within_burst_boundary(self):
        iface = self._make_mem_iface(128)
        ardata = {
            "id": 5,
            "addr": 0x20000020,
            "size": 4,
            "len": 3,
            "burst": AxiBurst.WRAP,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 4)
        expected_offsets = [0x20, 0x30, 0x00, 0x10]
        for beat, off in zip(beats, expected_offsets):
            self.assertEqual(
                beat["data"].to_bytes(byteorder="little"),
                bytes(range(off, off + 16)),
            )

    def test_out_of_bounds_subsequent_beat_returns_slverr(self):
        iface = self._make_mem_iface(32)
        ardata = {
            "id": 6,
            "addr": 0x20000010,
            "size": 4,
            "len": 1,
            "burst": AxiBurst.INCR,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 2)
        self.assertEqual(beats[0]["resp"], AxiResp.OKAY)
        self.assertEqual(
            beats[0]["data"].to_bytes(byteorder="little"),
            bytes(range(16, 32)),
        )
        self.assertEqual(beats[1]["resp"], AxiResp.SLVERR)
        self.assertEqual(beats[1]["data"], 0)
        self.assertEqual(beats[1]["last"], 1)

    def test_reserved_burst_type_returns_slverr(self):
        iface = self._make_mem_iface(64)
        ardata = {
            "id": 7,
            "addr": 0x20000000,
            "size": 4,
            "len": 0,
            "burst": 3,
            "accept_cycle": 0,
        }
        beats = self._collect_beats(iface, ardata)
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0]["resp"], AxiResp.SLVERR)
        self.assertEqual(beats[0]["data"], 0)


if __name__ == "__main__":
    unittest.main()
