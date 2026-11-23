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
"""AXI burst arithmetic: beat addresses and active byte lanes."""

BURST_FIXED = 0
BURST_INCR = 1
BURST_WRAP = 2


def beat_addresses(
    start: int,
    size: int,
    burst_len: int,
    burst: int = BURST_INCR
) -> list[int]:
    """Returns the address of every beat of an AXI burst"""
    nbytes = 1 << size
    beats = burst_len + 1
    if burst == BURST_FIXED:
        return [start] * beats
    if burst == BURST_WRAP:
        total = nbytes * beats
        boundary = (start // total) * total
        return [
            boundary + ((start - boundary) + i * nbytes) % total
            for i in range(beats)
        ]
    aligned = (start // nbytes) * nbytes
    return [start] + [aligned + i * nbytes for i in range(1, beats)]


def beat_lanes(beat_addr: int, size: int, bus_bytes: int) -> range:
    """Returns the data-bus byte lanes that carry data in one beat"""
    nbytes = 1 << size
    aligned = (beat_addr // nbytes) * nbytes
    lower = beat_addr % bus_bytes
    upper = aligned % bus_bytes + nbytes - 1
    return range(lower, upper + 1)


def strobe_addresses(beat_addr: int, strb: int, bus_bytes: int) -> list[int]:
    """Returns the address of each byte a W beat writes, lowest lane first"""
    base = beat_addr & ~(bus_bytes - 1)
    return [base + lane for lane in range(bus_bytes) if (strb >> lane) & 1]


def lane_addresses(beat_addr: int, lanes, bus_bytes: int) -> list[int]:
    """Returns the address of each of `lanes` in the beat's bus line"""
    base = beat_addr & ~(bus_bytes - 1)
    return [base + lane for lane in lanes]


def split_lanes(bits: str, bus_bytes: int) -> list[int | None]:
    """Returns each byte lane of a bus value, lane 0 first.

    `bits` is the bus as a binary string, most significant bit first: what
    str() gives for a cocotb LogicArray. A lane with any bit that isn't 0 or 1
    (X or Z in a 4-state simulator) comes back as None.
    """
    lanes = []
    for lane in range(bus_bytes):
        end = len(bits) - 8 * lane
        byte = bits[end - 8:end]
        lanes.append(int(byte, 2) if set(byte) <= {"0", "1"} else None)
    return lanes
