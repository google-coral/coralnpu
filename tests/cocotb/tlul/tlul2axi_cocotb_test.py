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
import enum
import random

from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge


class TLUL_OpcodeA(enum.IntEnum):
    PutFullData = 0
    PutPartialData = 1
    Get = 4


class TLUL_OpcodeD(enum.IntEnum):
    AccessAck = 0
    AccessAckData = 1


async def reset_dut(dut):
    """Applies reset to the DUT."""
    dut.reset.value = 1
    dut.io_tl_a_valid.value = 0
    dut.io_tl_d_ready.value = 0
    dut.io_tl_a_bits_opcode.value = 0
    dut.io_tl_a_bits_param.value = 0
    dut.io_tl_a_bits_size.value = 0
    dut.io_tl_a_bits_source.value = 0
    dut.io_tl_a_bits_address.value = 0
    dut.io_tl_a_bits_mask.value = 0
    dut.io_tl_a_bits_data.value = 0
    dut.io_tl_a_bits_user_rsvd.value = 0
    dut.io_tl_a_bits_user_instr_type.value = 0x9
    dut.io_tl_a_bits_user_cmd_intg.value = 0
    dut.io_tl_a_bits_user_data_intg.value = 0
    await ClockCycles(dut.clock, 2)
    dut.reset.value = 0
    await ClockCycles(dut.clock, 2)


async def wait_for_signal(clock, signal, timeout_cycles=1000, message=None):
    """Waits for a signal to be asserted."""
    if message is None:
        message = f"Timeout waiting for {signal._name}"

    for _ in range(timeout_cycles):
        await RisingEdge(clock)
        if signal.value:
            return
    else:
        raise RuntimeError(message)


async def tl_send_get(
    dut, address, source, size, instr_type=0x9, timeout_cycles=1000
):
    """Sends a TileLink Get request."""
    dut.io_tl_a_valid.value = 1
    dut.io_tl_a_bits_opcode.value = TLUL_OpcodeA.Get
    dut.io_tl_a_bits_address.value = address
    dut.io_tl_a_bits_source.value = source
    dut.io_tl_a_bits_size.value = size
    dut.io_tl_a_bits_mask.value = 0  # Mask is ignored for Get
    dut.io_tl_a_bits_data.value = 0  # Data is ignored for Get
    dut.io_tl_a_bits_user_instr_type.value = instr_type

    await wait_for_signal(dut.clock, dut.io_tl_a_ready, timeout_cycles)

    dut.io_tl_a_valid.value = 0


async def tl_send_put(
    dut, address, source, size, data, mask, timeout_cycles=1000
):
    """Sends a TileLink PutFullData request."""
    dut.io_tl_a_valid.value = 1
    dut.io_tl_a_bits_opcode.value = TLUL_OpcodeA.PutFullData
    dut.io_tl_a_bits_address.value = address
    dut.io_tl_a_bits_source.value = source
    dut.io_tl_a_bits_size.value = size
    dut.io_tl_a_bits_data.value = data
    dut.io_tl_a_bits_mask.value = mask

    await wait_for_signal(dut.clock, dut.io_tl_a_ready, timeout_cycles)

    dut.io_tl_a_valid.value = 0


@cocotb.test()
async def test_put_request(dut):
    """Tests a simple Put request."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    # Reset
    await reset_dut(dut)

    # AXI slave initial state
    dut.io_axi_read_addr_ready.value = 0
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Test parameters
    addr_width = 32
    source_width = 6
    data_width_bytes = 32  # Corresponds to 256 bits
    timeout_cycles = 1000

    size_power = random.randint(0, 5)  # 2**5 = 32 bytes
    test_size = size_power
    num_bytes = 2**size_power

    test_addr = random.randint(0, (2**addr_width) - 1)
    test_source = random.randint(0, (2**source_width) - 1)
    test_data = random.randint(0, (2**(data_width_bytes * 8)) - 1)
    test_mask = (1 << num_bytes) - 1

    # Drive TL Put request
    await tl_send_put(
        dut,
        address=test_addr,
        source=test_source,
        size=test_size,
        data=test_data,
        mask=test_mask,
        timeout_cycles=timeout_cycles
    )

    #
    # Check AXI Write Address and Data Channels
    #
    await wait_for_signal(
        dut.clock, dut.io_axi_write_addr_valid, timeout_cycles,
        "Timeout waiting for AXI AWVALID for Put"
    )

    assert dut.io_axi_write_addr_valid.value, "AXI AWVALID should be high"
    assert dut.io_axi_write_data_valid.value, "AXI WVALID should be high"
    assert dut.io_axi_write_addr_bits_addr.value == test_addr, "AXI AWADDR is incorrect"
    assert dut.io_axi_write_addr_bits_id.value == test_source, "AXI AWID is incorrect"
    assert dut.io_axi_write_addr_bits_size.value == test_size, "AXI AWSIZE is incorrect"
    assert dut.io_axi_write_data_bits_data.value == test_data, "AXI WDATA is incorrect"
    assert dut.io_axi_write_data_bits_strb.value == test_mask, "AXI WSTRB is incorrect"

    # AXI slave accepts the request
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    await RisingEdge(dut.clock)
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0

    #
    # AXI slave provides write response
    #
    await RisingEdge(dut.clock)
    dut.io_axi_write_resp_valid.value = 1
    dut.io_axi_write_resp_bits_id.value = test_source
    dut.io_axi_write_resp_bits_resp.value = 0  # OKAY

    await wait_for_signal(
        dut.clock, dut.io_axi_write_resp_ready, timeout_cycles
    )
    dut.io_axi_write_resp_valid.value = 0

    #
    # Check TileLink D Channel
    #
    dut.io_tl_d_ready.value = 1
    await wait_for_signal(
        dut.clock, dut.io_tl_d_valid, timeout_cycles,
        "Timeout waiting for TL D_VALID for Put"
    )

    assert dut.io_tl_d_valid.value, "TL D_VALID should be high"
    assert dut.io_tl_d_bits_opcode.value == TLUL_OpcodeD.AccessAck, "TL D_OPCODE should be AccessAck"
    assert dut.io_tl_d_bits_size.value == test_size, "TL D_SIZE is incorrect"
    assert dut.io_tl_d_bits_source.value == test_source, "TL D_SOURCE is incorrect"
    assert not dut.io_tl_d_bits_error.value, "TL D_ERROR should be low"
    dut.io_tl_d_ready.value = 0

    # Allow a few extra cycles for waveform viewing.
    await ClockCycles(dut.clock, 5)


@cocotb.test()
async def test_get_request(dut):
    """Tests a simple Get request."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    # Reset
    await reset_dut(dut)

    # AXI slave initial state
    dut.io_axi_read_addr_ready.value = 0
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Test parameters
    addr_width = 32
    source_width = 6
    data_width_bytes = 32
    timeout_cycles = 1000

    size_power = random.randint(0, 5)
    test_size = size_power

    test_addr = random.randint(0, (2**addr_width) - 1)
    test_source = random.randint(0, (2**source_width) - 1)
    test_data = random.randint(0, (2**(data_width_bytes * 8)) - 1)

    # Drive TL Get request
    await tl_send_get(
        dut,
        address=test_addr,
        source=test_source,
        size=test_size,
        timeout_cycles=timeout_cycles
    )

    #
    # Check AXI Read Address Channel
    #
    await RisingEdge(dut.clock)
    assert dut.io_axi_read_addr_valid.value, "AXI ARVALID should be high"
    assert dut.io_axi_read_addr_bits_addr.value == test_addr, "AXI ARADDR is incorrect"
    assert dut.io_axi_read_addr_bits_id.value == test_source, "AXI ARID is incorrect"
    assert dut.io_axi_read_addr_bits_size.value == test_size, "AXI ARSIZE is incorrect"

    # AXI slave accepts the request
    dut.io_axi_read_addr_ready.value = 1
    await RisingEdge(dut.clock)
    dut.io_axi_read_addr_ready.value = 0

    #
    # AXI slave provides read data
    #
    await RisingEdge(dut.clock)
    dut.io_axi_read_data_valid.value = 1
    dut.io_axi_read_data_bits_data.value = test_data
    dut.io_axi_read_data_bits_id.value = test_source
    dut.io_axi_read_data_bits_resp.value = 0  # OKAY

    await wait_for_signal(
        dut.clock, dut.io_axi_read_data_ready, timeout_cycles
    )
    dut.io_axi_read_data_valid.value = 0

    #
    # Check TileLink D Channel
    #
    dut.io_tl_d_ready.value = 1
    await wait_for_signal(
        dut.clock, dut.io_tl_d_valid, timeout_cycles,
        "Timeout waiting for TL D_VALID for Get"
    )

    assert dut.io_tl_d_valid.value, "TL D_VALID should be high"
    assert dut.io_tl_d_bits_opcode.value == TLUL_OpcodeD.AccessAckData, "TL D_OPCODE should be AccessAckData"
    assert dut.io_tl_d_bits_size.value == test_size, "TL D_SIZE is incorrect"
    assert dut.io_tl_d_bits_source.value == test_source, "TL D_SOURCE is incorrect"
    assert dut.io_tl_d_bits_data.value == test_data, "TL D_DATA is incorrect"
    assert not dut.io_tl_d_bits_error.value, "TL D_ERROR should be low"
    dut.io_tl_d_ready.value = 0

    # Allow a few extra cycles for waveform viewing.
    await ClockCycles(dut.clock, 5)


@cocotb.test()
async def test_backpressure(dut):
    """Tests backpressure from the AXI slave."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    # Reset
    await reset_dut(dut)

    # AXI slave initial state
    dut.io_axi_read_addr_ready.value = 0
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Test parameters
    addr_width = 32
    source_width = 6
    data_width_bytes = 32  # Corresponds to 256 bits
    timeout_cycles = 1000

    size_power = random.randint(0, 5)  # 2**5 = 32 bytes
    test_size = size_power
    num_bytes = 2**size_power

    test_addr = random.randint(0, (2**addr_width) - 1)
    test_source = random.randint(0, (2**source_width) - 1)
    test_data = random.randint(0, (2**(data_width_bytes * 8)) - 1)
    test_mask = (1 << num_bytes) - 1

    # Drive TL Put request
    await tl_send_put(
        dut,
        address=test_addr,
        source=test_source,
        size=test_size,
        data=test_data,
        mask=test_mask,
        timeout_cycles=timeout_cycles
    )

    #
    # Check AXI Write Address and Data Channels
    #
    await wait_for_signal(
        dut.clock, dut.io_axi_write_addr_valid, timeout_cycles,
        "Timeout waiting for AXI AWVALID for Put"
    )

    assert dut.io_axi_write_addr_valid.value, "AXI AWVALID should be high"
    assert dut.io_axi_write_data_valid.value, "AXI WVALID should be high"

    # Apply backpressure to address channel
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 1

    await ClockCycles(dut.clock, 10)

    # Address channel should be stalled, data channel should have cleared
    assert dut.io_axi_write_addr_valid.value, "AXI AWVALID should remain high"
    assert not dut.io_axi_write_data_valid.value, "AXI WVALID should be low"

    # Release backpressure
    dut.io_axi_write_addr_ready.value = 1
    await RisingEdge(dut.clock)
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0

    #
    # AXI slave provides write response
    #
    await RisingEdge(dut.clock)
    dut.io_axi_write_resp_valid.value = 1
    dut.io_axi_write_resp_bits_id.value = test_source
    dut.io_axi_write_resp_bits_resp.value = 0  # OKAY

    await wait_for_signal(
        dut.clock, dut.io_axi_write_resp_ready, timeout_cycles
    )
    dut.io_axi_write_resp_valid.value = 0

    #
    # Check TileLink D Channel
    #
    dut.io_tl_d_ready.value = 1
    await wait_for_signal(
        dut.clock, dut.io_tl_d_valid, timeout_cycles,
        "Timeout waiting for TL D_VALID for Put"
    )

    assert dut.io_tl_d_valid.value, "TL D_VALID should be high"
    assert dut.io_tl_d_bits_opcode.value == TLUL_OpcodeD.AccessAck, "TL D_OPCODE should be AccessAck"
    assert dut.io_tl_d_bits_size.value == test_size, "TL D_SIZE is incorrect"
    assert dut.io_tl_d_bits_source.value == test_source, "TL D_SOURCE is incorrect"
    assert not dut.io_tl_d_bits_error.value, "TL D_ERROR should be low"
    dut.io_tl_d_ready.value = 0

    # Allow a few extra cycles for waveform viewing.
    await ClockCycles(dut.clock, 5)


@cocotb.test()
async def test_put_then_get(dut):
    """Tests a Put request followed by a Get request."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    # Reset
    await reset_dut(dut)

    # AXI slave initial state
    dut.io_axi_read_addr_ready.value = 0
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Test parameters
    addr_width = 32
    source_width = 6
    data_width_bytes = 32
    timeout_cycles = 1000

    # Put parameters
    put_size_power = random.randint(0, 5)
    put_size = put_size_power
    put_num_bytes = 2**put_size_power
    put_addr = random.randint(0, (2**addr_width) - 1)
    put_source = random.randint(0, (2**source_width) - 1)
    put_data = random.randint(0, (2**(data_width_bytes * 8)) - 1)
    put_mask = (1 << put_num_bytes) - 1

    # Get parameters
    get_size_power = random.randint(0, 5)
    get_size = get_size_power
    get_addr = random.randint(0, (2**addr_width) - 1)
    get_source = random.randint(0, (2**source_width) - 1)
    get_data = random.randint(0, (2**(data_width_bytes * 8)) - 1)

    #
    # Complete Put Transaction
    #
    await tl_send_put(
        dut,
        address=put_addr,
        source=put_source,
        size=put_size,
        data=put_data,
        mask=put_mask,
        timeout_cycles=timeout_cycles
    )

    await wait_for_signal(
        dut.clock, dut.io_axi_write_addr_valid, timeout_cycles,
        "Timeout waiting for AXI AWVALID for Put"
    )
    assert dut.io_axi_write_addr_valid.value, "AXI AWVALID should be high for Put"
    assert dut.io_axi_write_data_valid.value, "AXI WVALID should be high for Put"

    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    await RisingEdge(dut.clock)
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0

    await RisingEdge(dut.clock)
    dut.io_axi_write_resp_valid.value = 1
    dut.io_axi_write_resp_bits_id.value = put_source
    dut.io_axi_write_resp_bits_resp.value = 0
    await wait_for_signal(
        dut.clock, dut.io_axi_write_resp_ready, timeout_cycles
    )
    dut.io_axi_write_resp_valid.value = 0

    dut.io_tl_d_ready.value = 1
    await wait_for_signal(dut.clock, dut.io_tl_d_valid, timeout_cycles)
    assert dut.io_tl_d_valid.value, "TL D_VALID should be high for Put"
    assert dut.io_tl_d_bits_opcode.value == TLUL_OpcodeD.AccessAck, "TL D_OPCODE should be AccessAck for Put"
    assert dut.io_tl_d_bits_size.value == put_size, "TL D_SIZE is incorrect for Put"
    assert dut.io_tl_d_bits_source.value == put_source, "TL D_SOURCE is incorrect for Put"
    dut.io_tl_d_ready.value = 0

    #
    # Complete Get Transaction
    #
    await tl_send_get(
        dut,
        address=get_addr,
        source=get_source,
        size=get_size,
        timeout_cycles=timeout_cycles
    )

    await RisingEdge(dut.clock)
    assert dut.io_axi_read_addr_valid.value, "AXI ARVALID should be high for Get"

    dut.io_axi_read_addr_ready.value = 1
    await RisingEdge(dut.clock)
    dut.io_axi_read_addr_ready.value = 0

    await RisingEdge(dut.clock)
    dut.io_axi_read_data_valid.value = 1
    dut.io_axi_read_data_bits_id.value = get_source
    dut.io_axi_read_data_bits_data.value = get_data
    dut.io_axi_read_data_bits_resp.value = 0
    await wait_for_signal(
        dut.clock, dut.io_axi_read_data_ready, timeout_cycles
    )
    dut.io_axi_read_data_valid.value = 0

    dut.io_tl_d_ready.value = 1
    await wait_for_signal(dut.clock, dut.io_tl_d_valid, timeout_cycles)
    assert dut.io_tl_d_valid.value, "TL D_VALID should be high for Get"
    assert dut.io_tl_d_bits_opcode.value == TLUL_OpcodeD.AccessAckData, "TL D_OPCODE should be AccessAckData for Get"
    assert dut.io_tl_d_bits_size.value == get_size, "TL D_SIZE is incorrect for Get"
    assert dut.io_tl_d_bits_source.value == get_source, "TL D_SOURCE is incorrect for Get"
    dut.io_tl_d_ready.value = 0

    # Allow a few extra cycles for waveform viewing.
    await ClockCycles(dut.clock, 5)


@cocotb.test()
async def test_instr_type_to_prot_mapping(dut):
    """Verifies OpenTitan MuBi4 instr_type maps to AXI AxPROT[2]."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 0
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    for source, instr_type, expected_prot in [
        (3, 0x9, 0b000),
        (32, 0x6, 0b100),
    ]:
        await tl_send_get(
            dut,
            address=0x20000000,
            source=source,
            size=4,
            instr_type=instr_type,
        )
        await RisingEdge(dut.clock)
        assert dut.io_axi_read_addr_valid.value
        assert int(dut.io_axi_read_addr_bits_prot.value) == expected_prot

        dut.io_axi_read_addr_ready.value = 1
        await RisingEdge(dut.clock)
        dut.io_axi_read_addr_ready.value = 0

        await RisingEdge(dut.clock)
        dut.io_axi_read_data_valid.value = 1
        dut.io_axi_read_data_bits_id.value = source
        dut.io_axi_read_data_bits_data.value = 0
        dut.io_axi_read_data_bits_resp.value = 0
        dut.io_axi_read_data_bits_last.value = 1
        dut.io_tl_d_ready.value = 1
        await wait_for_signal(dut.clock, dut.io_axi_read_data_ready, 1000)
        dut.io_axi_read_data_valid.value = 0
        await wait_for_signal(dut.clock, dut.io_tl_d_valid, 1000)
        dut.io_tl_d_ready.value = 0
        await ClockCycles(dut.clock, 2)


@cocotb.test()
async def test_ooo_mixed_size_reads(dut):
    """Verifies out-of-order read responses preserve per-ID TL size."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 0
    dut.io_axi_write_data_ready.value = 0
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Issue two Get requests with distinct IDs and distinct sizes.
    await tl_send_get(dut, address=0x80000000, source=3, size=4)
    await tl_send_get(dut, address=0x80000040, source=7, size=2)
    await ClockCycles(dut.clock, 3)

    # Return ID 7 first, then ID 3 (out of order).
    dut.io_tl_d_ready.value = 1
    for resp_id, expected_size, resp_data in [
        (7, 2, 0xAABBCCDD),
        (3, 4, 0x1122334455667788),
    ]:
        dut.io_axi_read_data_valid.value = 1
        dut.io_axi_read_data_bits_id.value = resp_id
        dut.io_axi_read_data_bits_data.value = resp_data
        dut.io_axi_read_data_bits_resp.value = 0
        dut.io_axi_read_data_bits_last.value = 1
        await wait_for_signal(dut.clock, dut.io_axi_read_data_ready, 1000)
        dut.io_axi_read_data_valid.value = 0

        await wait_for_signal(dut.clock, dut.io_tl_d_valid, 1000)
        assert int(dut.io_tl_d_bits_source.value) == resp_id
        assert int(dut.io_tl_d_bits_size.value) == expected_size
        assert int(dut.io_tl_d_bits_data.value) == resp_data
        assert not dut.io_tl_d_bits_error.value
    dut.io_tl_d_ready.value = 0
    await ClockCycles(dut.clock, 2)


async def tl_send_request(
    dut,
    opcode,
    address,
    source,
    size,
    data=0,
    mask=0,
    instr_type=0x9,
    timeout_cycles=1000,
):
    """Drives a single TileLink-UL Channel A request until handshake."""
    dut.io_tl_a_valid.value = 1
    dut.io_tl_a_bits_opcode.value = opcode
    dut.io_tl_a_bits_address.value = address
    dut.io_tl_a_bits_source.value = source
    dut.io_tl_a_bits_size.value = size
    dut.io_tl_a_bits_data.value = data
    dut.io_tl_a_bits_mask.value = mask
    dut.io_tl_a_bits_user_instr_type.value = instr_type

    for _ in range(timeout_cycles):
        await RisingEdge(dut.clock)
        if dut.io_tl_a_ready.value:
            break
    else:
        raise RuntimeError("Timeout waiting for io_tl_a_ready")

    dut.io_tl_a_valid.value = 0


async def tl_recv_response(dut, timeout_cycles=1000):
    """Accepts one TileLink-UL Channel D response and returns its fields."""
    dut.io_tl_d_ready.value = 1
    for _ in range(timeout_cycles):
        await RisingEdge(dut.clock)
        if dut.io_tl_d_valid.value:
            resp = {
                "opcode": int(dut.io_tl_d_bits_opcode.value),
                "size": int(dut.io_tl_d_bits_size.value),
                "source": int(dut.io_tl_d_bits_source.value),
                "data": int(dut.io_tl_d_bits_data.value),
                "error": int(dut.io_tl_d_bits_error.value),
            }
            dut.io_tl_d_ready.value = 0
            return resp
    dut.io_tl_d_ready.value = 0
    raise RuntimeError("Timeout waiting for io_tl_d_valid")


@cocotb.test()
async def test_response_size_preservation(dut):
    """Verifies 256-bit TLUL2Axi echoes exact request a_size across 1B..32B."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    for size in range(6):
        num_bytes = 1 << size
        mask = (1 << num_bytes) - 1
        addr = 0x2000_0000 + (size << 6)

        # Verify Get size echo
        src_get = size + 1
        data_val = (0xA500_0000 + size) | ((size + 1) << 128)
        await tl_send_request(
            dut,
            opcode=TLUL_OpcodeA.Get,
            address=addr,
            source=src_get,
            size=size,
            mask=mask,
        )
        await wait_for_signal(dut.clock, dut.io_axi_read_addr_valid, 100)
        assert int(dut.io_axi_read_addr_bits_size.value) == size
        assert int(dut.io_axi_read_addr_bits_id.value) == src_get

        dut.io_axi_read_data_valid.value = 1
        dut.io_axi_read_data_bits_id.value = src_get
        dut.io_axi_read_data_bits_data.value = data_val
        dut.io_axi_read_data_bits_resp.value = 0
        dut.io_axi_read_data_bits_last.value = 1
        await wait_for_signal(dut.clock, dut.io_axi_read_data_ready, 100)
        dut.io_axi_read_data_valid.value = 0

        resp = await tl_recv_response(dut, 100)
        assert resp["opcode"] == TLUL_OpcodeD.AccessAckData
        assert resp["source"] == src_get
        assert resp["size"] == size, (
            f"Get d_size mismatch for a_size={size}: got {resp['size']}"
        )
        assert resp["data"] == data_val
        assert resp["error"] == 0

        # Verify PutFullData and PutPartialData size echo
        for idx, opcode in enumerate(
            (TLUL_OpcodeA.PutFullData, TLUL_OpcodeA.PutPartialData)):
            src_put = 16 + size * 2 + idx
            put_mask = mask if opcode == TLUL_OpcodeA.PutFullData else 1
            await tl_send_request(
                dut,
                opcode=opcode,
                address=addr,
                source=src_put,
                size=size,
                data=data_val,
                mask=put_mask,
            )
            await wait_for_signal(dut.clock, dut.io_axi_write_addr_valid, 100)
            assert int(dut.io_axi_write_addr_bits_size.value) == size
            assert int(dut.io_axi_write_addr_bits_id.value) == src_put

            dut.io_axi_write_resp_valid.value = 1
            dut.io_axi_write_resp_bits_id.value = src_put
            dut.io_axi_write_resp_bits_resp.value = 0
            await wait_for_signal(dut.clock, dut.io_axi_write_resp_ready, 100)
            dut.io_axi_write_resp_valid.value = 0

            resp = await tl_recv_response(dut, 100)
            assert resp["opcode"] == TLUL_OpcodeD.AccessAck
            assert resp["source"] == src_put
            assert resp["size"] == size, (
                f"Put d_size mismatch for a_size={size}: got {resp['size']}"
            )
            assert resp["error"] == 0


@cocotb.test()
async def test_ooo_read_response_size_by_id(dut):
    """Verifies out-of-order AXI RID responses and live shift-down compaction."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    # Four concurrent reads with distinct source IDs and distinct sizes.
    reqs = [
        {
            "source": 1,
            "size": 0,
            "addr": 0x1000_0000,
            "data": 0x1111,
            "err": 0
        },
        {
            "source": 5,
            "size": 2,
            "addr": 0x1000_0040,
            "data": 0x2222,
            "err": 1
        },
        {
            "source": 17,
            "size": 4,
            "addr": 0x1000_0080,
            "data": 0x3333,
            "err": 0
        },
        {
            "source": 63,
            "size": 5,
            "addr": 0x1000_00C0,
            "data": 0x4444,
            "err": 1
        },
    ]

    for r in reqs:
        await tl_send_request(
            dut,
            opcode=TLUL_OpcodeA.Get,
            address=r["addr"],
            source=r["source"],
            size=r["size"],
        )

    await ClockCycles(dut.clock, 4)

    # Retire middle (slot 2), then head (slot 0), then slot 1, then last.
    # Forces live-entry shift-down compaction on both middle and head removes.
    return_order = [reqs[2], reqs[0], reqs[3], reqs[1]]
    dut.io_tl_d_ready.value = 1
    received = {}

    async def collect_d():
        while len(received) < len(reqs):
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                src = int(dut.io_tl_d_bits_source.value)
                received[src] = {
                    "opcode": int(dut.io_tl_d_bits_opcode.value),
                    "size": int(dut.io_tl_d_bits_size.value),
                    "data": int(dut.io_tl_d_bits_data.value),
                    "error": int(dut.io_tl_d_bits_error.value),
                }

    collector = cocotb.start_soon(collect_d())

    for r in return_order:
        dut.io_axi_read_data_valid.value = 1
        dut.io_axi_read_data_bits_id.value = r["source"]
        dut.io_axi_read_data_bits_data.value = r["data"]
        dut.io_axi_read_data_bits_resp.value = 2 if r["err"] else 0
        dut.io_axi_read_data_bits_last.value = 1
        while True:
            await RisingEdge(dut.clock)
            if dut.io_axi_read_data_ready.value:
                break
        dut.io_axi_read_data_valid.value = 0

    await collector
    dut.io_tl_d_ready.value = 0

    for r in reqs:
        got = received[r["source"]]
        assert got["opcode"] == TLUL_OpcodeD.AccessAckData
        assert got["size"] == r["size"], (
            f"OoO read source={r['source']} expected size={r['size']}, got {got['size']}"
        )
        assert got["data"] == r["data"]
        assert got["error"] == r["err"]


@cocotb.test()
async def test_ooo_write_response_size_by_id(dut):
    """Verifies out-of-order AXI BID responses and write_tx_info compaction."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0

    reqs = [
        {
            "source": 2,
            "size": 1,
            "addr": 0x2000_0000,
            "err": 0
        },
        {
            "source": 9,
            "size": 3,
            "addr": 0x2000_0040,
            "err": 1
        },
        {
            "source": 20,
            "size": 0,
            "addr": 0x2000_0080,
            "err": 0
        },
        {
            "source": 42,
            "size": 5,
            "addr": 0x2000_00C0,
            "err": 1
        },
    ]

    for r in reqs:
        mask = (1 << (1 << r["size"])) - 1
        await tl_send_request(
            dut,
            opcode=TLUL_OpcodeA.PutFullData,
            address=r["addr"],
            source=r["source"],
            size=r["size"],
            data=0xCAFE_0000 + r["source"],
            mask=mask,
        )

    await ClockCycles(dut.clock, 6)

    # Retire middle (slot 1), then head (slot 0), then tail (slot 3), then slot 2.
    return_order = [reqs[1], reqs[0], reqs[3], reqs[2]]
    dut.io_tl_d_ready.value = 1
    received = {}

    async def collect_d():
        while len(received) < len(reqs):
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                src = int(dut.io_tl_d_bits_source.value)
                received[src] = {
                    "opcode": int(dut.io_tl_d_bits_opcode.value),
                    "size": int(dut.io_tl_d_bits_size.value),
                    "error": int(dut.io_tl_d_bits_error.value),
                }

    collector = cocotb.start_soon(collect_d())

    for r in return_order:
        dut.io_axi_write_resp_valid.value = 1
        dut.io_axi_write_resp_bits_id.value = r["source"]
        dut.io_axi_write_resp_bits_resp.value = 2 if r["err"] else 0
        while True:
            await RisingEdge(dut.clock)
            if dut.io_axi_write_resp_ready.value:
                break
        dut.io_axi_write_resp_valid.value = 0

    await collector
    dut.io_tl_d_ready.value = 0

    for r in reqs:
        got = received[r["source"]]
        assert got["opcode"] == TLUL_OpcodeD.AccessAck
        assert got["size"] == r["size"], (
            f"OoO write source={r['source']} expected size={r['size']}, got {got['size']}"
        )
        assert got["error"] == r["err"]


@cocotb.test()
async def test_inflight_limit_and_mixed_ooo_rw(dut):
    """Verifies maxReadTx=8 limit, simultaneous enq/deq, and mixed OoO R/W."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0
    dut.io_tl_d_ready.value = 1

    # Issue 4 concurrent writes on disjoint IDs and 8 reads (fills maxReadTx=8)
    # before sending a 9th read that must stall at AR until a read completes.
    write_reqs = [{
        "source": 32 + i,
        "size": (5 - i) % 6,
        "addr": 0x4000_0000 + (i << 6)
    } for i in range(4)]
    read_reqs = [{
        "source": i,
        "size": i % 6,
        "addr": 0x3000_0000 + (i << 6)
    } for i in range(9)]
    ar_accepted = []

    async def monitor_ar():
        while len(ar_accepted) < 9:
            await RisingEdge(dut.clock)
            if dut.io_axi_read_addr_valid.value and dut.io_axi_read_addr_ready.value:
                ar_accepted.append(int(dut.io_axi_read_addr_bits_id.value))

    ar_mon = cocotb.start_soon(monitor_ar())

    for w in write_reqs:
        await tl_send_request(
            dut,
            opcode=TLUL_OpcodeA.PutFullData,
            address=w["addr"],
            source=w["source"],
            size=w["size"],
            data=0x5500 + w["source"],
            mask=(1 << (1 << w["size"])) - 1,
        )

    for r in read_reqs:
        await tl_send_request(
            dut,
            opcode=TLUL_OpcodeA.Get,
            address=r["addr"],
            source=r["source"],
            size=r["size"],
        )

    await ClockCycles(dut.clock, 5)
    assert len(ar_accepted) == 8, (
        f"Expected maxReadTx=8 to cap AR launches at 8, got {len(ar_accepted)}"
    )
    assert not dut.io_axi_read_addr_valid.value, (
        "9th AR must remain gated while 8 reads are in flight"
    )

    received = {}

    async def collect_all_d():
        while len(received) < 13:
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                src = int(dut.io_tl_d_bits_source.value)
                received[src] = {
                    "opcode": int(dut.io_tl_d_bits_opcode.value),
                    "size": int(dut.io_tl_d_bits_size.value),
                }

    collector = cocotb.start_soon(collect_all_d())

    # Retire middle read (ID=5) while simultaneously returning write (ID=34).
    dut.io_axi_read_data_valid.value = 1
    dut.io_axi_read_data_bits_id.value = 5
    dut.io_axi_read_data_bits_data.value = 0xBEEF
    dut.io_axi_read_data_bits_resp.value = 0
    dut.io_axi_read_data_bits_last.value = 1
    dut.io_axi_write_resp_valid.value = 1
    dut.io_axi_write_resp_bits_id.value = 34
    dut.io_axi_write_resp_bits_resp.value = 0
    r_done = False
    w_done = False
    for _ in range(20):
        await RisingEdge(dut.clock)
        if dut.io_axi_read_data_valid.value and dut.io_axi_read_data_ready.value:
            dut.io_axi_read_data_valid.value = 0
            r_done = True
        if dut.io_axi_write_resp_valid.value and dut.io_axi_write_resp_ready.value:
            dut.io_axi_write_resp_valid.value = 0
            w_done = True
        if r_done and w_done:
            break
    assert r_done and w_done

    # 9th read (ID=8) should now launch on AR.
    await ar_mon
    assert ar_accepted[-1] == 8

    # Drain remaining 8 reads (head/middle interleaved) and 3 writes.
    rem_reads = [2, 0, 7, 4, 8, 1, 6, 3]
    rem_writes = [33, 35, 32]
    for idx in range(max(len(rem_reads), len(rem_writes))):
        if idx < len(rem_reads):
            dut.io_axi_read_data_valid.value = 1
            dut.io_axi_read_data_bits_id.value = rem_reads[idx]
            dut.io_axi_read_data_bits_data.value = 0x1000 + rem_reads[idx]
            dut.io_axi_read_data_bits_resp.value = 0
            dut.io_axi_read_data_bits_last.value = 1
        if idx < len(rem_writes):
            dut.io_axi_write_resp_valid.value = 1
            dut.io_axi_write_resp_bits_id.value = rem_writes[idx]
            dut.io_axi_write_resp_bits_resp.value = 0
        for _ in range(20):
            await RisingEdge(dut.clock)
            if dut.io_axi_read_data_valid.value and dut.io_axi_read_data_ready.value:
                dut.io_axi_read_data_valid.value = 0
            if dut.io_axi_write_resp_valid.value and dut.io_axi_write_resp_ready.value:
                dut.io_axi_write_resp_valid.value = 0
            if not dut.io_axi_read_data_valid.value and not dut.io_axi_write_resp_valid.value:
                break

    await collector
    dut.io_tl_d_ready.value = 0

    for r in read_reqs:
        got = received[r["source"]]
        assert got["opcode"] == TLUL_OpcodeD.AccessAckData
        assert got["size"] == r["size"], (
            f"Read ID={r['source']} expected size={r['size']}, got {got['size']}"
        )
    for w in write_reqs:
        got = received[w["source"]]
        assert got["opcode"] == TLUL_OpcodeD.AccessAck
        assert got["size"] == w["size"], (
            f"Write ID={w['source']} expected size={w['size']}, got {got['size']}"
        )


@cocotb.test()
async def test_write_inflight_limit_and_cam_concurrency(dut):
    """Verifies maxWriteTx=8 cap, separate R/W CAM concurrency, same-ID FIFO, and simultaneous enq/deq."""
    clock = Clock(dut.clock, 10, unit="us")
    cocotb.start_soon(clock.start())

    await reset_dut(dut)
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_write_addr_ready.value = 1
    dut.io_axi_write_data_ready.value = 1
    dut.io_axi_write_resp_valid.value = 0
    dut.io_axi_read_data_valid.value = 0
    dut.io_tl_d_ready.value = 1

    # Part 1: Verify maxWriteTx=8 caps concurrent writes (mix PutFull/PutPartial).
    write_reqs = [{
        "source":
        10 + i,
        "size":
        i % 6,
        "addr":
        0x5000_0000 + (i << 6),
        "opcode":
        TLUL_OpcodeA.PutPartialData if (i % 2) else TLUL_OpcodeA.PutFullData,
    } for i in range(9)]
    aw_accepted = []

    async def monitor_aw():
        while len(aw_accepted) < 9:
            await RisingEdge(dut.clock)
            if dut.io_axi_write_addr_valid.value and dut.io_axi_write_addr_ready.value:
                aw_accepted.append(int(dut.io_axi_write_addr_bits_id.value))

    aw_mon = cocotb.start_soon(monitor_aw())

    for w in write_reqs:
        mask = 1 if w["opcode"] == TLUL_OpcodeA.PutPartialData else (
            (1 << (1 << w["size"])) - 1
        )
        await tl_send_request(
            dut,
            opcode=w["opcode"],
            address=w["addr"],
            source=w["source"],
            size=w["size"],
            data=0xAA00 + w["source"],
            mask=mask,
        )

    await ClockCycles(dut.clock, 6)
    assert len(aw_accepted) == 8, (
        f"Expected maxWriteTx=8 to cap AW launches at 8, got {len(aw_accepted)}"
    )

    received_w = {}

    async def collect_w_d():
        while len(received_w) < 9:
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                src = int(dut.io_tl_d_bits_source.value)
                received_w[src] = {
                    "opcode": int(dut.io_tl_d_bits_opcode.value),
                    "size": int(dut.io_tl_d_bits_size.value),
                }

    w_collector = cocotb.start_soon(collect_w_d())

    # Retire middle write ID=14 so the 9th write (ID=18) launches, then retire scrambled.
    for bid in [14, 10, 18, 13, 17, 11, 16, 12, 15]:
        if bid == 18:
            await aw_mon
            assert aw_accepted[-1] == 18
        dut.io_axi_write_resp_valid.value = 1
        dut.io_axi_write_resp_bits_id.value = bid
        dut.io_axi_write_resp_bits_resp.value = 0
        while True:
            await RisingEdge(dut.clock)
            if dut.io_axi_write_resp_ready.value:
                break
        dut.io_axi_write_resp_valid.value = 0

    await w_collector
    for w in write_reqs:
        got = received_w[w["source"]]
        assert got["opcode"] == TLUL_OpcodeD.AccessAck
        assert got["size"] == w["size"], (
            f"Write ID={w['source']} expected size={w['size']}, got {got['size']}"
        )

    # Part 2: Verify separate R/W TxSizeTable CAMs allow concurrent same-ID R & W
    # without cross-channel size clobbering (even when Put completes before Get).
    aw_saw_id7 = False

    async def watch_id7_aw():
        nonlocal aw_saw_id7
        while True:
            await RisingEdge(dut.clock)
            if (dut.io_axi_write_addr_valid.value
                    and dut.io_axi_write_addr_ready.value
                    and int(dut.io_axi_write_addr_bits_id.value) == 7):
                aw_saw_id7 = True
                return

    aw_watcher = cocotb.start_soon(watch_id7_aw())

    await tl_send_request(
        dut, opcode=TLUL_OpcodeA.Get, address=0x6000_0000, source=7, size=1
    )
    await tl_send_request(
        dut,
        opcode=TLUL_OpcodeA.PutFullData,
        address=0x6000_0040,
        source=7,
        size=4,
        data=0xDEAD_BEEF,
        mask=0xFFFF,
    )
    await aw_watcher
    assert aw_saw_id7, "Separate write CAM should issue AW(ID=7) while AR(ID=7) is active"

    got_d = []

    async def collect_two_d():
        while len(got_d) < 2:
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                got_d.append((
                    int(dut.io_tl_d_bits_opcode.value),
                    int(dut.io_tl_d_bits_source.value),
                    int(dut.io_tl_d_bits_size.value),
                ))

    d_pair = cocotb.start_soon(collect_two_d())

    # Complete Put(ID=7, size=4) first, then Get(ID=7, size=1).
    dut.io_axi_write_resp_valid.value = 1
    dut.io_axi_write_resp_bits_id.value = 7
    dut.io_axi_write_resp_bits_resp.value = 0
    while True:
        await RisingEdge(dut.clock)
        if dut.io_axi_write_resp_ready.value:
            break
    dut.io_axi_write_resp_valid.value = 0

    dut.io_axi_read_data_valid.value = 1
    dut.io_axi_read_data_bits_id.value = 7
    dut.io_axi_read_data_bits_data.value = 0x1234
    dut.io_axi_read_data_bits_resp.value = 0
    dut.io_axi_read_data_bits_last.value = 1
    while True:
        await RisingEdge(dut.clock)
        if dut.io_axi_read_data_ready.value:
            break
    dut.io_axi_read_data_valid.value = 0

    await d_pair
    assert got_d[0] == (TLUL_OpcodeD.AccessAck, 7,
                        4), (f"Expected Put(ID=7, size=4), got {got_d[0]}")
    assert got_d[1] == (TLUL_OpcodeD.AccessAckData, 7,
                        1), (f"Expected Get(ID=7, size=1), got {got_d[1]}")

    # Part 3: Verify same-ID FIFO ordering with distinct sizes and simultaneous enq/deq.
    # Issue 3 same-ID reads (ID=5, sizes 4, 1, 0) plus a different-ID read (ID=9, size=3).
    for addr, src, sz in [
        (0x7000_0000, 5, 4),
        (0x7000_0040, 9, 3),
        (0x7000_0080, 5, 1),
        (0x7000_00C0, 5, 0),
    ]:
        await tl_send_request(
            dut, opcode=TLUL_OpcodeA.Get, address=addr, source=src, size=sz
        )
    await ClockCycles(dut.clock, 4)

    # Queue a 5th read (ID=12, size=5) while holding ARREADY low, then assert ARREADY
    # and RVALID(ID=9) on the exact same cycle to exercise simultaneous do_enq && do_deq
    # with middle-slot compaction.
    dut.io_axi_read_addr_ready.value = 0
    await tl_send_request(
        dut, opcode=TLUL_OpcodeA.Get, address=0x7000_0100, source=12, size=5
    )
    await wait_for_signal(dut.clock, dut.io_axi_read_addr_valid, 100)

    fifo_d = []

    async def collect_five_d():
        while len(fifo_d) < 5:
            await RisingEdge(dut.clock)
            if dut.io_tl_d_valid.value:
                fifo_d.append((
                    int(dut.io_tl_d_bits_source.value),
                    int(dut.io_tl_d_bits_size.value),
                ))

    fifo_collector = cocotb.start_soon(collect_five_d())

    # Fire AR(ID=12, size=5) and R(ID=9, size=3) on the exact same rising edge.
    dut.io_axi_read_addr_ready.value = 1
    dut.io_axi_read_data_valid.value = 1
    dut.io_axi_read_data_bits_id.value = 9
    dut.io_axi_read_data_bits_data.value = 0x9999
    dut.io_axi_read_data_bits_resp.value = 0
    dut.io_axi_read_data_bits_last.value = 1
    while True:
        await RisingEdge(dut.clock)
        if dut.io_axi_read_data_ready.value:
            break
    dut.io_axi_read_data_valid.value = 0

    # Return ID=5 three times (must yield sizes 4 -> 1 -> 0 in FIFO order), then ID=12 (size=5).
    for rid in [5, 5, 12, 5]:
        dut.io_axi_read_data_valid.value = 1
        dut.io_axi_read_data_bits_id.value = rid
        dut.io_axi_read_data_bits_data.value = 0x5000 + rid
        dut.io_axi_read_data_bits_resp.value = 0
        dut.io_axi_read_data_bits_last.value = 1
        while True:
            await RisingEdge(dut.clock)
            if dut.io_axi_read_data_ready.value:
                break
        dut.io_axi_read_data_valid.value = 0

    await fifo_collector
    dut.io_tl_d_ready.value = 0
    assert fifo_d == [
        (9, 3), (5, 4), (5, 1), (12, 5), (5, 0)
    ], (f"Expected [(9,3), (5,4), (5,1), (12,5), (5,0)], got {fifo_d}")
