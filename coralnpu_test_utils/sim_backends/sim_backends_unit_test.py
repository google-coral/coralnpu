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
"""Unified unit test suite for all CoralNPU sim_backends fixtures."""

import asyncio
import os
import pathlib
import re
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import numpy as np

from coralnpu_test_utils.sim_backends.common_utils import (
    get_elf_dtcm_origin,
    infer_read_size_bytes,
    parse_elf_symbols,
    reconstruct_read_data,
    resolve_runfile_path,
    resolve_symbol_address,
    to_uint8_array,
)
from coralnpu_test_utils.sim_backends.fpga_test_fixture import FpgaTestFixture
from coralnpu_test_utils.sim_backends.mpact_npusim_test_fixture import MpactNpuSimTestFixture
from coralnpu_test_utils.sim_backends.uvm_test_fixture import (
    UvmTestFixture,
    _PersistentUvmWorker,
    _UvmCoverageSession,
    _copy_writable_tree,
    _shutdown_all_workers,
    merge_verilator_dat_files,
)
from coralnpu_test_utils.sim_backends.verilator_test_fixture import VerilatorTestFixture


class CommonUtilsTest(unittest.TestCase):
    """Tests for shared ELF symbol parsing and tensor marshaling."""

    def test_to_uint8_array_and_reconstruct(self):
        scalar_arr = to_uint8_array(0x01020304)
        self.assertEqual(len(scalar_arr), 4)
        self.assertEqual(
            reconstruct_read_data(scalar_arr, dtype=np.uint32)[0], 0x01020304
        )

        self.assertEqual(len(to_uint8_array(np.uint8(7))), 1)
        self.assertEqual(len(to_uint8_array(np.int16(-2))), 2)
        self.assertEqual(len(to_uint8_array(np.uint64(0x1_0000_0000))), 8)

        mat = np.arange(6, dtype=np.float32).reshape((2, 3))
        raw = to_uint8_array(mat)
        restored = reconstruct_read_data(raw, dtype=np.float32, shape=(2, 3))
        np.testing.assert_array_equal(restored, mat)

    def test_infer_read_size_bytes(self):
        sym_sizes = {"my_buf": 64}
        self.assertEqual(infer_read_size_bytes("my_buf", sym_sizes), 64)
        self.assertEqual(
            infer_read_size_bytes(
                "other", sym_sizes, dtype=np.int32, shape=(4, 4)
            ),
            64,
        )
        self.assertEqual(
            infer_read_size_bytes("other", sym_sizes, size=128), 128
        )

    def test_parse_elf_symbols_three_tiers(self):
        elf_path = resolve_runfile_path(
            "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf"
        )
        entry, syms, sizes = parse_elf_symbols(
            elf_path,
            symbols=["in_buf_1", "in_buf_2", "out_buf"],
            optional_symbols=["nonexistent_sim_symbol"],
            strict=True,
        )
        self.assertGreaterEqual(entry, 0)
        self.assertIn("in_buf_1", syms)
        self.assertIn("out_buf", syms)
        self.assertNotIn("nonexistent_sim_symbol", syms)
        self.assertGreater(sizes["in_buf_1"], 0)

        with self.assertRaises(ValueError):
            parse_elf_symbols(
                elf_path, symbols=["missing_required_sym"], strict=True
            )

        _, lazy_syms, _ = parse_elf_symbols(
            elf_path, symbols=["missing_required_sym"], strict=False
        )
        with self.assertRaises(ValueError):
            resolve_symbol_address("missing_required_sym", lazy_syms)

    def test_resolve_runfile_path(self):
        self.assertEqual(resolve_runfile_path(""), "")
        self.assertEqual(
            resolve_runfile_path("/nonexistent/file.elf"),
            "/nonexistent/file.elf",
        )
        elf_path = resolve_runfile_path(
            "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf"
        )
        self.assertTrue(os.path.exists(elf_path))

    def test_get_elf_dtcm_origin(self):
        elf_path = resolve_runfile_path(
            "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf"
        )
        self.assertEqual(get_elf_dtcm_origin(elf_path), 0x00010000)
        self.assertIsNone(get_elf_dtcm_origin("/nonexistent/file.elf"))


class TestVerilatorTestFixture(unittest.IsolatedAsyncioTestCase):
    """Tests for VerilatorTestFixture."""

    def setUp(self):
        self.elf_path = resolve_runfile_path(
            "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf"
        )
        self.mock_dut = MagicMock()
        self.mock_dut.io_fault.value = 0

    @patch(
        "coralnpu_test_utils.sim_backends.verilator_test_fixture.CoreMiniAxiInterface"
    )
    @patch("cocotb.start_soon")
    async def test_create_and_load_elf_lazy_symbols(
        self, mock_start_soon, mock_axi_cls
    ):
        mock_axi = MagicMock()
        mock_axi.init = AsyncMock()
        mock_axi.reset = AsyncMock()
        mock_axi.load_elf = AsyncMock(return_value=0x100)
        mock_axi_cls.return_value = mock_axi

        fixture = await VerilatorTestFixture.Create(
            self.mock_dut, highmem=True
        )
        mock_axi_cls.assert_called_once_with(
            self.mock_dut, csr_base_addr=0x200000
        )
        mock_axi.init.assert_awaited_once()
        mock_axi.reset.assert_awaited_once()
        mock_start_soon.assert_called_once()

        with self.assertRaises(ValueError):
            await fixture.load_elf_and_lookup_symbols(
                self.elf_path,
                symbols=["in_buf_1", "unused_missing_sym"],
                optional=False,
            )

        syms = await fixture.load_elf_and_lookup_symbols(
            self.elf_path,
            symbols=["in_buf_1", "in_buf_2", "out_buf", "unused_missing_sym"],
            optional=True,
        )
        self.assertIn("in_buf_1", syms)
        self.assertNotIn("unused_missing_sym", syms)

        with self.assertRaises(ValueError):
            await fixture.read_word("unused_missing_sym")

    @patch(
        "coralnpu_test_utils.sim_backends.verilator_test_fixture.CoreMiniAxiInterface"
    )
    async def test_read_write_and_execution(self, mock_axi_cls):
        mock_axi = MagicMock()
        mock_axi.dut = self.mock_dut
        mock_axi.write = AsyncMock()
        mock_axi.write_word = AsyncMock()
        mock_axi.read = AsyncMock(
            return_value=np.array([10, 20, 30, 40], dtype=np.int32
                                  ).view(np.uint8)
        )
        mock_axi.read_word = AsyncMock(
            return_value=np.
            frombuffer(struct.pack("<I", 0xDEADBEEF), dtype=np.uint8)
        )
        mock_axi.execute_from = AsyncMock()
        mock_axi.wait_for_halted = AsyncMock(return_value=250)
        mock_axi.wait_for_fault = AsyncMock(return_value=120)
        mock_axi_cls.return_value = mock_axi

        fixture = VerilatorTestFixture(self.mock_dut)
        fixture.entry_point = 0x100
        fixture.symbols = {"buf": 0x1000, "ptr": 0x2000}
        fixture.symbol_sizes = {"buf": 16}

        arr = np.array([1, 2, 3, 4], dtype=np.int32)
        await fixture.write("buf", arr)
        mock_axi.write.assert_awaited_once()
        self.assertEqual(mock_axi.write.call_args[0][0], 0x1000)

        await fixture.write_word("buf", 0xCAFEBABE, offset=4)
        mock_axi.write_word.assert_awaited_with(0x1004, 0xCAFEBABE)

        await fixture.write_ptr("ptr", "buf", offset=8)
        mock_axi.write_word.assert_awaited_with(0x2000, 0x1008)

        read_arr = await fixture.read("buf", dtype=np.int32, shape=(4, ))
        np.testing.assert_array_equal(
            read_arr, np.array([10, 20, 30, 40], dtype=np.int32)
        )

        word = await fixture.read_word("buf")
        self.assertEqual(word, 0xDEADBEEF)

        cycles = await fixture.run_to_halt(timeout_cycles=5000)
        self.assertEqual(cycles, 250)
        self.assertEqual(fixture.get_cycle_count(), 250)

        fault_cycles = await fixture.run_to_fault(timeout_cycles=1000)
        self.assertEqual(fault_cycles, 120)
        self.assertFalse(fixture.fault())
        self.mock_dut.io_fault.value = 1
        self.assertTrue(fixture.fault())

    @patch(
        "coralnpu_test_utils.sim_backends.verilator_test_fixture.CoreMiniAxiInterface"
    )
    def test_get_axi_config(self, mock_axi_cls):
        mock_axi = MagicMock()
        mock_axi.read_delay_cycles = 20
        mock_axi.write_delay_cycles = 10
        mock_axi.max_tx = 4
        mock_axi.ext_bus_width_bits = 32
        mock_axi_cls.return_value = mock_axi

        fixture = VerilatorTestFixture(
            self.mock_dut,
            read_delay_cycles=20,
            write_delay_cycles=10,
            max_tx=4,
            ext_bus_width_bits=32,
        )
        mock_axi_cls.assert_called_once_with(
            self.mock_dut,
            read_delay_cycles=20,
            write_delay_cycles=10,
            max_tx=4,
            ext_bus_width_bits=32,
        )
        self.assertEqual(
            fixture.get_axi_config(),
            {
                "read_delay_cycles": 20,
                "write_delay_cycles": 10,
                "max_tx": 4,
                "ext_bus_width_bits": 32,
            },
        )


class TestMpactNpuSimTestFixture(unittest.IsolatedAsyncioTestCase):
    """Unit and real-ELF smoke tests for MpactNpuSimTestFixture."""

    def setUp(self):
        self.elf_path = resolve_runfile_path(
            "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf"
        )

    async def test_end_to_end_rvv_add_int8_m1(self):
        fixture = await MpactNpuSimTestFixture.Create(highmem=True)
        await fixture.load_elf_and_lookup_symbols(
            self.elf_path,
            symbols=["in_buf_1", "in_buf_2", "out_buf"],
        )

        in1 = np.arange(16, dtype=np.uint8)
        in2 = np.arange(16, dtype=np.uint8) * 2
        await fixture.write("in_buf_1", in1)
        await fixture.write("in_buf_2", in2)

        halted = await fixture.run_to_halt()
        self.assertTrue(halted)
        self.assertGreater(fixture.get_cycle_count(), 0)

        actual_out = await fixture.read(
            "out_buf", size=16, dtype=np.uint8, shape=(16, )
        )
        np.testing.assert_array_equal(actual_out, in1 + in2)

        first_word = await fixture.read_word("out_buf")
        expected_word = int.from_bytes((in1 + in2)[:4].tobytes(), "little")
        self.assertEqual(first_word, expected_word)

    async def test_write_word_np_uint32_and_offset(self):
        mock_sim = MagicMock()
        mock_sim.get_cycle_count.return_value = 42
        mock_sim.read_memory.return_value = np.array([0x78, 0x56, 0x34, 0x12],
                                                     dtype=np.uint8)

        fixture = MpactNpuSimTestFixture(sim=mock_sim)
        fixture.symbols = {"buf": 0x1000}

        await fixture.write_word("buf", 0x12345678, offset=4)
        mock_sim.write_word.assert_called_once()
        addr_arg, val_arg = mock_sim.write_word.call_args[0]
        self.assertEqual(addr_arg, 0x1004)
        self.assertEqual(val_arg.dtype, np.uint32)
        self.assertEqual(int(val_arg), 0x12345678)

        word = await fixture.read_word("buf", offset=4)
        self.assertEqual(word, 0x12345678)

    async def test_run_to_halt_timeout_cycles(self):
        mock_sim = MagicMock()
        mock_sim.step.side_effect = [1_000_000, 250]
        mock_sim.get_cycle_count.side_effect = [100, 1_000_350]

        fixture = MpactNpuSimTestFixture(sim=mock_sim)
        fixture.entry_point = 0x100
        cycles = await fixture.run_to_halt(timeout_cycles=2_000_000)
        self.assertEqual(cycles, 1_000_250)
        self.assertEqual(fixture.get_cycle_count(), 1_000_250)

        mock_sim_hang = MagicMock()
        mock_sim_hang.get_cycle_count.return_value = 0
        mock_sim_hang.step.side_effect = lambda n: n
        fixture_hang = MpactNpuSimTestFixture(sim=mock_sim_hang)
        with self.assertRaises(TimeoutError):
            await fixture_hang.run_to_halt(timeout_cycles=2_000)

        mock_sim_err = MagicMock()
        mock_sim_err.get_cycle_count.return_value = 0
        mock_sim_err.step.return_value = -1
        fixture_err = MpactNpuSimTestFixture(sim=mock_sim_err)
        with self.assertRaises(RuntimeError):
            await fixture_err.run_to_halt(timeout_cycles=2_000)


class TestUvmTestFixture(unittest.IsolatedAsyncioTestCase):
    """Tests for UvmTestFixture."""

    def setUp(self):
        self._temp_dir = tempfile.TemporaryDirectory()
        self._env_patcher = patch.dict(
            os.environ, {"TEST_UNDECLARED_OUTPUTS_DIR": self._temp_dir.name}
        )
        self._env_patcher.start()

    def tearDown(self):
        self._env_patcher.stop()
        self._temp_dir.cleanup()

    async def test_offline_memory_staging(self):
        fixture = UvmTestFixture()
        fixture.elf_path = "dummy.elf"
        fixture.symbols = {
            "my_var": 0x1000,
            "my_array": 0x2000,
            "tohost": 0x3000,
        }

        await fixture.write_word("my_var", 0xDEADBEEF)
        await fixture.write("my_var", 0xCAFEBABE, offset=4)

        arr = np.array([1, 2, 3, 4], dtype=np.int32)
        await fixture.write("my_array", arr)

        barr = bytearray(b"\x01\x02\x03\x04")
        await fixture.write("tohost", barr)

        self.assertIn(0x1000, fixture.staged_memory)
        self.assertIn(0x1004, fixture.staged_memory)
        self.assertIn(0x2000, fixture.staged_memory)
        self.assertIn(0x3000, fixture.staged_memory)
        self.assertEqual(fixture.staged_memory[0x1000], b"\xef\xbe\xad\xde")
        self.assertEqual(fixture.staged_memory[0x1004], b"\xbe\xba\xfe\xca")
        self.assertEqual(fixture.staged_memory[0x2000], arr.tobytes())
        self.assertEqual(fixture.staged_memory[0x3000], b"\x01\x02\x03\x04")

        # Partial write at offset 0 of my_array must update first word without truncating array
        await fixture.write_word("my_array", 99, offset=0)
        expected_arr = np.array([99, 2, 3, 4], dtype=np.int32)
        self.assertEqual(fixture.staged_memory[0x2000], expected_arr.tobytes())

        with self.assertRaises(TypeError):
            await fixture.write("my_var", 3.14)

    async def test_read_and_read_word_from_dump(self):
        fixture = UvmTestFixture()
        fixture.symbols = {"scalar_val": 0x1000, "tensor_val": 0x2000}
        dump_data = bytearray(8192)
        dump_data[0:4] = struct.pack("<I", 0x12345678)
        tensor = np.array([10, 20, 30, 40], dtype=np.int32)
        offset = 0x2000 - 0x1000
        dump_data[offset:offset + tensor.nbytes] = tensor.tobytes()

        fixture.dumped_memory = [(0x1000, bytes(dump_data))]

        val_word = await fixture.read_word("scalar_val")
        self.assertEqual(val_word, 0x12345678)

        val_word_offset = await fixture.read_word("tensor_val", offset=4)
        self.assertEqual(val_word_offset, 20)

        val_arr = await fixture.read("tensor_val", dtype=np.int32, shape=(4, ))
        np.testing.assert_array_equal(val_arr, tensor)

        val_arr_offset = await fixture.read(
            "tensor_val", offset=4, dtype=np.int32, shape=(3, )
        )
        np.testing.assert_array_equal(val_arr_offset, tensor[1:])

        val_bytes = await fixture.read("scalar_val", size=4)
        self.assertEqual(val_bytes.tobytes(), struct.pack("<I", 0x12345678))

        val_bytes_offset = await fixture.read("scalar_val", size=2, offset=2)
        self.assertEqual(val_bytes_offset.tobytes(), b"\x34\x12")

        with self.assertRaises(KeyError):
            await fixture.read("tensor_val", size=8192)

    def test_log_parser_pass(self):
        fixture = UvmTestFixture()
        log = "UVM_INFO: ...\ncycle count: 12345\n** UVM TEST PASSED **"
        fixture._parse_uvm_logs(log)
        self.assertTrue(fixture.test_passed)
        self.assertEqual(fixture.get_cycle_count(), 12345)

    def test_log_parser_fail_uvm_test_failed(self):
        fixture = UvmTestFixture()
        log = "** UVM TEST FAILED **"
        with self.assertRaisesRegex(RuntimeError, "UVM execution failed"):
            fixture._parse_uvm_logs(log)

    def test_log_parser_fail_without_pass_confirmation(self):
        fixture = UvmTestFixture()
        log = "Simulation ended abruptly"
        with self.assertRaisesRegex(RuntimeError,
                                    "without a PASS confirmation"):
            fixture._parse_uvm_logs(log)

    def test_log_parser_fail_uvm_error(self):
        fixture = UvmTestFixture()
        log = "UVM_ERROR :    1\ntohost write detected: 0"
        with self.assertRaises(RuntimeError) as ctx:
            fixture._parse_uvm_logs(log)
        err_msg = str(ctx.exception)
        self.assertIn("Full simulation log dumped to:", err_msg)
        self.assertNotIn("Simulation Log Tail", err_msg)

        match = re.search(r"Full simulation log dumped to:\s*(\S+)", err_msg)
        self.assertIsNotNone(match)
        dump_path = match.group(1)
        self.assertTrue(os.path.exists(dump_path))
        try:
            with open(dump_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertEqual(content, log)
        finally:
            if os.path.exists(dump_path):
                os.remove(dump_path)

    def test_dump_sim_log_direct(self):
        log = "Line 1\nLine 2\nLine 3\nLine 4\nLine 5"
        msg = UvmTestFixture._dump_sim_log(log, reason="Custom Failure")
        self.assertIn("Custom Failure", msg)
        self.assertNotIn("Simulation Log Tail", msg)

        match = re.search(r"Full simulation log dumped to:\s*(\S+)", msg)
        self.assertIsNotNone(match)
        dump_path = match.group(1)
        self.assertTrue(os.path.exists(dump_path))
        try:
            with open(dump_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), log)
        finally:
            if os.path.exists(dump_path):
                os.remove(dump_path)

    def test_resolve_path(self):
        self.assertEqual(resolve_runfile_path(__file__), __file__)
        self.assertEqual(resolve_runfile_path(""), "")
        p = pathlib.Path(__file__)
        self.assertEqual(resolve_runfile_path(p), str(p))

    def test_get_simulator_binary_resolves_path(self):
        fixture = UvmTestFixture()
        fixture.sim_binary_path = "custom/sim/binary"
        with patch(
                "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                return_value="/abs/path/custom/sim/binary",
        ) as mock_resolve:
            resolved = fixture._get_simulator_binary()
            mock_resolve.assert_called_once_with("custom/sim/binary")
            self.assertEqual(resolved, "/abs/path/custom/sim/binary")

    async def test_temp_file_cleanup_on_subprocess_failure(self):
        fixture = UvmTestFixture()
        fixture.elf_path = "dummy.elf"
        fixture.entry_point = 0x1000
        fixture.tohost_addr = 0x2000
        fixture.staged_memory[0x1000] = b"\x01\x02\x03\x04"

        created_patch = None
        orig_create_patch = fixture._create_patch_file

        def tracked_create_patch():
            nonlocal created_patch
            created_patch = orig_create_patch()
            return created_patch

        fixture._create_patch_file = tracked_create_patch

        with patch(
                "asyncio.create_subprocess_exec",
                side_effect=FileNotFoundError("Missing binary"),
        ):
            with self.assertRaises(FileNotFoundError):
                await fixture.run_to_halt()

        self.assertIsNotNone(created_patch)
        self.assertFalse(
            os.path.exists(created_patch),
            "Temporary memory patch file must be cleaned up on subprocess failure",
        )

    async def test_subprocess_crash_raises_runtime_error(self):
        fixture = UvmTestFixture()
        fixture.elf_path = "dummy.elf"
        fixture.entry_point = 0x1000
        fixture.tohost_addr = 0x2000

        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(
            return_value=(
                b"Simulation line 1\nSimulation crashed: Segmentation fault\n",
                b"",
            )
        )
        mock_process.returncode = 139

        with patch("asyncio.create_subprocess_exec",
                   return_value=mock_process):
            with self.assertRaises(RuntimeError) as ctx:
                await fixture.run_to_halt()

        err_msg = str(ctx.exception)
        self.assertIn("crashed with exit code 139", err_msg)
        self.assertIn("Full simulation log dumped to:", err_msg)
        self.assertNotIn("Simulation Log Tail", err_msg)

    async def test_subprocess_killed_on_cancellation(self):
        fixture = UvmTestFixture()
        fixture.elf_path = "dummy.elf"
        fixture.entry_point = 0x1000
        fixture.tohost_addr = 0x2000

        mock_process = MagicMock()
        mock_process.returncode = None
        mock_process.kill = MagicMock()
        mock_process.wait = AsyncMock()
        mock_process.communicate = AsyncMock(
            side_effect=asyncio.CancelledError()
        )

        with patch("asyncio.create_subprocess_exec",
                   return_value=mock_process):
            with self.assertRaises(asyncio.CancelledError):
                await fixture.run_to_halt()

        mock_process.kill.assert_called_once()
        mock_process.wait.assert_awaited_once()

    def test_log_parser_returncode_priority(self):
        fixture = UvmTestFixture()
        log_with_error = "UVM_ERROR :    1\nsome info"
        with self.assertRaises(RuntimeError) as ctx:
            fixture._parse_uvm_logs(log_with_error, returncode=1)
        self.assertIn("UVM test failed: UVM_ERROR :    1", str(ctx.exception))

        log_crash = "Assertion failed in DUT at cycle 100"
        with self.assertRaises(RuntimeError) as ctx:
            fixture._parse_uvm_logs(log_crash, returncode=2)
        self.assertIn("crashed with exit code 2", str(ctx.exception))

    async def test_run_batch_single_invocation_and_cleanup(self):
        fixture = UvmTestFixture(sim_binary_path="/bin/simv")
        elf1 = os.path.join(self._temp_dir.name, "prog_000.elf")
        elf2 = os.path.join(self._temp_dir.name, "prog_001.elf")
        for p in (elf1, elf2):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

        captured_reg_list_content = None
        captured_reg_list_path = None

        async def fake_exec(*cmd, **_kwargs):
            nonlocal captured_reg_list_content, captured_reg_list_path
            for arg in cmd:
                if arg.startswith("+REGRESSION_LIST="):
                    captured_reg_list_path = arg.split("=", 1)[1]
                    with open(captured_reg_list_path, "r",
                              encoding="utf-8") as rf:
                        captured_reg_list_content = rf.read()
            mock_proc = MagicMock()
            mock_proc.returncode = 0
            log = (
                "--- STARTING TEST: prog_000.elf ---\n"
                "tohost write detected on DBUS.\n"
                "** UVM TEST PASSED **\n"
                "--- FINISHED TEST: prog_000.elf ---\n"
                "--- STARTING TEST: prog_001.elf ---\n"
                "tohost write detected on DBUS.\n"
                "** UVM TEST PASSED **\n"
                "--- FINISHED TEST: prog_001.elf ---\n"
                "REGRESSION COMPLETE. Passed: 2/2\n"
            )
            mock_proc.communicate = AsyncMock(
                return_value=(log.encode("utf-8"), b"")
            )
            return mock_proc

        with (
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
                ),
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.parse_elf_symbols",
                    return_value=(0x0, {"tohost": 0x10000}, {"tohost": 8}),
                ),
                patch(
                    "asyncio.create_subprocess_exec",
                    side_effect=fake_exec,
                ) as mock_exec,
        ):
            ok = await fixture.run_batch([elf1, elf2], timeout_cycles=50000)

        self.assertTrue(ok)
        self.assertEqual(mock_exec.call_count, 1)
        self.assertIsNotNone(captured_reg_list_content)
        self.assertIn(
            f"{os.path.abspath(elf1)} 00010000 00000000 500000 SPIKE prog_000.elf",
            captured_reg_list_content,
        )
        self.assertIn(
            f"{os.path.abspath(elf2)} 00010000 00000000 500000 SPIKE prog_001.elf",
            captured_reg_list_content,
        )
        self.assertIsNotNone(captured_reg_list_path)
        self.assertFalse(os.path.exists(captured_reg_list_path))

    async def test_run_batch_missing_tohost_write_raises(self):
        fixture = UvmTestFixture(sim_binary_path="/bin/simv")
        elf1 = os.path.join(self._temp_dir.name, "prog_000.elf")
        elf2 = os.path.join(self._temp_dir.name, "prog_001.elf")
        for p in (elf1, elf2):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        log = (
            "--- STARTING TEST: prog_000.elf ---\n"
            "tohost write detected on DBUS.\n"
            "** UVM TEST PASSED **\n"
            "--- FINISHED TEST: prog_000.elf ---\n"
            "--- STARTING TEST: prog_001.elf ---\n"
            "** UVM TEST PASSED **\n"
            "--- FINISHED TEST: prog_001.elf ---\n"
            "REGRESSION COMPLETE. Passed: 2/2\n"
        )
        mock_proc.communicate = AsyncMock(
            return_value=(log.encode("utf-8"), b"")
        )

        with (
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
                ),
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.parse_elf_symbols",
                    return_value=(0x0, {"tohost": 0x10000}, {"tohost": 8}),
                ),
                patch("asyncio.create_subprocess_exec",
                      return_value=mock_proc),
        ):
            with self.assertRaisesRegex(RuntimeError,
                                        "prog_001.elf: expected tohost == 1"):
                await fixture.run_batch([elf1, elf2])

    async def test_run_batch_without_tohost_symbol_passes_on_halt(self):
        fixture = UvmTestFixture(sim_binary_path="/bin/simv")
        elf1 = os.path.join(self._temp_dir.name, "prog_000.elf")
        elf2 = os.path.join(self._temp_dir.name, "prog_001.elf")
        for p in (elf1, elf2):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        log = (
            "--- STARTING TEST: prog_000.elf ---\n"
            "** UVM TEST PASSED **\n"
            "--- FINISHED TEST: prog_000.elf ---\n"
            "--- STARTING TEST: prog_001.elf ---\n"
            "** UVM TEST PASSED **\n"
            "--- FINISHED TEST: prog_001.elf ---\n"
            "REGRESSION COMPLETE. Passed: 2/2\n"
        )
        mock_proc.communicate = AsyncMock(
            return_value=(log.encode("utf-8"), b"")
        )

        with (
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
                ),
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.parse_elf_symbols",
                    return_value=(0x0, {}, {}),
                ),
                patch("asyncio.create_subprocess_exec",
                      return_value=mock_proc),
        ):
            ok = await fixture.run_batch([elf1, elf2])
        self.assertTrue(ok)

    async def test_run_batch_timeout_preserves_partial_stdout_and_clamps_test_timeout(
        self
    ):
        from coralnpu_test_utils.sim_backends.uvm_test_fixture import (
            _effective_timeout_sec,
        )

        with patch.dict(os.environ, {"TEST_TIMEOUT": "300"}):
            self.assertEqual(_effective_timeout_sec(None), 290.0)
            self.assertEqual(_effective_timeout_sec(600.0), 290.0)
            self.assertEqual(_effective_timeout_sec(20.0), 20.0)
        with patch.dict(os.environ, {"TEST_TIMEOUT": "3600"}):
            self.assertEqual(_effective_timeout_sec(None), 3590.0)
            self.assertEqual(_effective_timeout_sec(600.0), 600.0)
        with patch.dict(os.environ, {"TEST_TIMEOUT": ""}):
            self.assertEqual(_effective_timeout_sec(None), 600.0)

        fake_sim = os.path.join(self._temp_dir.name, "fake_hanging_simv.py")
        with open(fake_sim, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import time\n"
                "print('--- STARTING TEST: prog_000.elf ---', flush=True)\n"
                "print('** UVM TEST PASSED **', flush=True)\n"
                "print('--- FINISHED TEST: prog_000.elf ---', flush=True)\n"
                "print('--- STARTING TEST: prog_001.elf ---', flush=True)\n"
                "print('LAST_GOOD_LINE_BEFORE_HANG', flush=True)\n"
                "time.sleep(30)\n"
            )
        os.chmod(fake_sim, 0o755)

        elf1 = os.path.join(self._temp_dir.name, "prog_000.elf")
        elf2 = os.path.join(self._temp_dir.name, "prog_001.elf")
        for p in (elf1, elf2):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

        fixture = UvmTestFixture(sim_binary_path=fake_sim)
        with (
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
                ),
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.parse_elf_symbols",
                    return_value=(0x0, {}, {}),
                ),
                patch.dict(
                    os.environ,
                    {"TEST_UNDECLARED_OUTPUTS_DIR": self._temp_dir.name},
                ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await fixture.run_batch([elf1, elf2], timeout_sec=0.2)

        msg = str(ctx.exception)
        self.assertIn("completed=1/2, current_elf=prog_001.elf", msg)
        self.assertIn("Full simulation log dumped to:", msg)
        dump_path = msg.split("Full simulation log dumped to:", 1)[1].strip()
        with open(dump_path, "r", encoding="utf-8") as df:
            dumped = df.read()
        self.assertIn("LAST_GOOD_LINE_BEFORE_HANG", dumped)

    async def test_persistent_worker_reused_across_runs(self):
        fake_sim = os.path.join(self._temp_dir.name, "fake_simv.py")
        with open(fake_sim, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import struct, sys\n"
                "fifo_path = [a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('+REGRESSION_LIST=')][0]\n"
                "with open(fifo_path, 'r', encoding='utf-8') as fifo:\n"
                "    for idx, line in enumerate(fifo, start=1):\n"
                "        parts = line.strip().split()\n"
                "        if not parts or parts[0] == 'QUIT':\n"
                "            break\n"
                "        tid, dump_file = parts[5], parts[8]\n"
                "        if dump_file != 'NONE':\n"
                "            with open(dump_file, 'wb') as df:\n"
                "                df.write(struct.pack('<QII', 0x1000, 4, 100 + idx))\n"
                "        print(f'--- STARTING TEST: {tid} ---', flush=True)\n"
                "        print(f'Cycle count: {idx * 10}', flush=True)\n"
                "        print('tohost write detected: 1', flush=True)\n"
                "        print('** UVM TEST PASSED **', flush=True)\n"
                "        print('--- FINISHED TEST: ' + tid + ' ---', flush=True)\n"
            )
        os.chmod(fake_sim, 0o755)

        elf_path = os.path.join(self._temp_dir.name, "test.elf")
        with open(elf_path, "wb") as f:
            f.write(b"\x7fELF")

        fixture = UvmTestFixture(sim_binary_path=fake_sim)
        fixture.elf_path = elf_path
        fixture.entry_point = 0x100
        fixture.tohost_addr = 0x2000
        fixture.symbols = {"out": 0x1000}

        try:
            with patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
            ):
                self.assertTrue(await fixture.run_to_halt())
                self.assertEqual(fixture.get_cycle_count(), 10)
                self.assertEqual(await fixture.read_word("out"), 101)

                self.assertTrue(await fixture.run_to_halt())
                self.assertEqual(fixture.get_cycle_count(), 20)
                self.assertEqual(await fixture.read_word("out"), 102)
        finally:
            _shutdown_all_workers()

    async def test_lsu_mem_check_default_on_and_opt_out_oneshot_and_batch(
        self
    ):
        elf1 = os.path.join(self._temp_dir.name, "prog_000.elf")
        elf2 = os.path.join(self._temp_dir.name, "prog_001.elf")
        for p in (elf1, elf2):
            with open(p, "wb") as f:
                f.write(b"\x7fELF")

        captured_cmds: list[tuple[str, ...]] = []

        async def fake_exec(*cmd, **_kwargs):
            captured_cmds.append(cmd)
            mock_proc = MagicMock()
            mock_proc.returncode = 0
            if any(a.startswith("+REGRESSION_LIST=") for a in cmd):
                log = (
                    "--- STARTING TEST: prog_000.elf ---\n"
                    "** UVM TEST PASSED **\n"
                    "--- FINISHED TEST: prog_000.elf ---\n"
                    "--- STARTING TEST: prog_001.elf ---\n"
                    "** UVM TEST PASSED **\n"
                    "--- FINISHED TEST: prog_001.elf ---\n"
                    "REGRESSION COMPLETE. Passed: 2/2\n"
                )
            else:
                log = "** UVM TEST PASSED **\n"
            mock_proc.communicate = AsyncMock(
                return_value=(log.encode("utf-8"), b"")
            )
            return mock_proc

        with (
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
                ),
                patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.parse_elf_symbols",
                    return_value=(0x0, {}, {}),
                ),
                patch(
                    "asyncio.create_subprocess_exec",
                    side_effect=fake_exec,
                ),
        ):
            # 1. Default (env unset): +COSIM_LSU_MEM_CHECK=1 is passed.
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CORALFLOW_LSU_MEM_CHECK", None)
                fixture = UvmTestFixture(sim_binary_path="/bin/simv")
                fixture.elf_path = elf1
                self.assertTrue(await fixture.run_to_halt())
                self.assertIn("+COSIM_LSU_MEM_CHECK=1", captured_cmds[-1])

                self.assertTrue(await fixture.run_batch([elf1, elf2]))
                self.assertIn("+COSIM_LSU_MEM_CHECK=1", captured_cmds[-1])

            # 2. Case-insensitive truthy env values keep checking enabled.
            for truthy in ("TRUE", "True", "true", "YES", "on", "1"):
                with patch.dict(os.environ,
                                {"CORALFLOW_LSU_MEM_CHECK": truthy}):
                    fixture = UvmTestFixture(sim_binary_path="/bin/simv")
                    fixture.elf_path = elf1
                    self.assertTrue(await fixture.run_to_halt())
                    self.assertIn("+COSIM_LSU_MEM_CHECK=1", captured_cmds[-1])

            # 3. Disabled via CORALFLOW_LSU_MEM_CHECK=0: +COSIM_LSU_MEM_CHECK=0 is passed.
            with patch.dict(os.environ, {"CORALFLOW_LSU_MEM_CHECK": "0"}):
                fixture = UvmTestFixture(sim_binary_path="/bin/simv")
                fixture.elf_path = elf1
                self.assertTrue(await fixture.run_to_halt())
                self.assertIn("+COSIM_LSU_MEM_CHECK=0", captured_cmds[-1])

                self.assertTrue(await fixture.run_batch([elf1, elf2]))
                self.assertIn("+COSIM_LSU_MEM_CHECK=0", captured_cmds[-1])

            # 4. Disabled via constructor kwarg lsu_mem_check=False.
            with patch.dict(os.environ, {"CORALFLOW_LSU_MEM_CHECK": "1"}):
                fixture = UvmTestFixture(
                    sim_binary_path="/bin/simv", lsu_mem_check=False
                )
                fixture.elf_path = elf1
                self.assertTrue(await fixture.run_to_halt())
                self.assertIn("+COSIM_LSU_MEM_CHECK=0", captured_cmds[-1])

    async def test_persistent_worker_passes_lsu_mem_check_plusarg(self):
        args_log = os.path.join(self._temp_dir.name, "worker_args.txt")
        fake_sim = os.path.join(self._temp_dir.name, "fake_simv_lsu.py")
        with open(fake_sim, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                f"with open({args_log!r}, 'a', encoding='utf-8') as af:\n"
                "    af.write(' '.join(sys.argv[1:]) + '\\n')\n"
                "fifo_path = [a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('+REGRESSION_LIST=')][0]\n"
                "with open(fifo_path, 'r', encoding='utf-8') as fifo:\n"
                "    for line in fifo:\n"
                "        parts = line.strip().split()\n"
                "        if not parts or parts[0] == 'QUIT':\n"
                "            break\n"
                "        tid = parts[5]\n"
                "        print(f'--- STARTING TEST: {tid} ---', flush=True)\n"
                "        print('** UVM TEST PASSED **', flush=True)\n"
                "        print('--- FINISHED TEST: ' + tid + ' ---', flush=True)\n"
            )
        os.chmod(fake_sim, 0o755)

        elf_path = os.path.join(self._temp_dir.name, "test.elf")
        with open(elf_path, "wb") as f:
            f.write(b"\x7fELF")

        try:
            with patch(
                    "coralnpu_test_utils.sim_backends.uvm_test_fixture.resolve_runfile_path",
                    side_effect=lambda p: str(p),
            ):
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("CORALFLOW_LSU_MEM_CHECK", None)
                    default_fixture = UvmTestFixture(sim_binary_path=fake_sim)
                    default_fixture.elf_path = elf_path
                    self.assertTrue(await default_fixture.run_to_halt())

                with patch.dict(os.environ, {"CORALFLOW_LSU_MEM_CHECK": "0"}):
                    off_fixture = UvmTestFixture(sim_binary_path=fake_sim)
                    off_fixture.elf_path = elf_path
                    self.assertTrue(await off_fixture.run_to_halt())

            with open(args_log, "r", encoding="utf-8") as af:
                lines = [ln.strip() for ln in af.readlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("+COSIM_LSU_MEM_CHECK=1", lines[0])
            self.assertIn("+COSIM_LSU_MEM_CHECK=0", lines[1])
        finally:
            _shutdown_all_workers()


class TestFpgaTestFixture(unittest.TestCase):
    """Tests for FpgaTestFixture."""

    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.FtdiSpiMaster")
    def setUp(self, mock_ftdi_cls):
        self.mock_spi = mock_ftdi_cls.return_value
        self.fixture = FpgaTestFixture(
            usb_serial="Nexus-FTDI-12",
            csr_base_addr=0x30000,
            auto_recovery=False,
        )

    def test_resolve_address(self):
        self.assertEqual(
            self.fixture.resolve_address(0x1000, offset=4), 0x1004
        )
        self.fixture.symbols["test_sym"] = 0x5000
        self.assertEqual(
            self.fixture.resolve_address("test_sym", offset=8), 0x5008
        )
        with self.assertRaises(ValueError):
            self.fixture.resolve_address("unknown_symbol")

    def test_check_memory_accessible(self):
        self.mock_spi.read_word.side_effect = [0x12345678, 0x5A5A5A5A]
        self.assertTrue(
            self.fixture.check_memory_accessible(
                0x80000000, pattern=0x5A5A5A5A
            )
        )

        self.mock_spi.read_word.side_effect = [0x12345678, 0xDEADBEEF]
        self.assertFalse(
            self.fixture.check_memory_accessible(
                0x80000000, pattern=0x5A5A5A5A
            )
        )

    def test_write_and_read_numpy(self):
        self.fixture.symbols["input_data"] = 0x4000
        self.fixture.symbol_sizes["input_data"] = 16
        input_arr = np.array([1, 2, 3, 4], dtype=np.int32)

        expected_write_to = FpgaTestFixture.calculate_write_timeout(
            len(input_arr.tobytes())
        )
        self.fixture.write("input_data", input_arr)
        self.mock_spi.load_data.assert_called_with(
            input_arr.tobytes(), 0x4000, timeout=expected_write_to
        )

        self.fixture.write("input_data", input_arr, timeout=45.0)
        self.mock_spi.load_data.assert_called_with(
            input_arr.tobytes(), 0x4000, timeout=45.0
        )

        expected_read_to = FpgaTestFixture.calculate_read_timeout(16)
        self.mock_spi.read_data.return_value = input_arr.tobytes()
        read_arr = self.fixture.read(
            "input_data", dtype=np.int32, shape=(2, 2)
        )
        self.mock_spi.read_data.assert_called_with(
            0x4000, 16, timeout=expected_read_to
        )
        np.testing.assert_array_equal(read_arr, input_arr.reshape((2, 2)))

        self.fixture.read(
            "input_data", dtype=np.int32, shape=(2, 2), timeout=60.0
        )
        self.mock_spi.read_data.assert_called_with(0x4000, 16, timeout=60.0)

    def test_write_and_read_scalars(self):
        self.fixture.symbols["test_var"] = 0x6000
        self.fixture.write("test_var", 42)
        self.mock_spi.write_word.assert_called_with(0x6000, 42)

        self.mock_spi.read_word.return_value = 42
        self.assertEqual(self.fixture.read_word("test_var"), 42)

    def test_read_word(self):
        self.fixture.symbols["status_reg"] = 0x00100004
        self.mock_spi.read_word.return_value = 0x12345678
        res = self.fixture.read_word("status_reg")
        self.assertEqual(res, 0x12345678)
        self.mock_spi.read_word.assert_called_with(0x00100004)

        self.mock_spi.read_word.return_value = 0xCAFEBABE
        self.assertEqual(self.fixture.read_word(0x40001000), 0xCAFEBABE)
        self.mock_spi.read_word.assert_called_with(0x40001000)

    def test_write_ptr(self):
        self.fixture.symbols["ptr_var"] = 0x5000
        self.fixture.symbols["data_buf"] = 0x80000000
        self.fixture.write_ptr("ptr_var", "data_buf", offset=16)
        self.mock_spi.write_word.assert_called_with(0x5000, 0x80000010)

    def test_run_to_halt(self):
        self.fixture.entry_point = 0x1000
        self.mock_spi.poll_for_halt.return_value = True
        self.assertTrue(self.fixture.run_to_halt(timeout_sec=10.0))
        self.mock_spi.set_entry_point.assert_called_once_with(0x1000)
        self.mock_spi.start_core.assert_called_once()
        self.mock_spi.poll_for_halt.assert_called_once_with(timeout=10.0)

        self.mock_spi.poll_for_halt.return_value = False
        with self.assertRaises(TimeoutError):
            self.fixture.run_to_halt(timeout_sec=5.0)

    def test_reset_hardware(self):
        self.fixture.reset_hardware()
        self.mock_spi.soft_reset.assert_called_once()
        self.fixture.soft_reset()
        self.assertEqual(self.mock_spi.soft_reset.call_count, 2)

    def test_get_core_frequency(self):
        # 1. Hardware read succeeds with 30 MHz (e.g. matrix highmem bitstream)
        self.mock_spi.read_word.side_effect = (
            lambda addr: 0x434C4B54
            if addr == 0x40001000 else (30 if addr == 0x40001004 else 0)
        )
        self.assertEqual(self.fixture.get_core_frequency_mhz(), 30)
        self.assertEqual(self.fixture.get_core_frequency_hz(), 30_000_000)

        # 2. Hardware read succeeds with 50 MHz (e.g. vector bitstream)
        self.mock_spi.read_word.side_effect = (
            lambda addr: 0x434C4B54
            if addr == 0x40001000 else (50 if addr == 0x40001004 else 0)
        )
        self.assertEqual(self.fixture.get_core_frequency_mhz(), 50)
        self.assertEqual(self.fixture.get_core_frequency_hz(), 50_000_000)

        # 3. Hardware read fails: falls back to default 50 MHz
        self.mock_spi.read_word.side_effect = RuntimeError("SPI read failed")
        self.assertEqual(self.fixture.get_core_frequency_mhz(), 50)
        self.assertEqual(self.fixture.get_core_frequency_hz(), 50_000_000)

    def test_calculate_transfer_timeout(self):
        self.assertAlmostEqual(
            FpgaTestFixture.calculate_write_timeout(0), 10.0
        )
        self.assertAlmostEqual(
            FpgaTestFixture.calculate_write_timeout(2_000_000), 12.0
        )
        self.assertAlmostEqual(
            FpgaTestFixture.calculate_write_timeout(10_000_000), 20.0
        )

        self.assertAlmostEqual(FpgaTestFixture.calculate_read_timeout(0), 10.0)
        self.assertAlmostEqual(
            FpgaTestFixture.calculate_read_timeout(500_000), 12.0
        )
        self.assertAlmostEqual(
            FpgaTestFixture.calculate_read_timeout(5_000_000), 30.0
        )

    def test_get_cycle_count(self):
        self.fixture.symbols["cycle_count"] = 0x1000
        self.mock_spi.read_word.return_value = 12345
        self.assertEqual(self.fixture.get_cycle_count(), 12345)

    def test_resolve_path_xlen(self):
        with (
                patch.dict("os.environ", {"TEST_XLEN": "64"}),
                patch("os.path.exists") as mock_exists,
        ):
            mock_exists.side_effect = lambda p: p == "/path/to/binary_64.elf"
            resolved = resolve_runfile_path("/path/to/binary.elf")
            self.assertEqual(resolved, "/path/to/binary_64.elf")

        with (
                patch.dict("os.environ", {"TEST_XLEN": "32"}),
                patch("os.path.exists") as mock_exists,
        ):
            mock_exists.side_effect = lambda p: p == "/path/to/binary.elf"
            resolved = resolve_runfile_path("/path/to/binary.elf")
            self.assertEqual(resolved, "/path/to/binary.elf")

    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.FtdiSpiMaster")
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.get_elf_dtcm_origin"
    )
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.parse_elf_symbols"
    )
    @patch("os.path.exists", return_value=True)
    def test_load_elf_layout_mismatch_highmem_raises(
        self, mock_exists, mock_parse, mock_dtcm, mock_ftdi_cls
    ):
        highmem_fixture = FpgaTestFixture(
            usb_serial="Nexus-FTDI-12",
            highmem=True,
            auto_recovery=False,
        )
        mock_dtcm.return_value = 0x00010000  # Lowmem DTCM base

        with self.assertRaises(ValueError) as ctx:
            highmem_fixture.load_elf_and_lookup_symbols("rvv_add.elf")
        self.assertIn("Memory layout mismatch", str(ctx.exception))
        self.assertIn("LOWMEM", str(ctx.exception))

    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.FtdiSpiMaster")
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.get_elf_dtcm_origin"
    )
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.parse_elf_symbols"
    )
    @patch("os.path.exists", return_value=True)
    def test_load_elf_layout_mismatch_lowmem_raises(
        self, mock_exists, mock_parse, mock_dtcm, mock_ftdi_cls
    ):
        lowmem_fixture = FpgaTestFixture(
            usb_serial="Nexus-FTDI-12",
            highmem=False,
            auto_recovery=False,
        )
        mock_dtcm.return_value = 0x00100000  # Highmem DTCM base

        with self.assertRaises(ValueError) as ctx:
            lowmem_fixture.load_elf_and_lookup_symbols(
                "rvv_matmul_highmem.elf"
            )
        self.assertIn("Memory layout mismatch", str(ctx.exception))
        self.assertIn("HIGHMEM", str(ctx.exception))

    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.FtdiSpiMaster")
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.get_elf_dtcm_origin"
    )
    @patch(
        "coralnpu_test_utils.sim_backends.fpga_test_fixture.parse_elf_symbols"
    )
    @patch("os.path.exists", return_value=True)
    def test_load_elf_layout_match_succeeds(
        self, mock_exists, mock_parse, mock_dtcm, mock_ftdi_cls
    ):
        highmem_fixture = FpgaTestFixture(
            usb_serial="Nexus-FTDI-12",
            highmem=True,
            auto_recovery=False,
        )
        mock_dtcm.return_value = 0x00100000  # Highmem DTCM base
        mock_parse.return_value = (0x0, {"lhs": 0x00100000}, {"lhs": 64})

        syms = highmem_fixture.load_elf_and_lookup_symbols(
            "rvv_matmul_highmem.elf"
        )
        self.assertIn("lhs", syms)
        highmem_fixture.spi_master.load_elf.assert_called_once()

    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.WideSpiMaster")
    @patch("coralnpu_test_utils.sim_backends.fpga_test_fixture.FtdiSpiMaster")
    def test_opt_in_som_transport_and_ddr_helpers(
        self, mock_ftdi_cls, mock_wide_cls
    ):
        # Opt-in som_host uses WideSpiMaster without constructing FtdiSpiMaster.
        mock_wide = MagicMock()
        mock_wide.read_word.return_value = (34 << 16) | (64 << 8) | 0x5
        mock_wide_cls.return_value = mock_wide

        som_fixture = FpgaTestFixture.create(som_host="nexus09", highmem=True)
        mock_wide_cls.assert_called_once_with(
            som_host="nexus09", csr_base_addr=0x200000
        )
        mock_ftdi_cls.assert_not_called()

        st = som_fixture.wait_for_ddr_ready(timeout_sec=1.0, poll_interval=0.0)
        self.assertTrue(st["ready"])
        self.assertEqual(st["ddr_width_bytes"], 64)
        self.assertEqual(st["ddr_addr_bits"], 34)

        som_fixture.set_ddr_bank(5, slverr_mode=True)
        mock_wide.write_word.assert_called_with(0x4000_1014, 0x105)
        with self.assertRaises(ValueError):
            som_fixture.set_ddr_bank(8)


class TestUvmCoverageSession(unittest.TestCase):
    """Tests Verilator and VCS coverage session management in UvmTestFixture."""

    def test_verilator_multipart_merge_and_metadata(self):
        import json

        session = _UvmCoverageSession()
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {
                "CORALFLOW_RTL_COVERAGE": "all",
                "TEST_UNDECLARED_OUTPUTS_DIR": tmpdir,
                "TEST_TARGET": "//tests/isg:isg_regression_uvm",
                "CORALFLOW_DECLARED_TOPLEVEL": "CoreMiniAxi",
            }
            with patch.dict(os.environ, env, clear=False):
                args1 = session.prepare_args("/path/to/uvm_sim_verilator_vme")
                args2 = session.prepare_args("/path/to/uvm_sim_verilator_vme")
                self.assertEqual(len(args1), 1)
                self.assertEqual(len(args2), 1)
                part1 = args1[0].removeprefix("+verilator+coverage+file+")
                part2 = args2[0].removeprefix("+verilator+coverage+file+")

                # Calling finalize() before a persistent worker writes its .dat
                # must NOT drop pending part paths.
                session.finalize()
                self.assertEqual(len(session.verilator_parts), 2)

                pathlib.Path(part1).write_text(
                    "# SystemC::Coverage-3\n"
                    "C '\x01f\x02Lsu.sv\x01l\x0210\x01t\x02line\x01' 3\n"
                    "C '\x01f\x02Lsu.sv\x01l\x0220\x01t\x02line\x01' 0\n",
                    encoding="utf-8",
                )
                pathlib.Path(part2).write_text(
                    "# SystemC::Coverage-3\n"
                    "C '\x01f\x02Lsu.sv\x01l\x0210\x01t\x02line\x01' 5\n"
                    "C '\x01f\x02Lsu.sv\x01l\x0220\x01t\x02line\x01' 2\n",
                    encoding="utf-8",
                )
                session.finalize()

                merged_path = pathlib.Path(tmpdir) / "coverage.dat"
                meta_path = pathlib.Path(tmpdir) / "coverage_meta.json"
                self.assertTrue(merged_path.exists())
                self.assertTrue(meta_path.exists())
                self.assertFalse(pathlib.Path(part1).exists())
                self.assertFalse(pathlib.Path(part2).exists())

                merged_text = merged_path.read_text(encoding="utf-8")
                self.assertIn("l\x0210\x01t\x02line\x01' 8", merged_text)
                self.assertIn("l\x0220\x01t\x02line\x01' 2", merged_text)

                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                self.assertEqual(meta["simulator"], "verilator")
                self.assertEqual(meta["backend"], "uvm")
                self.assertEqual(
                    meta["model_label"], "//tests/uvm:uvm_sim_verilator_vme"
                )
                self.assertEqual(meta["prod_toplevel"], "VmeCoreMiniAxi")
                self.assertEqual(meta["declared_toplevel"], "CoreMiniAxi")
                self.assertEqual(meta["artifact"], "coverage.dat")

    def test_vcs_vdb_copy_and_shard_metadata(self):
        import json

        session = _UvmCoverageSession()
        with tempfile.TemporaryDirectory() as tmpdir:
            sim_dir = pathlib.Path(tmpdir) / "sim"
            out_dir = pathlib.Path(tmpdir) / "out"
            sim_dir.mkdir()
            sim_bin = sim_dir / "uvm_sim_vcs"
            sim_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            static_vdb = sim_dir / "uvm_sim_vcs_simv.vdb"
            (static_vdb / "snps").mkdir(parents=True)
            (static_vdb / "snps" / "shape.db").write_text(
                "shape", encoding="utf-8"
            )

            env = {
                "CORALFLOW_RTL_COVERAGE": "line",
                "TEST_UNDECLARED_OUTPUTS_DIR": str(out_dir),
                "TEST_TARGET": "//tests/cocotb:rvv_test_uvm",
                "TEST_SHARD_INDEX": "2",
            }
            with patch.dict(os.environ, env, clear=False):
                args = session.prepare_args(str(sim_bin))
                self.assertIn("-cm", args)
                self.assertIn("line", args)
                self.assertIn("-cm_dir", args)
                session.finalize()

                vdb_out = out_dir / "cov_shard_2.vdb"
                meta_path = out_dir / "coverage_meta_shard_2.json"
                self.assertTrue((vdb_out / "snps" / "shape.db").exists())
                self.assertTrue(meta_path.exists())
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                self.assertEqual(meta["simulator"], "vcs")
                self.assertEqual(
                    meta["model_label"], "//tests/uvm:uvm_sim_vcs"
                )
                self.assertEqual(meta["prod_toplevel"], "RvvCoreMiniAxi")
                self.assertEqual(meta["shard_index"], 2)

    def test_merge_verilator_dat_deduplicates_passthrough_lines(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            out = root / "coverage.dat"
            p1 = root / "p1.dat"
            p2 = root / "p2.dat"
            p3 = root / "p3.dat"
            p1.write_text(
                "# SystemC::Coverage-3\n"
                "# meta-a\n"
                "# meta-b\n"
                "C 'k1' 1\n",
                encoding="utf-8",
            )
            p2.write_text(
                "# SystemC::Coverage-3\n"
                "# meta-a\n"
                "# meta-c\n"
                "C 'k1' 2\n",
                encoding="utf-8",
            )
            p3.write_text(
                "# SystemC::Coverage-3\n"
                "# meta-b\n"
                "C 'k1' 4\n",
                encoding="utf-8",
            )
            self.assertTrue(
                merge_verilator_dat_files([str(p1), str(p2)], str(out))
            )
            self.assertTrue(
                merge_verilator_dat_files([str(out), str(p3)], str(out))
            )
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                [l for l in lines if l.startswith("# meta-")],
                ["# meta-a", "# meta-b", "# meta-c"],
            )
            self.assertIn("C 'k1' 7", lines)

    def test_vcs_vdb_realpath_fallback_and_missing_vdb_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            real_dir = root / "real"
            link_dir = root / "runfiles"
            out_dir = root / "out"
            real_dir.mkdir()
            link_dir.mkdir()
            real_bin = real_dir / "uvm_sim_vcs"
            real_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            real_vdb = real_dir / "uvm_sim_vcs_simv.vdb"
            (real_vdb / "snps").mkdir(parents=True)
            (real_vdb / "snps" / "shape.db").write_text("s", encoding="utf-8")
            link_bin = link_dir / "uvm_sim_vcs"
            link_bin.symlink_to(real_bin)

            env = {
                "CORALFLOW_RTL_COVERAGE": "line",
                "TEST_UNDECLARED_OUTPUTS_DIR": str(out_dir),
                "TEST_TARGET": "//tests/cocotb:rvv_test_uvm",
            }
            with patch.dict(os.environ, env, clear=False):
                # 1. Symlinked binary falls back to realpath + '_simv.vdb'.
                session = _UvmCoverageSession()
                args = session.prepare_args(str(link_bin))
                self.assertIn("-cm_dir", args)
                self.assertTrue(
                    (out_dir / "cov.vdb" / "snps" / "shape.db").exists()
                )

                # 2. Missing static .vdb fails fast with FileNotFoundError.
                missing_bin = root / "no_vdb" / "uvm_sim_vcs"
                missing_bin.parent.mkdir()
                missing_bin.write_text("#!/bin/sh\n", encoding="utf-8")
                bad_session = _UvmCoverageSession()
                with self.assertRaises(FileNotFoundError):
                    bad_session.prepare_args(str(missing_bin))

                # 3. Empty static .vdb (without snps/ contents) also fails fast.
                empty_vdb = missing_bin.parent / "uvm_sim_vcs_simv.vdb"
                empty_vdb.mkdir()
                empty_session = _UvmCoverageSession()
                with self.assertRaises(FileNotFoundError):
                    empty_session.prepare_args(str(missing_bin))

    def test_copy_writable_tree_readonly_dst_exec_bit_and_symlinks(self):
        import stat as stat_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            src = root / "src"
            dst = root / "dst"
            (src / "sub").mkdir(parents=True)
            exe_file = src / "sub" / "tool.sh"
            exe_file.write_text("#!/bin/sh\n", encoding="utf-8")
            exe_file.chmod(0o555)
            data_file = src / "sub" / "data.txt"
            data_file.write_text("v2", encoding="utf-8")
            data_file.chmod(0o444)
            os.symlink("/nonexistent/dangling_target", src / "dangling_link")

            # Pre-populate dst with read-only files & directory (0o444/0o555).
            (dst / "sub").mkdir(parents=True)
            old_data = dst / "sub" / "data.txt"
            old_data.write_text("v1", encoding="utf-8")
            old_data.chmod(0o444)
            (dst / "sub").chmod(0o555)
            dst.chmod(0o555)

            try:
                _copy_writable_tree(str(src), str(dst))
                self.assertEqual((dst / "sub" / "data.txt").read_text(), "v2")
                self.assertTrue(
                    bool((dst / "sub" / "tool.sh").stat().st_mode
                         & stat_mod.S_IXUSR),
                    "Executable bit must be preserved",
                )
                self.assertTrue(
                    bool((dst / "sub" / "tool.sh").stat().st_mode
                         & stat_mod.S_IWUSR),
                    "Owner write bit must be added",
                )
                self.assertTrue((dst / "dangling_link").is_symlink())
            finally:
                for p in (dst, dst / "sub", dst / "sub" / "data.txt",
                          dst / "sub" / "tool.sh"):
                    if p.exists() and not p.is_symlink():
                        p.chmod(0o755 if p.is_dir() else 0o644)

    def test_persistent_worker_timeout_kills_immediately_without_graceful_wait(
        self,
    ):
        r_fd, w_fd = os.pipe()
        os.set_blocking(r_fd, False)
        fake_stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc = MagicMock()
        fake_proc.stdout = fake_stdout
        fake_proc.poll.return_value = None
        wait_timeouts = []

        def fake_wait(timeout=None):
            wait_timeouts.append(timeout)
            return -9

        fake_proc.wait.side_effect = fake_wait

        with tempfile.TemporaryDirectory() as tmpdir:
            elf = pathlib.Path(tmpdir) / "test.elf"
            elf.write_bytes(b"\x7fELF")
            worker = _PersistentUvmWorker("/fake/uvm_sim_verilator")
            with (
                    patch.dict(
                        os.environ,
                        {"CORALFLOW_RTL_COVERAGE": "all"},
                        clear=False,
                    ),
                    patch(
                        "coralnpu_test_utils.sim_backends.uvm_test_fixture.subprocess.Popen",
                        return_value=fake_proc,
                    ),
            ):
                try:
                    with self.assertRaises(TimeoutError):
                        worker.run_test(
                            elf_path=str(elf),
                            entry_point=0,
                            tohost_addr=0,
                            timeout_sec=0.05,
                            timeout_cycles=100,
                            halt_on_wfi=True,
                            patch_file=None,
                            dump_file=None,
                        )
                finally:
                    os.close(w_fd)
            fake_proc.kill.assert_called_once()
            self.assertEqual(
                wait_timeouts,
                [None],
                f"Timeout close must kill immediately without graceful wait: {wait_timeouts}",
            )


if __name__ == "__main__":
    unittest.main()
