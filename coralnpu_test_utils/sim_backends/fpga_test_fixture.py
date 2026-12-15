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
"""Unified FPGA Test Orchestrator for CoralNPU hardware."""

from __future__ import annotations

import os
from typing import Optional, Tuple, Union

import numpy as np

from coralnpu_test_utils.coralflow.base_fixture import BaseCoralNPUFixture
from coralnpu_test_utils.ftdi_spi_master import FtdiSpiMaster
from coralnpu_test_utils.wide_spi_master import (
    DDR_STATUS_ADDR,
    DDR_WINDOW_CTRL_ADDR,
    WideSpiMaster,
    decode_ddr_status,
    poll_ddr_ready,
)
from coralnpu_test_utils.sim_backends.common_utils import (
    get_elf_dtcm_origin,
    infer_read_size_bytes,
    parse_elf_symbols,
    reconstruct_read_data,
    resolve_runfile_path,
)


class FpgaTestFixture(BaseCoralNPUFixture):
    """Unified Test Fixture for CoralNPU FPGA Hardware."""

    def __init__(
        self,
        usb_serial: Optional[str] = None,
        highmem: bool = True,
        ftdi_port: int = 1,
        csr_base_addr: int | None = None,
        auto_recovery: bool = True,
        verify: bool = False,
        som_host: Optional[str] = None,
        **_kwargs,
    ):
        super().__init__()
        self.usb_serial = usb_serial
        self.som_host = som_host
        self.highmem = highmem
        self.ftdi_port = ftdi_port
        self.auto_recovery = auto_recovery
        self.verify = verify
        self.csr_base_addr = (
            csr_base_addr if csr_base_addr is not None else
            (0x200000 if highmem else 0x30000)
        )
        # FTDI (FtdiSpiMaster) remains the default transport; WideSpiMaster is
        # strictly opt-in when som_host is explicitly provided.
        if som_host:
            self.spi_master = WideSpiMaster(
                som_host=som_host,
                csr_base_addr=self.csr_base_addr,
            )
        else:
            if not usb_serial:
                raise ValueError(
                    "usb_serial must be provided (default FTDI transport) "
                    "unless opt-in som_host is specified."
                )
            self.spi_master = FtdiSpiMaster(
                usb_serial=usb_serial,
                ftdi_port=ftdi_port,
                csr_base_addr=self.csr_base_addr,
            )

    @classmethod
    def create(
        cls,
        usb_serial: Optional[str] = None,
        highmem: bool = True,
        som_host: Optional[str] = None,
        **kwargs,
    ) -> FpgaTestFixture:
        """Factory method to instantiate the fixture."""
        return cls(
            usb_serial=usb_serial,
            highmem=highmem,
            som_host=som_host,
            **kwargs,
        )

    Create = create

    def close(self) -> None:
        if hasattr(self.spi_master, "close"):
            self.spi_master.close()

    def check_memory_accessible(
        self,
        addr_or_symbol: Union[int, str],
        pattern: int = 0x5A5A5A5A,
        restore: bool = True,
    ) -> bool:
        """Tests whether a memory address or symbol is read/write accessible via pattern probe."""
        addr = self.resolve_address(addr_or_symbol)
        orig = self.read_word(addr) if restore else None
        try:
            self.write_word(addr, pattern)
            return self.read_word(addr) == pattern
        except Exception:
            return False
        finally:
            if restore and orig is not None:
                try:
                    self.write_word(addr, orig)
                except Exception:
                    pass

    def load_elf_and_lookup_symbols(
        self,
        elf_file: str | os.PathLike,
        symbols: list[str] | None = None,
        optional: bool = False,
        optional_symbols: list[str] | None = None,
        verify: bool | None = None,
        verify_memory: bool = False,
        check_layout: bool = True,
    ) -> dict[str, int]:
        """Loads ELF binary onto FPGA hardware and resolves requested symbol table entries."""
        elf_str = os.fspath(elf_file)
        resolved_elf = ""
        if (self.highmem and elf_str.endswith(".elf")
                and not elf_str.endswith("_highmem.elf")):
            highmem_candidate = resolve_runfile_path(
                elf_str[:-4] + "_highmem.elf"
            )
            if os.path.exists(highmem_candidate):
                resolved_elf = highmem_candidate
        if not resolved_elf:
            resolved_elf = resolve_runfile_path(elf_file)
        if not os.path.exists(resolved_elf):
            raise FileNotFoundError(f"Could not find ELF file: {elf_file}")

        if check_layout:
            dtcm_origin = get_elf_dtcm_origin(resolved_elf)
            if dtcm_origin is not None:
                if self.highmem and dtcm_origin < 0x00100000:
                    raise ValueError(
                        f"[CORALFLOW / FPGA] Memory layout mismatch for '{resolved_elf}':\n"
                        f"  Binary was compiled for LOWMEM (DTCM at 0x{dtcm_origin:08x} < 0x00100000),\n"
                        f"  but fixture is configured for HIGHMEM (CSR base 0x{self.csr_base_addr:05x}, 1MB ITCM, 1MB DTCM).\n"
                        f"  Data at 0x{dtcm_origin:08x} falls inside instruction TCM on Highmem hardware,\n"
                        f"  which will cause the core to trap or hang.\n"
                        f"  Fix: compile with highmem parameters (itcm_size_kbytes=1024, dtcm_size_kbytes=1024)\n"
                        f"       or provide a *_highmem.elf binary.\n"
                        f"       If running on a custom lowmem FPGA bitstream, pass --lowmem."
                    )
                elif not self.highmem and dtcm_origin >= 0x00100000:
                    raise ValueError(
                        f"[CORALFLOW / FPGA] Memory layout mismatch for '{resolved_elf}':\n"
                        f"  Binary was compiled for HIGHMEM (DTCM at 0x{dtcm_origin:08x} >= 0x00100000),\n"
                        f"  but fixture is configured for LOWMEM (CSR base 0x{self.csr_base_addr:05x}, 8KB ITCM, 32KB DTCM).\n"
                        f"  Fix: pass --highmem on the command line or configure highmem=True."
                    )

        self.entry_point, self.symbols, self.symbol_sizes = parse_elf_symbols(
            resolved_elf,
            symbols=symbols,
            optional_symbols=optional_symbols,
            strict=not optional,
            require_symtab=True,
        )

        should_verify = self.verify if verify is None else verify
        self.spi_master.load_elf(
            resolved_elf, start_core=False, verify=should_verify
        )

        if verify_memory:
            for s, addr in self.symbols.items():
                if not self.check_memory_accessible(addr):
                    raise RuntimeError(
                        f"Memory accessibility check failed for symbol '{s}' at 0x{addr:08x}"
                    )

        return self.symbols

    # SPI throughput constants based on measured FTDI SPI master transfers
    SPI_WRITE_BYTES_PER_SEC: float = 2_000_000.0  # ~2 MB/s write throughput
    SPI_READ_BYTES_PER_SEC: float = 500_000.0  # ~500 kB/s read throughput
    BASE_TRANSFER_TIMEOUT_SEC: float = 10.0  # Base setup/overhead latency
    TRANSFER_SAFETY_MARGIN: float = 2.0  # 2.0x safety factor for bus contention

    @classmethod
    def calculate_transfer_timeout(
        cls,
        size_bytes: int,
        is_read: bool = False,
        base_sec: float = BASE_TRANSFER_TIMEOUT_SEC,
        safety_factor: float = TRANSFER_SAFETY_MARGIN,
    ) -> float:
        """Calculates transfer timeout based on size, direction, and measured SPI throughput."""
        rate = (
            cls.SPI_READ_BYTES_PER_SEC
            if is_read else cls.SPI_WRITE_BYTES_PER_SEC
        )
        return base_sec + (size_bytes / rate) * safety_factor

    @classmethod
    def calculate_write_timeout(cls, size_bytes: int) -> float:
        """Calculates write transfer timeout based on SPI write rate (~2 MB/s)."""
        return cls.calculate_transfer_timeout(size_bytes, is_read=False)

    @classmethod
    def calculate_read_timeout(cls, size_bytes: int) -> float:
        """Calculates read transfer timeout based on SPI read rate (~500 kB/s)."""
        return cls.calculate_transfer_timeout(size_bytes, is_read=True)

    def write(
        self,
        addr_or_symbol: Union[int, str],
        data: Union[bytes, bytearray, np.ndarray, int, np.integer],
        offset: int = 0,
        timeout: Optional[float] = None,
    ):
        """Writes data (scalar integer, NumPy array, or bytes) to memory or a resolved symbol."""
        addr = self.resolve_address(addr_or_symbol, offset=offset)

        if isinstance(data, (int, np.integer)) and not isinstance(data, bool):
            self.spi_master.write_word(addr, int(data) & 0xFFFFFFFF)
        elif isinstance(data, np.ndarray):
            data_bytes = data.tobytes()
            to = (
                timeout if timeout is not None else
                self.calculate_write_timeout(len(data_bytes))
            )
            self.spi_master.load_data(data_bytes, addr, timeout=to)
        elif isinstance(data, (bytes, bytearray)):
            to = (
                timeout if timeout is not None else
                self.calculate_write_timeout(len(data))
            )
            self.spi_master.load_data(bytes(data), addr, timeout=to)
        else:
            raise TypeError(f"Unsupported data type for write: {type(data)}")

    def write_word(
        self,
        addr_or_symbol: Union[int, str],
        value: Union[int, np.integer],
        offset: int = 0,
    ):
        """Writes a single 32-bit word to memory."""
        self.spi_master.write_word(
            self.resolve_address(addr_or_symbol, offset=offset),
            int(value) & 0xFFFFFFFF,
        )

    def write_ptr(self, addr_symbol: str, data_symbol: str, offset: int = 0):
        """Writes the pointer address of data_symbol into addr_symbol."""
        self.write_word(
            addr_symbol, self.resolve_address(data_symbol, offset=offset)
        )

    def read(
        self,
        addr_or_symbol: Union[int, str],
        size: Optional[int] = None,
        offset: int = 0,
        dtype: Optional[np.dtype] = None,
        shape: Optional[Tuple[int, ...]] = None,
        timeout: Optional[float] = None,
    ) -> np.ndarray:
        """Reads data from memory or a resolved symbol with automatic dtype/shape reconstruction."""
        addr = self.resolve_address(addr_or_symbol, offset=offset)
        try:
            nbytes = infer_read_size_bytes(
                addr_or_symbol,
                self.symbol_sizes,
                size=size,
                dtype=dtype,
                shape=shape,
            )
        except ValueError:
            nbytes = 4

        to = (
            timeout
            if timeout is not None else self.calculate_read_timeout(nbytes)
        )
        raw_bytes = self.spi_master.read_data(addr, nbytes, timeout=to)
        return reconstruct_read_data(raw_bytes, dtype=dtype, shape=shape)

    def read_word(
        self, addr_or_symbol: Union[int, str], offset: int = 0
    ) -> int:
        """Reads a single 32-bit word from memory."""
        return int(
            self.spi_master.read_word(
                self.resolve_address(addr_or_symbol, offset=offset)
            )
        )

    def run_to_halt(
        self,
        timeout_sec: float = 60.0,
        timeout_cycles: Optional[int] = None,
    ) -> bool:
        """Starts core execution from entry point and polls for halt status."""
        del timeout_cycles
        if self.entry_point is None:
            raise ValueError(
                "Entry point is not set. Load an ELF binary first."
            )
        self.spi_master.set_entry_point(self.entry_point)
        self.spi_master.start_core()
        if not self.spi_master.poll_for_halt(timeout=timeout_sec):
            raise TimeoutError(
                f"FPGA core did not halt within {timeout_sec}s timeout."
            )
        return True

    def soft_reset(self):
        """Performs a non-destructive soft reset of the CoralNPU core."""
        self.spi_master.soft_reset()

    def reset_hardware(self):
        """Performs a non-destructive soft reset of the CoralNPU core."""
        self.soft_reset()

    def get_cycle_count(self) -> Optional[int]:
        """Reads hardware execution cycle count from resolved cycle counter symbols."""
        for sym in ["cycle_count", "csr_cycle_count"]:
            if sym in self.symbols:
                return int(self.read_word(sym))
        if "cycle_count_hi" in self.symbols and "cycle_count_lo" in self.symbols:
            return (int(self.read_word("cycle_count_hi")) << 32) | int(
                self.read_word("cycle_count_lo")
            )
        return None

    def get_core_frequency_mhz(self) -> int:
        """Retrieves core clock frequency in MHz from FPGA hardware Clock Table register (0x40001000)."""
        try:
            if self.read_word(0x40001000) == 0x434C4B54:  # "CLKT"
                freq = int(self.read_word(0x40001004))
                if 1 <= freq <= 500:
                    return freq
        except Exception:
            pass
        return 50  # Default 50 MHz for Nexus FPGA bitstream

    def get_core_frequency_hz(self) -> int:
        """Retrieves core clock frequency in Hz."""
        return self.get_core_frequency_mhz() * 1_000_000

    def read_ddr_status(self) -> dict:
        """Reads and decodes DDR_STATUS (0x4000_1010) from clk_table."""
        return decode_ddr_status(self.read_word(DDR_STATUS_ADDR))

    def wait_for_ddr_ready(
        self, timeout_sec: float = 15.0, poll_interval: float = 0.2
    ) -> dict:
        """Deterministically polls DDR_STATUS until calib_complete && scrub_done."""
        return poll_ddr_ready(
            self.read_word, timeout=timeout_sec, poll_interval=poll_interval
        )

    def set_ddr_bank(self, bank: int, slverr_mode: bool = True) -> None:
        """Selects active 2 GiB bank (0..7) in DDR_WINDOW_CTRL (0x4000_1014)."""
        if not 0 <= bank <= 7:
            raise ValueError(f"DDR bank must be 0..7, got {bank}")
        val = (bank & 0x7) | ((1 if slverr_mode else 0) << 8)
        self.write_word(DDR_WINDOW_CTRL_ADDR, val)
