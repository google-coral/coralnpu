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
"""Unit tests for parameter-derived GDB server memory maps."""

import types
import unittest

from coralnpu_test_utils.core_mini_axi_pyocd_gdbserver import (
    build_memory_map,
)


def _fake_core_mini_axi(
    memory_base_addr: int = 0x20000000, memory_size: int = 0x400000
):
    return types.SimpleNamespace(
        memory_base_addr=memory_base_addr,
        memory=bytearray(memory_size),
    )


class CoreMiniAxiPyocdGdbserverTest(unittest.TestCase):

    def test_default_itcm_with_ext_fetch(self):
        params = {
            "enableItcm": True,
            "itcmBaseAddr": 0x0,
            "itcmSizeBytes": 0x2000,
            "dtcmBaseAddr": 0x10000,
            "dtcmSizeBytes": 0x8000,
            "enableAxiInstructionFetch": True,
        }
        mmap = build_memory_map(_fake_core_mini_axi(), params)
        self.assertEqual(
            [(r.start, r.end, r.length) for r in mmap.regions],
            [
                (0x0, 0x1FFF, 0x2000),
                (0x10000, 0x17FFF, 0x8000),
                (0x20000000, 0x203FFFFF, 0x400000),
            ],
        )

    def test_ext_fetch_disabled_omits_ext_region(self):
        params = {
            "enableItcm": True,
            "itcmBaseAddr": 0x0,
            "itcmSizeBytes": 0x2000,
            "dtcmBaseAddr": 0x10000,
            "dtcmSizeBytes": 0x8000,
            "enableAxiInstructionFetch": False,
        }
        mmap = build_memory_map(_fake_core_mini_axi(), params)
        self.assertEqual(
            [(r.start, r.end, r.length) for r in mmap.regions],
            [
                (0x0, 0x1FFF, 0x2000),
                (0x10000, 0x17FFF, 0x8000),
            ],
        )

    def test_highmem_and_custom_ext_region(self):
        params = {
            "enableItcm": True,
            "itcmBaseAddr": 0x0,
            "itcmSizeBytes": 0x100000,
            "dtcmBaseAddr": 0x100000,
            "dtcmSizeBytes": 0x100000,
            "enableAxiInstructionFetch": True,
        }
        mmap = build_memory_map(
            _fake_core_mini_axi(
                memory_base_addr=0x30000000, memory_size=0x200000
            ),
            params,
        )
        self.assertEqual(
            [(r.start, r.end, r.length) for r in mmap.regions],
            [
                (0x0, 0xFFFFF, 0x100000),
                (0x100000, 0x1FFFFF, 0x100000),
                (0x30000000, 0x301FFFFF, 0x200000),
            ],
        )

    def test_noitcm_omits_itcm_region(self):
        params = {
            "enableItcm": False,
            "itcmBaseAddr": 0x0,
            "itcmSizeBytes": 0x2000,
            "dtcmBaseAddr": 0x10000,
            "dtcmSizeBytes": 0x8000,
            "enableAxiInstructionFetch": True,
        }
        mmap = build_memory_map(_fake_core_mini_axi(), params)
        self.assertEqual(
            [(r.start, r.end, r.length) for r in mmap.regions],
            [
                (0x10000, 0x17FFF, 0x8000),
                (0x20000000, 0x203FFFFF, 0x400000),
            ],
        )


if __name__ == "__main__":
    unittest.main()
