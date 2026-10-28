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
"""Cocotb testbench for static VME GEMM power characterization and FSDB generation."""

import cocotb
from coralnpu_test_utils.sim_backends.verilator_test_fixture import VerilatorTestFixture
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles


def _find_vme_elf(r, candidate_names):
    for name in candidate_names:
        path = r.Rlocation("coralnpu_hw/tests/cocotb/vme_test/" + name)
        if path:
            return path
    raise ValueError(f"Could not find any of {candidate_names}")


async def _run_vme_gemm_int8_32x256x32_power(dut):
    """Run static VME INT8 GEMM power benchmark (2x2 multi-tile ping-pong 32x256x32)."""
    fixture = await VerilatorTestFixture.Create(dut)
    r = runfiles.Create()
    elf_path = _find_vme_elf(
        r,
        [
            "vme_gemm_int8_32x256x32_2x2_tile_power_bench.elf",
        ],
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "bench_cycles",
            "gemm_c",
            "interleaved_a",
            "interleaved_b",
        ],
    )
    await fixture.run_to_halt(timeout_cycles=50000)
    assert not fixture.fault(
    ), "Core faulted unexpectedly in INT8 2x2 benchmark"

    raw_cycles = await fixture.read("bench_cycles", 8)
    cycles = int(np.frombuffer(raw_cycles, dtype=np.uint64)[0])
    assert cycles > 0, f"Expected bench_cycles > 0, got {cycles}"

    total_macs = 32 * 256 * 32  # 262,144 INT8 MACs
    macs_per_cycle = total_macs / cycles

    raw_c = await fixture.read("gemm_c", 32 * 32 * 4)
    c_mat = np.frombuffer(raw_c, dtype=np.int32).reshape(32, 32)
    assert not np.all(c_mat == 0), "Output buffer gemm_c is all zeros!"

    raw_a = await fixture.read("interleaved_a", 256 * 32)
    raw_b = await fixture.read("interleaved_b", 256 * 32)
    a_arr = np.frombuffer(raw_a, dtype=np.int8).reshape(256, 32)
    b_arr = np.frombuffer(raw_b, dtype=np.int8).reshape(256, 32)

    golden_c = a_arr.astype(np.int32).T @ b_arr.astype(np.int32)
    np.testing.assert_array_equal(
        c_mat,
        golden_c,
        err_msg="INT8 2x2 VME GEMM mismatch against NumPy reference",
    )

    print(
        f"[INT8 VME GEMM 2x2 Power Target (32x256x32)]\n"
        f"  Active Power Window (0x7c0): {cycles} cycles | {macs_per_cycle:.3f} MACs/cycle\n"
        f"  Total INT8 MACs            : {total_macs:,} (i8 * i8 -> i32, altfmt=1)\n"
        f"  Golden Match vs NumPy      : EXACT (32x32 bit-exact)\n"
        f"  gemm_c range               : [{int(np.min(c_mat))}, {int(np.max(c_mat))}], C[0,0]={int(c_mat[0, 0])}",
        flush=True,
    )


async def _run_vme_gemm_fp32_32x64x32_power(dut):
    """Run static VME FP32 GEMM power benchmark (2x2 multi-tile ping-pong 32x64x32)."""
    fixture = await VerilatorTestFixture.Create(dut)
    r = runfiles.Create()
    elf_path = _find_vme_elf(
        r,
        [
            "vme_gemm_fp32_32x64x32_2x2_tile_power_bench.elf",
        ],
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "bench_cycles",
            "gemm_c",
            "fp32_a",
            "fp32_b",
        ],
    )
    await fixture.run_to_halt(timeout_cycles=50000)
    assert not fixture.fault(
    ), "Core faulted unexpectedly in FP32 2x2 benchmark"

    raw_bench = await fixture.read("bench_cycles", 8)
    bench_cycles = int(np.frombuffer(raw_bench, dtype=np.uint64)[0])
    assert bench_cycles > 0, f"Expected bench_cycles > 0, got {bench_cycles}"

    total_macs = 32 * 64 * 32  # 65,536 FP32 MACs
    total_flops = total_macs * 2  # 131,072 FLOPs
    bench_macs_per_cycle = total_macs / bench_cycles
    bench_flops_per_cycle = total_flops / bench_cycles

    raw_c = await fixture.read("gemm_c", 32 * 32 * 4)
    c_mat = np.frombuffer(raw_c, dtype=np.float32).reshape(32, 32)
    assert not np.all(c_mat == 0.0), "Output buffer gemm_c is all zeros!"

    raw_a = await fixture.read("fp32_a", 64 * 32 * 4)
    raw_b = await fixture.read("fp32_b", 64 * 32 * 4)
    a_arr = np.frombuffer(raw_a, dtype=np.float32).reshape(64, 32)
    b_arr = np.frombuffer(raw_b, dtype=np.float32).reshape(64, 32)

    golden_c = (a_arr.astype(np.float64).T @ b_arr.astype(np.float64)).astype(
        np.float32
    )
    max_err = float(np.max(np.abs(c_mat - golden_c)))
    np.testing.assert_allclose(
        c_mat,
        golden_c,
        rtol=1e-5,
        atol=1e-5,
        err_msg=f"FP32 2x2 VME GEMM mismatch against NumPy (max_err={max_err})",
    )

    print(
        f"[FP32 VME GEMM 2x2 Power Target (32x64x32)]\n"
        f"  Active Power Window (0x7c0): {bench_cycles} cycles | {bench_macs_per_cycle:.3f} MACs/cycle ({bench_flops_per_cycle:.3f} FLOPs/cycle)\n"
        f"  Total FP32 MACs            : {total_macs:,} (23-bit mantissa entropy + ReLU/weight sparsity)\n"
        f"  Golden Match vs NumPy      : PASS (max_err = {max_err:.6e})\n"
        f"  gemm_c range               : [{float(np.min(c_mat)):.4f}, {float(np.max(c_mat)):.4f}], C[0,0]={float(c_mat[0, 0]):.6f}",
        flush=True,
    )


@cocotb.test()
async def int8_32x256x32(dut):
    await _run_vme_gemm_int8_32x256x32_power(dut)


@cocotb.test()
async def fp32_32x64x32(dut):
    await _run_vme_gemm_fp32_32x64x32_power(dut)
