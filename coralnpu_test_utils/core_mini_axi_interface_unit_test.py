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

from coralnpu_test_utils.core_mini_axi_interface import (
    _AxiHazardTracker,
    _AxiInFlightTracker,
    _HalfDuplexBusScheduler,
    _compute_beat_cycles,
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


if __name__ == "__main__":
    unittest.main()
