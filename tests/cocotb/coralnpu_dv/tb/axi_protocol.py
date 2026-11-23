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
"""AXI4 handshake and burst checks for one port, one clock edge at a time."""

import collections
from dataclasses import dataclass

from tb.axi_beats import BURST_INCR

# Responses come first: on one clock edge, a B or R must not be matched to
# an AW, W or AR that completes on that same edge (AXI4 A3.3.1).
CHANNELS = ("b", "r", "aw", "w", "ar")
FOUR_KB = 4096
# Payload position of the data on the channels that carry it. Data may be X;
# every other payload field is control, which must not be X or Z.
DATA_FIELDS = {"w": 0, "r": 0}


@dataclass(frozen=True)
class ChannelSample:
    """One AXI channel's VALID, READY and payload at one clock edge"""
    valid: bool
    ready: bool
    payload: tuple = ()


class AxiProtocolChecker:
    """Checks the AXI4 rules on one port, one clock edge at a time.

    Pure Python and simulator-free: `AxiProtocolMonitor` calls `step` on
    every rising edge, and `tb_unit_test` calls it with hand-made samples.
    Checked rules:

    - VALID stays high, with a stable payload, until READY.
    - No X or Z on a control field during a handshake (data may be X).
    - INCR bursts on AW and AR don't cross a 4 KB boundary.
    - A write burst has AWLEN + 1 W beats, the last with WLAST. AW and W
      bursts pair up in order, since AXI4 has no WID.
    - Every B and R beat carries the ID of an outstanding write or read,
      and a read burst has ARLEN + 1 R beats, the last with RLAST.
    - A B comes only after its write's AW and WLAST, and an R only after
      its AR, never on the same clock edge.
    - At `finish`, every write has its B, every read its RLAST, and every
      AW a complete W burst (and the reverse).

    Not checked: WSTRB, WRAP and FIXED burst limits, AxSIZE against the bus
    width, and values during reset.

    Violations are collected, not raised; the caller decides when to fail.
    """

    def __init__(self, name: str):
        self.name = name
        self.cycle = 0
        self.handshakes = 0
        self.violations: list[str] = []
        self._stalled: dict[str, tuple] = {}
        self._aw_lens = collections.deque()
        self._w_counts = collections.deque()
        self._w_beats = 0
        self._awaiting_b = collections.defaultdict(int)
        self._ar_lens = collections.defaultdict(collections.deque)
        self._r_beats = collections.defaultdict(int)

    def step(self, samples: dict[str, ChannelSample]):
        """Checks one clock edge"""
        for channel in CHANNELS:
            self._check_stable(channel, samples[channel])
        for channel in CHANNELS:
            sample = samples[channel]
            if sample.valid and sample.ready:
                self.handshakes += 1
                if self._unknown_control(channel, sample.payload):
                    continue
                getattr(self, f"_on_{channel}")(sample.payload)
        self.cycle += 1

    def finish(self):
        """Adds violations for transfers that never completed.

        Call once, after the last `step`.
        """
        writes = sum(self._awaiting_b.values())
        if writes:
            self._violation("b", f"{writes} write(s) never got a B response")
        reads = sum(len(q) for q in self._ar_lens.values())
        if reads:
            self._violation("r", f"{reads} read(s) never got their last beat")
        if self._w_beats or self._aw_lens or self._w_counts:
            self._violation("w", "write address and data don't pair up")

    def _violation(self, channel: str, what: str):
        self.violations.append(f"cycle {self.cycle}: {channel}: {what}")

    def _unknown_control(self, channel: str, payload: tuple) -> bool:
        data = DATA_FIELDS.get(channel)
        if any(isinstance(value, str)
               for i, value in enumerate(payload)
               if i != data):
            self._violation(channel, "X or Z on a control field")
            return True
        return False

    def _check_stable(self, channel: str, sample: ChannelSample):
        held = self._stalled.pop(channel, None)
        if held is not None:
            if not sample.valid:
                self._violation(channel, "VALID dropped before READY")
            elif sample.payload != held:
                self._violation(channel, "payload changed while waiting")
        if sample.valid and not sample.ready:
            self._stalled[channel] = sample.payload

    def _check_4kb(self, channel, addr, length, size, burst):
        if burst != BURST_INCR:
            return
        nbytes = 1 << size
        last = (addr // nbytes) * nbytes + (length + 1) * nbytes - 1
        if addr // FOUR_KB != last // FOUR_KB:
            self._violation(
                channel, f"INCR burst {addr:#x}..{last:#x} crosses 4 KB"
            )

    def _on_aw(self, payload):
        addr, axi_id, length, size, burst = payload
        self._check_4kb("aw", addr, length, size, burst)
        self._aw_lens.append((axi_id, length))
        self._pair_writes()

    def _on_w(self, payload):
        _, _, last = payload
        self._w_beats += 1
        if last:
            self._w_counts.append(self._w_beats)
            self._w_beats = 0
            self._pair_writes()

    def _pair_writes(self):
        while self._aw_lens and self._w_counts:
            axi_id, length = self._aw_lens.popleft()
            beats = self._w_counts.popleft()
            if beats != length + 1:
                self._violation(
                    "w", f"WLAST after {beats} beat(s), AWLEN={length}"
                )
            self._awaiting_b[axi_id] += 1

    def _on_b(self, payload):
        axi_id, _ = payload
        if not self._awaiting_b[axi_id]:
            self._violation("b", f"B id={axi_id} matches no write")
            return
        self._awaiting_b[axi_id] -= 1

    def _on_ar(self, payload):
        addr, axi_id, length, size, burst = payload
        self._check_4kb("ar", addr, length, size, burst)
        self._ar_lens[axi_id].append(length)

    def _on_r(self, payload):
        _, axi_id, _, last = payload
        if not self._ar_lens[axi_id]:
            self._violation("r", f"R id={axi_id} matches no read")
            return
        self._r_beats[axi_id] += 1
        if last:
            length = self._ar_lens[axi_id].popleft()
            beats = self._r_beats.pop(axi_id)
            if beats != length + 1:
                self._violation(
                    "r", f"RLAST after {beats} beat(s), ARLEN={length}"
                )
