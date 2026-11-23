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
"""MemoryModel: the memory contents the testbench expects"""

import numpy as np


class MemoryModel:
    """What memory should contain, built from observed writes"""

    def __init__(self):
        self._bytes: dict[int, int] = {}

    def write(self, addrs, data: np.ndarray, x_bytes=None):
        """Records each byte of `data` at the matching address in `addrs`

        A byte flagged in `x_bytes` was written as X or Z, so its value is now
        unknown: the model forgets that address.
        """
        data = np.asarray(data, dtype=np.uint8)
        assert len(addrs) == len(data), "one address per byte"
        for addr, byte, x in zip(addrs, data, _flags(x_bytes, len(data))):
            if x:
                self._bytes.pop(int(addr), None)
            else:
                self._bytes[int(addr)] = int(byte)

    def compare(self,
                addrs,
                data: np.ndarray,
                x_bytes=None) -> tuple[list[int], int]:
        """Checks `data` against the model, one address per byte

        A byte flagged in `x_bytes` read back as X or Z: that's a mismatch if
        the model knows the address, and skipped like any unknown byte if not.
        """
        data = np.asarray(data, dtype=np.uint8)
        assert len(addrs) == len(data), "one address per byte"
        mismatches = []
        known = 0
        flags = _flags(x_bytes, len(data))
        for offset, (addr, byte, x) in enumerate(zip(addrs, data, flags)):
            expected = self._bytes.get(int(addr))
            if expected is None:
                continue
            known += 1
            if x or int(byte) != expected:
                mismatches.append(offset)
        return mismatches, known


def _flags(x_bytes, length: int) -> np.ndarray:
    """`x_bytes` as one flag per byte; none set if it's None or empty"""
    if x_bytes is None or len(x_bytes) == 0:
        return np.zeros(length, dtype=bool)
    assert len(x_bytes) == length, "one X flag per byte"
    return np.asarray(x_bytes, dtype=bool)
