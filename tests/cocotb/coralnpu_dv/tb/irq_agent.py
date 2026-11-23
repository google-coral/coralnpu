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
from dataclasses import dataclass, field

import cocotb
from cocotb.queue import Queue
from cocotb.triggers import ClockCycles, Event, RisingEdge

from tb.analysis import AnalysisPort
from tb.irq import IRQ_PINS, irq_edges
from tb.sequences import Sequencer, Sequence


@dataclass(eq=False)
class IrqItem:
    name: str
    hold_cycles: int
    done: Event = field(default_factory=Event, repr=False)


class IrqDriver:
    """Owns the interrupt pins after the BFM has reset them to 0."""

    def __init__(self, name: str, dut):
        self.name = name
        self.dut = dut
        self.seq_item_port: Queue[IrqItem] = Queue()
        self._pins = {n: getattr(dut, pin) for n, pin in IRQ_PINS.items()}
        self.log = logging.getLogger(f"cocotb.{name}")

    def start(self):
        cocotb.start_soon(self.run_phase())

    async def run_phase(self):
        while True:
            item = await self.seq_item_port.get()
            pin = self._pins[item.name]
            pin.value = 1
            await ClockCycles(self.dut.io_aclk, item.hold_cycles)
            pin.value = 0
            # One edge with the pin low: a queued pulse can't merge with this
            # one, and IrqMonitor has sampled the fall before `done` is set.
            await RisingEdge(self.dut.io_aclk)
            self.log.info(f"pulsed {item.name} for {item.hold_cycles} cycles")
            item.done.set()


class IrqMonitor:
    """Passive: samples the interrupt pins every cycle."""

    def __init__(self, name: str, dut):
        self.name = name
        self.dut = dut
        self.irq_ap = AnalysisPort(f"{name}.irq_ap")
        self._pins = {n: getattr(dut, pin) for n, pin in IRQ_PINS.items()}
        self.log = logging.getLogger(f"cocotb.{name}")

    def start(self):
        cocotb.start_soon(self._run())

    def _levels(self) -> dict[str, int]:
        return {name: int(pin.value) for name, pin in self._pins.items()}

    async def _run(self):
        before = self._levels()
        cycle = 0
        while True:
            await RisingEdge(self.dut.io_aclk)
            cycle += 1
            after = self._levels()
            for event in irq_edges(before, after, cycle):
                self.log.info(f"saw {event}")
                self.irq_ap.write(event)
            before = after


class IrqAgent:
    """~ uvm_agent for io_irq, io_timer_irq and io_software_irq."""

    def __init__(self, name: str, dut):
        self.name = name
        self.driver = IrqDriver(f"{name}.driver", dut)
        self.sequencer = Sequencer(f"{name}.sequencer", self.driver)
        self.monitor = IrqMonitor(f"{name}.monitor", dut)

    def start(self):
        self.monitor.start()
        self.driver.start()


class IrqPulseSequence(Sequence):
    """Holds one interrupt pin high for `hold_cycles` cycles, then low."""

    def __init__(self, name: str, irq: str, hold_cycles: int):
        super().__init__(name)
        if hold_cycles < 1:
            raise ValueError(
                f"hold_cycles must be at least 1, got {hold_cycles}"
            )
        self.irq = irq
        self.hold_cycles = hold_cycles

    async def body(self):
        await self.send(IrqItem(self.irq, self.hold_cycles))
