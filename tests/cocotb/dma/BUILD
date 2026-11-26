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

load("@coralnpu_hw//rules:coco_tb.bzl", "cocotb_test_suite")

package(default_visibility = ["//visibility:public"])

# BEGIN_TESTCASES_FOR_transpose_buffer_cocotb_test
TRANSPOSE_BUFFER_TESTCASES = [
    "test_transpose_buffer_randomized",
    "test_transpose_buffer_out_of_order",
    "test_transpose_buffer_memcopy",
]
# END_TESTCASES_FOR_transpose_buffer_cocotb_test

cocotb_test_suite(
    name = "transpose_buffer_cocotb_test",
    simulators = [
        "verilator",
    ],
    testcases = TRANSPOSE_BUFFER_TESTCASES,
    testcases_vname = "TRANSPOSE_BUFFER_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "TransposeBuffer",
        "test_module": ["test_transpose_buffer.py"],
        "waves": True,
        "default_testcase_size": "medium",
        "size": "medium",
    },
    verilator_model = "//hdl/chisel/src/dma:transpose_buffer_model",
)

# BEGIN_TESTCASES_FOR_dma_bypass_buffer_cocotb_test
DMA_BYPASS_BUFFER_TESTCASES = [
    "test_bypass_fill_then_drain",
    "test_bypass_out_of_order_writes",
    "test_bypass_full_empty_edges",
    "test_bypass_realloc_after_pop",
    "test_bypass_alloc_write_pop_same_cycle",
    "test_bypass_clear",
    "test_bypass_randomized",
]
# END_TESTCASES_FOR_dma_bypass_buffer_cocotb_test

cocotb_test_suite(
    name = "dma_bypass_buffer_cocotb_test",
    simulators = [
        "verilator",
    ],
    testcases = DMA_BYPASS_BUFFER_TESTCASES,
    testcases_vname = "DMA_BYPASS_BUFFER_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "DmaBypassBuffer",
        "test_module": ["test_dma_bypass_buffer.py"],
        "waves": True,
        "default_testcase_size": "medium",
        "size": "medium",
    },
    verilator_model = "//hdl/chisel/src/dma:dma_bypass_buffer_model",
)

# BEGIN_TESTCASES_FOR_dma_core_cocotb_test
DMA_CORE_TESTCASES = [
    "test_dma_single_chunk",
    "test_dma_partial_tail",
    "test_dma_multi_chunk_partial",
    "test_dma_source_integrity",
    "test_dma_randomized",
    "test_dma_strided_tail",
    "test_dma_error_gate",
    "test_dma_strided_randomized",
    "test_dma_bypass_used",
    "test_dma_bypass_bus_error",
    "test_dma_2d_copy",
    "test_dma_2d_copy_randomized",
    "test_dma_push_scalar_vs_vector",
    "test_dma_submit_backpressure",
    "test_dma_queue_back_to_back",
    "test_dma_queue_error_flush",
    "test_dma_queue_bad_submit_while_running",
    "test_dma_window_any_order",
    "test_dma_error_while_running",
    "test_dma_submit_disabled",
    "test_dma_submit_rejects",
    "test_dma_csr_readback",
    "test_dma_deint2d_worked_example",
    "test_dma_deint2d_ragged",
    "test_dma_deint2d_rgba_16bit",
    "test_dma_deint2d_row_interleaved",
    "test_dma_deint2d_rows1_matches_1d",
    "test_dma_deint2d_randomized",
    "test_dma_deint2d_bus_error",
    "test_dma_mode_switch_2d",
    "test_dma_pass_row_rem",
]
# END_TESTCASES_FOR_dma_core_cocotb_test

cocotb_test_suite(
    name = "dma_core_cocotb_test",
    simulators = [
        "verilator",
    ],
    testcases = DMA_CORE_TESTCASES,
    testcases_vname = "DMA_CORE_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "DmaCore",
        "test_module": ["test_dma_core.py"],
        "waves": True,
        "default_testcase_size": "medium",
        "size": "medium",
    },
    verilator_model = "//hdl/chisel/src/dma:dma_core_model",
)
