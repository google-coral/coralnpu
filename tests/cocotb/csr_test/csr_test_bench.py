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

from bazel_tools.tools.python.runfiles import runfiles
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test
import numpy as np


@coralflow_test
async def csr_read_write_test(fixture):
    """Test CSR read/write operations."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/csr_test/csr_test_program.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(elf_path, ["csr_results"])
    await fixture.run_to_halt()

    results_bytes = await fixture.read("csr_results", 11 * 4)
    results = results_bytes.view(np.uint32)

    test_1_write = int(results[0])
    test_1_read = int(results[1])
    test_2_write = int(results[2])
    test_2_read = int(results[3])
    test_3_write = int(results[4])
    test_3_read = int(results[5])
    test_4_write = int(results[6])
    test_4_read = int(results[7])
    test_5_write = int(results[8])
    test_5_read = int(results[9])
    test_status = int(results[10])

    assert (test_1_read & test_1_write) == test_1_write, (
        f"Test 1 failed: 0x{test_1_write:08x} != 0x{test_1_read:08x}"
    )
    assert (test_2_read & test_2_write) == test_2_write, (
        f"Test 2 failed: 0x{test_2_write:08x} != 0x{test_2_read:08x}"
    )
    assert (test_3_read & test_3_write) == test_3_write, (
        f"Test 3 failed: 0x{test_3_write:08x} != 0x{test_3_read:08x}"
    )
    assert test_4_read == 0x00000000, (
        f"Test 4 failed: 0x{test_4_write:08x} != 0x{test_4_read:08x}"
    )
    assert test_5_read == (test_5_write & ~0x3), (
        f"Test 5 failed: 0x{test_5_write:08x} != 0x{test_5_read:08x}"
    )
    assert test_status == 0, "CSR test failed in program"


@coralflow_test
async def csr_mcountinhibit_test(fixture):
    """Test mcountinhibit WARL behavior and mcycle/minstret counter gating."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/csr_test/csr_mcountinhibit_program.elf"
    )
    if not elf_path:
        raise ValueError("Could not find csr_mcountinhibit_program.elf.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["mcountinhibit_results"]
    )
    await fixture.run_to_halt()
    assert not fixture.fault(), "Unexpected fault during mcountinhibit test"

    results = (await fixture.read("mcountinhibit_results",
                                  9 * 4)).view(np.uint32)
    reset_val = int(results[0])
    warl_val = int(results[1])
    cy_inhibit_lo = int(results[2])
    cy_inhibit_hi = int(results[3])
    ir_delta_cy_inh = int(results[4])
    ir_delta_ir_inh = int(results[5])
    cy_delta_ir_inh = int(results[6])
    resume_cy_delta = int(results[7])
    resume_ir_delta = int(results[8])

    assert reset_val == 0, f"Expected reset mcountinhibit=0, got 0x{reset_val:x}"
    assert warl_val == 0x5, (
        f"Expected WARL mcountinhibit=0x5, got 0x{warl_val:08x}"
    )
    assert cy_inhibit_lo == 0xFFFFFFFE and cy_inhibit_hi == 0x7, (
        f"Expected frozen mcycle=0x7_fffffffe, got 0x{cy_inhibit_hi:x}_{cy_inhibit_lo:08x}"
    )
    assert ir_delta_cy_inh >= 5, (
        f"Expected minstret to advance (>=5) when IR=0, got {ir_delta_cy_inh}"
    )
    assert ir_delta_ir_inh == 0, (
        f"Expected minstret delta=0 when IR=1, got {ir_delta_ir_inh}"
    )
    assert cy_delta_ir_inh > 0, (
        f"Expected mcycle to advance when CY=0, got {cy_delta_ir_inh}"
    )
    assert resume_cy_delta > 0 and resume_ir_delta >= 5, (
        f"Expected counters to resume (cy={resume_cy_delta}, ir={resume_ir_delta})"
    )


@coralflow_test
async def csr_readonly_shadow_test(fixture):
    """Test read-only shadow CSRs (cycle, cycleh, instret, instreth) and illegal write/time traps."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/csr_test/csr_readonly_shadow_program.elf"
    )
    if not elf_path:
        raise ValueError("Could not find csr_readonly_shadow_program.elf.")

    await fixture.load_elf_and_lookup_symbols(elf_path, ["shadow_csr_results"])
    await fixture.run_to_halt()
    assert not fixture.fault(
    ), "Unexpected fault during readonly shadow CSR test"

    results = (await fixture.read("shadow_csr_results",
                                  10 * 4)).view(np.uint32)
    cycle_lo = int(results[0])
    cycle_hi = int(results[1])
    instret_lo = int(results[2])
    instret_hi = int(results[3])
    live_cy_delta = int(results[4])
    live_ir_delta = int(results[5])
    trap_count = int(results[6])
    bad_mcause_mask = int(results[7])
    post_trap_cy = int(results[8])
    post_trap_ir = int(results[9])

    assert cycle_lo == 0x55667788 and cycle_hi == 0x11223344, (
        f"Expected cycleh:cycle=0x11223344_55667788, got 0x{cycle_hi:08x}_{cycle_lo:08x}"
    )
    assert instret_lo == 0xDDEEFF00 and instret_hi == 0x99AABBCC, (
        f"Expected instreth:instret=0x99aabbcc_ddeeff00, got 0x{instret_hi:08x}_{instret_lo:08x}"
    )
    assert live_cy_delta > 0 and live_ir_delta >= 5, (
        f"Expected live shadow deltas >0 / >=5, got cy={live_cy_delta}, ir={live_ir_delta}"
    )
    assert trap_count == 10 and bad_mcause_mask == 0, (
        f"Expected 10 illegal-instruction traps (mcause=2), got count={trap_count}, bad={bad_mcause_mask}"
    )
    assert post_trap_cy == 0x55667788 and post_trap_ir == 0xDDEEFF00, (
        f"Expected trapped shadow writes to leave counters intact, got cy=0x{post_trap_cy:08x}, ir=0x{post_trap_ir:08x}"
    )


if __name__ == "__main__":
    coralflow_main()
