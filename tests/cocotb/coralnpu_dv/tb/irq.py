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

from dataclasses import dataclass

IRQ_PINS = {
    "external": "io_irq",
    "timer": "io_timer_irq",
    "software": "io_software_irq",
}

_INTERRUPT = 1 << 31
_CODE = {"external": 11, "timer": 7, "software": 3}
MCAUSE = {name: _INTERRUPT | code for name, code in _CODE.items()}
MIE_BIT = {name: 1 << code for name, code in _CODE.items()}


@dataclass(frozen=True)
class IrqEvent:
    name: str
    level: int
    cycle: int


def irq_edges(before: dict[str, int], after: dict[str, int],
              cycle: int) -> list[IrqEvent]:
    """The pins whose level differs between two samples, in IRQ_PINS order."""
    return [
        IrqEvent(name, after[name], cycle)
        for name in IRQ_PINS
        if after[name] != before[name]
    ]
