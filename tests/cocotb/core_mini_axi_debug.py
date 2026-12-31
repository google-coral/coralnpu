# Copyright 2025 Google LLC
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

from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test
import random

from cocotb.triggers import ClockCycles
from coralnpu_test_utils.core_mini_axi_interface import CoreMiniAxiInterface, DmCmdType, DmRspOp
from coralnpu_test_utils.core_mini_axi_pyocd_gdbserver import CoreMiniAxiGDBServer
from bazel_tools.tools.python.runfiles import runfiles


@coralflow_test
async def core_mini_axi_debug_gdbserver(fixture):
    core_mini_axi = fixture.core_mini_axi

    gdbserver = CoreMiniAxiGDBServer(core_mini_axi)
    r = runfiles.Create()

    # Just poke some FPU register.
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/registers.elf"),
              "rb") as f:
        cmds = [
            "info reg f0",
        ]
        assert await gdbserver.run(f, cmds)

    # Test which calls memcpy through a function pointer.
    # Ensure we correctly break in memcpy.
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/fptr.elf"), "rb") as f:
        memcpy = core_mini_axi.lookup_symbol(f, "memcpy")
        cmds = [
            f"break *{hex(memcpy)}",
            "continue",
            f"if $pc != {hex(memcpy)}",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

    # Test which calls a computation function repeatedly.
    # Check the result of the second iteration, which should be 5.
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/math.elf"), "rb") as f:
        cmds = [
            f"break math",
            "continue",
            "continue",
            "delete",
            "finish",
            "if $a0 != 5",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

    # Set and continue to a breakpoint, and then single step.
    # This step should cause the PC to change.
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/math.elf"), "rb") as f:
        cmds = [
            f"break math",
            "continue",
            "set $bpc = $pc",
            "stepi",
            "if $bpc == $pc",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

    # Set and continue to a breakpoint, and single step.
    # The breakpointed function is an infinite loop, so PC should not change.
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/loop.elf"), "rb") as f:
        cmds = [
            f"break loop",
            "continue",
            "set $bpc = $pc",
            "stepi",
            "if $bpc != $pc",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

    # Test memory writes/reads at different sizes via GDB.
    # Target DTCM at address 0x10000.
    dtcm_addr = 0x10000
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        # Test byte write/read
        cmds = [
            f"set {{unsigned char}}{hex(dtcm_addr)} = 0xAA",
            f"if {{unsigned char}}{hex(dtcm_addr)} != 0xAA",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Test short write/read
        cmds = [
            f"set {{unsigned short}}{hex(dtcm_addr)} = 0xBBCC",
            f"if {{unsigned short}}{hex(dtcm_addr)} != 0xBBCC",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Test word write/read
        cmds = [
            f"set {{unsigned int}}{hex(dtcm_addr)} = 0xDDEEFF00",
            f"if {{unsigned int}}{hex(dtcm_addr)} != 0xDDEEFF00",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Test offset/misaligned accesses
        # Byte at offset 1 (0x10001)
        cmds = [
            f"set {{unsigned char}}{hex(dtcm_addr + 1)} = 0x55",
            f"if {{unsigned char}}{hex(dtcm_addr + 1)} != 0x55",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Short at offset 2 (0x10002) - Upper half of word
        cmds = [
            f"set {{unsigned short}}{hex(dtcm_addr + 2)} = 0x8899",
            f"if {{unsigned short}}{hex(dtcm_addr + 2)} != 0x8899",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Short at offset 1 (0x10001) - Misaligned
        # Note: This relies on the memory subsystem supporting this strobe pattern (0110).
        cmds = [
            f"set {{unsigned short}}{hex(dtcm_addr + 1)} = 0x3344",
            f"if {{unsigned short}}{hex(dtcm_addr + 1)} != 0x3344",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)

        # Test block access (7 bytes)
        # Should result in 4-byte, 2-byte, 1-byte accesses.
        # Write 0x01020304050607
        cmds = [
            f"set {{unsigned long long}}{hex(dtcm_addr)} = 0x07060504030201",
            # Verify bytes individually
            f"if {{unsigned char}}{hex(dtcm_addr)} != 0x01",
            "quit 1",
            "end",
            f"if {{unsigned char}}{hex(dtcm_addr + 4)} != 0x05",
            "quit 1",
            "end",
            f"if {{unsigned char}}{hex(dtcm_addr + 6)} != 0x07",
            "quit 1",
            "end",
        ]
        assert await gdbserver.run(f, cmds)


@coralflow_test
async def core_mini_axi_debug_dmactive(fixture):
    core_mini_axi = fixture.core_mini_axi

    # If we're not active, go ahead and become active
    dmcontrol = await core_mini_axi.dm_read(0x10)
    dmactive = dmcontrol & (1 << 0)
    if not dmactive:
        dmcontrol = dmcontrol | 1
        rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
        assert rsp["op"] == DmRspOp.SUCCESS

    # Set some random value into data0
    data0_val = random.randint(0, 2**32 - 1)
    rsp = await core_mini_axi.dm_write(0x4, data0_val)
    assert rsp["op"] == DmRspOp.SUCCESS
    data0_reg = await core_mini_axi.dm_read(0x4)
    assert (data0_reg == data0_val)

    # Push the debug module into reset
    dmcontrol = dmcontrol & ~1
    rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
    assert rsp["op"] == DmRspOp.SUCCESS
    retries = 0
    while True:
        dmcontrol = await core_mini_axi.dm_read(0x10)
        dmactive = dmcontrol & 1
        if dmactive == 0:
            break
        retries += 1
        if retries == 100:
            assert False, "Failed to set dmactive"

    # Pull the debug module out of reset
    dmcontrol = dmcontrol | 1
    rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
    assert rsp["op"] == DmRspOp.SUCCESS
    retries = 0
    while True:
        dmcontrol = await core_mini_axi.dm_read(0x10)
        dmactive = dmcontrol & 1
        if dmactive == 1:
            break
        retries += 1
        if retries == 100:
            assert False, "Failed to set dmactive"

    # This should be 0 after reset.
    data0_reg = await core_mini_axi.dm_read(0x4)
    assert (data0_reg == 0)


@coralflow_test
async def core_mini_axi_debug_probe_impl(fixture):
    # See Debug Spec 3.13 Version Detection
    core_mini_axi = fixture.core_mini_axi

    dmcontrol = await core_mini_axi.dm_read(0x10)
    dmactive = dmcontrol & (1 << 0)
    ndmreset = dmcontrol & (1 << 1)
    if dmactive == 0 or ndmreset == 1:
        retries = 0
        while True:
            # Set dmactive, clear ndmreset
            new_dmcontrol = dmcontrol | 1 & ~(1 << 1)
            rsp = await core_mini_axi.dm_write(0x10, new_dmcontrol)
            assert rsp["op"] == DmRspOp.SUCCESS
            dmcontrol = await core_mini_axi.dm_read(0x10)
            dmactive = dmcontrol & (1 << 0)
            if dmactive == 1:
                break
            retries += 1
            if retries == 100:
                assert False, "Failed to set dmactive"
    dmstatus = await core_mini_axi.dm_read(0x11)
    version = dmstatus & (2 << 0)
    # TODO(atv): Don't care about the concrete version for now, just a version.
    assert (version != 0)

    hartinfo = await core_mini_axi.dm_read(0x12)
    nscratch = (hartinfo >> 20) & 0xF
    assert (nscratch == 2)
    dataaccess = (hartinfo >> 16) & 1
    assert (dataaccess == 0)
    datasize = (hartinfo >> 12) & 0xF
    assert (datasize == 0)
    dataaddr = hartinfo & 0xFFF
    assert (dataaddr == 0x7B4)


@coralflow_test
async def core_mini_axi_debug_ndmreset(fixture):
    core_mini_axi = fixture.core_mini_axi

    dmcontrol = await core_mini_axi.dm_read(0x10)
    dmcontrol = dmcontrol | (1 << 1)
    rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
    assert rsp["op"] == DmRspOp.SUCCESS

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.execute_from(entry_point)
        wait_for_halted_asserted = False
        try:
            await core_mini_axi.wait_for_halted()
        except:
            wait_for_halted_asserted = True
        assert wait_for_halted_asserted
        dmcontrol = dmcontrol & ~(1 << 1)
        rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
        assert rsp["op"] == DmRspOp.SUCCESS
        await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_axi_debug_halt_resume(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

        await core_mini_axi.dm_request_halt()

        # Start the core so we're ungated (can we do something better here?)
        await core_mini_axi.execute_from(entry_point)

        # Probe for halted
        await core_mini_axi.dm_wait_for_halted()
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert (dcsr_cause == 3)

        await ClockCycles(core_mini_axi.dut.io_aclk, 1000)
        # We are halted via debug, so the program should not have executed.
        assert core_mini_axi.dut.io_halted.value == 0

        await core_mini_axi.dm_request_resume()

        await core_mini_axi.dm_wait_for_resumed()

        await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_axi_debug_hartsel(fixture):
    # This should be 1
    core_mini_axi = fixture.core_mini_axi

    # Write all 1s to hartsel, read back to see the real count
    dmcontrol = await core_mini_axi.dm_read(0x10)
    dmcontrol = dmcontrol | (0xFFFFF << 6)
    rsp = await core_mini_axi.dm_write(0x10, dmcontrol)
    assert rsp["op"] == DmRspOp.SUCCESS
    dmcontrol = await core_mini_axi.dm_read(0x10)
    hartsel = (dmcontrol >> 6) & 0xFFFFF
    assert (hartsel == 1)


@coralflow_test
async def core_mini_axi_debug_abstract_access_registers(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()

        # Start the core so we're ungated (can we do something better here?)
        await core_mini_axi.execute_from(entry_point)

        # Probe for halted
        await core_mini_axi.dm_wait_for_halted()
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert (dcsr_cause == 3)

        # Read back the mvendorid CSR
        mvendorid = await core_mini_axi.dm_read_reg(0xF11)
        assert (mvendorid == 0x426)

        regs = [
            0x7B2,  # dscratch0
            0x100a,  # a0
            0x1030,  # f10
        ]

        for reg in regs:
            new_val = random.randint(0, 2**32 - 1)

            # Write reg
            await core_mini_axi.dm_write_reg(reg, new_val)

            # Reset data0
            await core_mini_axi.dm_write(0x04, 0)

            # Read dscratch0
            readback = await core_mini_axi.dm_read_reg(reg)
            assert (readback == new_val)


@coralflow_test
async def core_mini_axi_debug_abstract_access_nonexistent_register(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()
        await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.dm_wait_for_halted()

        # Read a non-existent register. This should fail.
        await core_mini_axi.dm_read_reg(0xDEAD, DmRspOp.FAILED)


@coralflow_test
async def core_mini_axi_debug_single_step(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()

        # Start the core so we're ungated (can we do something better here?)
        await core_mini_axi.execute_from(entry_point)

        # Probe for halted
        await core_mini_axi.dm_wait_for_halted()
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert (dcsr_cause == 3)

        # Write `step` in dcsr
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr = dcsr | (1 << 2)
        await core_mini_axi.dm_write_reg(0x7B0, dcsr)

        # Read `dpc`
        dpc = await core_mini_axi.dm_read_reg(0x7B1)

        for i in range(0, 3):
            await core_mini_axi.dm_request_resume()

            # Probe for halted to re-occur
            await core_mini_axi.dm_wait_for_halted()
            dcsr = await core_mini_axi.dm_read_reg(0x7B0)
            dcsr_cause = (dcsr >> 6) & 0b111
            assert (dcsr_cause == 4)

            # Check some CSRs?
            new_dpc = await core_mini_axi.dm_read_reg(0x7B1)
            assert (new_dpc == (dpc + 4))
            dpc = new_dpc

        # Clear `step` in dcsr
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr = dcsr & ~(1 << 2)
        await core_mini_axi.dm_write_reg(0x7B0, dcsr)

        await core_mini_axi.dm_request_resume()

        await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_axi_debug_breakpoint(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()

        # Start the core so we're ungated (can we do something better here?)
        await core_mini_axi.execute_from(entry_point)

        # Probe for halted
        await core_mini_axi.dm_wait_for_halted()
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert (dcsr_cause == 3)

        main = core_mini_axi.lookup_symbol(f, "main")

        # Write 0 to tselect
        await core_mini_axi.dm_write_reg(0x7A0, 0)

        # Validate tinfo
        tinfo = await core_mini_axi.dm_read_reg(0x7A4)
        # Assert about tinfo
        assert tinfo == 0x01000040

        # Write 0 to tdata1, read back
        await core_mini_axi.dm_write_reg(0x7A1, 0)
        tdata1 = await core_mini_axi.dm_read_reg(0x7A1)
        # Check that the trigger is type 6
        assert (tdata1 & 0x60000000) == 0x60000000

        # Write tdata2
        await core_mini_axi.dm_write_reg(0x7A2, main)
        # TODO(atv): Actually make tdata1 mutable-ish instead of fixed config.
        # Even if that just disable things.
        # Write mcontext6-type data to tdata1
        # tdata1 = tdata1 |...
        desired_tdata1 = 0x68001044
        await core_mini_axi.dm_write_reg(0x7A1, desired_tdata1)
        tdata1 = await core_mini_axi.dm_read_reg(0x7A1)
        assert tdata1 == desired_tdata1

        # Request resume
        await core_mini_axi.dm_request_resume()

        # Probe for halted to re-occur
        await core_mini_axi.dm_wait_for_halted()
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert (dcsr_cause == 2)

        new_dpc = await core_mini_axi.dm_read_reg(0x7B1)
        assert (new_dpc == main)

        # Tick a few cycles, we should still be halted.
        await ClockCycles(core_mini_axi.dut.io_aclk, 100)
        await core_mini_axi.dm_wait_for_halted()

        # Clear breakpoint
        await core_mini_axi.dm_write_reg(0x7A0, 0)
        await core_mini_axi.dm_write_reg(0x7A1, 0)
        await core_mini_axi.dm_write_reg(0x7A2, 0)

        # Request resume
        await core_mini_axi.dm_request_resume()

        # Assert that the program eventually terminates successfully.
        await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_axi_debug_scalar_registers(fixture):
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/registers.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.wait_for_wfi()

        await core_mini_axi.dm_request_halt()
        await core_mini_axi.dm_wait_for_halted()

        # After WFI, check that the registers have their expected values.
        for i in range(1, 32):
            scalar = await core_mini_axi.dm_read_reg(i + 0x1000)
            expected_val = (1 << i)
            assert (scalar == expected_val)

        flt = await core_mini_axi.dm_read_reg(0x1020)
        assert (flt == 0)
        for i in range(1, 32):
            flt = await core_mini_axi.dm_read_reg(i + 0x1020)
            expected_val = (1 << i)
            assert (flt == expected_val)

        # Write x30 and x31 to the same value, so the test case
        # exits successfully.
        await core_mini_axi.dm_write_reg(0x101e, 0xdeadbeef)
        await core_mini_axi.dm_write_reg(0x101f, 0xdeadbeef)
        await core_mini_axi.dm_request_resume()
        # NB: We don't raise_irq here, because the debug halt resolves WFI.

        await core_mini_axi.wait_for_halted()
        assert core_mini_axi.dut.io_fault.value == 0


@coralflow_test
async def core_mini_axi_debug_wfi_halt_with_mie(fixture):
    """Verifies DM haltreq during WFI with MIE=1 does not trigger an IRQ trap."""
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/wfi_irq_test.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        after_wfi = core_mini_axi.lookup_symbol(f, "after_wfi")
        isr_ran_addr = core_mini_axi.lookup_symbol(f, "isr_ran")
        result_after_wfi_addr = core_mini_axi.lookup_symbol(
            f, "result_after_wfi"
        )

    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.wait_for_wfi()

    await core_mini_axi.dm_request_halt()
    await core_mini_axi.dm_wait_for_halted()

    dpc = await core_mini_axi.dm_read_reg(0x7B1)
    mstatus = await core_mini_axi.dm_read_reg(0x300)
    assert dpc == after_wfi, f"Expected dpc={hex(after_wfi)}, got {hex(dpc)}"
    assert (
        mstatus & 0x8
    ) != 0, f"Expected MIE still set, got mstatus={hex(mstatus)}"

    await core_mini_axi.dm_request_resume()
    await core_mini_axi.wait_for_halted()
    assert core_mini_axi.dut.io_fault.value == 0

    isr_ran = int.from_bytes(
        await core_mini_axi.read_word(isr_ran_addr), byteorder="little"
    )
    result_after_wfi = int.from_bytes(
        await core_mini_axi.read_word(result_after_wfi_addr),
        byteorder="little",
    )
    assert isr_ran == 0, f"Expected isr_ran == 0 on DM halt wakeup, got {isr_ran}"
    assert result_after_wfi == 0, (
        f"Expected result_after_wfi == 0 on DM halt wakeup, got {result_after_wfi}"
    )


@coralflow_test
async def core_mini_axi_debug_step_over_wfi(fixture):
    """Steps over a wfi: it acts as a nop and the core halts behind it."""
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/wfi_irq_test.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        after_wfi = core_mini_axi.lookup_symbol(f, "after_wfi")

    await core_mini_axi.dm_request_halt()
    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.dm_wait_for_halted()

    # Run to the wfi, then clear the breakpoint.
    await core_mini_axi.dm_write_reg(0x7A0, 0)
    await core_mini_axi.dm_write_reg(0x7A1, 0x68001044)
    await core_mini_axi.dm_write_reg(0x7A2, after_wfi - 4)
    await core_mini_axi.dm_request_resume()
    await core_mini_axi.dm_wait_for_halted(retry_count=1000)
    assert await core_mini_axi.dm_read_reg(0x7B1) == after_wfi - 4
    await core_mini_axi.dm_write_reg(0x7A1, 0)
    await core_mini_axi.dm_write_reg(0x7A2, 0)

    dcsr = await core_mini_axi.dm_read_reg(0x7B0)
    await core_mini_axi.dm_write_reg(0x7B0, dcsr | (1 << 2))
    await core_mini_axi.dm_request_resume()
    await core_mini_axi.dm_wait_for_halted()
    dcsr = await core_mini_axi.dm_read_reg(0x7B0)
    assert (dcsr >> 6) & 0b111 == 4
    dpc = await core_mini_axi.dm_read_reg(0x7B1)
    assert dpc == after_wfi, f"Expected {hex(after_wfi)}, got {hex(dpc)}"


@coralflow_test
async def core_mini_axi_debug_halt_at_wfi(fixture):
    """A halt request in the first cycle of a wfi gives the right dpc."""
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/debug_wfi_test.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        start = core_mini_axi.lookup_symbol(f, "delayed_wfi")
        after_wfi = core_mini_axi.lookup_symbol(f, "after_delayed_wfi")

    await core_mini_axi.dm_request_halt()
    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.dm_wait_for_halted()

    # Halt one cycle later each time until the request reaches the wfi.
    for delay in range(1, 300):
        await core_mini_axi.dm_write_reg(0x7B1, start)
        await core_mini_axi.dm_request_resume()
        await ClockCycles(core_mini_axi.dut.io_aclk, delay)
        await core_mini_axi.dm_request_halt()
        await core_mini_axi.dm_wait_for_halted()
        dpc = await core_mini_axi.dm_read_reg(0x7B1)
        if dpc >= after_wfi:
            break
    assert delay > 1, "The first halt came too late"
    assert dpc == after_wfi, f"Expected {hex(after_wfi)}, got {hex(dpc)}"


@coralflow_test
async def core_mini_axi_debug_trigger_behind_wfi(fixture):
    """A breakpoint behind a wfi hits only after the core wakes up."""
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/debug_wfi_test.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        main = core_mini_axi.lookup_symbol(f, "main")
        after_wfi = core_mini_axi.lookup_symbol(f, "after_wfi")

    await core_mini_axi.dm_request_halt()
    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.dm_wait_for_halted()

    await core_mini_axi.dm_write_reg(0x304, 1 << 11)  # mie.MEIE
    await core_mini_axi.dm_write_reg(0x7A0, 0)
    await core_mini_axi.dm_write_reg(0x7A1, 0x68001044)
    await core_mini_axi.dm_write_reg(0x7A2, after_wfi)
    await core_mini_axi.dm_write_reg(0x7B1, main)
    await core_mini_axi.dm_request_resume()
    await core_mini_axi.wait_for_wfi()
    await ClockCycles(core_mini_axi.dut.io_aclk, 10)
    assert not await core_mini_axi.dm_check_for_halted(), "Halted during wfi"

    await core_mini_axi.raise_irq()
    await core_mini_axi.dm_wait_for_halted()
    dcsr = await core_mini_axi.dm_read_reg(0x7B0)
    assert (dcsr >> 6) & 0b111 == 2
    dpc = await core_mini_axi.dm_read_reg(0x7B1)
    assert dpc == after_wfi, f"Expected {hex(after_wfi)}, got {hex(dpc)}"


@coralflow_test
async def core_mini_axi_debug_trigger_match(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/debug_trigger_test.elf"),
              "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

        await core_mini_axi.dm_request_halt()
        await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.dm_wait_for_halted()

        addr_b = core_mini_axi.lookup_symbol(f, "trigger_target")
        tdata1_val = 0x68001044

        await core_mini_axi.dm_write_reg(0x7A0, 0)  # Select trigger 0
        await core_mini_axi.dm_write_reg(
            0x7A1, tdata1_val
        )  # Configure trigger 0 (tdata1)
        await core_mini_axi.dm_write_reg(
            0x7A2, addr_b
        )  # Set match address (tdata2)

        await core_mini_axi.dm_request_resume()

        # Wait for trigger halt
        await core_mini_axi.dm_wait_for_halted()

        # Verify cause is trigger (2)
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert dcsr_cause == 2, f"Expected trigger cause (2), got {dcsr_cause}"

        # Verify dpc is AddrB
        dpc = await core_mini_axi.dm_read_reg(0x7B1)
        assert dpc == addr_b, f"Expected dpc to be trigger_target ({hex(addr_b)}), got {hex(dpc)}"

        # Verify x1 is 1 (Instruction B not executed yet)
        x1_val = await core_mini_axi.dm_read_reg(0x1001)
        assert x1_val == 1, f"Expected x1 to be 1, got {x1_val}"

        # Re-program trigger 0 to match end_target
        addr_end = core_mini_axi.lookup_symbol(f, "end_target")
        await core_mini_axi.dm_write_reg(0x7A0, 0)  # Select trigger 0
        await core_mini_axi.dm_write_reg(
            0x7A2, addr_end
        )  # Set match address (tdata2)

        # Resume
        await core_mini_axi.dm_request_resume()

        # Wait for trigger halt at end_target
        await core_mini_axi.dm_wait_for_halted()

        # Verify cause is trigger (2)
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        dcsr_cause = (dcsr >> 6) & 0b111
        assert dcsr_cause == 2, f"Expected trigger cause (2), got {dcsr_cause}"

        # Verify dpc is AddrEnd
        dpc = await core_mini_axi.dm_read_reg(0x7B1)
        assert dpc == addr_end, f"Expected dpc to be end_target ({hex(addr_end)}), got {hex(dpc)}"

        # Verify final x1 is 3 (not 4)
        x1_val_final = await core_mini_axi.dm_read_reg(0x1001)
        assert x1_val_final == 3, f"Expected final x1 to be 3, got {x1_val_final} (Duplicate execution detected!)"


@coralflow_test
async def core_mini_axi_debug_abstract_access_memory(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()
        await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.dm_wait_for_halted()

        # 1. ITCM read/write via DM TL-UL port
        itcm_addr = 0x1F00
        await core_mini_axi.dm_write_mem(itcm_addr, 0xCAFEBABE, 4)
        assert (await core_mini_axi.dm_read_mem(itcm_addr, 4)) == 0xCAFEBABE
        await core_mini_axi.dm_write_mem(itcm_addr + 2, 0x1234, 2)
        assert (await core_mini_axi.dm_read_mem(itcm_addr, 4)) == 0x1234BABE

        # 2. DTCM write/read with post-increment check
        dtcm_addr = 0x10100
        await core_mini_axi.dm_write(0x05, dtcm_addr)
        await core_mini_axi.dm_write(0x04, 0xDEADC0DE)
        cmd_write_inc = ((DmCmdType.ACCESS_MEMORY << 24)
                         | (2 << 20)
                         | (1 << 19)
                         | (1 << 16))
        rsp = await core_mini_axi.dm_write(0x17, cmd_write_inc)
        assert rsp["op"] == DmRspOp.SUCCESS
        assert (await core_mini_axi.dm_read(0x05)) == dtcm_addr + 4
        assert (await core_mini_axi.dm_read_mem(dtcm_addr, 4)) == 0xDEADC0DE

        # 3. External memory read/write via ExtArbiter -> TLUL2Axi
        ext_addr = core_mini_axi.memory_base_addr + 0x100
        await core_mini_axi.dm_write_mem(ext_addr, 0x89ABCDEF, 4)
        assert (await core_mini_axi.dm_read_mem(ext_addr, 4)) == 0x89ABCDEF
        await core_mini_axi.dm_write_mem(ext_addr + 1, 0x5A, 1)
        assert (
            await core_mini_axi.dm_read_mem(ext_addr + 1, 1) & 0xFF
        ) == 0x5A
        assert (await core_mini_axi.dm_read_mem(ext_addr, 4)) == 0x89AB5AEF

        # 4. CSR region must be blocked by dmRouter (cmderr == 5, CSR untouched)
        pc_csr_addr = core_mini_axi.csr_base_addr + 0x4
        orig_pc_csr = int.from_bytes(
            await core_mini_axi.read_word(pc_csr_addr), byteorder="little"
        )
        await core_mini_axi.dm_write(0x05, pc_csr_addr)
        await core_mini_axi.dm_write(0x04, 0xBAD0BEEF)
        rsp = await core_mini_axi.dm_write(0x17, cmd_write_inc)
        assert rsp["op"] == DmRspOp.SUCCESS
        abstractcs = await core_mini_axi.dm_read(0x16)
        assert ((abstractcs >> 8) & 0x7) == 5
        # Post-increment must not advance data1 on bus error
        assert (await core_mini_axi.dm_read(0x05)) == pc_csr_addr
        # Clear cmderr (W1C) and verify CSR value was not modified
        await core_mini_axi.dm_write(0x16, 0x7 << 8)
        assert (((await core_mini_axi.dm_read(0x16)) >> 8) & 0x7) == 0
        new_pc_csr = int.from_bytes(
            await core_mini_axi.read_word(pc_csr_addr), byteorder="little"
        )
        assert new_pc_csr == orig_pc_csr


@coralflow_test
async def core_mini_axi_debug_stopcount(fixture):
    core_mini_axi = fixture.core_mini_axi

    r = runfiles.Create()
    with open(r.Rlocation("coralnpu_hw/tests/cocotb/noop.elf"), "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)
        await core_mini_axi.dm_request_halt()
        await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.dm_wait_for_halted()

        # 1. Default dcsr.stopcount == 0: mcycle increments while halted in Debug Mode.
        cy0 = await core_mini_axi.dm_read_reg(0xB00)
        await ClockCycles(core_mini_axi.dut.io_aclk, 200)
        cy1 = await core_mini_axi.dm_read_reg(0xB00)
        assert cy1 - cy0 >= 200, (
            f"Expected mcycle to advance >=200 with stopcount=0, got {cy1 - cy0}"
        )

        # 2. Set dcsr.stopcount = 1 (bit 10): mcycle freezes while in Debug Mode.
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        await core_mini_axi.dm_write_reg(0x7B0, dcsr | (1 << 10))

        cy_frozen_0 = await core_mini_axi.dm_read_reg(0xB00)
        await ClockCycles(core_mini_axi.dut.io_aclk, 500)
        cy_frozen_1 = await core_mini_axi.dm_read_reg(0xB00)
        assert cy_frozen_1 == cy_frozen_0, (
            f"Expected mcycle to freeze in Debug Mode with stopcount=1 ({cy_frozen_0} -> {cy_frozen_1})"
        )

        # 3. Single-step Machine-Mode instructions with stopcount=1:
        #    First advance past CRT's initial `csrw minstret[h], 0` instructions,
        #    then verify mcycle advances only during Machine-Mode execution and
        #    minstret increments by 2 across the next 2 single-steps.
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        await core_mini_axi.dm_write_reg(0x7B0, dcsr | (1 << 10) | (1 << 2))
        for _ in range(2):
            await core_mini_axi.dm_request_resume()
            await core_mini_axi.dm_wait_for_halted()

        cy_step_0 = await core_mini_axi.dm_read_reg(0xB00)
        ir0 = await core_mini_axi.dm_read_reg(0xB02)

        for _ in range(2):
            await core_mini_axi.dm_request_resume()
            await core_mini_axi.dm_wait_for_halted()
            await ClockCycles(core_mini_axi.dut.io_aclk, 200)

        cy_after_steps = await core_mini_axi.dm_read_reg(0xB00)
        ir_after_steps = await core_mini_axi.dm_read_reg(0xB02)
        step_cy_delta = cy_after_steps - cy_step_0
        step_ir_delta = ir_after_steps - ir0
        assert 0 < step_cy_delta < 25, (
            f"Expected small Machine-Mode mcycle delta (<25) across 2 steps, got {step_cy_delta}"
        )
        assert step_ir_delta == 2, (
            f"Expected minstret delta of 2 across 2 single-steps, got {step_ir_delta}"
        )

        # Clear step and finish execution.
        dcsr = await core_mini_axi.dm_read_reg(0x7B0)
        await core_mini_axi.dm_write_reg(0x7B0, dcsr & ~(1 << 2))
        await core_mini_axi.dm_request_resume()
        await core_mini_axi.wait_for_halted()


if __name__ == "__main__":
    coralflow_main()
