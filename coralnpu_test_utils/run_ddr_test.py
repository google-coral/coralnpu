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
"""DDR Memory Stress, Diagnostic, and Boundary Validation Suite for CoralNPU FPGA."""

import argparse
import logging
import os
import sys
import time
from typing import Dict, List, Tuple
import numpy as np

from coralnpu_test_utils.sim_backends.fpga_test_fixture import FpgaTestFixture
from coralnpu_test_utils.wide_spi_master import (
    CLK_TABLE_MAGIC_ADDR,
    CLK_TABLE_MAGIC_VAL,
    DDR_WINDOW_CTRL_ADDR,
)

logger = logging.getLogger(__name__)

DDR_BASE_ADDR = 0x80000000
DDR_CTRL_BASE_ADDR = 0x70000000
MIG_ECC_STATUS_OFFSET = 0x00
MIG_ECC_ON_OFF_OFFSET = 0x08
MIG_CE_CNT_OFFSET = 0x0C

PATTERN_GENERATORS = {
    "zeros":
    lambda size: np.zeros(size, dtype=np.uint8),
    "ones":
    lambda size: np.full(size, 0xFF, dtype=np.uint8),
    "0x55":
    lambda size: np.full(size, 0x55, dtype=np.uint8),
    "0xAA":
    lambda size: np.full(size, 0xAA, dtype=np.uint8),
    "incrementing":
    lambda size: (np.arange(size, dtype=np.uint32) & 0xFF).astype(np.uint8),
    "random":
    lambda size: np.random.default_rng(seed=42).
    integers(0, 256, size=size, dtype=np.uint8),
}


class DdrDiagnosticRunner:
    """Comprehensive diagnostic test runner for CoralNPU DDR memory (0x80000000)."""

    def __init__(
        self,
        fixture: FpgaTestFixture,
        max_size: int = 65536,
        continue_on_error: bool = False,
    ):
        self.fixture = fixture
        self.max_size = max_size
        self.continue_on_error = continue_on_error
        self.results: List[Dict] = []

    def _format_ranges(self, indices: np.ndarray) -> str:
        """Formats array of mismatch indices into concise hex address ranges."""
        if len(indices) == 0:
            return "None"
        ranges = []
        start = prev = indices[0]
        for i in range(1, len(indices)):
            if indices[i] == prev + 1:
                prev = indices[i]
            else:
                ranges.append((start, prev))
                start = prev = indices[i]
        ranges.append((start, prev))
        return ", ".join([
            f"0x{s:x}" if s == e else f"0x{s:x}-0x{e:x}" for s, e in ranges[:8]
        ])

    def run_single_pattern_test(
        self, offset: int, size: int, pattern_name: str
    ) -> Tuple[bool, str]:
        """Runs pattern write-read-verify on DDR."""
        target_addr = DDR_BASE_ADDR + offset
        golden_data = PATTERN_GENERATORS[pattern_name](size)

        # 1. Write pattern to DDR
        start_w = time.time()
        self.fixture.write(target_addr, golden_data.tobytes())
        write_duration = time.time() - start_w

        # 2. Read back from DDR
        start_r = time.time()
        result_data = self.fixture.read(target_addr, size=size)
        read_duration = time.time() - start_r

        # 3. Bit-exact verification
        if np.array_equal(golden_data, result_data):
            w_kb = (
                size / 1024.0
            ) / write_duration if write_duration > 0 else 0
            r_kb = (size / 1024.0) / read_duration if read_duration > 0 else 0
            return True, f"PASS (W: {w_kb:.1f} KB/s, R: {r_kb:.1f} KB/s)"

        mismatches = np.where(golden_data != result_data)[0]
        err_count = len(mismatches)
        first_err = mismatches[0]
        exp_val = golden_data[first_err]
        got_val = result_data[first_err] if first_err < len(
            result_data
        ) else 0xFF
        diff_bits = exp_val ^ got_val

        detail = (
            f"FAIL: {err_count}/{size} bytes mismatch. "
            f"First @ +0x{first_err:x} (0x{target_addr + first_err:x}): "
            f"Exp 0x{exp_val:02x}, Got 0x{got_val:02x} (Diff bits: 0x{diff_bits:02x}). "
            f"Err offsets: {self._format_ranges(mismatches)}"
        )
        return False, detail

    def test_walking_bits(self, offset: int = 0) -> bool:
        """Tests individual bit lines (walking 1s and walking 0s) to detect stuck-at / bridging faults."""
        target_addr = DDR_BASE_ADDR + offset
        print(
            f"\n--- [1/4] Running Walking Bits Integrity Test (32-bit width) ---"
        )
        passed = True

        for bit in range(32):
            pattern_1 = 1 << bit
            pattern_0 = (~(1 << bit)) & 0xFFFFFFFF

            # Walking 1
            self.fixture.write_word(target_addr, pattern_1)
            read_1 = self.fixture.read_word(target_addr)
            if read_1 != pattern_1:
                print(
                    f"  [FAIL] Walking 1s (Bit {bit:2d}): Expected 0x{pattern_1:08x}, Got 0x{read_1:08x} (Diff: 0x{pattern_1 ^ read_1:08x})"
                )
                passed = False

            # Walking 0
            self.fixture.write_word(target_addr, pattern_0)
            read_0 = self.fixture.read_word(target_addr)
            if read_0 != pattern_0:
                print(
                    f"  [FAIL] Walking 0s (Bit {bit:2d}): Expected 0x{pattern_0:08x}, Got 0x{read_0:08x} (Diff: 0x{pattern_0 ^ read_0:08x})"
                )
                passed = False

        if passed:
            print(
                "  [PASS] All 32 data bus lines verified with 0 bit-sticking or cross-line bridges."
            )
        return passed

    def test_address_aliasing(self, span_mb: int = 16) -> bool:
        """Writes unique address-derived signatures across DDR to detect address pin opens/shorts."""
        print(
            f"\n--- [2/4] Running Address Bus Aliasing Test ({span_mb} MB DDR Span) ---"
        )
        offsets = [
            0x00000000,
            0x00000010,
            0x00000100,
            0x00001000,
            0x00010000,
            0x00040000,
            0x00100000,
            0x00400000,
            0x00800000,
            0x01000000,
        ]
        signatures: Dict[int, int] = {}

        # 1. Write unique signature to each address power-of-two offset
        for off in offsets:
            addr = DDR_BASE_ADDR + off
            sig = (0xA5000000 | (off & 0x00FFFFFF)) ^ 0x12345678
            signatures[addr] = sig
            self.fixture.write_word(addr, sig)

        # 2. Read back all addresses and verify no aliasing occurred
        aliased = False
        for addr, expected_sig in signatures.items():
            actual_sig = self.fixture.read_word(addr)
            if actual_sig != expected_sig:
                print(
                    f"  [FAIL] Address Aliasing @ 0x{addr:08x}: Expected 0x{expected_sig:08x}, Read 0x{actual_sig:08x}"
                )
                aliased = True

        if not aliased:
            print(
                f"  [PASS] No address line aliasing detected across {len(offsets)} distinct power-of-2 boundaries."
            )
        return not aliased

    def test_burst_sizes_and_patterns(self) -> bool:
        """Sweeps burst sizes (4B to max_size) across all data patterns."""
        print(
            f"\n--- [3/4] Running Pattern & Burst Size Sweep (4 Bytes -> {self.max_size:,} Bytes) ---"
        )

        sizes = []
        curr = 4
        while curr <= self.max_size:
            sizes.append(curr)
            curr *= 4

        all_passed = True

        for size in sizes:
            for pat_name in ["zeros", "ones", "0x55", "0xAA", "incrementing",
                             "random"]:
                success, details = self.run_single_pattern_test(
                    offset=0, size=size, pattern_name=pat_name
                )
                self.results.append({
                    "size": size,
                    "pattern": pat_name,
                    "success": success,
                    "details": details,
                })
                status_str = "PASS" if success else "FAIL"
                print(
                    f"  Size: {size:>7d} bytes | Pattern: {pat_name:<12s} | [{status_str}] {details}"
                )

                if not success:
                    all_passed = False
                    if not self.continue_on_error:
                        return False

        return all_passed

    def test_cross_page_boundaries(self) -> bool:
        """Tests unaligned read/write across 4KB page and 64-byte burst boundaries."""
        print(
            f"\n--- [4/4] Running Cross-Page & Unaligned Boundary Validation ---"
        )
        unaligned_offsets = [1, 3, 7, 15, 63, 4095]
        all_passed = True

        for off in unaligned_offsets:
            size = 128
            success, details = self.run_single_pattern_test(
                offset=off, size=size, pattern_name="incrementing"
            )
            status_str = "PASS" if success else "FAIL"
            print(
                f"  Offset: +0x{off:04x} | Size: {size}B | [{status_str}] {details}"
            )
            if not success:
                all_passed = False
                if not self.continue_on_error:
                    return False

        return all_passed

    def test_16gb_cold_ecc_scrub_zeros(self, banks: List[int]) -> bool:
        """Reads untouched cold-boot DRAM across all 8 x 2 GiB banks to verify HW ECC scrub."""
        print(
            f"\n--- [0B] Cold-Boot Untouched 16 GiB Hardware ECC Scrubber Check (banks {banks}) ---"
        )
        sample_offsets = [0x00000000, 0x00100000, 0x20000000, 0x7FFFFFC0]
        all_zero = True
        try:
            for bank in banks:
                self.fixture.set_ddr_bank(bank, slverr_mode=True)
                ctrl_rb = self.fixture.read_word(DDR_WINDOW_CTRL_ADDR)
                if (ctrl_rb & 0x7) != bank:
                    print(
                        f"  [FAIL] DDR_WINDOW_CTRL bank readback mismatch: expected {bank}, got {ctrl_rb & 0x7}"
                    )
                    return False
                for off in sample_offsets:
                    val = self.fixture.read_word(DDR_BASE_ADDR + off)
                    phys = (bank << 31) | off
                    if val != 0:
                        print(
                            f"  [FAIL] Bank {bank} (PA 0x{phys:09x}): expected scrubbed 0x00000000, got 0x{val:08x}"
                        )
                        all_zero = False
            if all_zero:
                print(
                    f"  [PASS] All {len(banks) * len(sample_offsets)} untouched cold DRAM probes "
                    f"across {len(banks) * 2} GiB read 0x00000000 cleanly."
                )
            return all_zero
        finally:
            self.fixture.set_ddr_bank(1, slverr_mode=True)

    def test_16gb_cross_bank_sweep(self, banks: List[int]) -> bool:
        """Verifies full 16 GiB (34-bit PA) distinctness and write/read/complement across banks 0..7."""
        print(
            f"\n--- [5/6] Running Full 16 GiB Cross-Bank Aliasing & Complement Sweep (banks {banks}) ---"
        )
        offsets = [0x00000000, 0x00040000, 0x40000000, 0x7FFFFFC0]
        all_passed = True
        try:
            # Phase 1: Write unique bank+offset signatures across every bank.
            for bank in banks:
                self.fixture.set_ddr_bank(bank, slverr_mode=True)
                for idx, off in enumerate(offsets):
                    sig = ((0xB0 + bank) << 24) | ((idx + 1) <<
                                                   16) | ((off >> 16) & 0xFFFF)
                    self.fixture.write_word(DDR_BASE_ADDR + off, sig)

            # Phase 2: Read back across all banks to detect any upper-address aliasing.
            for bank in banks:
                self.fixture.set_ddr_bank(bank, slverr_mode=True)
                for idx, off in enumerate(offsets):
                    expected = ((0xB0 + bank) << 24
                                ) | ((idx + 1) << 16) | ((off >> 16) & 0xFFFF)
                    got = self.fixture.read_word(DDR_BASE_ADDR + off)
                    phys = (bank << 31) | off
                    if got != expected:
                        print(
                            f"  [FAIL] Bank {bank} (PA 0x{phys:09x}): expected 0x{expected:08x}, got 0x{got:08x}"
                        )
                        all_passed = False

            # Phase 3: Complement write/verify and restore to 0x0.
            for bank in banks:
                self.fixture.set_ddr_bank(bank, slverr_mode=True)
                for idx, off in enumerate(offsets):
                    comp = (
                        ~(((0xB0 + bank) << 24)
                          | ((idx + 1) << 16)
                          | ((off >> 16) & 0xFFFF))
                        & 0xFFFFFFFF
                    )
                    self.fixture.write_word(DDR_BASE_ADDR + off, comp)
                    got = self.fixture.read_word(DDR_BASE_ADDR + off)
                    if got != comp:
                        phys = (bank << 31) | off
                        print(
                            f"  [FAIL] Complement Bank {bank} (PA 0x{phys:09x}): expected 0x{comp:08x}, got 0x{got:08x}"
                        )
                        all_passed = False
                    self.fixture.write_word(DDR_BASE_ADDR + off, 0)

            if all_passed:
                print(
                    f"  [PASS] All {len(banks)} x 2 GiB banks ({len(banks) * 2} GiB total, 34-bit PA) "
                    "passed aliasing and complement verification with 0 errors."
                )
            return all_passed
        finally:
            self.fixture.set_ddr_bank(1, slverr_mode=True)

    def test_mig_ecc_ctrl_status(self) -> bool:
        """Checks MIG v2.2 AXI-Lite ECC status registers (0x7000_0000) for 0 CE / 0 UE."""
        print(
            "\n--- [6/6] Checking DDR4 MIG ECC Control Registers (0x70000000) ---"
        )
        ecc_status = self.fixture.read_word(
            DDR_CTRL_BASE_ADDR + MIG_ECC_STATUS_OFFSET
        )
        ecc_on_off = self.fixture.read_word(
            DDR_CTRL_BASE_ADDR + MIG_ECC_ON_OFF_OFFSET
        )
        ce_cnt = self.fixture.read_word(DDR_CTRL_BASE_ADDR + MIG_CE_CNT_OFFSET)
        print(
            f"  ECC_ON_OFF=0x{ecc_on_off:08x}, ECC_STATUS=0x{ecc_status:08x}, CE_CNT={ce_cnt & 0xFF}"
        )
        if (ecc_on_off & 0x1) != 1:
            print("  [FAIL] MIG ECC_ON_OFF bit 0 is not enabled!")
            return False
        if (ecc_status & 0x3) != 0 or (ce_cnt & 0xFF) != 0:
            print(
                f"  [FAIL] MIG reported ECC errors (ECC_STATUS=0x{ecc_status:x}, CE_CNT={ce_cnt & 0xFF})!"
            )
            return False
        print(
            "  [PASS] MIG 72-bit ECC enabled with 0 correctable and 0 uncorrectable errors."
        )
        return True

    def verify_prerequisites(
        self,
        check_ddr_status: bool = True,
        check_cold_scrub: bool = True,
        banks: List[int] | None = None,
    ) -> Tuple[bool, str]:
        """Runs deterministic DDR_STATUS, cold-boot ECC scrub, SRAM, and DDR probes."""
        print(
            f"\n===================================================================="
        )
        print(f"STEP 0: Hardware Bus, DDR_STATUS & Cold-Boot ECC Verification")
        print(
            f"===================================================================="
        )

        # 0A. Deterministic CLK_TABLE & DDR_STATUS verification (0x4000_1000..1010)
        ddr_status_supported = False
        if check_ddr_status:
            print(
                "  [Probe 0/2] Polling CLK_TABLE (0x40001000) & DDR_STATUS (0x40001010)..."
            )
            magic = self.fixture.read_word(CLK_TABLE_MAGIC_ADDR)
            if magic != CLK_TABLE_MAGIC_VAL:
                return (
                    False,
                    f"CLK_TABLE magic mismatch at 0x{CLK_TABLE_MAGIC_ADDR:08x}: "
                    f"expected 0x{CLK_TABLE_MAGIC_VAL:08x}, got 0x{magic:08x}",
                )
            st = self.fixture.wait_for_ddr_ready(timeout_sec=15.0)
            ddr_status_supported = st["ddr_width_bytes"] > 0
            print(
                f"    [OK] DDR_STATUS=0x{st['raw']:08x} "
                f"(calib={st['calib_complete']}, scrub_done={st['scrub_done']}, "
                f"scrub_err={st['scrub_err']}, width={st['ddr_width_bytes']}B, "
                f"addr_bits={st['ddr_addr_bits']})"
            )
            if ddr_status_supported and (st["ddr_width_bytes"] != 64
                                         or st["ddr_addr_bits"] != 34):
                return (
                    False,
                    f"Unexpected DDR geometry in DDR_STATUS: width={st['ddr_width_bytes']}B "
                    f"(expected 64B), addr_bits={st['ddr_addr_bits']} (expected 34).",
                )

        # 0B. Cold-boot untouched 16 GiB ECC scrubber check BEFORE writing anything
        if check_cold_scrub and ddr_status_supported and banks:
            if not self.test_16gb_cold_ecc_scrub_zeros(banks):
                return (
                    False,
                    "Cold-boot untouched 16 GiB ECC scrubber zero check failed "
                    "(pass --skip-cold-scrub-check if DRAM was already written since last bitstream load).",
                )

        # 1. Probe On-Chip SRAM (0x20000000)
        print(
            f"  [Probe 1/2] Checking TileLink System Crossbar & SRAM (0x20000000)..."
        )
        if not self.fixture.check_memory_accessible(0x20000000,
                                                    pattern=0xCAFEFEED):
            return False, "System Bus / SRAM (0x20000000) probe failed. Please soft reset or reload bitstream."
        print(
            f"    [OK] On-Chip SRAM (0x20000000) is responsive. System Bus is 100% healthy."
        )

        # 2. Probe Physical DDR DRAM Memory Space (0x80000000)
        print(
            f"  [Probe 2/2] Checking Physical DDR DRAM Memory Space (0x80000000)..."
        )
        if not self.fixture.check_memory_accessible(0x80000000,
                                                    pattern=0xA55A1234):
            return False, "DDR DRAM (0x80000000) probe failed (uncalibrated or memory timeout)."
        print(
            f"    [OK] Physical DDR DRAM (0x80000000) is responsive! Memory is calibrated and ready."
        )

        return True, "All Prerequisites PASSED."

    def print_summary(self):
        """Prints a summary table of all test results."""
        print("\n" + "=" * 80)
        print(f"{'DDR Test Summary Table':^80}")
        print("=" * 80)
        print(
            f"{'Size (Bytes)':<14} | {'Pattern':<14} | {'Result':<10} | {'Details'}"
        )
        print("-" * 80)
        for r in self.results:
            res_str = "PASS" if r["success"] else "FAIL"
            print(
                f"{r['size']:<14d} | {r['pattern']:<14s} | {res_str:<10s} | {r['details']}"
            )
        print("=" * 80)
        total = len(self.results)
        passed = sum(1 for r in self.results if r["success"])
        print(f"Total Tests Executed : {total}")
        print(f"Total Tests Passed   : {passed}")
        print(f"Total Tests Failed   : {total - passed}")
        print("=" * 80 + "\n")


def run_ddr_diagnostics(
    fixture: FpgaTestFixture,
    *,
    banks: List[int] | None = None,
    check_cold_scrub: bool = True,
    check_ecc_ctrl: bool = True,
):
    """Main entry point for DDR test suite."""
    target_desc = (
        f"SOM Wide-SPI (opt-in): {fixture.som_host}"
        if fixture.som_host else f"FTDI SPI (default): {fixture.usb_serial}"
    )
    active_banks = list(range(8)) if banks is None else banks
    print(
        f"\n===================================================================="
    )
    print(
        f"CoralNPU FPGA 512-bit / 16 GiB DDR4 + ECC Diagnostic & Stress Suite"
    )
    print(f"Target Transport: {target_desc}")
    print(
        f"===================================================================="
    )

    runner = DdrDiagnosticRunner(
        fixture=fixture,
        max_size=65536,
        continue_on_error=True,
    )

    prereq_ok, prereq_msg = runner.verify_prerequisites(
        check_ddr_status=True,
        check_cold_scrub=check_cold_scrub,
        banks=active_banks,
    )
    if not prereq_ok:
        raise RuntimeError(f"DDR Prerequisite check failed: {prereq_msg}")

    print(
        f"\nProceeding to deep memory stress, 16 GiB bank sweep, and ECC checks..."
    )
    t1 = runner.test_walking_bits(offset=0)
    t2 = runner.test_address_aliasing(span_mb=16)
    t3 = runner.test_burst_sizes_and_patterns()
    t4 = runner.test_cross_page_boundaries()
    t5 = runner.test_16gb_cross_bank_sweep(
        active_banks
    ) if active_banks else True
    t6 = runner.test_mig_ecc_ctrl_status() if check_ecc_ctrl else True

    runner.print_summary()

    if not (t1 and t2 and t3 and t4 and t5 and t6):
        raise RuntimeError("DDR Diagnostic suite completed with errors.")


def main():
    parser = argparse.ArgumentParser(
        description="CoralNPU 512-bit / 16 GiB DDR4 & ECC Diagnostic Suite"
    )
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument(
        "--usb-serial",
        help=
        "USB serial of the FTDI device (default lab transport, e.g. Nexus-FTDI-14).",
    )
    transport.add_argument(
        "--som",
        help=
        "Opt-in Zynq SOM hostname for 16-bit Wide-SPI prototype transport (e.g. nexus09).",
    )
    parser.add_argument(
        "--highmem",
        action="store_true",
        default=True,
        help="Use highmem CSR base address (0x200000)."
    )
    parser.add_argument(
        "--soft-reset",
        action="store_true",
        help="Perform non-destructive core soft reset before running."
    )
    parser.add_argument(
        "--ddr-banks",
        default="0,1,2,3,4,5,6,7",
        help=
        "Comma-separated list of 2 GiB DDR banks (0..7) to test (default: 0,1,2,3,4,5,6,7).",
    )
    parser.add_argument(
        "--skip-cold-scrub-check",
        action="store_true",
        help=
        "Skip untouched cold-boot zero-read check (use if DRAM was already written).",
    )
    parser.add_argument(
        "--skip-ecc-ctrl",
        action="store_true",
        help="Skip MIG 0x7000_0000 ECC control register check.",
    )
    args = parser.parse_args()

    banks = [int(b.strip()) for b in args.ddr_banks.split(",") if b.strip()]
    fixture = FpgaTestFixture.create(
        usb_serial=args.usb_serial,
        som_host=args.som,
        highmem=args.highmem,
    )
    if args.soft_reset:
        print("Performing core soft reset...")
        fixture.soft_reset()

    run_ddr_diagnostics(
        fixture,
        banks=banks,
        check_cold_scrub=not args.skip_cold_scrub_check,
        check_ecc_ctrl=not args.skip_ecc_ctrl,
    )


if __name__ == "__main__":
    main()
