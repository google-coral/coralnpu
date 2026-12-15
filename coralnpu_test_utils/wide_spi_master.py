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
"""Opt-in Zynq SOM 16-bit Wide-SPI transport backend for Nexus FPGA boards.

NOTE: USB FTDI (FtdiSpiMaster / --usb-serial) remains the default transport
across CoralNPU lab tooling until the Nexus lab fleet is uniformly upgraded
for Wide SPI. Use WideSpiMaster (--som <host>) as an opt-in prototype on
upgraded units (e.g. nexus09) that provide /usr/bin/wide_spi_loader on the
Zynq SOM.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from typing import Any

from elftools.elf.elffile import ELFFile

logger = logging.getLogger(__name__)

# Clock Table & DDR4 Status CSR addresses (fpga/rtl/clk_table.sv)
CLK_TABLE_BASE = 0x4000_1000
CLK_TABLE_MAGIC_ADDR = CLK_TABLE_BASE + 0x00
CLK_TABLE_MAGIC_VAL = 0x434C4B54  # "CLKT"
CLK_TABLE_CORE_MHZ_ADDR = CLK_TABLE_BASE + 0x04
DDR_STATUS_ADDR = CLK_TABLE_BASE + 0x10
DDR_WINDOW_CTRL_ADDR = CLK_TABLE_BASE + 0x14

# DDR_STATUS bitfield definitions
DDR_STATUS_CALIB_COMPLETE = 1 << 0
DDR_STATUS_SCRUB_BUSY = 1 << 1
DDR_STATUS_SCRUB_DONE = 1 << 2
DDR_STATUS_SCRUB_ERR = 1 << 3

_HEX_VALUE_RE = re.compile(r"0x[0-9a-fA-F]+")


def decode_ddr_status(raw: int) -> dict[str, Any]:
    """Decodes the 32-bit DDR_STATUS register (0x4000_1010)."""
    return {
        "raw":
        raw & 0xFFFFFFFF,
        "calib_complete":
        bool(raw & DDR_STATUS_CALIB_COMPLETE),
        "scrub_busy":
        bool(raw & DDR_STATUS_SCRUB_BUSY),
        "scrub_done":
        bool(raw & DDR_STATUS_SCRUB_DONE),
        "scrub_err":
        bool(raw & DDR_STATUS_SCRUB_ERR),
        "ddr_width_bytes": (raw >> 8) & 0xFF,
        "ddr_addr_bits": (raw >> 16) & 0xFF,
        "ready":
        bool(raw & DDR_STATUS_CALIB_COMPLETE)
        and bool(raw & DDR_STATUS_SCRUB_DONE)
        and not bool(raw & DDR_STATUS_SCRUB_ERR),
    }


def poll_ddr_ready(
    read_word_fn,
    timeout: float = 15.0,
    poll_interval: float = 0.2,
) -> dict[str, Any]:
    """Deterministically polls DDR_STATUS (0x4000_1010) until calib + scrub complete."""
    deadline = time.monotonic() + timeout
    last_status = decode_ddr_status(0)
    while True:
        try:
            raw = int(read_word_fn(DDR_STATUS_ADDR))
            last_status = decode_ddr_status(raw)
            if last_status["scrub_err"]:
                raise RuntimeError(
                    f"DDR4 ECC scrubber reported an error (DDR_STATUS=0x{raw:08x})."
                )
            if last_status["ready"]:
                return last_status
        except RuntimeError:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug("Transient error polling DDR_STATUS: %s", exc)

        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out after {timeout:.1f}s waiting for DDR4 ready "
                f"(last DDR_STATUS=0x{last_status['raw']:08x}, "
                f"calib={last_status['calib_complete']}, "
                f"scrub_busy={last_status['scrub_busy']}, "
                f"scrub_done={last_status['scrub_done']})."
            )
        time.sleep(poll_interval)


class WideSpiMaster:
    """Opt-in Zynq SOM 16-bit Wide-SPI backend speaking /usr/bin/wide_spi_loader."""

    def __init__(
        self,
        som_host: str,
        csr_base_addr: int = 0x200000,
        loader_bin: str = "/usr/bin/wide_spi_loader",
        bitstream: str = "/data/chip_nexus.bin",
        ssh_user: str = "root",
    ):
        self.som_host = som_host
        self.ssh_target = (
            som_host if "@" in som_host else f"{ssh_user}@{som_host}"
        )
        self.csr_base_addr = csr_base_addr
        self.loader_bin = loader_bin
        self.bitstream = os.environ.get("NEXUS_BITSTREAM", bitstream)
        logger.info(
            "Initialized opt-in WideSpiMaster (target=%s, loader=%s, csr_base=0x%x)",
            self.ssh_target,
            self.loader_bin,
            self.csr_base_addr,
        )

    def _ssh_cmd(self, remote_cmd: str) -> list[str]:
        return [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "ConnectTimeout=10",
            self.ssh_target,
            remote_cmd,
        ]

    def _run_remote(
        self,
        remote_cmd: str,
        *,
        input_bytes: bytes | None = None,
        timeout: float = 30.0,
    ) -> bytes:
        res = subprocess.run(
            self._ssh_cmd(remote_cmd),
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            err_txt = res.stderr.decode(errors="replace").strip()
            raise RuntimeError(
                f"Wide-SPI SSH command failed (rc={res.returncode}): "
                f"{remote_cmd}\nstderr: {err_txt}"
            )
        return res.stdout

    def close(self) -> None:
        pass

    def idle_clocking(self, cycles: int) -> None:
        del cycles

    def device_reset(self) -> None:
        """Reloads the FPGA bitstream on the SOM using zturn --no-mcud."""
        logger.info(
            "Reloading bitstream %s on %s via zturn --no-mcud...",
            self.bitstream,
            self.ssh_target,
        )
        self._run_remote(
            f"zturn --no-mcud -d '{self.bitstream}'", timeout=60.0
        )
        self.wait_for_ddr_ready(timeout=15.0)

    def soft_reset(self) -> None:
        """Issues Wide-SPI OP_SOFT_RESET (0x0003) -> wide_spi2tlul.io.sys_rst_o."""
        logger.info("Soft resetting device via Wide-SPI...")
        self._run_remote(f"{self.loader_bin} reset", timeout=15.0)

    def read_word(self, address: int) -> int:
        out = self._run_remote(
            f"{self.loader_bin} peek 0x{address & 0xFFFFFFFF:08x}",
            timeout=15.0,
        ).decode(errors="replace").strip()
        # wide_spi_loader prints either "0xDEADBEEF" or "0xADDR: 0xDEADBEEF"
        matches = _HEX_VALUE_RE.findall(out)
        if not matches:
            raise ValueError(
                f"Could not parse 32-bit hex value from wide_spi_loader peek: {out!r}"
            )
        return int(matches[-1], 16) & 0xFFFFFFFF

    def write_word(self, address: int, data: int) -> None:
        self._run_remote(
            f"{self.loader_bin} poke 0x{address & 0xFFFFFFFF:08x} "
            f"0x{data & 0xFFFFFFFF:08x}",
            timeout=15.0,
        )

    def _read_aligned_16b(
        self, aligned_addr: int, aligned_size: int, timeout: float
    ) -> bytearray:
        remote_tmp = f"/tmp/wspi_r_{os.getpid()}_{time.monotonic_ns()}.bin"
        cmd = (
            f"{self.loader_bin} read 0x{aligned_addr:08x} {aligned_size} "
            f"{remote_tmp} >/dev/null && cat {remote_tmp}; "
            f"rc=$?; rm -f {remote_tmp}; exit $rc"
        )
        raw = self._run_remote(cmd, timeout=timeout)
        if len(raw) != aligned_size:
            raise RuntimeError(
                f"Wide-SPI read returned {len(raw)} bytes, expected {aligned_size}"
            )
        return bytearray(raw)

    def _write_aligned_16b(
        self, aligned_addr: int, payload: bytes, timeout: float
    ) -> None:
        remote_tmp = f"/tmp/wspi_w_{os.getpid()}_{time.monotonic_ns()}.bin"
        cmd = (
            f"cat > {remote_tmp} && "
            f"{self.loader_bin} write 0x{aligned_addr:08x} {remote_tmp} >/dev/null; "
            f"rc=$?; rm -f {remote_tmp}; exit $rc"
        )
        self._run_remote(cmd, input_bytes=payload, timeout=timeout)

    def read_data(
        self,
        address: int,
        size: int,
        verbose: bool = True,
        timeout: float | None = None,
    ) -> bytearray:
        del verbose
        if size == 0:
            return bytearray()
        addr = address & 0xFFFFFFFF
        aligned_start = addr & ~0xF
        pad_head = addr - aligned_start
        aligned_end = (addr + size + 15) & ~0xF
        aligned_size = aligned_end - aligned_start
        to = timeout if timeout is not None else max(
            15.0, 10.0 + aligned_size / 2_000_000.0
        )
        buf = self._read_aligned_16b(aligned_start, aligned_size, timeout=to)
        return buf[pad_head:pad_head + size]

    def load_data(
        self,
        data: bytes | bytearray,
        address: int,
        timeout: float | None = None,
    ) -> None:
        payload = bytes(data)
        size = len(payload)
        if size == 0:
            return
        addr = address & 0xFFFFFFFF
        aligned_start = addr & ~0xF
        pad_head = addr - aligned_start
        aligned_end = (addr + size + 15) & ~0xF
        aligned_size = aligned_end - aligned_start
        to = timeout if timeout is not None else max(
            15.0, 10.0 + aligned_size / 2_000_000.0
        )

        if pad_head == 0 and aligned_size == size:
            self._write_aligned_16b(aligned_start, payload, timeout=to)
            return

        # Read-modify-write only the unaligned boundary 16-byte beat(s) so
        # arbitrary byte offsets and lengths behave identically to FTDI SPI.
        full = bytearray(aligned_size)
        if pad_head != 0:
            head_beat = self._read_aligned_16b(aligned_start, 16, timeout=15.0)
            full[:16] = head_beat
        tail_offset = aligned_size - 16
        if (pad_head + size) != aligned_size:
            if tail_offset == 0 and pad_head != 0:
                pass  # Already fetched single 16-byte beat above.
            else:
                tail_beat = self._read_aligned_16b(
                    aligned_start + tail_offset, 16, timeout=15.0
                )
                full[tail_offset:] = tail_beat
        full[pad_head:pad_head + size] = payload
        self._write_aligned_16b(aligned_start, bytes(full), timeout=to)

    def load_file(
        self,
        file_path: str,
        address: int,
        timeout: float | None = None
    ) -> None:
        with open(file_path, "rb") as fp:
            self.load_data(fp.read(), address, timeout=timeout)

    def set_entry_point(self, entry_point: int) -> None:
        self.write_word(self.csr_base_addr + 0x4, entry_point)

    def start_core(self) -> None:
        self.write_word(self.csr_base_addr + 0x0, 1)
        time.sleep(0.001)
        self.write_word(self.csr_base_addr + 0x0, 0)

    def poll_for_halt(
        self,
        timeout: float = 10.0,
        status_addr: int | None = None,
        status_size: int | None = None,
    ) -> bool:
        del status_addr, status_size
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            val = self.read_word(self.csr_base_addr + 0x8)
            if val == 1:
                return True
            time.sleep(0.02)
        return False

    def load_elf(
        self,
        elf_file: str,
        start_core: bool = True,
        verify: bool = False,
        poll_halt: float | None = None,
        status_addr: int | None = None,
        status_size: int | None = None,
    ) -> None:
        with open(elf_file, "rb") as fp:
            elf = ELFFile(fp)
            entry_point = int(elf.header["e_entry"])
            for seg in elf.iter_segments():
                if seg["p_type"] != "PT_LOAD":
                    continue
                filesz = int(seg["p_filesz"])
                if filesz == 0:
                    continue
                paddr = int(seg["p_vaddr"])
                data = seg.data()
                self.load_data(data, paddr)
                if verify:
                    readback = bytes(self.read_data(paddr, filesz))
                    if readback != data:
                        raise RuntimeError(
                            f"Wide-SPI ELF verify mismatch at 0x{paddr:08x} ({filesz} bytes)."
                        )

        if start_core:
            self.set_entry_point(entry_point)
            self.start_core()
        if poll_halt is not None:
            if not self.poll_for_halt(
                    timeout=poll_halt,
                    status_addr=status_addr,
                    status_size=status_size,
            ):
                raise TimeoutError(
                    f"Core did not halt within {poll_halt}s over Wide-SPI."
                )

    def read_ddr_status(self) -> dict[str, Any]:
        return decode_ddr_status(self.read_word(DDR_STATUS_ADDR))

    def wait_for_ddr_ready(
        self,
        timeout: float = 15.0,
        poll_interval: float = 0.2
    ) -> dict[str, Any]:
        return poll_ddr_ready(
            self.read_word, timeout=timeout, poll_interval=poll_interval
        )
