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
from cocotb.triggers import ClockCycles, Event, First, RisingEdge


class HaltMonitor:
    """~ uvm_monitor for the core's halted, fault and WFI outputs."""

    def __init__(self, name: str, dut):
        self.name = name
        self.dut = dut
        self.cycle = 0
        self.halted_cycle: int | None = None
        self.fault_cycle: int | None = None
        self.wfi_entries = 0
        self._halted = Event()
        self._wfi = Event()
        self.log = logging.getLogger(f"cocotb.{name}")

    def start(self):
        cocotb.start_soon(self._run())

    async def _run(self):
        in_wfi = False
        while True:
            await RisingEdge(self.dut.io_aclk)
            self.cycle += 1
            if self.dut.io_fault.value == 1 and self.fault_cycle is None:
                self.fault_cycle = self.cycle
                self.log.error(f"io_fault at cycle {self.cycle}")
            wfi = self.dut.io_wfi.value == 1
            if wfi and not in_wfi:
                self.wfi_entries += 1
                self.log.info(
                    f"entered WFI (#{self.wfi_entries}) at cycle {self.cycle}"
                )
                self._wfi.set()
            in_wfi = wfi
            if self.dut.io_halted.value == 1 and self.halted_cycle is None:
                self.halted_cycle = self.cycle
                self.log.info(f"halted at cycle {self.cycle}")
                self._halted.set()

    async def wait_wfi(self, timeout_cycles: int):
        """Returns once the core has entered WFI at least once."""
        await self._wait(self._wfi, "WFI", timeout_cycles)

    async def wait_halted(self, timeout_cycles: int):
        """Returns once io_halted has risen."""
        await self._wait(self._halted, "halt", timeout_cycles)

    async def _wait(self, event: Event, what: str, timeout_cycles: int):
        await First(
            event.wait(), ClockCycles(self.dut.io_aclk, timeout_cycles)
        )
        assert event.is_set(), \
            f"{self.name}: no {what} within {timeout_cycles} cycles"

    def check_phase(self):
        assert self.fault_cycle is None, \
            f"{self.name}: io_fault at cycle {self.fault_cycle}"
        assert self.halted_cycle is not None, f"{self.name}: never halted"
