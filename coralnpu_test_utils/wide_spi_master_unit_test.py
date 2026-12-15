#!/usr/bin/env python3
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
"""Unit tests for opt-in WideSpiMaster and DDR_STATUS helpers."""

import subprocess
import unittest
from unittest import mock

from coralnpu_test_utils import wide_spi_master


class WideSpiMasterUnitTest(unittest.TestCase):

    def test_decode_ddr_status_512b_34b_ready(self):
        # addr_bits=34 (0x22), width_bytes=64 (0x40), calib=1, scrub_done=1
        raw = (34 << 16) | (64 << 8) | 0x5
        st = wide_spi_master.decode_ddr_status(raw)
        self.assertTrue(st["calib_complete"])
        self.assertFalse(st["scrub_busy"])
        self.assertTrue(st["scrub_done"])
        self.assertFalse(st["scrub_err"])
        self.assertEqual(st["ddr_width_bytes"], 64)
        self.assertEqual(st["ddr_addr_bits"], 34)
        self.assertTrue(st["ready"])

    def test_poll_ddr_ready_waits_then_succeeds(self):
        seq = iter([
            (34 << 16) | (64 << 8) | 0x1,  # calib=1, scrub_done=0
            (34 << 16) | (64 << 8) | 0x3,  # calib=1, scrub_busy=1
            (34 << 16) | (64 << 8) | 0x5,  # calib=1, scrub_done=1
        ])
        st = wide_spi_master.poll_ddr_ready(
            lambda _addr: next(seq), timeout=2.0, poll_interval=0.0
        )
        self.assertTrue(st["ready"])

    def test_poll_ddr_ready_raises_on_scrub_err(self):
        with self.assertRaisesRegex(RuntimeError,
                                    "scrubber reported an error"):
            wide_spi_master.poll_ddr_ready(
                lambda _addr: (34 << 16) | (64 << 8) | 0xD,
                timeout=1.0,
                poll_interval=0.0,
            )

    def test_read_and_write_word_via_ssh(self):
        master = wide_spi_master.WideSpiMaster("nexus09")
        with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["ssh"], returncode=0, stdout=b"0x40001000: 0x434c4b54\n",
                    stderr=b""),
        ) as mock_run:
            val = master.read_word(0x4000_1000)
            self.assertEqual(val, 0x434C4B54)
            cmd = mock_run.call_args[0][0]
            self.assertIn("root@nexus09", cmd)
            self.assertIn("peek 0x40001000", cmd[-1])

    def test_unaligned_load_data_performs_16b_rmw(self):
        master = wide_spi_master.WideSpiMaster("nexus09")
        backing = bytearray(bytes(range(32)))

        def fake_read(aligned_addr, aligned_size, timeout):
            del timeout
            off = aligned_addr - 0x8000_0000
            return bytearray(backing[off:off + aligned_size])

        def fake_write(aligned_addr, payload, timeout):
            del timeout
            off = aligned_addr - 0x8000_0000
            backing[off:off + len(payload)] = payload

        with mock.patch.object(master, "_read_aligned_16b", side_effect=fake_read), \
             mock.patch.object(master, "_write_aligned_16b", side_effect=fake_write):
            master.load_data(b"\xAA\xBB\xCC\xDD\xEE", 0x8000_0003)
            got = master.read_data(0x8000_0000, 16)
            expected = bytearray(range(16))
            expected[3:8] = b"\xAA\xBB\xCC\xDD\xEE"
            self.assertEqual(got, expected)

    def test_soft_reset_invokes_wide_spi_loader_reset(self):
        master = wide_spi_master.WideSpiMaster("root@nexus09")
        with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["ssh"], returncode=0,
                                                         stdout=b"",
                                                         stderr=b""),
        ) as mock_run:
            master.soft_reset()
            cmd = mock_run.call_args[0][0]
            self.assertEqual(cmd[-2], "root@nexus09")
            self.assertEqual(cmd[-1], "/usr/bin/wide_spi_loader reset")


if __name__ == "__main__":
    unittest.main()
