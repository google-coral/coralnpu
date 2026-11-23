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
"""AxiMemoryScoreboard: checks every AXI read against the writes before it"""

import logging

import cocotb
from cocotb.queue import Queue

from tb.memory_model import MemoryModel
from tb.transaction import AxiResp, TxnKind


class AxiMemoryScoreboard:

    def __init__(self, name: str, mmio_base: int | None = 0x30000):
        self.name = name
        # Accesses at or above mmio_base are registers, not memory, and are
        # skipped. None means there are no registers: every access is memory.
        self.mmio_base = mmio_base
        self.model = MemoryModel()
        self.analysis_export: Queue = Queue()
        self.writes = 0
        self.reads = 0
        self.checked_bytes = 0
        self.mmio_skipped = 0
        self.errors: list[str] = []
        self.mismatches: list[str] = []
        self.log = logging.getLogger(f"cocotb.{name}")

    def start(self):
        cocotb.start_soon(self._run())

    async def _run(self):
        while True:
            self.observe(await self.analysis_export.get())

    def observe(self, txn):
        if self.mmio_base is not None and txn.addr >= self.mmio_base:
            self.mmio_skipped += 1
            return
        if txn.resp != AxiResp.OKAY:
            message = f"{txn}: error response to a memory access"
            self.log.error(f"ERROR {message}")
            self.errors.append(message)
            return
        if txn.kind is TxnKind.WRITE:
            self.model.write(txn.byte_addrs, txn.data, txn.x_bytes)
            self.writes += 1
            return
        bad, known = self.model.compare(txn.byte_addrs, txn.data, txn.x_bytes)
        self.reads += 1
        self.checked_bytes += known
        if bad:
            message = (
                f"{txn}: {len(bad)} byte(s) differ, first at "
                f"{txn.byte_addrs[bad[0]]:#x}"
            )
            self.log.error(f"MISMATCH {message}")
            self.mismatches.append(message)

    def check_phase(self):
        # The last read can be published on the same edge the test ends,
        # before _run() wakes up: check anything still queued first.
        while not self.analysis_export.empty():
            self.observe(self.analysis_export.get_nowait())
        assert not self.errors, \
            f"{len(self.errors)} error response(s): {self.errors[0]}"
        assert not self.mismatches, \
            f"{len(self.mismatches)} read mismatch(es): {self.mismatches[0]}"
        assert self.checked_bytes > 0, "no read data was checked"
        self.log.info(
            f"PASS: {self.writes} writes, {self.reads} reads, "
            f"{self.checked_bytes} bytes checked, "
            f"{self.mmio_skipped} MMIO accesses skipped"
        )
