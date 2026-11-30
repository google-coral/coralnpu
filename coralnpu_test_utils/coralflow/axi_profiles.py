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
"""Shared AXI bus modeling profiles and frequency-grouped sweep sets for CoralFlow.

Profiles model external memory accessed via CoralNPU's AXI master interface in
core clock cycles. Because cycle latencies depend on CoralNPU's operating
frequency, profiles are grouped into frequency-specific sets (250 MHz, 500 MHz,
800 MHz) plus an optional PCIe host-memory set.

All preset collections use immutable ``tuple`` containers rather than ``list``
(to prevent accidental mutation of shared globals) or ``set`` (whose iteration
order is randomized across processes, which would break CoralFlow's
index-based Bazel test sharding).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Union

AXI_BUS_PARAM_KEYS: frozenset[str] = frozenset({
    "read_delay_cycles",
    "write_delay_cycles",
    "max_tx",
    "ext_bus_width_bits",
})


@dataclass(frozen=True)
class AxiProfile:
    """Named AXI slave bus modeling configuration.

    Attributes:
        name: Identifier suffix used in generated sweep testcase names
            (``<test_func>__<name>``). Must be a valid Python identifier.
        read_delay_cycles: Base read response latency in core clock cycles.
        write_delay_cycles: Base write response latency in core clock cycles.
        max_tx: Unified in-flight transaction limit (reads + writes), or
            ``None`` for unlimited.
        ext_bus_width_bits: External data bus width in bits (positive multiple
            of 8), or ``None`` for the core's native AXI width. Peak external
            half-duplex bandwidth at core frequency ``f`` is
            ``f * ext_bus_width_bits / 8`` (capped by the core's own AXI width
            when ``ext_bus_width_bits`` exceeds it).
    """

    name: str
    read_delay_cycles: int = 0
    write_delay_cycles: int = 0
    max_tx: int | None = None
    ext_bus_width_bits: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.isidentifier():
            raise ValueError(
                "AxiProfile.name must be a valid Python identifier, "
                f"got {self.name!r}"
            )
        if (isinstance(self.read_delay_cycles, bool)
                or not isinstance(self.read_delay_cycles, int)
                or self.read_delay_cycles < 0):
            raise ValueError(
                "read_delay_cycles must be an int >= 0, "
                f"got {self.read_delay_cycles!r}"
            )
        if (isinstance(self.write_delay_cycles, bool)
                or not isinstance(self.write_delay_cycles, int)
                or self.write_delay_cycles < 0):
            raise ValueError(
                "write_delay_cycles must be an int >= 0, "
                f"got {self.write_delay_cycles!r}"
            )
        if self.max_tx is not None and (isinstance(self.max_tx, bool)
                                        or not isinstance(self.max_tx, int)
                                        or self.max_tx < 1):
            raise ValueError(
                f"max_tx must be an int >= 1 or None, got {self.max_tx!r}"
            )
        if self.ext_bus_width_bits is not None and (
                isinstance(self.ext_bus_width_bits, bool)
                or not isinstance(self.ext_bus_width_bits, int)
                or self.ext_bus_width_bits < 8
                or self.ext_bus_width_bits % 8 != 0):
            raise ValueError(
                "ext_bus_width_bits must be a positive multiple of 8 or None, "
                f"got {self.ext_bus_width_bits!r}"
            )

    def to_fixture_kwargs(self) -> dict[str, int | None]:
        """Returns fixture kwargs matching CoreMiniAxiInterface parameters."""
        return {
            "read_delay_cycles": self.read_delay_cycles,
            "write_delay_cycles": self.write_delay_cycles,
            "max_tx": self.max_tx,
            "ext_bus_width_bits": self.ext_bus_width_bits,
        }


class AxiBusProfile(Enum):
    """Shared AXI bus modeling presets for ARM App-class, AI-xMCU, and PCIe SoCs.

    Physical latency targets (cycle counts = round(target_ns / period_ns)):
      - App-class SoC SRAM (256b, max_tx=32): ~20 ns read, ~12 ns write.
      - AI-xMCU SoC SRAM (128b, max_tx=16): ~15-16 ns read, ~10 ns write.
      - App-class LPDDR5 (256b, max_tx=64): ~80 ns read, ~32 ns posted write.
      - LPDDR4X / AI-xMCU SiP DRAM (128b, max_tx=32): ~100 ns read, ~40 ns
        posted write.
      - Narrow 64b / shared DRAM (64b, max_tx=16): ~120 ns read, ~48 ns write.
      - PCIe Host Memory (128b bridge, max_tx=128): ~500 ns read, ~40 ns
        posted write.
    """

    # Frequency-independent ideal baseline (native core bus, 0 delay, unlimited).
    IDEAL = AxiProfile("ideal")

    # --- 250 MHz (4.0 ns/cycle) ---
    # App-class Cortex-A SoC (CMN/NIC-450 256b fabric + banked SRAM, 8.0 GB/s ext).
    SRAM_APP_250MHZ = AxiProfile(
        "sram_app_250mhz",
        read_delay_cycles=5,
        write_delay_cycles=3,
        max_tx=32,
        ext_bus_width_bits=256,
    )
    # AI-xMCU (e.g., Cortex-M85 + 128b AXI5 banked SRAM, 4.0 GB/s ext).
    SRAM_XMCU_250MHZ = AxiProfile(
        "sram_xmcu_250mhz",
        read_delay_cycles=4,
        write_delay_cycles=3,
        max_tx=16,
        ext_bus_width_bits=128,
    )
    # App-class LPDDR5-6400 via NoC + DMC-620/uMCTL2 (256b port, 8.0 GB/s ext).
    LPDDR5_APP_250MHZ = AxiProfile(
        "lpddr5_app_250mhz",
        read_delay_cycles=20,
        write_delay_cycles=8,
        max_tx=64,
        ext_bus_width_bits=256,
    )
    # Mid-range LPDDR4X-4266 or AI-xMCU SiP DRAM (128b port, 4.0 GB/s ext).
    DRAM_XMCU_250MHZ = AxiProfile(
        "dram_xmcu_250mhz",
        read_delay_cycles=25,
        write_delay_cycles=10,
        max_tx=32,
        ext_bus_width_bits=128,
    )
    # Narrow 64b / heavily shared DRAM port (64b ext bus, 2.0 GB/s ext).
    DRAM_CONSTRAINED_250MHZ = AxiProfile(
        "dram_constrained_250mhz",
        read_delay_cycles=30,
        write_delay_cycles=12,
        max_tx=16,
        ext_bus_width_bits=64,
    )
    # PCIe host memory via 128b AXI bridge with extended tags (4.0 GB/s ext).
    PCIE_HOST_250MHZ = AxiProfile(
        "pcie_host_250mhz",
        read_delay_cycles=125,
        write_delay_cycles=10,
        max_tx=128,
        ext_bus_width_bits=128,
    )

    # --- 500 MHz (2.0 ns/cycle) ---
    # App-class SoC SRAM (256b fabric, 16.0 GB/s ext).
    SRAM_APP_500MHZ = AxiProfile(
        "sram_app_500mhz",
        read_delay_cycles=10,
        write_delay_cycles=6,
        max_tx=32,
        ext_bus_width_bits=256,
    )
    # AI-xMCU SoC SRAM (128b AXI5 fabric, 8.0 GB/s ext).
    SRAM_XMCU_500MHZ = AxiProfile(
        "sram_xmcu_500mhz",
        read_delay_cycles=8,
        write_delay_cycles=5,
        max_tx=16,
        ext_bus_width_bits=128,
    )
    # App-class LPDDR5-6400 (256b port, 16.0 GB/s ext).
    LPDDR5_APP_500MHZ = AxiProfile(
        "lpddr5_app_500mhz",
        read_delay_cycles=40,
        write_delay_cycles=16,
        max_tx=64,
        ext_bus_width_bits=256,
    )
    # Mid-range LPDDR4X-4266 or AI-xMCU SiP DRAM (128b port, 8.0 GB/s ext).
    DRAM_XMCU_500MHZ = AxiProfile(
        "dram_xmcu_500mhz",
        read_delay_cycles=50,
        write_delay_cycles=20,
        max_tx=32,
        ext_bus_width_bits=128,
    )
    # Narrow 64b / heavily shared DRAM port (64b ext bus, 4.0 GB/s ext).
    DRAM_CONSTRAINED_500MHZ = AxiProfile(
        "dram_constrained_500mhz",
        read_delay_cycles=60,
        write_delay_cycles=24,
        max_tx=16,
        ext_bus_width_bits=64,
    )
    # PCIe host memory via 128b AXI bridge with extended tags (8.0 GB/s ext).
    PCIE_HOST_500MHZ = AxiProfile(
        "pcie_host_500mhz",
        read_delay_cycles=250,
        write_delay_cycles=20,
        max_tx=128,
        ext_bus_width_bits=128,
    )

    # --- 800 MHz (1.25 ns/cycle) ---
    # App-class SoC SRAM (256b fabric, 25.6 GB/s ext).
    SRAM_APP_800MHZ = AxiProfile(
        "sram_app_800mhz",
        read_delay_cycles=16,
        write_delay_cycles=10,
        max_tx=32,
        ext_bus_width_bits=256,
    )
    # AI-xMCU SoC SRAM (128b AXI5 fabric, 12.8 GB/s ext).
    SRAM_XMCU_800MHZ = AxiProfile(
        "sram_xmcu_800mhz",
        read_delay_cycles=12,
        write_delay_cycles=8,
        max_tx=16,
        ext_bus_width_bits=128,
    )
    # App-class LPDDR5-6400 (256b port, 25.6 GB/s ext).
    LPDDR5_APP_800MHZ = AxiProfile(
        "lpddr5_app_800mhz",
        read_delay_cycles=64,
        write_delay_cycles=26,
        max_tx=64,
        ext_bus_width_bits=256,
    )
    # Mid-range LPDDR4X-4266 or AI-xMCU SiP DRAM (128b port, 12.8 GB/s ext).
    DRAM_XMCU_800MHZ = AxiProfile(
        "dram_xmcu_800mhz",
        read_delay_cycles=80,
        write_delay_cycles=32,
        max_tx=32,
        ext_bus_width_bits=128,
    )
    # Narrow 64b / heavily shared DRAM port (64b ext bus, 6.4 GB/s ext).
    DRAM_CONSTRAINED_800MHZ = AxiProfile(
        "dram_constrained_800mhz",
        read_delay_cycles=96,
        write_delay_cycles=38,
        max_tx=16,
        ext_bus_width_bits=64,
    )
    # PCIe host memory via 128b AXI bridge with extended tags (12.8 GB/s ext).
    PCIE_HOST_800MHZ = AxiProfile(
        "pcie_host_800mhz",
        read_delay_cycles=400,
        write_delay_cycles=32,
        max_tx=128,
        ext_bus_width_bits=128,
    )


class AxiProfileSet(Enum):
    """Named frequency/platform groups of AXI bus profiles."""

    CLK_250MHZ = (
        AxiBusProfile.SRAM_APP_250MHZ,
        AxiBusProfile.SRAM_XMCU_250MHZ,
        AxiBusProfile.LPDDR5_APP_250MHZ,
        AxiBusProfile.DRAM_XMCU_250MHZ,
        AxiBusProfile.DRAM_CONSTRAINED_250MHZ,
    )
    CLK_500MHZ = (
        AxiBusProfile.SRAM_APP_500MHZ,
        AxiBusProfile.SRAM_XMCU_500MHZ,
        AxiBusProfile.LPDDR5_APP_500MHZ,
        AxiBusProfile.DRAM_XMCU_500MHZ,
        AxiBusProfile.DRAM_CONSTRAINED_500MHZ,
    )
    CLK_800MHZ = (
        AxiBusProfile.SRAM_APP_800MHZ,
        AxiBusProfile.SRAM_XMCU_800MHZ,
        AxiBusProfile.LPDDR5_APP_800MHZ,
        AxiBusProfile.DRAM_XMCU_800MHZ,
        AxiBusProfile.DRAM_CONSTRAINED_800MHZ,
    )
    PCIE_HOST = (
        AxiBusProfile.PCIE_HOST_250MHZ,
        AxiBusProfile.PCIE_HOST_500MHZ,
        AxiBusProfile.PCIE_HOST_800MHZ,
    )


DEFAULT_AXI_PROFILE_SETS: tuple[AxiProfileSet, ...] = (
    AxiProfileSet.CLK_250MHZ,
    AxiProfileSet.CLK_500MHZ,
    AxiProfileSet.CLK_800MHZ,
)

DEFAULT_AXI_PROFILES: tuple[AxiBusProfile, ...] = (
    AxiBusProfile.IDEAL,
    *AxiProfileSet.CLK_250MHZ.value,
    *AxiProfileSet.CLK_500MHZ.value,
    *AxiProfileSet.CLK_800MHZ.value,
)

AxiProfileLike = Union[AxiBusProfile, AxiProfile]
AxiProfileSetLike = Union[AxiProfileSet, Sequence[AxiProfileLike]]


def _to_axi_profile(item: AxiProfileLike) -> AxiProfile:
    if isinstance(item, AxiBusProfile):
        return item.value
    if isinstance(item, AxiProfile):
        return item
    raise TypeError(
        "Expected AxiBusProfile or AxiProfile, "
        f"got {type(item).__name__}: {item!r}"
    )


def _validate_ordered_sequence(obj: object, arg_name: str) -> Sequence:
    if isinstance(obj, (set, frozenset)):
        raise TypeError(
            f"{arg_name} must be an ordered sequence (tuple or list), not "
            f"{type(obj).__name__}; deterministic ordering is required for "
            "Bazel test sharding."
        )
    if isinstance(obj, (str, bytes)) or not isinstance(obj, Sequence):
        raise TypeError(
            f"{arg_name} must be an ordered sequence (tuple or list), "
            f"got {type(obj).__name__}: {obj!r}"
        )
    return obj


def resolve_axi_profiles(
    profile_sets: Sequence[AxiProfileSetLike] | None = None,
    profiles: Sequence[AxiProfileLike] | None = None,
) -> tuple[AxiProfile, ...]:
    """Combines zero-to-many profile sets and extra profiles deterministically.

    When both ``profile_sets`` and ``profiles`` are ``None``, returns the
    built-in ``DEFAULT_AXI_PROFILES`` (``IDEAL`` plus 250/500/800 MHz sets).
    Identical ``AxiProfile`` entries are deduplicated preserving first-seen
    order; distinct profiles with colliding names raise ``ValueError``.
    """
    raw_items: list[AxiProfile] = []
    if profile_sets is None and profiles is None:
        raw_items.extend(_to_axi_profile(p) for p in DEFAULT_AXI_PROFILES)
    else:
        if profile_sets is not None:
            for pset in _validate_ordered_sequence(profile_sets,
                                                   "profile_sets"):
                if isinstance(pset, AxiProfileSet):
                    members = pset.value
                else:
                    members = _validate_ordered_sequence(
                        pset, "profile_sets element"
                    )
                for member in members:
                    raw_items.append(_to_axi_profile(member))
        if profiles is not None:
            for item in _validate_ordered_sequence(profiles, "profiles"):
                raw_items.append(_to_axi_profile(item))

    if not raw_items:
        raise ValueError(
            "AXI sweep requires at least one profile; got empty profile_sets "
            "and profiles."
        )

    by_name: dict[str, AxiProfile] = {}
    resolved: list[AxiProfile] = []
    for prof in raw_items:
        existing = by_name.get(prof.name)
        if existing is not None:
            if existing != prof:
                raise ValueError(
                    f"Conflicting AXI profiles share name {prof.name!r}: "
                    f"{existing!r} vs {prof!r}"
                )
            continue
        by_name[prof.name] = prof
        resolved.append(prof)
    return tuple(resolved)
