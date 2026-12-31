from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test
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

import cocotb
import glob
import logging
import numpy as np
import os
import tqdm
import random

from coralnpu_test_utils.core_mini_axi_interface import AxiBurst, AxiResp, CoreMiniAxiInterface
from bazel_tools.tools.python.runfiles import runfiles
from cocotb.triggers import ClockCycles, FallingEdge


def _is_rvv_core(fixture) -> bool:
    if hasattr(fixture, "core_mini_axi"):
        name = fixture.core_mini_axi.dut._name
        return "Rvv" in name or "Vme" in name
    return True


@coralflow_test
async def core_mini_axi_basic_write_read_memory(fixture):
    """Basic test to check if TCM memory can be written and read back."""
    core_mini_axi = fixture.core_mini_axi

    # Test reading/writing words
    await core_mini_axi.write_word(0x100, 0x42)
    await core_mini_axi.write_word(0x104, 0x43)
    rdata = (await core_mini_axi.read(0x100, 16)).view(np.uint32)
    assert (rdata[0:2] == np.array([0x42, 0x43])).all()

    # Three write/read data burst
    wdata = np.arange(48, dtype=np.uint8)
    await core_mini_axi.write(0x0, wdata)

    # Unaligned read, taking two bursts
    rdata = await core_mini_axi.read(0x8, 16)
    assert (np.arange(8, 24, dtype=np.uint8) == rdata).all()

    # Unaligned write, taking two bursts
    wdata = np.arange(20, dtype=np.uint8)
    await core_mini_axi.write(0x204, wdata)
    rdata = await core_mini_axi.read(0x200, 32)
    assert (wdata == rdata[4:24]).all()

    # Iterate over both TCMs with all valid AXI sizes
    for size in range(13):
        txn_bytes = 2**size
        wdata = np.random.randint(0, 255, txn_bytes, dtype=np.uint8)
        for i in tqdm.tqdm(range((8 * 1024) // txn_bytes)):
            await core_mini_axi.write(i * txn_bytes, wdata)
        for i in tqdm.tqdm(range((32 * 1024) // txn_bytes)):
            await core_mini_axi.write(0x10000 + (i * txn_bytes), wdata)

        for i in tqdm.tqdm(range((8 * 1024) // txn_bytes)):
            rdata = await core_mini_axi.read(i * txn_bytes, txn_bytes)
            assert (rdata == wdata).all()
        for i in tqdm.tqdm(range((32 * 1024) // txn_bytes)):
            rdata = await core_mini_axi.read(
                0x10000 + (i * txn_bytes), txn_bytes
            )
            assert (rdata == wdata).all()


@coralflow_test
async def core_mini_axi_run_wfi_in_all_slots(fixture):
    """Tests the WFI instruction in each of the 4 issue slots."""
    r = runfiles.Create()

    for slot in range(0, 4):
        await fixture.load_elf_and_lookup_symbols(
            r.Rlocation(f"coralnpu_hw/tests/cocotb/wfi_slot_{slot}.elf"), []
        )
        if hasattr(fixture, "core_mini_axi"):
            await fixture.run_to_wfi()
            await fixture.core_mini_axi.raise_irq()
            await fixture.core_mini_axi.wait_for_halted()
        else:
            await fixture.run_to_halt()


@coralflow_test
async def core_mini_axi_wfi_irq_test(fixture):
    """Tests that waking WFI with MIE=1 via a 1-cycle IRQ traps before after_wfi."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/wfi_irq_test.elf"),
        [
            "after_wfi", "trap_info", "isr_ran", "result_after_wfi",
            "mstatus_after_wfi"
        ],
    )
    await fixture.run_to_wfi()
    await fixture.core_mini_axi.raise_irq(cycles=1)
    await fixture.core_mini_axi.wait_for_halted()

    assert not fixture.fault(), "Expected clean halt without fault"
    isr_ran = int(await fixture.read_word("isr_ran"))
    result_after_wfi = int(await fixture.read_word("result_after_wfi"))
    mcause, mepc, mtval, isr_mstatus = (await
                                        fixture.read("trap_info",
                                                     16)).view(np.uint32)
    mstatus_after_wfi = int(await fixture.read_word("mstatus_after_wfi"))

    assert isr_ran == 1, f"Expected isr_ran == 1, got {isr_ran}"
    assert result_after_wfi == 1, (
        f"Expected result_after_wfi == 1 (ISR before after_wfi), got {result_after_wfi}"
    )
    assert int(
        mcause
    ) == 0x8000000B, f"Expected mcause=0x8000000b, got {hex(int(mcause))}"
    assert int(mepc) == fixture.symbols["after_wfi"], (
        f"Expected mepc={hex(fixture.symbols['after_wfi'])}, got {hex(int(mepc))}"
    )
    assert int(mtval) == 0, f"Expected mtval=0, got {hex(int(mtval))}"
    assert (int(isr_mstatus) & 0x8) == 0, (
        f"Expected MIE cleared inside ISR, mstatus={hex(int(isr_mstatus))}"
    )
    assert (int(isr_mstatus) & 0x80) != 0, (
        f"Expected MPIE set inside ISR, mstatus={hex(int(isr_mstatus))}"
    )
    assert (mstatus_after_wfi & 0x8) != 0, (
        f"Expected MIE restored after mret, mstatus={hex(mstatus_after_wfi)}"
    )


@coralflow_test
async def core_mini_axi_multi_irq_priority_test(fixture):
    """Tests MEI > MSI > MTI priority and straight-line interruptibility."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/multi_irq_priority_test.elf"),
        [
            "after_wfi", "after_csrs_start", "after_csrs", "irq_count",
            "count_at_after_wfi", "count_at_straight_line", "irq_causes",
            "irq_mepcs", "irq_fflags"
        ],
    )
    await fixture.run_to_wfi()

    dut = fixture.core_mini_axi.dut
    try:
        dut.io_irq.value = 1
        dut.io_software_irq.value = 1
        dut.io_timer_irq.value = 1
        await fixture.core_mini_axi.wait_for_halted()
    finally:
        dut.io_irq.value = 0
        dut.io_software_irq.value = 0
        dut.io_timer_irq.value = 0

    assert not fixture.fault(), "Expected clean halt without fault"
    irq_count = int(await fixture.read_word("irq_count"))
    count_at_after_wfi = int(await fixture.read_word("count_at_after_wfi"))
    count_at_straight_line = int(
        await fixture.read_word("count_at_straight_line")
    )
    causes = [
        int(x) for x in (await fixture.read("irq_causes", 16)).view(np.uint32)
    ]
    mepcs = [
        int(x) for x in (await fixture.read("irq_mepcs", 16)).view(np.uint32)
    ]
    fflags = [
        int(x) for x in (await fixture.read("irq_fflags", 16)).view(np.uint32)
    ]

    assert irq_count == 4, f"Expected 4 interrupts total, got {irq_count}"
    assert count_at_after_wfi == 3, (
        f"Expected 3 traps before after_wfi, got {count_at_after_wfi}"
    )
    assert count_at_straight_line == 4, (
        f"Expected straight-line trap before mpause, got {count_at_straight_line}"
    )
    assert causes == [0x8000000B, 0x80000003, 0x80000007, 0x8000000B], (
        f"Expected causes [MEI, MSI, MTI, MEI], got {[hex(c) for c in causes]}"
    )
    assert (fflags[3] & 0x1) != 0, (
        f"Expected NX flag set before 4th ISR (FloatCore drained), got fflags={hex(fflags[3])}"
    )
    after_wfi = fixture.symbols["after_wfi"]
    assert mepcs[:3] == [after_wfi, after_wfi, after_wfi], (
        f"Expected mepcs[:3] == {hex(after_wfi)}, got {[hex(m) for m in mepcs[:3]]}"
    )
    assert (
        fixture.symbols["after_csrs_start"] <= mepcs[3] <=
        fixture.symbols["after_csrs"]
    ), (
        f"Expected straight-line mepc in "
        f"[{hex(fixture.symbols['after_csrs_start'])}, {hex(fixture.symbols['after_csrs'])}], "
        f"got {hex(mepcs[3])}"
    )


@coralflow_test
async def core_mini_axi_slow_bready(fixture):
    """Test that BVALID stays high until BREADY is presented"""
    core_mini_axi = fixture.core_mini_axi

    wdata = np.arange(16, dtype=np.uint8)
    for i in tqdm.trange(100):
        bready_delay = random.randint(0, 50)
        await core_mini_axi.write(i * 32, wdata, delay_bready=bready_delay)

    for _ in tqdm.trange(100):
        rdata = await core_mini_axi.read(i * 32, 16)
        assert (wdata == rdata).all()


@coralflow_test
async def core_mini_axi_slow_rready(fixture):
    """Test that a read response does not change until RREADY is presented"""
    core_mini_axi = fixture.core_mini_axi
    dut = core_mini_axi.dut
    await core_mini_axi.write_word(0x0, 0xAAAA0000)  # ITCM
    await core_mini_axi.write_word(0x10000, 0xBBBB0000)  # DTCM

    dut.io_axi_slave_read_data_ready.value = 0
    await core_mini_axi._read_addr(0x10000, 2, axi_id=1)
    await core_mini_axi._read_addr(0x0, 2, axi_id=2)
    seen = []
    for _ in range(40):
        await FallingEdge(dut.io_aclk)
        if dut.io_axi_slave_read_data_valid.value == 1:
            data = dut.io_axi_slave_read_data_bits_data.value.to_unsigned()
            seen.append((
                dut.io_axi_slave_read_data_bits_id.value.to_unsigned(),
                hex(data & 0xFFFFFFFF),
            ))
        elif seen:
            seen.append("RVALID low")
    dut.io_axi_slave_read_data_ready.value = 1
    assert set(seen) == {(1, "0xbbbb0000")}, f"RREADY low, seen: {seen[:4]}"


@coralflow_test
async def core_mini_axi_slow_bready_two_writes(fixture):
    """Test that BVALID and BID stay until BREADY is presented"""
    core_mini_axi = fixture.core_mini_axi
    dut = core_mini_axi.dut
    data = np.arange(64, dtype=np.uint8)
    mask = np.ones(64, dtype=bool)
    await core_mini_axi.write_word(0x0, 0)

    dut.io_axi_slave_write_resp_ready.value = 0
    await core_mini_axi._write_addr(0x10000, 4, 1, axi_id=1)
    await core_mini_axi._write_data(0x10000, data[:16], mask[:16], 1)
    await core_mini_axi._write_addr(0x0, 4, 4, axi_id=2)
    await core_mini_axi._write_data(0x0, data, mask, 4)
    seen = []
    for _ in range(40):
        await FallingEdge(dut.io_aclk)
        if dut.io_axi_slave_write_resp_valid.value == 1:
            seen.append(
                dut.io_axi_slave_write_resp_bits_id.value.to_unsigned()
            )
        elif seen:
            seen.append("BVALID low")
    dut.io_axi_slave_write_resp_ready.value = 1
    assert set(seen) == {1}, f"BREADY low, seen: {seen[:8]}"


@coralflow_test
async def core_mini_axi_write_read_memory_stress_test(fixture):
    """Stress test reading/writing from DTCM."""
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    with open(r.Rlocation("coralnpu_hw/tests/cocotb/stress_test.elf"),
              "rb") as f:
        halt = core_mini_axi.lookup_symbol(f, "halt")
        dtcm_vec = core_mini_axi.lookup_symbol(f, "dtcm_vec")
        entry_point = await core_mini_axi.load_elf(f)
    await core_mini_axi.execute_from(entry_point)

    # Range for a DTCM buffer we can read/write too.
    DTCM_START = dtcm_vec
    DTCM_SIZE = 0x2000
    DTCM_END = DTCM_START + DTCM_SIZE
    dtcm_model_buffer = await core_mini_axi.read(DTCM_START, DTCM_SIZE)

    for i in tqdm.trange(1000):
        start_addr = random.randint(DTCM_START, DTCM_END - 2)
        end_addr = random.randint(start_addr, DTCM_END - 1)
        transaction_length = end_addr - start_addr

        if random.randint(0, 1) == 1:
            wdata = np.random.randint(
                0, 256, transaction_length, dtype=np.uint8
            )
            await core_mini_axi.write(start_addr, wdata)
            dtcm_model_buffer[start_addr - DTCM_START:end_addr -
                              DTCM_START] = wdata
        else:
            expected = dtcm_model_buffer[start_addr - DTCM_START:end_addr -
                                         DTCM_START]
            rdata = await core_mini_axi.read(start_addr, transaction_length)
            assert (expected == rdata).all()

    await core_mini_axi.write_word(halt, 1)
    try:
        await core_mini_axi.wait_for_halted()
    except:
        await core_mini_axi.halt()


@coralflow_test
async def core_mini_axi_master_write_alignment(fixture):
    """Test data alignment during AXI master writes"""
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/align_test.elf"), []
    )
    await fixture.run_to_halt()
    assert not fixture.fault()


@coralflow_test
async def core_mini_axi_finish_txn_before_halt_test(fixture):
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/finish_txn_before_halt.elf"), []
    )
    await fixture.run_to_halt()

    if hasattr(fixture, "core_mini_axi"):
        core_mini_axi = fixture.core_mini_axi
        assert (core_mini_axi.master_arfifo.qsize() + \
                core_mini_axi.master_rfifo.qsize() + \
                core_mini_axi.master_awfifo.qsize() + \
                core_mini_axi.master_wfifo.qsize() + \
                core_mini_axi.master_bfifo.qsize()) == 0


@coralflow_test
async def core_mini_axi_riscv_tests(fixture):
    r = runfiles.Create()

    riscv_test_path_template = "coralnpu_hw/third_party/riscv-tests/copy_riscv_tests_rv32{suffix}/riscv_tests_rv32{suffix}/isa"
    riscv_test_suites = ['ui', 'um', 'uzbb', 'uf']
    riscv_test_paths = [
        r.Rlocation(riscv_test_path_template.format(suffix=suffix))
        for suffix in riscv_test_suites
    ]
    riscv_test_elfs = [
        os.path.join(riscv_test_path, f)
        for riscv_test_path in riscv_test_paths
        for f in sorted(os.listdir(riscv_test_path))
        if not f.endswith(".dump")
    ]
    with tqdm.tqdm(riscv_test_elfs) as t:
        for elf in t:
            t.set_postfix({"binary": os.path.basename(elf)})
            await fixture.load_elf_and_lookup_symbols(elf, [])
            await fixture.run_to_halt(timeout_cycles=100_000)
            assert not fixture.fault()


@coralflow_test
async def core_mini_axi_riscv_dv(fixture):
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    riscv_dv_path = r.Rlocation("coralnpu_hw/tests/cocotb/riscv-dv")
    riscv_dv_elfs = [
        os.path.join(riscv_dv_path, f)
        for f in sorted(os.listdir(riscv_dv_path))
        if f.endswith(".o")
    ]
    with tqdm.tqdm(riscv_dv_elfs) as t:
        for elf in tqdm.tqdm(riscv_dv_elfs):
            t.set_postfix({"binary": os.path.basename(elf)})
            with open(elf, "rb") as f:
                await core_mini_axi.reset()
                entry_point = await core_mini_axi.load_elf(f)
                await core_mini_axi.execute_from(entry_point)
                await core_mini_axi.wait_for_halted_semihost(f)


@coralflow_test
async def core_mini_axi_csr_test(fixture):
    """Exercises the CoreAxiCSR module."""
    core_mini_axi = fixture.core_mini_axi

    for _ in tqdm.tqdm(range(10000)):
        reset_csr_wdata = np.random.randint(0, 255, 4, dtype=np.uint8)
        await core_mini_axi.write(0x30000, reset_csr_wdata)
        reset_csr_rdata = await core_mini_axi.read_word(0x30000)
        assert (reset_csr_wdata == reset_csr_rdata).all()

    for _ in tqdm.tqdm(range(10000)):
        pc_start_csr_wdata = np.random.randint(0, 255, 4, dtype=np.uint8)
        await core_mini_axi.write(0x30004, pc_start_csr_wdata)
        pc_start_csr_rdata = await core_mini_axi.read_word(0x30004)
        assert (pc_start_csr_wdata == pc_start_csr_rdata).all()

    # Neither of these are valid CSRs, but this will exercise the top half of the wdata field.
    for _ in tqdm.tqdm(range(10000)):
        csr_wdata = np.random.randint(0, 255, 4, dtype=np.uint8)
        await core_mini_axi.write(0x30008, csr_wdata)
        await core_mini_axi.write(0x3000c, csr_wdata)

    status_reg_csr_rdata = await core_mini_axi.read_word(0x30008)
    # Because we write a random value to the reset CSR, it's possible
    # for this register to either be 0, 1, or 3.
    assert (status_reg_csr_rdata.view(np.uint32) <= 3)

    # Read valid CSRs
    for i in range(8):
        misc_csr_rdata = await core_mini_axi.read_word(0x30100 + (4 * i))
    # Read invalid CSRs, expect error response
    for i in range(3, 0x100 // 4):
        misc_csr_rdata = await core_mini_axi.read_word(
            0x30000 + (4 * i), expected_resp=AxiResp.SLVERR
        )
    for i in [i for i in range(9, 0x2000 // 4)
              if (0x100 + 4 * i) not in range(0x800, 0x818)]:
        misc_csr_rdata = await core_mini_axi.read_word(
            0x30100 + (4 * i), expected_resp=AxiResp.SLVERR
        )


@coralflow_test
async def core_mini_axi_exceptions_test(fixture):
    r = runfiles.Create()

    exceptions_path = r.Rlocation("coralnpu_hw/tests/cocotb/exceptions")
    exceptions_elfs = [
        os.path.join(exceptions_path, f)
        for f in sorted(os.listdir(exceptions_path))
        if f.endswith(".elf")
    ]
    with tqdm.tqdm(exceptions_elfs) as t:
        for elf in tqdm.tqdm(exceptions_elfs):
            t.set_postfix({"binary": os.path.basename(elf)})
            await fixture.load_elf_and_lookup_symbols(elf, [])
            await fixture.run_to_halt()
            assert not fixture.fault()


@coralflow_test
async def rvv_exceptions_test(fixture):
    if not _is_rvv_core(fixture):
        logging.info("Skipping rvv_exceptions_test on non-RVV core")
        return
    r = runfiles.Create()

    elf = r.Rlocation("coralnpu_hw/tests/cocotb/vector_store_fault.elf")
    await fixture.load_elf_and_lookup_symbols(elf, [])
    await fixture.run_to_halt(timeout_cycles=50000)
    assert not fixture.fault()


@coralflow_test
async def core_mini_axi_coralnpu_isa_test(fixture):
    r = runfiles.Create()

    coralnpu_isa_path = r.Rlocation("coralnpu_hw/tests/cocotb/coralnpu_isa")
    coralnpu_isa_elfs = [
        os.path.join(coralnpu_isa_path, f)
        for f in sorted(os.listdir(coralnpu_isa_path))
        if f.endswith(".elf")
    ]
    for elf in tqdm.tqdm(coralnpu_isa_elfs):
        await fixture.load_elf_and_lookup_symbols(elf, [])
        await fixture.run_to_halt()
        assert not fixture.fault()


@coralflow_test
async def core_mini_axi_rand_instr_test(fixture):
    core_mini_axi = fixture.core_mini_axi

    # Zero out memory to avoid xprop issues on jump instructions.
    await core_mini_axi.write(0, np.ones(0x2000, dtype=np.uint8))

    for _ in tqdm.tqdm(range(1000)):
        instr = np.random.randint(0, 2**32, 1, dtype=np.uint32)
        mpause = np.array([0x8000073], dtype=np.uint32)
        # For our instruction stream, set mpause as instr 0.
        # If we have an exception, we should jump to 0 due to
        # the default `mtvec` being 0, and halt.
        wdata = np.concatenate([mpause, instr, mpause, mpause])
        await core_mini_axi.reset()
        await core_mini_axi.write(0, wdata)
        await core_mini_axi.execute_from(4)
        try:
            await core_mini_axi.wait_for_halted(timeout_cycles=100)
        except:
            await core_mini_axi.halt()


@coralflow_test
async def core_mini_axi_burst_types_test(fixture):
    core_mini_axi = fixture.core_mini_axi

    # AxiBurst.FIXED
    for _ in tqdm.trange(1000):
        beats = random.randint(2, 255)
        wdata = np.random.randint(0, 255, 16 * beats, dtype=np.uint8)
        await core_mini_axi.write(0, wdata, burst=AxiBurst.FIXED)
        rdata = await core_mini_axi.read(0, 16, burst=AxiBurst.FIXED)
        assert (wdata[((beats - 1) * 16):(beats * 16)] == rdata).all()

    # AxiBurst.INCR
    for _ in tqdm.trange(1000):
        beats = random.randint(2, 255)
        wdata = np.random.randint(0, 255, 16 * beats, dtype=np.uint8)
        await core_mini_axi.write(0, wdata, burst=AxiBurst.INCR)
        rdata = await core_mini_axi.read(0, beats * 16, burst=AxiBurst.INCR)
        assert (wdata == rdata).all()

    # AxiBurst.WRAP
    for _ in tqdm.trange(1000):
        beats = random.choice([2, 4, 8, 16])
        wdata = np.random.randint(0, 255, 16 * beats, dtype=np.uint8)
        write_beat = random.randint(0, beats - 1)
        read_beat = random.randint(0, beats - 1)
        await core_mini_axi.write(write_beat * 16, wdata, burst=AxiBurst.WRAP)
        rdata = await core_mini_axi.read(
            read_beat * 16, 16 * beats, burst=AxiBurst.WRAP
        )
        expected_mem = np.roll(wdata, write_beat * 16)
        expected_read = np.roll(expected_mem, -read_beat * 16)
        assert (expected_read == rdata).all()


@coralflow_test
async def core_mini_axi_float_csr_test(fixture):
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/float_csr_interlock_test.elf"),
        []
    )
    await fixture.run_to_halt()
    assert not fixture.fault()


@coralflow_test
async def core_mini_axi_float_hazard_test(fixture):
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/float_hazard_tests.elf"), []
    )
    await fixture.run_to_halt()
    assert not fixture.fault()


@coralflow_test
async def unreachable_prefetch_fault(fixture):
    r = runfiles.Create()
    cases = [
        ('direct_iaf', 1, 0),
        ('mpause', 0, 0),
        ('jalr', 0, 0),
        ('branch_forward', 0, 0),
        ('branch_backward', 0, 0),
        ('ebreak', 0, 0),
        ('ecall', 0, 1),
        # ('vill1', 0, 1),
        ('vill2', 0, 1),
        ('unimp', 0, 1),
        ('load', 0, 1),
        ('store', 0, 1),
        ('csrr', 0, 1),
        ('csrw', 0, 1),
    ]
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/unreachable_prefetch_fault.elf'),
        ['impl', 'iaf_count', 'other_count'] + [c for c, _, _ in cases] +
        ['wfi'],
    )

    for c, expected_iaf, expected_other in tqdm.tqdm(cases):
        await fixture.write_ptr('impl', c)
        await fixture.run_to_halt()
        iaf_count = await fixture.read_word('iaf_count')
        other_count = await fixture.read_word('other_count')
        assert iaf_count == expected_iaf
        assert other_count == expected_other

    for c in tqdm.tqdm(['wfi']):
        await fixture.write_ptr('impl', c)
        await fixture.run_to_wfi()
        iaf_count = await fixture.read_word('iaf_count')
        other_count = await fixture.read_word('other_count')
        assert iaf_count == 0
        assert other_count == 0


@coralflow_test
async def core_mini_axi_frm_test(fixture):
    """Tests the FRM CSR with valid and invalid values."""
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/frm_test.elf"),
        ['frm', 'result', 'faulted', 'mcause', 'mtval'],
    )

    for mode in range(8):
        await fixture.write('frm', np.array([mode], dtype=np.uint32))
        valid_mode = (mode <= 4)
        await fixture.run_to_halt()
        faulted = (await fixture.read('faulted', 4)).view(np.uint32)
        mcause = (await fixture.read('mcause', 4)).view(np.uint32)
        if valid_mode:
            assert faulted == 0
        else:
            assert (mcause == 0x2)


@coralflow_test
async def core_mini_axi_backdoor_load_test(fixture):
    """Compares front-door AXI load vs backdoor load for the same ELF."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    core_mini_axi = fixture.core_mini_axi
    dut = core_mini_axi.dut
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/math.elf")

    # 1. Load via AXI (front-door) and capture memory state
    await core_mini_axi.reset()
    await ClockCycles(dut.io_aclk, 10)
    # Zero out memory first
    await core_mini_axi.write(0x0, np.zeros(0x2000, dtype=np.uint8))
    await core_mini_axi.write(0x10000, np.zeros(0x8000, dtype=np.uint8))

    with open(elf_path, "rb") as f:
        await core_mini_axi.load_elf_axi(f)
        # We'll read back ITCM (0x0-0x2000) and DTCM (0x10000-0x18000)
        itcm_front = await core_mini_axi.read(0x0, 0x2000)
        dtcm_front = await core_mini_axi.read(0x10000, 0x8000)

    # 2. Reset and load via backdoor
    await core_mini_axi.reset()
    # Wait a few cycles to ensure SRAMs are initialized and registered
    await ClockCycles(dut.io_aclk, 10)

    # Zero out memory first to be sure
    await core_mini_axi.write(0x0, np.zeros(0x2000, dtype=np.uint8))
    await core_mini_axi.write(0x10000, np.zeros(0x8000, dtype=np.uint8))

    with open(elf_path, "rb") as f:
        entry_point = await core_mini_axi.load_elf_backdoor(f)
        itcm_back = await core_mini_axi.read(0x0, 0x2000)
        dtcm_back = await core_mini_axi.read(0x10000, 0x8000)

    # 3. Compare
    assert (itcm_front == itcm_back
            ).all(), "ITCM mismatch between AXI and Backdoor load"
    assert (dtcm_front == dtcm_back
            ).all(), "DTCM mismatch between AXI and Backdoor load"

    # 4. Execute to ensure it actually works
    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.wait_for_halted()
    assert core_mini_axi.dut.io_fault.value == 0
    logging.info("Backdoor load comparison test passed!")


@coralflow_test
async def core_mini_axi_minstret_test(fixture):
    """Runs minstret_test.elf and verifies the value of minstret_val."""
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/minstret_test.elf")

    symbols = await fixture.load_elf_and_lookup_symbols(
        elf_path, symbols=['minstret_val', '__init_array_start__']
    )

    # Run the test to halt (mpause)
    await fixture.run_to_halt()
    # Read minstret_val from memory
    minstret_val = await fixture.read_word('minstret_val')

    logging.info(f"minstret_val read from memory: {minstret_val}")

    # In ITCM (__init_array_start__ < 0x800), the linker relaxes both
    # `la s0/s1, __init_array_{start,end}__` in coralnpu_start.S to single
    # `li` instructions (118 retired). In no-ITCM/EXTMEM (0x20000000), each
    # remains a 2-instruction `auipc` + `addi` pair (+2 -> 120 retired).
    expected_minstret = (
        120 if symbols['__init_array_start__'] >= 0x800 else 118
    )
    assert minstret_val == expected_minstret, (
        f"Expected minstret={expected_minstret}, got {minstret_val}"
    )


@coralflow_test
async def core_mini_axi_fcsr_frm_hazard_test(fixture):
    """Tests the FCSR write to FRM RAW hazard for scalar float."""
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/fcsr_frm_hazard_test.elf"),
        ['result', 'faulted', 'mcause', 'mtval'],
    )

    await fixture.run_to_halt()
    faulted = (await fixture.read('faulted', 4)).view(np.uint32)[0]
    result = (await fixture.read('result', 4)).view(np.uint32)[0]
    logging.info(f"FCSR Hazard Test: faulted={faulted}, result={hex(result)}")
    assert faulted == 0, f"Test faulted with mcause={hex((await fixture.read('mcause', 4)).view(np.uint32)[0])}"
    assert result == 0x3f800003, f"Expected 0x3f800003 (RUP), got {hex(result)}"


@coralflow_test
async def rvv_frm_hazard_test(fixture):
    """Tests the FRM/FCSR write to FRM RAW hazard for vector float."""
    if not _is_rvv_core(fixture):
        logging.info("Skipping rvv_frm_hazard_test on non-RVV core")
        return
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/rvv_frm_hazard_test.elf"),
        ['result_frm', 'result_fcsr', 'faulted', 'mcause', 'mtval'],
    )

    await fixture.run_to_halt()
    faulted = (await fixture.read('faulted', 4)).view(np.uint32)[0]
    result_frm = (await fixture.read('result_frm', 16)).view(np.uint32)
    result_fcsr = (await fixture.read('result_fcsr', 16)).view(np.uint32)
    logging.info(f"RVV Hazard Test: faulted={faulted}")
    logging.info(f"result_frm: {[hex(x) for x in result_frm]}")
    logging.info(f"result_fcsr: {[hex(x) for x in result_fcsr]}")
    assert faulted == 0, f"Test faulted with mcause={hex((await fixture.read('mcause', 4)).view(np.uint32)[0])}"

    # Expected result: all entries should be 0x3f800003 (RUP)
    # Buggy result: entries will be 0x3f800002 (RNE, stale)
    for i in range(4):
        assert result_frm[
            i
        ] == 0x3f800003, f"result_frm[{i}] expected 0x3f800003 (RUP), got {hex(result_frm[i])}"
        assert result_fcsr[
            i
        ] == 0x3f800003, f"result_fcsr[{i}] expected 0x3f800003 (RUP), got {hex(result_fcsr[i])}"


@coralflow_test
async def fencei_test(fixture):
    """Tests the FENCE.I instruction by modifying code in external memory."""
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/fencei_test.elf"),
        ["result_smc", "result1", "result2"],
    )

    await fixture.run_to_halt(timeout_cycles=100000)
    result_smc = (await fixture.read("result_smc", 4)).view(np.uint32)[0]
    result1 = (await fixture.read("result1", 4)).view(np.uint32)[0]
    result2 = (await fixture.read("result2", 4)).view(np.uint32)[0]
    logging.info(
        f"fencei_test: result_smc={result_smc}, result1={result1}, result2={result2}"
    )
    assert result_smc == 30, f"Expected result_smc=30, got {result_smc}"
    assert result1 == 42, f"Expected result1=42, got {result1}"
    assert result2 == 99, f"Expected result2=99, got {result2}"


def check_misa_value(misa_val: int, is_rvv: bool, has_float: bool = True):
    """Validates the exact contents of MISA according to the RISC-V Privileged specification."""
    # Base architecture: MXL[31:30]
    mxl = (misa_val >> 30) & 0x3
    assert mxl == 1, f"Expected MXL=1 (RV32), got {mxl} (MISA=0x{misa_val:08x})"
    assert (misa_val & (1 << 31)) == 0, "Bit 31 must be 0 for RV32"
    assert (misa_val & (1 << 30)) != 0, "Bit 30 must be 1 for RV32"

    # Reserved bits [29:26] must return zero
    reserved = (misa_val >> 26) & 0xF
    assert reserved == 0, f"Reserved bits [29:26] must be 0, got {reserved:#x} (MISA=0x{misa_val:08x})"

    # Base integer ISA: 'I' (bit 8)
    assert (
        misa_val & (1 << 8)
    ) != 0, f"Expected 'I' extension (bit 8) to be set in 0x{misa_val:08x}"

    # Integer Multiply/Divide: 'M' (bit 12)
    assert (
        misa_val & (1 << 12)
    ) != 0, f"Expected 'M' extension (bit 12) to be set in 0x{misa_val:08x}"

    # Non-standard / Custom extensions: 'X' (bit 23)
    assert (
        misa_val & (1 << 23)
    ) != 0, f"Expected 'X' extension (bit 23) to be set in 0x{misa_val:08x}"

    # Vector extension: 'V' (bit 21) - Per RISC-V Vector spec Ch. 18,
    # embedded vector extensions (Zve*) do not set misa.V
    assert (
        misa_val & (1 << 21)
    ) == 0, f"Expected 'V' extension (bit 21) to be clear (Zve embedded vector) in 0x{misa_val:08x}"

    # Floating-point extension: 'F' (bit 5)
    if has_float:
        assert (
            misa_val & (1 << 5)
        ) != 0, f"Expected 'F' extension (bit 5) to be set when Float enabled in 0x{misa_val:08x}"
    else:
        assert (
            misa_val & (1 << 5)
        ) == 0, f"Expected 'F' extension (bit 5) to be clear when Float disabled in 0x{misa_val:08x}"

    # Unimplemented standard extensions must return 0
    unimplemented_bits = [
        0, 1, 2, 3, 4, 6, 7, 9, 10, 11, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22,
        24, 25
    ]
    for bit in unimplemented_bits:
        char = chr(ord('A') + bit)
        assert (
            misa_val & (1 << bit)
        ) == 0, f"Expected '{char}' extension (bit {bit}) to be 0, got 1 in 0x{misa_val:08x}"

    # Verify complete 32-bit value: RV32 (bit 30) | X (bit 23) | M (bit 12) | I (bit 8)
    expected = (1 << 30) | (1 << 23) | (1 << 12) | (1 << 8)
    if has_float:
        expected |= (1 << 5)
    assert misa_val == expected, f"Expected MISA=0x{expected:08x}, got 0x{misa_val:08x}"


@coralflow_test
async def core_mini_axi_misa_test(fixture):
    """Validates MISA CSR contents and WARL read/write behavior on CoreMiniAxi."""
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/misa_test.elf")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['results'],
    )

    await fixture.run_to_halt()

    results_bytes = await fixture.read('results', 17 * 4)
    results = results_bytes.view(np.uint32)

    initial_misa = int(results[0])
    write_zero_read = int(results[1])
    write_all_ones_read = int(results[2])
    write_toggle_v_read = int(results[3])
    write_toggle_f_read = int(results[4])
    write_toggle_x_read = int(results[5])
    write_patterns_read = [int(results[6 + i]) for i in range(6)]
    csrrs_set_all_read = int(results[12])
    csrrc_clear_all_read = int(results[13])
    faulted = int(results[14])
    mcause = int(results[15])
    mtval = int(results[16])

    logging.info(f"Initial MISA: 0x{initial_misa:08x}")
    logging.info(
        f"Faulted: {faulted}, mcause: 0x{mcause:08x}, mtval: 0x{mtval:08x}"
    )

    assert faulted == 0, f"Test faulted with mcause=0x{mcause:08x}"
    assert not fixture.fault(), "DUT reported hardware fault"

    is_rvv = _is_rvv_core(fixture)
    has_float = True

    # 1. Validate MISA extension contents per RTL configuration
    check_misa_value(initial_misa, is_rvv=is_rvv, has_float=has_float)

    # 2. Validate WARL behavior: writes must not alter hardwired legal value
    assert write_zero_read == initial_misa, f"WARL violation: write 0 changed MISA to 0x{write_zero_read:08x}"
    assert write_all_ones_read == initial_misa, f"WARL violation: write 0xFFFFFFFF changed MISA to 0x{write_all_ones_read:08x}"
    assert write_toggle_v_read == initial_misa, f"WARL violation: toggle V changed MISA to 0x{write_toggle_v_read:08x}"
    assert write_toggle_f_read == initial_misa, f"WARL violation: toggle F changed MISA to 0x{write_toggle_f_read:08x}"
    assert write_toggle_x_read == initial_misa, f"WARL violation: toggle X changed MISA to 0x{write_toggle_x_read:08x}"
    for i, pat_read in enumerate(write_patterns_read):
        assert pat_read == initial_misa, f"WARL violation: pattern[{i}] changed MISA to 0x{pat_read:08x}"
    assert csrrs_set_all_read == initial_misa, f"WARL violation: CSRRS changed MISA to 0x{csrrs_set_all_read:08x}"
    assert csrrc_clear_all_read == initial_misa, f"WARL violation: CSRRC changed MISA to 0x{csrrc_clear_all_read:08x}"

    logging.info("CoreMiniAxi MISA contents and WARL test passed!")


@coralflow_test
async def core_mini_axi_dma_memcpy_test(fixture):
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/dma_memcpy_test.elf")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['results'],
    )

    await fixture.run_to_halt(timeout_cycles=500000)

    results_bytes = await fixture.read('results', 11 * 4)
    results = results_bytes.view(np.uint32)

    status = int(results[0])
    mismatches = int(results[1])
    first_bad_index = int(results[2])
    dst_addr = int(results[3])
    src_addr = int(results[4])
    timed_out = int(results[5])
    src_corrupted = int(results[6])
    canary_bad = int(results[7])
    faulted = int(results[8])
    mcause = int(results[9])
    mtval = int(results[10])

    dump = (await fixture.read(dst_addr, 80)).view(np.uint8)
    dst_hex = ' '.join(f"{int(b):02x}" for b in dump[:64])
    canary_hex = ' '.join(f"{int(b):02x}" for b in dump[64:80])
    error_bits = [
        name for bit, name in ((3, "align_error"), (4, "cfg_error"),
                               (5, "xfer_error")) if status & (1 << bit)
    ]

    def check(cond, msg):
        if not cond:
            logging.error(f"STATUS: 0x{status:08x}, error bits: {error_bits}")
            logging.error(f"first_bad_index: 0x{first_bad_index:08x}")
            logging.error(
                f"src_addr: 0x{src_addr:08x}, dst_addr: 0x{dst_addr:08x}"
            )
            logging.error(f"dst[0:64]: {dst_hex}")
            logging.error(f"canary[0:16]: {canary_hex}")
        assert cond, msg

    check(not fixture.fault(), "DUT reported hardware fault")
    check(
        faulted == 0,
        f"Firmware faulted: mcause=0x{mcause:08x}, mtval=0x{mtval:08x}"
    )
    check(timed_out == 0, "DMA STATUS poll timed out (no done or error)")
    check(status & 0x2, f"DMA not done: STATUS=0x{status:08x}")
    check(
        not status & 0x4,
        f"DMA error: STATUS=0x{status:08x}, error bits: {error_bits}"
    )
    check(
        mismatches == 0,
        f"dst mismatches: {mismatches}, first_bad_index={first_bad_index}"
    )
    check(src_corrupted == 0, f"src corrupted: {src_corrupted} bytes changed")
    check(canary_bad == 0, f"Canary overwritten: {canary_bad} bytes changed")

    logging.info("CoreMiniAxi DMA memcpy test passed!")


def golden_planes(src_bytes, n_areas, elem_size):
    """Return a list of n_areas plane byte-strings."""
    if n_areas == 1:
        return [bytes(src_bytes)]
    dtype = {1: np.uint8, 2: np.uint16, 4: np.uint32, 8: np.uint64}[elem_size]
    elems = np.frombuffer(src_bytes, dtype=dtype)
    planes = elems.reshape(-1, n_areas).T
    return [planes[j].tobytes() for j in range(n_areas)]


async def run_strided_case(fixture, length, n_areas, elem_size):
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/dma_strided_test.elf")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['src', 'dst', 'cfg', 'results'],
    )

    src_size = 256
    dst_size = 256 + 16
    area_size = length // n_areas
    row_pitch = -(-area_size // 16) * 16
    xfer_width = elem_size.bit_length() - 1

    logging.info(
        f"strided case: len={length}, n_areas={n_areas}, elem_size={elem_size}, "
        f"area_size={area_size}, row_pitch={row_pitch}"
    )
    src = ((np.arange(src_size, dtype=np.uint32) * 37 + 11)
           & 0xFF).astype(np.uint8)

    await fixture.write('dst', np.full(dst_size, 0xA5, dtype=np.uint8))
    await fixture.write(
        'cfg',
        np.array([length, n_areas, xfer_width, area_size], dtype=np.uint32)
    )

    await fixture.run_to_halt(timeout_cycles=500000)

    results = (await fixture.read('results', 8 * 4)).view(np.uint32)
    status = int(results[0])
    timed_out = int(results[1])
    dst_addr = int(results[2])
    src_addr = int(results[3])
    src_corrupted = int(results[4])
    faulted = int(results[5])
    mcause = int(results[6])
    mtval = int(results[7])
    error_bits = [
        name for bit, name in ((3, "align_error"), (4, "cfg_error"),
                               (5, "xfer_error")) if status & (1 << bit)
    ]
    logging.info(
        f"STATUS: 0x{status:08x}, src_addr: 0x{src_addr:08x}, "
        f"dst_addr: 0x{dst_addr:08x}"
    )

    assert not fixture.fault(), "DUT reported hardware fault"
    assert faulted == 0, (
        f"Firmware faulted: mcause=0x{mcause:08x}, mtval=0x{mtval:08x}"
    )
    assert timed_out == 0, "DMA STATUS poll timed out (no done or error)"
    assert status & 0x2, f"DMA not done: STATUS=0x{status:08x}"
    assert not status & 0x4, (
        f"DMA error: STATUS=0x{status:08x}, error bits: {error_bits}"
    )

    dst = (await fixture.read('dst', dst_size)).view(np.uint8)
    golden = golden_planes(src[:length].tobytes(), n_areas, elem_size)

    for j in range(n_areas):
        base = j * row_pitch
        expected = np.frombuffer(golden[j], dtype=np.uint8)
        actual = dst[base:base + area_size]
        if not np.array_equal(actual, expected):
            bad = int(np.flatnonzero(actual != expected)[0])
            logging.error(f"plane {j}: first bad offset {bad}")
            logging.error(f"plane {j} expected: {expected.tobytes().hex(' ')}")
            logging.error(f"plane {j} actual:   {actual.tobytes().hex(' ')}")
            assert False, f"plane {j} mismatch at offset {bad}"
        padding = dst[base + area_size:base + row_pitch]
        assert np.all(
            padding == 0xA5
        ), (f"plane {j} padding overwritten: {padding.tobytes().hex(' ')}")

    canary = dst[n_areas * row_pitch:n_areas * row_pitch + 16]
    assert np.all(canary == 0xA5
                  ), (f"Canary overwritten: {canary.tobytes().hex(' ')}")

    assert src_corrupted == 0, (
        f"src changed during the transfer: {src_corrupted} bytes"
    )


@coralflow_test
async def core_mini_axi_dma_strided_test(fixture):
    await run_strided_case(fixture, length=120, n_areas=3, elem_size=1)
    logging.info("CoreMiniAxi DMA strided test passed!")


@coralflow_test
async def core_mini_axi_dma_tile_test(fixture):
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/dma_tile_test.elf")

    symbols = await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['matrix', 'dst', 'results'],
    )

    tile = 16
    dst_size = tile * tile + 16
    await fixture.write('dst', np.full(dst_size, 0xA5, dtype=np.uint8))

    await fixture.run_to_halt(timeout_cycles=500000)

    results = (await fixture.read('results', 7 * 4)).view(np.uint32)
    status = int(results[0])
    timed_out = int(results[1])
    dst_addr = int(results[2])
    src_addr = int(results[3])
    faulted = int(results[4])
    mcause = int(results[5])
    mtval = int(results[6])
    error_bits = [
        name for bit, name in ((3, "align_error"), (4, "cfg_error"),
                               (5, "xfer_error")) if status & (1 << bit)
    ]
    logging.info(
        f"STATUS: 0x{status:08x}, src_addr: 0x{src_addr:08x}, "
        f"dst_addr: 0x{dst_addr:08x}"
    )

    assert not fixture.fault(), "DUT reported hardware fault"
    assert faulted == 0, (
        f"Firmware faulted: mcause=0x{mcause:08x}, mtval=0x{mtval:08x}"
    )
    assert timed_out == 0, "DMA STATUS poll timed out (no done or error)"
    assert status & 0x2, f"DMA not done: STATUS=0x{status:08x}"
    assert not status & 0x4, (
        f"DMA error: STATUS=0x{status:08x}, error bits: {error_bits}"
    )
    assert src_addr == symbols['matrix'] + 0x420, (
        f"tile address 0x{src_addr:08x} != matrix + 0x420"
    )

    matrix = ((np.arange(64 * 64, dtype=np.uint32) * 37 + 11)
              & 0xFF).astype(np.uint8).reshape(64, 64)
    expected = matrix[16:32, 32:48]
    dst = (await fixture.read('dst', dst_size)).view(np.uint8)
    actual = dst[:tile * tile].reshape(tile, tile)
    if not np.array_equal(actual, expected):
        row = int(np.flatnonzero((actual != expected).any(axis=1))[0])
        logging.error(
            f"row {row} expected: {expected[row].tobytes().hex(' ')}"
        )
        logging.error(f"row {row} actual:   {actual[row].tobytes().hex(' ')}")
        assert False, f"tile mismatch in row {row}"

    canary = dst[tile * tile:]
    assert np.all(canary == 0xA5
                  ), (f"Canary overwritten: {canary.tobytes().hex(' ')}")

    logging.info("CoreMiniAxi DMA tile test passed!")


@coralflow_test
async def core_mini_axi_dma_deint2d_test(fixture):
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/dma_deint2d_test.elf")

    symbols = await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['image', 'dst', 'results'],
    )

    pitch, image_rows, channels = 304, 8, 3
    tile_rows, tile_pixels, tile_column = 4, 16, 32
    plane_stride = tile_rows * tile_pixels
    dst_size = channels * plane_stride + 16
    await fixture.write('dst', np.full(dst_size, 0xA5, dtype=np.uint8))

    await fixture.run_to_halt(timeout_cycles=500000)

    results = (await fixture.read('results', 7 * 4)).view(np.uint32)
    status = int(results[0])
    timed_out = int(results[1])
    src_addr = int(results[3])
    faulted = int(results[4])
    mcause = int(results[5])
    mtval = int(results[6])
    error_bits = [
        name for bit, name in ((3, "align_error"), (4, "cfg_error"),
                               (5, "xfer_error")) if status & (1 << bit)
    ]
    logging.info(f"STATUS: 0x{status:08x}, src_addr: 0x{src_addr:08x}")

    assert not fixture.fault(), "DUT reported hardware fault"
    assert faulted == 0, (
        f"Firmware faulted: mcause=0x{mcause:08x}, mtval=0x{mtval:08x}"
    )
    assert timed_out == 0, "DMA STATUS poll timed out (no done or error)"
    assert status & 0x2, f"DMA not done: STATUS=0x{status:08x}"
    assert not status & 0x4, (
        f"DMA error: STATUS=0x{status:08x}, error bits: {error_bits}"
    )
    assert src_addr == symbols['image'] + tile_column * channels, (
        f"tile address 0x{src_addr:08x} != image + {tile_column * channels}"
    )

    image = ((np.arange(image_rows * pitch, dtype=np.uint32) * 37 + 11)
             & 0xFF).astype(np.uint8).reshape(image_rows, pitch)
    col = tile_column * channels
    tile = image[0:tile_rows, col:col + tile_pixels * channels]
    expected = tile.reshape(tile_rows, tile_pixels,
                            channels).transpose(2, 0, 1)
    dst = (await fixture.read('dst', dst_size)).view(np.uint8)
    actual = dst[:channels *
                 plane_stride].reshape(channels, tile_rows, tile_pixels)
    for j in range(channels):
        for row in range(tile_rows):
            if not np.array_equal(actual[j, row], expected[j, row]):
                logging.error(
                    f"plane {j} row {row} expected: "
                    f"{expected[j, row].tobytes().hex(' ')}"
                )
                logging.error(
                    f"plane {j} row {row} actual:   "
                    f"{actual[j, row].tobytes().hex(' ')}"
                )
                assert False, f"plane {j} row {row} mismatch"

    canary = dst[channels * plane_stride:]
    assert np.all(canary == 0xA5
                  ), (f"Canary overwritten: {canary.tobytes().hex(' ')}")

    logging.info("CoreMiniAxi DMA 2-D de-interleave test passed!")


@coralflow_test
async def rvv_misa_test(fixture):
    """Validates MISA CSR contents and WARL read/write behavior on RvvCoreMiniAxi."""
    if not _is_rvv_core(fixture):
        logging.info("Skipping rvv_misa_test on non-RVV core")
        return
    r = runfiles.Create()
    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/misa_test.elf")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ['results'],
    )

    await fixture.run_to_halt()

    results_bytes = await fixture.read('results', 17 * 4)
    results = results_bytes.view(np.uint32)

    initial_misa = int(results[0])
    write_zero_read = int(results[1])
    write_all_ones_read = int(results[2])
    write_toggle_v_read = int(results[3])
    write_toggle_f_read = int(results[4])
    write_toggle_x_read = int(results[5])
    write_patterns_read = [int(results[6 + i]) for i in range(6)]
    csrrs_set_all_read = int(results[12])
    csrrc_clear_all_read = int(results[13])
    faulted = int(results[14])
    mcause = int(results[15])
    mtval = int(results[16])

    logging.info(f"RvvCoreMiniAxi Initial MISA: 0x{initial_misa:08x}")
    logging.info(
        f"Faulted: {faulted}, mcause: 0x{mcause:08x}, mtval: 0x{mtval:08x}"
    )

    assert faulted == 0, f"Test faulted with mcause=0x{mcause:08x}"
    assert not fixture.fault(), "DUT reported hardware fault"

    # 1. Validate MISA extension contents for RVV core (V=1, F=1, X=1, M=1, I=1, MXL=1)
    check_misa_value(initial_misa, is_rvv=True, has_float=True)

    # 2. Validate WARL behavior: writes must not alter hardwired legal value
    assert write_zero_read == initial_misa, f"WARL violation: write 0 changed MISA to 0x{write_zero_read:08x}"
    assert write_all_ones_read == initial_misa, f"WARL violation: write 0xFFFFFFFF changed MISA to 0x{write_all_ones_read:08x}"
    assert write_toggle_v_read == initial_misa, f"WARL violation: toggle V changed MISA to 0x{write_toggle_v_read:08x}"
    assert write_toggle_f_read == initial_misa, f"WARL violation: toggle F changed MISA to 0x{write_toggle_f_read:08x}"
    assert write_toggle_x_read == initial_misa, f"WARL violation: toggle X changed MISA to 0x{write_toggle_x_read:08x}"
    for i, pat_read in enumerate(write_patterns_read):
        assert pat_read == initial_misa, f"WARL violation: pattern[{i}] changed MISA to 0x{pat_read:08x}"
    assert csrrs_set_all_read == initial_misa, f"WARL violation: CSRRS changed MISA to 0x{csrrs_set_all_read:08x}"
    assert csrrc_clear_all_read == initial_misa, f"WARL violation: CSRRC changed MISA to 0x{csrrc_clear_all_read:08x}"

    logging.info("RvvCoreMiniAxi MISA contents and WARL test passed!")


@coralflow_test(read_delay_cycles=50)
async def core_mini_axi_retire_buffer_full_illegal_inst_test(fixture):
    """Verifies that an illegal instruction does not push into a full RetirementBuffer."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/retire_buffer_full_illegal_inst.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    with open(elf_path, "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

    with open(elf_path, "rb") as f:
        trap_info_addr = core_mini_axi.lookup_symbol(f, "trap_info")
        illegal_inst_addr = core_mini_axi.lookup_symbol(f, "illegal_inst")
        ext_scratch_addr = core_mini_axi.lookup_symbol(f, "ext_scratch")

    # Initialize external memory scratch word
    await core_mini_axi.write_word(ext_scratch_addr, 0x12345678)
    await core_mini_axi.write(trap_info_addr, np.zeros(4, dtype=np.uint32))

    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.wait_for_wfi()

    trap_info = (await core_mini_axi.read(trap_info_addr, 16)).view(np.uint32)
    mcause, mepc, mtval, trap_count = trap_info

    logging.info(
        f"TRAP INFO: mcause={mcause}, mepc={hex(mepc)}, mtval={hex(mtval)}, trap_count={trap_count}"
    )

    assert trap_count == 1, f"Expected 1 trap, got {trap_count}"
    assert mcause == 2, f"Expected mcause=2 (Illegal instruction), got {mcause}"
    assert mepc == illegal_inst_addr, f"Expected mepc={hex(illegal_inst_addr)}, got {hex(mepc)}"


@coralflow_test(write_delay_cycles=50)
async def core_mini_axi_retire_buffer_full_fetch_fault_test(fixture):
    """Verifies a fetch fault waits when RetirementBuffer is full (nSpace == 0)."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/retire_buffer_full_fetch_fault.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    with open(elf_path, "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

    with open(elf_path, "rb") as f:
        trap_info_addr = core_mini_axi.lookup_symbol(f, "trap_info")
        prologue_saved_addr = core_mini_axi.lookup_symbol(f, "prologue_saved")
        addi_result_addr = core_mini_axi.lookup_symbol(f, "addi_result")
        after_jump_addr = core_mini_axi.lookup_symbol(f, "after_jump")
        ext_scratch_addr = core_mini_axi.lookup_symbol(f, "ext_scratch")

    await core_mini_axi.write_word(ext_scratch_addr, 0)
    await core_mini_axi.write(trap_info_addr, np.zeros(5, dtype=np.uint32))
    await core_mini_axi.write_word(prologue_saved_addr, 0)
    await core_mini_axi.write_word(addi_result_addr, 0)

    await core_mini_axi.execute_from(entry_point)
    await core_mini_axi.wait_for_wfi()

    trap_info = (await core_mini_axi.read(trap_info_addr, 20)).view(np.uint32)
    mcause, mepc, mtval, saved_ra, trap_count = [int(x) for x in trap_info]
    prologue_saved = int((await core_mini_axi.read(prologue_saved_addr,
                                                   4)).view(np.uint32)[0])
    addi_result = int((await core_mini_axi.read(addi_result_addr,
                                                4)).view(np.uint32)[0])
    ext_word = int((await core_mini_axi.read(ext_scratch_addr,
                                             4)).view(np.uint32)[0])

    logging.info(
        f"FETCH FAULT FULL ROB: prologue_saved={hex(prologue_saved)}, "
        f"trap_count={trap_count}, mcause={mcause}, mepc={hex(mepc)}, "
        f"mtval={hex(mtval)}, saved_ra={hex(saved_ra)}, "
        f"addi_result={addi_result}, ext_word={hex(ext_word)}"
    )

    assert prologue_saved == 0x55AA1234, (
        f"Expected prologue_saved=0x55aa1234, got {hex(prologue_saved)}"
    )
    assert trap_count == 1, f"Expected 1 trap, got {trap_count}"
    assert mcause == 1, f"Expected mcause=1 (Instruction access fault), got {mcause}"
    assert mepc == 0x40000000, f"Expected mepc=0x40000000, got {hex(mepc)}"
    assert mtval == 0x40000000, f"Expected mtval=0x40000000, got {hex(mtval)}"
    assert saved_ra == after_jump_addr, (
        f"Expected saved_ra={hex(after_jump_addr)}, got {hex(saved_ra)}"
    )
    assert addi_result == 14, f"Expected addi_result=14, got {addi_result}"
    assert ext_word == 0xDEADBEEF, (
        f"Expected ext_word=0xdeadbeef, got {hex(ext_word)}"
    )


@coralflow_test
async def core_mini_axi_cf_fault_retire_test(fixture):
    """Verifies that control flow instructions (jal, jalr, branch) retire cleanly

    with trap=0 and link register writeback when targeting or preceding a decode fault,
    and that the decode fault instruction retires independently at slot 0 with trap=1.
    """
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/cf_fault_retire_test.elf")
    if not elf_path:
        raise ValueError("elf_path must be a valid path")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "jump_jal",
            "fault_jal",
            "jump_jalr",
            "fault_jalr",
            "branch_inst",
            "fault_branch",
            "trap_record",
            "total_traps",
            "test_failed_flag",
        ],
    )
    jump_jal = fixture.symbols["jump_jal"]
    fault_jal = fixture.symbols["fault_jal"]
    jump_jalr = fixture.symbols["jump_jalr"]
    fault_jalr = fixture.symbols["fault_jalr"]
    branch_inst = fixture.symbols["branch_inst"]
    fault_branch = fixture.symbols["fault_branch"]

    await fixture.run_to_wfi()

    failed_flag = int(await fixture.read_word("test_failed_flag"))
    assert failed_flag == 0, "Test execution reached test_fail!"

    total_traps = int(await fixture.read_word("total_traps"))
    assert total_traps == 3, f"Expected exactly 3 traps, got {total_traps}"

    records = (await fixture.read("trap_record", 48)).view(np.uint32)

    # Trap 0: JAL
    mcause0, mepc0, mtval0, ra0 = records[0:4]
    logging.info(
        f"TRAP 0 (JAL): mcause={mcause0}, mepc={hex(mepc0)}, mtval={hex(mtval0)}, ra={hex(ra0)}"
    )
    assert mcause0 == 2, f"Expected mcause=2, got {mcause0}"
    assert mepc0 == fault_jal, f"Expected mepc={hex(fault_jal)}, got {hex(mepc0)} (jump was {hex(jump_jal)})"
    assert mtval0 == 0x7B, f"Expected mtval=0x7b, got {hex(mtval0)}"
    assert ra0 == jump_jal + 4, f"Expected ra={hex(jump_jal + 4)}, got {hex(ra0)}"

    # Trap 1: JALR
    mcause1, mepc1, mtval1, ra1 = records[4:8]
    logging.info(
        f"TRAP 1 (JALR): mcause={mcause1}, mepc={hex(mepc1)}, mtval={hex(mtval1)}, ra={hex(ra1)}"
    )
    assert mcause1 == 2, f"Expected mcause=2, got {mcause1}"
    assert mepc1 == fault_jalr, f"Expected mepc={hex(fault_jalr)}, got {hex(mepc1)} (jump was {hex(jump_jalr)})"
    assert mtval1 == 0x7B, f"Expected mtval=0x7b, got {hex(mtval1)}"
    assert ra1 == jump_jalr + 4, f"Expected ra={hex(jump_jalr + 4)}, got {hex(ra1)}"

    # Trap 2: Branch
    mcause2, mepc2, mtval2, _ = records[8:12]
    logging.info(
        f"TRAP 2 (BNE): mcause={mcause2}, mepc={hex(mepc2)}, mtval={hex(mtval2)}"
    )
    assert mcause2 == 2, f"Expected mcause=2, got {mcause2}"
    assert mepc2 == fault_branch, f"Expected mepc={hex(fault_branch)}, got {hex(mepc2)} (branch was {hex(branch_inst)})"
    assert mtval2 == 0x7B, f"Expected mtval=0x7b, got {hex(mtval2)}"


@coralflow_test
async def core_mini_axi_wrap_burst_test(fixture):
    """Test for AXI slave WRAP boundary calculation."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    core_mini_axi = fixture.core_mini_axi

    # DTCM in default memory map is 0x00010000..0x00017FFF.
    # Use 0x00017210 (wrap boundary 0x00017200 for 32-byte window: AWSIZE=4, AWLEN=1).
    wrap_boundary = 0x00017200
    start_addr = 0x00017210

    # Zero-initialize both 16-byte lines first
    zeros = np.zeros(32, dtype=np.uint8)
    await core_mini_axi.write(wrap_boundary, zeros, burst=AxiBurst.INCR)

    # Beat 0 = 0xAA...AA (at 0x00017210), Beat 1 = 0x55...55 (wraps to 0x00017200)
    beat0 = np.full(16, 0xAA, dtype=np.uint8)
    beat1 = np.full(16, 0x55, dtype=np.uint8)
    wdata = np.concatenate([beat0, beat1])

    await core_mini_axi.write(start_addr, wdata, burst=AxiBurst.WRAP)

    # Single-beat 16-byte reads (ARLEN=0, ARSIZE=4)
    rdata_200 = await core_mini_axi.read(
        wrap_boundary, 16, burst=AxiBurst.INCR
    )
    rdata_210 = await core_mini_axi.read(start_addr, 16, burst=AxiBurst.INCR)

    assert (rdata_200 == beat1).all(), (
        f"Expected 0x55..55 at wrap boundary {hex(wrap_boundary)}, "
        f"got {rdata_200.tobytes().hex()}"
    )
    assert (rdata_210 == beat0).all(), (
        f"Expected 0xAA..AA at start addr {hex(start_addr)}, "
        f"got {rdata_210.tobytes().hex()}"
    )

    # Also verify multi-beat WRAP read starting from start_addr
    rdata_wrap = await core_mini_axi.read(start_addr, 32, burst=AxiBurst.WRAP)
    assert (rdata_wrap == wdata).all()


@coralflow_test
async def core_mini_axi_csr_illegal_write_test(fixture):
    """Verifies that writes to read-only CSRs (vl, vlenb, vtype) raise illegal-instruction exceptions."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/csr_illegal_write_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(elf_path, ["trap_info"])

    await fixture.write("trap_info", np.zeros(6, dtype=np.uint32))
    await fixture.run_to_halt()

    trap_info = (await fixture.read("trap_info", 24)).view(np.uint32)
    trap_count, last_mcause, last_mtval, vl_val, vlenb_val, vtype_val = [
        int(x) for x in trap_info
    ]

    logging.info(
        f"CSR illegal write test: trap_count={trap_count}, "
        f"last_mcause=0x{last_mcause:x}, last_mtval=0x{last_mtval:08x}, "
        f"vl={vl_val}, vlenb={vlenb_val}, vtype=0x{vtype_val:08x}"
    )

    assert trap_count == 9, (
        f"Expected 9 illegal-instruction traps on read-only CSR writes, got {trap_count}"
    )
    assert last_mcause == 2, (
        f"Expected mcause=2 (Illegal instruction), got {last_mcause}"
    )
    assert last_mtval == 0xC2105073, (
        f"Expected mtval=0xC2105073 (csrwi vtype, 0), got 0x{last_mtval:08x}"
    )
    assert not fixture.fault(), "DUT halted with unexpected fault (ebreak)"

    if _is_rvv_core(fixture):
        assert vl_val == 0, f"Expected vl=0, got {vl_val}"
        assert vlenb_val == 16, f"Expected vlenb=16, got {vlenb_val}"
        assert vtype_val == 0x80000000, (
            f"Expected vtype=0x80000000 (vill=1), got 0x{vtype_val:08x}"
        )


@coralflow_test
async def core_mini_axi_csr_behavior_test(fixture):
    """Tests verify misc CSR behaviors (e.g. MIE fields, mtval on ECALL/EBREAK)."""
    r = runfiles.Create()

    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/csr_behavior.elf"),
        ["ebreak_test"],
    )
    fixture.symbols["mie_result"] = 0x10000
    fixture.symbols["ecall_mtval_result"] = 0x10004
    await fixture.run_to_wfi()

    # Read address 0x10000 (DTCM) where we stored the mie value
    mie_val = int(await fixture.read_word("mie_result"))
    # We expect 0x888 (MEIE | MTIE | MSIE).
    assert mie_val == 0x888, f"MIE register incorrect! Expecting 0x888, got Read value: {hex(mie_val)}"

    # Read address 0x10004 (DTCM) where we stored mtval after ECALL
    ecall_mtval = int(await fixture.read_word("ecall_mtval_result"))
    assert ecall_mtval == 0, f"ECALL mtval incorrect! Expecting 0x0, got {hex(ecall_mtval)}"

    # Verify EBREAK also clears mtval to 0
    if hasattr(fixture, "core_mini_axi"):
        await fixture.core_mini_axi.execute_from(
            fixture.symbols["ebreak_test"]
        )
        await fixture.core_mini_axi.wait_for_halted()
        ebreak_mtval = int(
            (await fixture.core_mini_axi.read_word(0x30108)).view(np.uint32)[0]
        )
        assert ebreak_mtval == 0, f"EBREAK mtval incorrect! Expecting 0x0, got {hex(ebreak_mtval)}"


@coralflow_test
async def core_mini_axi_mem_sweep_test(fixture):
    """Toggle-coverage sweep of DTCM, external memory (AXI master) and ITCM."""
    r = runfiles.Create()
    itcm_base, itcm_size = 0x00000, 8 * 1024

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/mem_sweep.elf")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["sweep_errors", "itcm_checksum"]
    )

    from elftools.elf.elffile import ELFFile
    with open(elf_path, "rb") as f:
        elf = ELFFile(f)
        prog_end = max(
            (
                seg["p_paddr"] + seg["p_memsz"]
                for seg in elf.iter_segments()
                if seg["p_type"] == "PT_LOAD" and seg["p_paddr"] < itcm_size
            ),
            default=0,
        )
    fill_start = (prog_end + 15) & ~15
    n_words = (itcm_base + itcm_size - fill_start) // 4
    if n_words > 0:
        fill = np.where(np.arange(n_words) % 2 == 0, 0x00000000,
                        0xFFFFFFFF).astype(np.uint32)
        await fixture.write(fill_start, fill)

    itcm = await fixture.read(itcm_base, itcm_size, dtype=np.uint32)
    exp_itcm = int(np.bitwise_xor.reduce(itcm))

    await fixture.run_to_halt(timeout_cycles=100_000_000)
    assert not fixture.fault(), "core faulted during sweep"

    errors = await fixture.read_word("sweep_errors")
    assert errors == 0, f"{errors} readback mismatches"
    itcm_checksum = await fixture.read_word("itcm_checksum")
    assert itcm_checksum == exp_itcm, (
        f"ITCM checksum mismatch: core {itcm_checksum:#x} vs host {exp_itcm:#x}"
    )


if __name__ == "__main__":
    coralflow_main()
