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

import logging

import cocotb
from cocotb.triggers import RisingEdge

from tb.axi_protocol import AxiProtocolChecker, ChannelSample

# channel -> (signal prefix, payload fields in ChannelSample order)
_CHANNELS = {
    "aw": ("write_addr", ("addr", "id", "len", "size", "burst")),
    "w": ("write_data", ("data", "strb", "last")),
    "b": ("write_resp", ("id", "resp")),
    "ar": ("read_addr", ("addr", "id", "len", "size", "burst")),
    "r": ("read_data", ("data", "id", "resp", "last")),
}


def _settle(value):
    """`value` as an int, or as its 0/1/X/Z string if a bit is X or Z.

    int() works for a 1-bit Logic (which has no to_unsigned()) and for a
    LogicArray, but cocotb 2.0 raises ValueError on X or Z. The data buses can
    legally carry X (inactive WDATA lanes, unwritten memory, RDATA on an error
    response), and a string still works for the stability check.
    """
    try:
        return int(value)
    except ValueError:
        return str(value)


class AxiProtocolMonitor:
    """Passive protocol checker for one AXI port (either prefix)."""

    def __init__(self, name: str, dut, prefix: str):
        self.name = name
        self.dut = dut
        self.checker = AxiProtocolChecker(name)
        self._handles = {
            channel: (
                getattr(dut, f"{prefix}_{signal}_valid"),
                getattr(dut, f"{prefix}_{signal}_ready"),
                [getattr(dut, f"{prefix}_{signal}_bits_{f}")
                 for f in fields],
            )
            for channel, (signal, fields) in _CHANNELS.items()
        }
        self.log = logging.getLogger(f"cocotb.{name}")

    def start(self):
        cocotb.start_soon(self._run())

    def _sample(self, valid, ready, fields) -> ChannelSample:
        is_valid = valid.value == 1
        # The payload only matters while VALID is high: skip reading it
        # otherwise, which saves most of the per-cycle work.
        payload = tuple(_settle(f.value) for f in fields) if is_valid else ()
        return ChannelSample(is_valid, ready.value == 1, payload)

    async def _run(self):
        while True:
            await RisingEdge(self.dut.io_aclk)
            self.checker.step({
                channel: self._sample(*handles)
                for channel, handles in self._handles.items()
            })

    def check_phase(self):
        checker = self.checker
        checker.finish()
        assert not checker.violations, (
            f"{len(checker.violations)} AXI protocol violation(s), first: "
            f"{checker.violations[0]}"
        )
        self.log.info(
            f"PASS: {checker.cycle} cycles, {checker.handshakes} handshakes, "
            f"0 violations"
        )