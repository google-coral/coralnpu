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

import collections
import logging

import cocotb
import numpy as np
from cocotb.triggers import RisingEdge

from tb.analysis import AnalysisPort
from tb.axi_beats import (
    beat_addresses, beat_lanes, lane_addresses, split_lanes, strobe_addresses
)
from tb.transaction import AxiTransaction, TxnKind, AxiResp


def _bytes_and_x(values: list) -> tuple[np.ndarray, np.ndarray]:
    """`values` as bytes (0 for None), and which of them were None"""
    x = np.array([value is None for value in values], dtype=bool)
    data = np.array([value or 0 for value in values], dtype=np.uint8)
    return data, x


class AxiMonitor:
    CHANNELS = (
        "write_addr", "write_data", "write_resp", "read_addr", "read_data"
    )

    def __init__(self, name: str, dut, prefix: str):
        self.name = name
        self.dut = dut
        self.prefix = prefix
        self.bus_bytes = len(self._sig("write_data_bits_data")) // 8
        self._handshake = {
            channel:
            (self._sig(f"{channel}_valid"), self._sig(f"{channel}_ready"))
            for channel in self.CHANNELS
        }
        self.write_ap = AnalysisPort(f"{name}.write_ap")
        self.read_ap = AnalysisPort(f"{name}.read_ap")
        self.log = logging.getLogger(f"cocotb.{name}")

    def _sig(self, signal: str):
        return getattr(self.dut, f"{self.prefix}_{signal}")

    def _fire(self, channel: str) -> bool:
        valid, ready = self._handshake[channel]
        return valid.value == 1 and ready.value == 1

    def _lane(self, data) -> list:
        """The bus's byte lanes, lane 0 first; None for a lane with X or Z"""
        value = data.value
        try:
            lanes = value.to_unsigned().to_bytes(self.bus_bytes, "little")
        except ValueError:
            return split_lanes(str(value), self.bus_bytes)
        return list(lanes)

    def start(self):
        cocotb.start_soon(self._write_path())
        cocotb.start_soon(self._read_path())

    async def _write_path(self):
        aw_addr = self._sig("write_addr_bits_addr")
        aw_id = self._sig("write_addr_bits_id")
        aw_len = self._sig("write_addr_bits_len")
        aw_size = self._sig("write_addr_bits_size")
        aw_burst = self._sig("write_addr_bits_burst")
        w_data = self._sig("write_data_bits_data")
        w_strb = self._sig("write_data_bits_strb")
        w_last = self._sig("write_data_bits_last")
        b_id = self._sig("write_resp_bits_id")
        b_resp = self._sig("write_resp_bits_resp")

        addrs = collections.deque()
        bursts = collections.deque()
        awaiting_b = collections.defaultdict(collections.deque)
        beats = []
        while True:
            await RisingEdge(self.dut.io_aclk)
            if self._fire("write_addr"):
                addrs.append((
                    aw_addr.value.to_unsigned(),
                    aw_id.value.to_unsigned(),
                    aw_len.value.to_unsigned(),
                    aw_size.value.to_unsigned(),
                    aw_burst.value.to_unsigned(),
                ))
            if self._fire("write_data"):
                beats.append((self._lane(w_data), w_strb.value.to_unsigned()))
                if w_last.value == 1:
                    bursts.append(beats)
                    beats = []
            while addrs and bursts:
                addr, axi_id, burst_len, size, burst_type = addrs.popleft()
                burst = bursts.popleft()
                assert len(burst) == burst_len + 1, (
                    f"{self.name}: write id={axi_id} got {len(burst)} beats, "
                    f"AWLEN={burst_len} expects {burst_len + 1}"
                )
                beat_addrs = beat_addresses(addr, size, burst_len, burst_type)
                data, byte_addrs = [], []
                for beat_addr, (lanes, strb) in zip(beat_addrs, burst):
                    written = strobe_addresses(beat_addr, strb, self.bus_bytes)
                    byte_addrs += written
                    data += [lanes[a % self.bus_bytes] for a in written]
                data, x_bytes = _bytes_and_x(data)
                awaiting_b[axi_id].append(
                    AxiTransaction(
                        TxnKind.WRITE,
                        addr,
                        data,
                        byte_addrs=np.array(byte_addrs, dtype=np.int64),
                        x_bytes=x_bytes,
                        axi_id=axi_id,
                        burst_len=burst_len,
                        size=size,
                    )
                )
            if self._fire("write_resp"):
                axi_id = b_id.value.to_unsigned()
                assert awaiting_b[
                    axi_id
                ], f"{self.name}: B response id={axi_id} matches no write"
                txn = awaiting_b[axi_id].popleft()
                txn.resp = AxiResp(b_resp.value.to_unsigned())
                self.log.info(f"saw {txn}")
                self.write_ap.write(txn)

    async def _read_path(self):
        ar_addr = self._sig("read_addr_bits_addr")
        ar_id = self._sig("read_addr_bits_id")
        ar_len = self._sig("read_addr_bits_len")
        ar_size = self._sig("read_addr_bits_size")
        ar_burst = self._sig("read_addr_bits_burst")
        r_data = self._sig("read_data_bits_data")
        r_last = self._sig("read_data_bits_last")
        r_resp = self._sig("read_data_bits_resp")
        r_id = self._sig("read_data_bits_id")

        pending = collections.defaultdict(collections.deque)
        beats = collections.defaultdict(list)
        worst = collections.defaultdict(int)
        while True:
            await RisingEdge(self.dut.io_aclk)
            if self._fire("read_addr"):
                pending[ar_id.value.to_unsigned()].append((
                    ar_addr.value.to_unsigned(), ar_len.value.to_unsigned(),
                    ar_size.value.to_unsigned(), ar_burst.value.to_unsigned()
                ))
            if not self._fire("read_data"):
                continue
            axi_id = r_id.value.to_unsigned()
            assert pending[
                axi_id
            ], f"{self.name}: R beat id={axi_id} matches no read address"
            beats[axi_id].append(self._lane(r_data))
            worst[axi_id] = max(worst[axi_id], r_resp.value.to_unsigned())
            if r_last.value != 1:
                continue
            addr, burst_len, size, burst = pending[axi_id].popleft()
            received = beats.pop(axi_id)
            assert len(received) == burst_len + 1, (
                f"{self.name}: read id={axi_id} got {len(received)} beats, "
                f"ARLEN={burst_len} expects {burst_len + 1}"
            )
            beat_addrs = beat_addresses(addr, size, burst_len, burst)
            data, byte_addrs = [], []
            for beat, beat_addr in zip(received, beat_addrs):
                active = beat_lanes(beat_addr, size, self.bus_bytes)
                data += [beat[lane] for lane in active]
                byte_addrs += lane_addresses(beat_addr, active, self.bus_bytes)
            data, x_bytes = _bytes_and_x(data)
            txn = AxiTransaction(
                TxnKind.READ,
                addr,
                data,
                byte_addrs=np.array(byte_addrs, dtype=np.int64),
                x_bytes=x_bytes,
                n_bytes=len(data),
                resp=AxiResp(worst.pop(axi_id)),
                axi_id=axi_id,
                burst_len=burst_len,
                size=size,
            )
            self.log.info(f"saw {txn}")
            self.read_ap.write(txn)
