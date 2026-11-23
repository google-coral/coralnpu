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
from dataclasses import dataclass

from tb.axi_master_agent import AxiMasterAgent
from tb.axi_slave_agent import AxiSlaveAgent
from tb.cosim import CosimScoreboard
from tb.halt_monitor import HaltMonitor
from tb.irq_agent import IrqAgent
from tb.lockstep import ExpectedDifferences
from tb.memory_scoreboard import AxiMemoryScoreboard
from tb.rvvi_monitor import RvviMonitor


@dataclass(frozen=True)
class EnvConfig:
    """Selects the components `CoralNpuEnv` builds (~ a UVM config object)"""
    cosim: bool = True
    expected: ExpectedDifferences = ExpectedDifferences()
    halt_monitor: bool = False
    irq_agent: bool = False
    master_agent: bool = False
    memory_scoreboard: bool = False


class CoralNpuEnv:

    def __init__(
        self,
        name: str,
        dut,
        bfm,
        config: EnvConfig = EnvConfig(),
        iss=None,
        scoreboards=()
    ):
        self.name = name
        self.dut = dut
        self.bfm = bfm
        self.config = config
        self.iss = iss
        self.scoreboards = list(scoreboards)
        self.axi_slave: AxiSlaveAgent | None = None
        self.axi_master: AxiMasterAgent | None = None
        self.irq: IrqAgent | None = None
        self.halt: HaltMonitor | None = None
        self.memory: AxiMemoryScoreboard | None = None
        self.rvvi: RvviMonitor | None = None
        self.cosim: CosimScoreboard | None = None
        self.log = logging.getLogger(f"cocotb.{name}")

    @property
    def sequencer(self):
        return self.axi_slave.sequencer

    def build_phase(self):
        self.axi_slave = AxiSlaveAgent(
            f"{self.name}.axi_slave", self.dut, self.bfm
        )
        if self.config.master_agent:
            self.axi_master = AxiMasterAgent(
                f"{self.name}.axi_master", self.dut
            )
        if self.config.irq_agent:
            self.irq = IrqAgent(f"{self.name}.irq", self.dut)
        if self.config.halt_monitor:
            self.halt = HaltMonitor(f"{self.name}.halt", self.dut)
        if self.config.memory_scoreboard:
            self.memory = AxiMemoryScoreboard(
                f"{self.name}.memory", self.bfm.csr_base_addr
            )
        if self.config.cosim:
            assert self.iss is not None, "EnvConfig(cosim=True) needs an ISS"
            self.rvvi = RvviMonitor(f"{self.name}.rvvi", self.dut)
            self.cosim = CosimScoreboard(
                f"{self.name}",
                self.iss,
                self.config.expected,
                mmio_base=self.bfm.csr_base_addr
            )

    def connect_phase(self):
        monitor = self.axi_slave.monitor
        for scoreboard in self.scoreboards:
            monitor.write_ap.connect(scoreboard.analysis_export)
        if self.memory:
            monitor.write_ap.connect(self.memory.analysis_export)
            monitor.read_ap.connect(self.memory.analysis_export)
        if self.cosim:
            monitor.write_ap.connect(self.cosim.axi_export)
            self.rvvi.retire_ap.connect(self.cosim.rvvi_export)

    def start_run_phase(self):
        passive = [self.axi_master, self.halt, self.rvvi, self.memory]
        for component in passive + [self.cosim] + self.scoreboards:
            if component:
                component.start()
        self.axi_slave.start()
        if self.irq:
            self.irq.start()

    def check_phase(self):
        self.axi_slave.protocol.check_phase()
        if self.axi_master:
            self.axi_master.protocol.check_phase()
        if self.memory:
            self.memory.check_phase()
        if self.halt:
            self.halt.check_phase()
        if self.cosim:
            self.cosim.check_phase(self.rvvi.retire_ap.count)
