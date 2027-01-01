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
"""Smoke test for the VME (Zvt) non-tile state and mset* instructions.

The companion ELF (`vme_mset_test.cc`) iterates over an input table written
into memory by this harness, executes msetmtype/msettn/msettm/msettk on each
row, and records the resulting mtype CSR value and rd writebacks into a
matching result table. This bench writes the input table, runs the program,
reads the results, and asserts per-row expected values.

The fifth instruction in the family, msetmtypei, has its operands encoded as
immediates, so it can't be parameterized from memory. The program runs a
single hard-coded variant and the harness verifies the readback separately.
"""

import logging
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from tqdm import tqdm

# struct VmeMsetCase   = 5 x uint32  (mtype, vtype, msettn_avl, msettm, msettk)
# struct VmeMsetResult = 6 x uint32
CASE_WORDS = 5
RESULT_WORDS = 6


def _pack_mtype(tm, tk, mtwiden):
    """Pack tm/tk/mtwiden into the mtype CSR bit layout (Zvt §12.1.1.2)."""
    return ((tm & 0x3FFF) << 10) | ((tk & 0x7) << 5) | (mtwiden & 0x3)


def _build_cases():
    """Test matrix. Each entry is (inputs, expected_results).

    Inputs (5 uint32 each, in struct order): mtype_value, vtype_value,
    msettn_avl, msettm_arg, msettk_arg.

    Expected results (6 uint32 each, in struct order):
      mtype_after_msetmtype, rd_after_msettn,
      rd_after_msettm, mtype_after_msettm,
      rd_after_msettk, mtype_after_msettk.
    """
    return [
        # Case 0: SEW8/LMUL1, mtype = tm=1 / tk=1 / mtwiden=1.
        # vlmax = VLENB >> sew = 16, so msettn(16) = 16.
        # msettm and msettk write their fields verbatim.
        dict(
            inputs=(
                _pack_mtype(tm=1, tk=1, mtwiden=1),  # mtype_value
                0x00,  # vtype: SEW8/LMUL1/vta=0/vma=0
                16,  # msettn avl
                5,  # msettm arg
                2,  # msettk arg
            ),
            expected=(
                _pack_mtype(tm=1, tk=1, mtwiden=1),  # mtype_after_msetmtype
                16,  # rd_after_msettn
                5,  # rd_after_msettm
                _pack_mtype(tm=5, tk=1, mtwiden=1),  # mtype_after_msettm
                2,  # rd_after_msettk
                _pack_mtype(tm=5, tk=2, mtwiden=1),  # mtype_after_msettk
            ),
        ),
        # Case 1: SEW16 with mtwiden=2 derives LMUL=2 (vlmax = 2 * (VLENB/2) = 16).
        # msettn(100) clamps to 16 (previously was 8 when LMUL was not derived).
        # msettm(0x3FFF) clamps to TE=16; msettk(10) clamps to KMAX=2 for SEW16.
        dict(
            inputs=(
                _pack_mtype(tm=3, tk=2, mtwiden=2),  # mtype_value
                0x08,  # vtype: SEW16/LMUL1 passed in rs2
                100,  # msettn avl  -> clamps to vlmax (16)
                0x3FFF,  # msettm arg  -> clamps to TE=16
                10,  # msettk arg  -> clamps to KMAX=2
            ),
            expected=(
                _pack_mtype(tm=3, tk=2, mtwiden=2),
                16,
                16,  # rd_after_msettm clamps to 16
                _pack_mtype(tm=16, tk=2, mtwiden=2),
                2,
                _pack_mtype(tm=16, tk=2, mtwiden=2),
            ),
        ),
        # Case 2: SEW32 with mtwiden=1 derives LMUL=4 (vlmax = 4 * (128/32) = 16).
        # Even if LMUL1 is passed in rs2 (vtype=0x10), msetmtype derives LMUL=4.
        # msettn(8) should set rd = vl = min(8, vlmax) = 8.
        dict(
            inputs=(
                0x2021,  # mtype_value: tm=8, tk=1, mtwiden=1
                0x10,  # vtype_value: SEW32, LMUL1 (0x10)
                8,  # msettn avl = 8
                8,  # msettm arg = 8
                1,  # msettk arg = 1
            ),
            expected=(
                0x2021,  # mtype_after_msetmtype
                8,  # rd_after_msettn (must be 8, not 4!)
                8,  # rd_after_msettm
                0x2021,  # mtype_after_msettm
                1,  # rd_after_msettk
                0x2021,  # mtype_after_msettk
            ),
        ),
        # Case 3: SEW32 with LMUL4 clamps to vlmax = 16 for avl >= 16.
        dict(
            inputs=(
                0x2021,  # mtype_value: tm=8, tk=1, mtwiden=1
                0x10,  # vtype_value: SEW32, LMUL1 (0x10)
                100,  # msettn avl = 100 -> clamps to vlmax (16)
                8,  # msettm arg = 8
                1,  # msettk arg = 1
            ),
            expected=(
                0x2021,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                8,  # rd_after_msettm
                0x2021,  # mtype_after_msettm
                1,  # rd_after_msettk
                0x2021,  # mtype_after_msettk
            ),
        ),
        # Case 4: Unconfigured matrix unit (mtwiden=0).
        # mtype is zeroed. vtype retains rs2 (SEW32, LMUL1) as in vsetvl.
        # vlmax = 4. msettn(100) clamps to 4.
        dict(
            inputs=(
                0x0000,  # mtype_value: mtwiden=0
                0x10,  # vtype_value: SEW32, LMUL1
                100,  # msettn avl = 100 -> clamps to vlmax (4)
                0,  # msettm arg
                0,  # msettk arg
            ),
            expected=(
                0x0000,  # mtype_after_msetmtype is 0
                4,  # rd_after_msettn (vlmax=4 under LMUL1)
                0,  # rd_after_msettm
                0x0000,  # mtype_after_msettm
                0,  # rd_after_msettk
                0x0000,  # mtype_after_msettk
            ),
        ),
        # Case 5: SEW8 with mtwiden=3 (TWIDEN=4, TEW=32, KMAX=4).
        # mtype = 0x4083 (tm=16, tk=4, mtwiden=3).
        # msettk(4) should clamp to min(4, KMAX=4) = 4, not 3.
        dict(
            inputs=(
                0x4083,  # mtype_value: tm=16, tk=4, mtwiden=3
                0x00,  # vtype_value: SEW8, LMUL1 (0x00)
                16,  # msettn avl = 16
                16,  # msettm arg = 16
                4,  # msettk arg = 4
            ),
            expected=(
                0x4083,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                16,  # rd_after_msettm
                0x4083,  # mtype_after_msettm
                4,  # rd_after_msettk
                0x4083,  # mtype_after_msettk
            ),
        ),
    ]


@coralflow_test
async def vme_mset_csr_test(fixture):
    """Drive a table of mset* operands and check the per-row CSR/rd snapshots."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mset_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "vme_num_cases",
            "vme_inputs",
            "vme_results",
            "vme_msetmtypei_result",
            "vme_msetmtypei_vtype_result",
            "vme_msetmtypei_altfmt1_result",
            "vme_msetmtypei_altfmt1_vtype_result",
            "vme_vsetvl_mtype_result",
        ],
    )

    cases = _build_cases()
    num_cases = len(cases)

    # Pack inputs and push them into the program's input table.
    inputs_packed = np.array([c["inputs"] for c in cases],
                             dtype=np.uint32).flatten()
    await fixture.write("vme_inputs", inputs_packed)
    await fixture.write(
        "vme_num_cases", np.array([num_cases], dtype=np.uint32)
    )

    await fixture.run_to_halt()

    # Pull results back: num_cases rows of RESULT_WORDS uint32 each.
    raw = await fixture.read("vme_results", num_cases * RESULT_WORDS * 4)
    results = np.frombuffer(
        raw, dtype=np.uint32
    ).reshape(num_cases, RESULT_WORDS)

    field_names = [
        "mtype_after_msetmtype",
        "rd_after_msettn",
        "rd_after_msettm",
        "mtype_after_msettm",
        "rd_after_msettk",
        "mtype_after_msettk",
    ]
    for i, case in enumerate(cases):
        expected = case["expected"]
        actual = [int(x) for x in results[i]]
        logging.info(f"[VME case {i}] inputs={case['inputs']}")
        for name, exp, act in zip(field_names, expected, actual):
            logging.info(
                f"  {name:<22s} expected=0x{exp:08x} actual=0x{act:08x}"
            )
            assert act == exp, (
                f"case {i} field `{name}` mismatch: "
                f"got 0x{act:08x}, expected 0x{exp:08x}"
            )

    # msetmtypei with altfmt=0
    msetmtypei_result = await fixture.read_word("vme_msetmtypei_result")
    EXPECTED_MTYPE_AFTER_MSETMTYPEI = 3  # mtwiden=3, tk=0, tm=0
    logging.info(
        f"[VME msetmtypei altfmt0] mtype: expected=0x{EXPECTED_MTYPE_AFTER_MSETMTYPEI:08x} "
        f"actual=0x{msetmtypei_result:08x}"
    )
    assert msetmtypei_result == EXPECTED_MTYPE_AFTER_MSETMTYPEI, (
        f"msetmtypei mtype mismatch: got 0x{msetmtypei_result:08x}, "
        f"expected 0x{EXPECTED_MTYPE_AFTER_MSETMTYPEI:08x}"
    )

    msetmtypei_vtype = await fixture.read_word("vme_msetmtypei_vtype_result")
    altfmt0_bit = (msetmtypei_vtype >> 8) & 1
    logging.info(
        f"[VME msetmtypei altfmt0] vtype=0x{msetmtypei_vtype:08x}, altfmt={altfmt0_bit}"
    )
    assert altfmt0_bit == 0, f"msetmtypei altfmt bit mismatch: expected 0, got {altfmt0_bit}"

    # msetmtypei with altfmt=1
    msetmtypei_altfmt1_result = await fixture.read_word(
        "vme_msetmtypei_altfmt1_result"
    )
    assert msetmtypei_altfmt1_result == EXPECTED_MTYPE_AFTER_MSETMTYPEI

    msetmtypei_altfmt1_vtype = await fixture.read_word(
        "vme_msetmtypei_altfmt1_vtype_result"
    )
    altfmt1_bit = (msetmtypei_altfmt1_vtype >> 8) & 1
    logging.info(
        f"[VME msetmtypei altfmt1] vtype=0x{msetmtypei_altfmt1_vtype:08x}, altfmt={altfmt1_bit}"
    )
    assert altfmt1_bit == 1, f"msetmtypei altfmt bit mismatch: expected 1, got {altfmt1_bit}"

    # vsetvl clears mtype
    vsetvl_mtype_result = await fixture.read_word("vme_vsetvl_mtype_result")
    logging.info(
        f"[VME vsetvl clears mtype] mtype=0x{vsetvl_mtype_result:08x}"
    )
    assert vsetvl_mtype_result == 0, f"vsetvl did not clear mtype: got 0x{vsetvl_mtype_result:08x}"

    logging.info(
        f"[VME] ✓ All {num_cases} parameterized cases + msetmtypei (altfmt0/1) + vsetvl clears mtype passed"
    )


# -----------------------------------------------------------------------------
# Matrix arithmetic tests (vtmmu/vtmms/vtfmm + vtzero + vtmv moves).
#
# The companion ELF (`vme_matmul_test.cc`) runs one case per
# run_to_halt: it initializes an accumulator tile (vtzero, or a preload of
# `mm_c_init` through vtmv.t.v), loads A/B operand rows into vector registers
# with ordinary vle, executes one matmul, and reads the 16x16 tile back into
# `mm_out` via vtmv.v.t + vse32. All tile accesses are register-to-register.
# -----------------------------------------------------------------------------

MM_DIM = 16  # TE at VLEN=128
MM_ROWS = 4  # A/B row slots in the program's operand buffers

_MM_IMPLS = [
    "vtmmu_mt0",
    "vtmmu_mt4",
    "vtmms_mt0",
    "vtmmu_i16_u16u16_mt0",
    "vtmmu_i16_u16s16_mt4",
    "vtmms_i16_s16u16_mt8",
    "vtmms_i16_s16s16_mt12",
    "vtfmm_bf16_mt0",
    "vtfmm_bf16_mt8",
    "vtfmm_mt0",
    "vtfmm_mt8",
]
_MM_SYMBOLS = [
    "mm_a",
    "mm_b",
    "mm_c_init",
    "mm_out",
    "mm_tm",
    "mm_tn",
    "mm_tk",
    "mm_init_mode",
    "mm_impl",
] + _MM_IMPLS


async def _load_matmul_fixture(fixture):
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_matmul_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")
    await fixture.load_elf_and_lookup_symbols(elf_path, _MM_SYMBOLS)
    return fixture


async def _run_matmul_case(fixture, case, a, b, c_init):
    """Write one case's inputs, run to halt, and return mm_out as uint32."""
    await fixture.write("mm_a", a)
    await fixture.write("mm_b", b)
    await fixture.write("mm_c_init", c_init)
    await fixture.write_word("mm_tm", case["tm"])
    await fixture.write_word("mm_tn", case["tn"])
    await fixture.write_word("mm_tk", case.get("tk", 1))
    await fixture.write_word("mm_init_mode", case["init"])
    # Clear the output buffer so stale data from a previous case can't pass.
    await fixture.write("mm_out", np.zeros(MM_DIM * MM_DIM, dtype=np.uint32))
    await fixture.write_ptr("mm_impl", case["impl"])
    await fixture.run_to_halt()
    raw = await fixture.read("mm_out", MM_DIM * MM_DIM * 4)
    return np.frombuffer(raw, dtype=np.uint32).reshape(MM_DIM, MM_DIM)


def _check_matmul_result(name, case, actual, expected):
    mism = np.argwhere(actual != expected)
    if mism.size:
        rows = "\n".join(
            f"  [{m},{n}] expected=0x{expected[m, n]:08x} actual=0x{actual[m, n]:08x}"
            for m, n in mism[:16]
        )
        raise AssertionError(
            f"{name} case {case}: {len(mism)} mismatching tile elements "
            f"(first {min(len(mism), 16)}):\n{rows}"
        )
    logging.info(f"[VME matmul] ✓ {name} {case}")


def _int_matmul_ref(a, b, c_init, tm, tn, tk, signed_a):
    """C[:tm,:tn] += castA(A[:tk,:tm]).T @ uint8(B[:tk,:tn]), int32 wraparound.

    B is always unsigned here (altfmt=0).
    """
    a_rows = a.reshape(MM_ROWS, MM_DIM)
    b_rows = b.reshape(MM_ROWS, MM_DIM)
    a_cast = (a_rows.astype(np.int8) if signed_a else a_rows).astype(np.int64)
    b_cast = b_rows.astype(np.int64)
    ref = c_init.astype(np.int64).reshape(MM_DIM, MM_DIM).copy()
    ref[:tm, :tn] += a_cast[:tk, :tm].T @ b_cast[:tk, :tn]
    return (ref & 0xFFFFFFFF).astype(np.uint32)


def _int16_matmul_ref(a, b, c_init, tm, tn, tk, signed_a, signed_b):
    """C[:tm,:tn] += castA(A[:tk,:tm]).T @ castB(B[:tk,:tn]), int32 wraparound."""
    a_rows = a.view(np.uint16).reshape(2, MM_DIM)
    b_rows = b.view(np.uint16).reshape(2, MM_DIM)
    a_cast = (a_rows.view(np.int16) if signed_a else a_rows).astype(np.int64)
    b_cast = (b_rows.view(np.int16) if signed_b else b_rows).astype(np.int64)
    ref = c_init.astype(np.int64).reshape(MM_DIM, MM_DIM).copy()
    ref[:tm, :tn] += a_cast[:tk, :tm].T @ b_cast[:tk, :tn]
    return (ref & 0xFFFFFFFF).astype(np.uint32)


def _fp_matmul_ref(a, b, c_init, tm, tn, tk=1):
    """C[:tm,:tn] += A[:tk,:tm].T @ B[:tk,:tn] in fp32 (tk=1 for SEW32)."""
    a_rows = a.view(np.float32).reshape(-1, MM_DIM)
    b_rows = b.view(np.float32).reshape(-1, MM_DIM)
    ref = c_init.view(np.float32).reshape(MM_DIM, MM_DIM).copy()
    ref[:tm, :tn] += a_rows[:tk, :tm].T @ b_rows[:tk, :tn]
    return ref.view(np.uint32)


@coralflow_test
async def vme_matmul_int8_test(fixture):
    """vtmmu/vtmms int8 outer-product accumulate into an int32 tile."""
    await _load_matmul_fixture(fixture)
    rng = np.random.default_rng(42)

    cases = [
        # vtzero-initialized full-tile multiply, max configurable tk.
        dict(impl="vtmmu_mt0", signed_a=False, init=0, tm=16, tn=16, tk=3),
        # Accumulate onto a preloaded tile (exercises vtmv.t.v), tile mt4.
        dict(impl="vtmmu_mt4", signed_a=False, init=1, tm=16, tn=16, tk=2),
        # Signed A operand.
        dict(impl="vtmms_mt0", signed_a=True, init=1, tm=16, tn=16, tk=3),
        # Tail case: elements outside [0,tm)x[0,tn) must keep their preload.
        dict(impl="vtmms_mt0", signed_a=True, init=1, tm=5, tn=7, tk=3),
        # tk=1 single-row dot product.
        dict(impl="vtmmu_mt0", signed_a=False, init=1, tm=16, tn=16, tk=1),
    ]

    for case in cases:
        # Full random operand buffers: row slots >= tk and elements >= tm/tn
        # carry garbage the hardware must mask off.
        a = rng.integers(0, 256, MM_ROWS * MM_DIM, dtype=np.uint8)
        b = rng.integers(0, 256, MM_ROWS * MM_DIM, dtype=np.uint8)
        c_init = rng.integers(0, 1 << 32, MM_DIM * MM_DIM, dtype=np.uint32)
        expected = _int_matmul_ref(
            a,
            b,
            c_init if case["init"] else np.zeros_like(c_init),
            case["tm"],
            case["tn"],
            case["tk"],
            case["signed_a"],
        )
        actual = await _run_matmul_case(fixture, case, a, b, c_init)
        _check_matmul_result("int8", case, actual, expected)


@coralflow_test
async def vme_matmul_int16_test(fixture):
    """vtmmu/vtmms int16 outer-product accumulate into an int32 tile."""
    await _load_matmul_fixture(fixture)
    rng = np.random.default_rng(1616)

    cases = [
        # uint16 x uint16 -> int32 (vtzero init, full tile, KMAX=2).
        dict(
            impl="vtmmu_i16_u16u16_mt0",
            signed_a=False,
            signed_b=False,
            init=0,
            tm=16,
            tn=16,
            tk=2,
        ),
        # uint16 x uint16 -> int32 with tk=1 (row 1 must be masked off).
        dict(
            impl="vtmmu_i16_u16u16_mt0",
            signed_a=False,
            signed_b=False,
            init=1,
            tm=16,
            tn=16,
            tk=1,
        ),
        # uint16 x int16 -> int32 (altfmt=1, Half-Hi bases v2 / v18, tile mt4).
        dict(
            impl="vtmmu_i16_u16s16_mt4",
            signed_a=False,
            signed_b=True,
            init=1,
            tm=16,
            tn=16,
            tk=2,
        ),
        # int16 x uint16 -> int32 (altfmt=0, Half-Hi bases v10 / v26, tail case).
        dict(
            impl="vtmms_i16_s16u16_mt8",
            signed_a=True,
            signed_b=False,
            init=1,
            tm=11,
            tn=13,
            tk=2,
        ),
        # int16 x int16 -> int32 (altfmt=1, tk=1 + tail case on tile mt12).
        dict(
            impl="vtmms_i16_s16s16_mt12",
            signed_a=True,
            signed_b=True,
            init=1,
            tm=7,
            tn=9,
            tk=1,
        ),
    ]

    for idx, case in enumerate(cases):
        a = rng.integers(0, 1 << 16, 2 * MM_DIM, dtype=np.uint16)
        b = rng.integers(0, 1 << 16, 2 * MM_DIM, dtype=np.uint16)
        if idx == 0:
            # Inject 16-bit signed/unsigned boundary extrema (0xFFFF, 0x8000, 0x7FFF).
            a[0], a[1], a[MM_DIM], a[MM_DIM +
                                     1] = 0xFFFF, 0x8000, 0xFFFF, 0x7FFF
            b[0], b[1], b[MM_DIM], b[MM_DIM +
                                     1] = 0xFFFF, 0x8000, 0xFFFF, 0x7FFF
        c_init = rng.integers(0, 1 << 32, MM_DIM * MM_DIM, dtype=np.uint32)
        expected = _int16_matmul_ref(
            a,
            b,
            c_init if case["init"] else np.zeros_like(c_init),
            case["tm"],
            case["tn"],
            case["tk"],
            case["signed_a"],
            case["signed_b"],
        )
        actual = await _run_matmul_case(
            fixture, case, a.view(np.uint8), b.view(np.uint8), c_init
        )
        _check_matmul_result("int16", case, actual, expected)


@coralflow_test
async def vme_matmul_bf16_test(fixture):
    """vtfmm.alt.tvv bf16 outer-product accumulate into an fp32 tile."""
    await _load_matmul_fixture(fixture)
    rng = np.random.default_rng(2026)

    cases = [
        # vtzero-initialized full-tile multiply with max tk=2 for SEW16.
        dict(impl="vtfmm_bf16_mt0", init=0, tm=16, tn=16, tk=2),
        # Accumulate onto a preloaded tile (exercises vtmv.t.v), tile mt8.
        dict(impl="vtfmm_bf16_mt8", init=1, tm=16, tn=16, tk=2),
        # tk=1 single-row outer product (row 1 must be masked off by hardware).
        dict(impl="vtfmm_bf16_mt0", init=1, tm=16, tn=16, tk=1),
        # Tail case: elements outside [0,tm)x[0,tn) must keep their preload.
        dict(impl="vtfmm_bf16_mt8", init=1, tm=9, tn=11, tk=2),
    ]

    for case in cases:
        # Quarter-integers in [-4, 4] are exact in bf16, and their products and
        # sums are exact in fp32. All row slots/columns carry random data.
        # TODO: Use random BF16 values.
        a_f32 = (rng.integers(-16, 17, 2 * MM_DIM) * 0.25).astype(np.float32)
        b_f32 = (rng.integers(-16, 17, 2 * MM_DIM) * 0.25).astype(np.float32)
        a = (a_f32.view(np.uint32) >> 16).astype(np.uint16)
        b = (b_f32.view(np.uint32) >> 16).astype(np.uint16)
        c_init = (
            rng.integers(-100, 101,
                         MM_DIM * MM_DIM).astype(np.float32).view(np.uint32)
        )
        expected = _fp_matmul_ref(
            a_f32,
            b_f32,
            c_init if case["init"] else np.zeros_like(c_init),
            case["tm"],
            case["tn"],
            case["tk"],
        )
        actual = await _run_matmul_case(fixture, case, a, b, c_init)
        _check_matmul_result("bf16", case, actual, expected)


@coralflow_test
async def vme_matmul_fp32_test(fixture):
    """vtfmm fp32 outer-product accumulate into an fp32 tile."""
    await _load_matmul_fixture(fixture)
    rng = np.random.default_rng(1234)

    cases = [
        dict(impl="vtfmm_mt0", init=0, tm=16, tn=16),
        # Accumulate + tail on tile mt8.
        dict(impl="vtfmm_mt8", init=1, tm=9, tn=11),
    ]

    for case in cases:
        # Small integer-valued floats: products and sums are exact in fp32,
        # so the numpy reference matches bit-for-bit regardless of rounding.
        a = (rng.integers(-8, 9, MM_DIM).astype(np.float32).view(np.uint8))
        b = (rng.integers(-8, 9, MM_DIM).astype(np.float32).view(np.uint8))
        c_init = (
            rng.integers(-100, 101,
                         MM_DIM * MM_DIM).astype(np.float32).view(np.uint32)
        )
        expected = _fp_matmul_ref(
            a,
            b,
            c_init if case["init"] else np.zeros_like(c_init),
            case["tm"],
            case["tn"],
        )
        actual = await _run_matmul_case(fixture, case, a, b, c_init)
        _check_matmul_result("fp32", case, actual, expected)


@coralflow_test
async def vme_decode_test(fixture):
    """Load and run vme_decode_test to verify illegal instruction trap behavior."""
    test_names = [
        "vtle64",
        "vtse64",
        "vtle_invalid_nf100",
        "vtse_invalid_nf100",
        "vtle_invalid_nf111",
        "vtse_invalid_nf111",
        "vtle8_masked_vm0",
        "vtse8_masked_vm0",
        "vtle8_nonzero_vd_vs3",
        "vtse8_nonzero_vd_vs3",
        "vtle8_nonzero_mop10",
        "vtse8_nonzero_mop01",
        "mew0_width7_load",
        "mew0_width7_store",
        "vill1_load",
        "vill1_store",
        "opve_invalid_funct3",
        "opv_reserved_funct6_111100",
        "vwmaccu_vv_vill",
        "vfwmacc_vv_vill",
        "vtmmu_sew8_vs2_v2",
        "vtmmu_sew8_vs1_v10",
        "vtmmu_sew16_odd_vs2",
        "vtmms_sew16_odd_vs1",
        "vtmmu_sew16_mtwiden1",
        "vtmmu_static_vs2_v4",
        "vtmmu_misaligned_mtd",
    ]

    opve_trap_tests = {
        "opve_invalid_funct3",
        "vtmmu_sew8_vs2_v2",
        "vtmmu_sew8_vs1_v10",
        "vtmmu_sew16_odd_vs2",
        "vtmms_sew16_odd_vs1",
        "vtmmu_sew16_mtwiden1",
        "vtmmu_static_vs2_v4",
        "vtmmu_misaligned_mtd",
    }

    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_decode_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "test_fn",
            "trap_count",
            "last_mcause",
            "last_mtval",
        ] + test_names,
    )

    for name in tqdm(test_names, desc="VME decode tests"):
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        last_mcause_val = await fixture.read_word("last_mcause")
        last_mtval_val = await fixture.read_word("last_mtval")
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 1, f"[{name}] Expected 1 trap, got {trap_count_val}"
        assert last_mcause_val == 2, f"[{name}] Expected mcause=2 (illegal), got {last_mcause_val}"
        if name in (
                "vfwmacc_vv_vill",
                "vwmaccu_vv_vill",
                "opv_reserved_funct6_111100",
        ):
            opcode = last_mtval_val & 0x7F
            assert opcode == 0x57, (
                f"[{name}] Expected mtval opcode 0x57 (OP-V), but got 0x{opcode:02x} "
                f"(mtval=0x{last_mtval_val:08x}). Round-trip reconstruction corrupted opcode!"
            )
        elif name in opve_trap_tests:
            opcode = last_mtval_val & 0x7F
            assert opcode == 0x77, (
                f"[{name}] Expected mtval opcode 0x77 (OP-VE), but got 0x{opcode:02x} "
                f"(mtval=0x{last_mtval_val:08x})"
            )


@coralflow_test
async def vme_mtwiden_test(fixture):
    """Load and run vme_mtwiden_test to verify mtwiden unconfigured trap behavior."""
    test_names = [
        "msettm_unconfigured",
        "msettk_unconfigured",
        "vill1_msettm_unconfigured",
        "vill1_msettk_unconfigured",
        "vtzero_unconfigured",
        "vtmmu_unconfigured",
        "vtle_unconfigured",
        "vtse_unconfigured",
        "vtmv_v_t_unconfigured",
        "vtmv_t_v_unconfigured",
        "vtmmu_sew8_vs2_v2_packet_trap",
        "vtmmu_sew16_odd_vs2_packet_trap",
        "vtmmu_sew16_mtwiden1_packet_trap",
        "vtfmm_bf16_altfmt0_packet_trap",
        "vtzero_misaligned_tile_packet_trap",
        "vtmv_v_t_odd_vd_packet_trap",
        "vtmv_t_v_odd_vs2_packet_trap",
        "vtzero_nonzero_vstart_packet_trap",
        "vtdiscard_nonzero_vstart_packet_trap",
    ]

    expected_rd_sentinels = {
        "msettm_unconfigured": 0x13579BDF,
        "msettk_unconfigured": 0x2468ACE0,
        "vill1_msettm_unconfigured": 4,
        "vill1_msettk_unconfigured": 7,
        "vtzero_nonzero_vstart_packet_trap": 0x12345678,
        "vtdiscard_nonzero_vstart_packet_trap": 3,
    }
    expected_exact_mtval = {
        "vtzero_nonzero_vstart_packet_trap": 0x43E06057,
        "vtdiscard_nonzero_vstart_packet_trap": 0x43C06057,
    }
    younger_probe_tests = {
        "msettm_unconfigured",
        "msettk_unconfigured",
        "vill1_msettm_unconfigured",
        "vill1_msettk_unconfigured",
        "vtzero_unconfigured",
        "vtmmu_unconfigured",
        "vtmmu_sew8_vs2_v2_packet_trap",
        "vtmmu_sew16_odd_vs2_packet_trap",
        "vtmmu_sew16_mtwiden1_packet_trap",
        "vtfmm_bf16_altfmt0_packet_trap",
        "vtzero_misaligned_tile_packet_trap",
        "vtmv_v_t_odd_vd_packet_trap",
        "vtmv_t_v_odd_vs2_packet_trap",
        "vtzero_nonzero_vstart_packet_trap",
        "vtdiscard_nonzero_vstart_packet_trap",
    }
    opve_mtval_tests = {
        "vtmmu_unconfigured",
        "vtmmu_sew8_vs2_v2_packet_trap",
        "vtmmu_sew16_odd_vs2_packet_trap",
        "vtmmu_sew16_mtwiden1_packet_trap",
        "vtfmm_bf16_altfmt0_packet_trap",
    }

    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mtwiden_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "test_fn",
            "trap_count",
            "last_mcause",
            "last_mtval",
            "unconfigured_rd_after_trap",
            "unconfigured_younger_count",
        ] + test_names,
    )

    for name in tqdm(test_names, desc="VME mtwiden tests"):
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        last_mcause_val = await fixture.read_word("last_mcause")
        last_mtval_val = await fixture.read_word("last_mtval")
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 1, f"[{name}] Expected 1 trap, got {trap_count_val}"
        assert last_mcause_val == 2, f"[{name}] Expected mcause=2 (illegal), got {last_mcause_val}"
        if name in opve_mtval_tests:
            opcode = last_mtval_val & 0x7F
            assert opcode == 0x77, (
                f"[{name}] Expected mtval opcode 0x77 (OP-VE), but got 0x{opcode:02x} "
                f"(mtval=0x{last_mtval_val:08x})"
            )
        if name in expected_exact_mtval:
            exp_mtval = expected_exact_mtval[name]
            assert last_mtval_val == exp_mtval, (
                f"[{name}] Expected mtval=0x{exp_mtval:08x}, got 0x{last_mtval_val:08x}"
            )
        if name in expected_rd_sentinels:
            rd_val = await fixture.read_word("unconfigured_rd_after_trap")
            exp_rd = expected_rd_sentinels[name]
            assert rd_val == exp_rd, (
                f"[{name}] Trapping instruction modified rd: "
                f"got 0x{rd_val:08x}, expected preserved 0x{exp_rd:08x}"
            )
        if name in younger_probe_tests:
            younger_val = await fixture.read_word("unconfigured_younger_count")
            assert younger_val == 1, (
                f"[{name}] Younger scalar instruction after trapping instruction "
                f"executed {younger_val} times (expected 1 after mret)"
            )


@coralflow_test
async def vme_load_store_test(fixture):
    """Load and run valid vtle and vtse instructions, verifying memory."""
    vlen = 128
    vl = vlen // 8  # Assuming TE = VLEN / 8 = 16 elements

    test_cases = [
        # EEW8
        {
            "name": "test_vtle8_row",
            "dtype": np.int8
        },
        {
            "name": "test_vtle8_col",
            "dtype": np.int8
        },
        {
            "name": "test_vtse8_row",
            "dtype": np.int8
        },
        {
            "name": "test_vtse8_col",
            "dtype": np.int8
        },
        # EEW16
        {
            "name": "test_vtle16_row",
            "dtype": np.int16
        },
        {
            "name": "test_vtle16_col",
            "dtype": np.int16
        },
        {
            "name": "test_vtse16_row",
            "dtype": np.int16
        },
        {
            "name": "test_vtse16_col",
            "dtype": np.int16
        },
        # EEW32
        {
            "name": "test_vtle32_row",
            "dtype": np.int32
        },
        {
            "name": "test_vtle32_col",
            "dtype": np.int32
        },
        {
            "name": "test_vtse32_row",
            "dtype": np.int32
        },
        {
            "name": "test_vtse32_col",
            "dtype": np.int32
        },
        # Roundtrip (Direct Memory <-> Tile)
        {
            "name": "test_roundtrip_e8_row",
            "dtype": np.int8
        },
        {
            "name": "test_roundtrip_e8_col",
            "dtype": np.int8
        },
        {
            "name": "test_roundtrip_e16_row",
            "dtype": np.int16
        },
        {
            "name": "test_roundtrip_e16_col",
            "dtype": np.int16
        },
        {
            "name": "test_roundtrip_e32_row",
            "dtype": np.int32
        },
        {
            "name": "test_roundtrip_e32_col",
            "dtype": np.int32
        },
        # Cross-SEW/LMUL and Partial-vl Configurations with vtle32 / vtse32
        {
            "name": "test_vtse32_sew8_lmul1",
            "dtype": np.int32
        },
        {
            "name": "test_vtse32_sew16_lmul1",
            "dtype": np.int32
        },
        {
            "name": "test_vtse32_vtzero_vtle32",
            "dtype": np.int32
        },
        {
            "name": "test_vtse32_vsetvli_sew16",
            "dtype": np.int32,
            "vl": 8
        },
        {
            "name": "test_vtse32_vsetvli_sew32",
            "dtype": np.int32,
            "vl": 4
        },
        {
            "name": "test_vtse32_tn8",
            "dtype": np.int32,
            "vl": 8
        },
        {
            "name": "test_vtle32_vtse32_vl0",
            "dtype": np.int32,
        },
        {
            "name": "test_vtle32_vtse32_vl_eq_vstart",
            "dtype": np.int32,
        },
        {
            "name": "test_vtle32_vtse32_vl_lt_vstart",
            "dtype": np.int32,
        },
        {
            "name": "test_vtse32_rvv_indexed_hazard",
            "dtype": np.int32,
        },
    ]

    test_names = [tc["name"] for tc in test_cases]

    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_load_store_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["test_fn", "trap_count", "last_mcause", "in_buf", "out_buf"] +
        test_names,
    )

    zeros = np.zeros(1024, dtype=np.uint8)

    for tc in tqdm(test_cases, desc="VME load store tests"):
        name = tc["name"]
        dtype = tc["dtype"]
        expected_len = tc.get("vl", vl)

        iinfo = np.iinfo(dtype)
        num_elements = 1024 // np.dtype(dtype).itemsize
        in_data = np.random.randint(
            iinfo.min, iinfo.max + 1, size=num_elements, dtype=dtype
        )

        await fixture.write("in_buf", in_data)
        await fixture.write("out_buf", zeros)

        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 0, f"[{name}] Expected no traps, got {trap_count_val}"

        out = (await fixture.read("out_buf", 1024)).view(dtype)

        expected = in_data[:expected_len]
        actual = out[:expected_len]

        np.testing.assert_array_equal(
            actual, expected, err_msg=f"[{name}] Output mismatch"
        )
        if expected_len < vl:
            np.testing.assert_array_equal(
                out[expected_len:vl],
                np.zeros(vl - expected_len, dtype=dtype),
                err_msg=f"[{name}] Tail elements should not be written",
            )


@coralflow_test
async def vme_transpose_test(fixture):
    """Verify 16x16 matrix transposition across EEW8, EEW16, EEW32."""
    test_cases = [
        # EEW8
        {
            "name": "test_transpose_e8_row_to_col",
            "dtype": np.int8
        },
        {
            "name": "test_transpose_e8_col_to_row",
            "dtype": np.int8
        },
        # EEW16
        {
            "name": "test_transpose_e16_row_to_col",
            "dtype": np.int16
        },
        {
            "name": "test_transpose_e16_col_to_row",
            "dtype": np.int16
        },
        # EEW32
        {
            "name": "test_transpose_e32_row_to_col",
            "dtype": np.int32
        },
        {
            "name": "test_transpose_e32_col_to_row",
            "dtype": np.int32
        },
    ]

    test_names = [tc["name"] for tc in test_cases]

    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_transpose_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["test_fn", "trap_count", "last_mcause", "in_buf", "out_buf"] +
        test_names,
    )

    zeros = np.zeros(1024, dtype=np.uint8)

    for tc in tqdm(test_cases, desc="VME transpose tests"):
        name = tc["name"]
        dtype = tc["dtype"]

        iinfo = np.iinfo(dtype)
        num_elements = 1024 // np.dtype(dtype).itemsize
        in_data = np.random.randint(
            iinfo.min, iinfo.max + 1, size=num_elements, dtype=dtype
        )

        await fixture.write("in_buf", in_data)
        await fixture.write("out_buf", zeros)

        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt(timeout_cycles=3000)

        trap_count_val = await fixture.read_word("trap_count")
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 0, f"[{name}] Expected no traps, got {trap_count_val}"

        out = (await fixture.read("out_buf", 1024)).view(dtype)

        # 16x16 matrix transpose verification
        in_mat = in_data[:256].reshape((16, 16))
        expected = in_mat.T.flatten()
        actual = out[:256]

        np.testing.assert_array_equal(
            actual, expected, err_msg=f"[{name}] Output mismatch"
        )


@coralflow_test
async def vme_msettk_clamp_test(fixture):
    """Test msettk clamping and msetmtype tk unpack.

    msettk should set rd and mtype.tk to min(rs1, KMAX).
    For SEW=8, KMAX=4:
      msettk(4) must give tk=4 (the design previously gave 3).
      msettk(7) must clamp to KMAX=4.
    Also tests msetmtype unpack of tk (bits [7:5]).
    """
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mset_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["vme_num_cases", "vme_inputs", "vme_results"]
    )

    # Test sequence:
    #   li   x6, 0x4083
    #   li   x9, 0x0
    #   .word 0x84937057              # msetmtype x6, x9 (SEW=8, TWIDEN=4, KMAX=4)
    #   li   x10, 16
    #   .word 0x880575D7              # msettn x11, x10
    #   li   x14, 16
    #   .word 0x881776D7              # msettm x13, x14
    #   li   x16, 4
    #   .word 0x882877D7              # msettk x15, x16
    #   # Expected: vl=tn=16, tm=16, tk=4
    cases = [
        dict(
            inputs=(
                0x4083,  # mtype_value: tm=16, tk=4, mtwiden=3
                0x00,  # vtype_value: SEW8, LMUL1
                16,  # msettn avl
                16,  # msettm arg
                4,  # msettk arg (min(4, 4) = 4)
            ),
            expected=(
                0x4083,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                16,  # rd_after_msettm
                0x4083,  # mtype_after_msettm
                4,  # rd_after_msettk (was 3 in buggy design)
                0x4083,  # mtype_after_msettk
            ),
        ),
        dict(
            inputs=(
                0x4083,  # mtype_value: tm=16, tk=4, mtwiden=3
                0x00,  # vtype_value: SEW8, LMUL1
                16,  # msettn avl
                16,  # msettm arg
                7,  # msettk arg: clamped to KMAX=4
            ),
            expected=(
                0x4083,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                16,  # rd_after_msettm
                0x4083,  # mtype_after_msettm
                4,  # rd_after_msettk: clamped to KMAX=4
                0x4083,  # mtype_after_msettk
            ),
        ),
    ]

    num_cases = len(cases)
    inputs_packed = np.array([c["inputs"] for c in cases],
                             dtype=np.uint32).flatten()
    await fixture.write("vme_inputs", inputs_packed)
    await fixture.write(
        "vme_num_cases", np.array([num_cases], dtype=np.uint32)
    )

    await fixture.run_to_halt()

    raw = await fixture.read("vme_results", num_cases * RESULT_WORDS * 4)
    results = np.frombuffer(
        raw, dtype=np.uint32
    ).reshape(num_cases, RESULT_WORDS)

    field_names = [
        "mtype_after_msetmtype",
        "rd_after_msettn",
        "rd_after_msettm",
        "mtype_after_msettm",
        "rd_after_msettk",
        "mtype_after_msettk",
    ]
    for i, case in enumerate(cases):
        expected = case["expected"]
        actual = [int(x) for x in results[i]]
        logging.info(f"[msettk_clamp case {i}] inputs={case['inputs']}")
        for name, exp, act in zip(field_names, expected, actual):
            logging.info(
                f"  {name:<22s} expected=0x{exp:08x} actual=0x{act:08x}"
            )
            assert act == exp, (
                f"case {i} field `{name}` mismatch: "
                f"got 0x{act:08x}, expected 0x{exp:08x}"
            )

    logging.info(f"[msettk_clamp] ✓ All {num_cases} test cases passed")


@coralflow_test
async def vme_msettm_clamp_test(fixture):
    """Directed tests for msettm clamping behavior:

    1. Clamping check:
       msetmtype clamps tm to TE=16 (min(rs1, 16)).
       msettm must also clamp to 16.
       Passing msettm(32) or msettm(100) must clamp to 16.

    2. Tile dimension bounds:
       Ensures tm is clamped within hardware tile bounds (TE=16).
    """
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mset_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["vme_num_cases", "vme_inputs", "vme_results"]
    )

    # We test:
    # Case 0: msettm(32) -> Should clamp to 16 (just like msetmtype does).
    # Expected: rd_after_msettm = 16, mtype_after_msettm has tm=16.
    cases = [
        dict(
            desc="msettm(32) should clamp to TE=16 (min(32, 16))",
            inputs=(
                0x4083,  # mtype: tm=16, tk=4, mtwiden=3
                0x00,  # vtype: SEW8, LMUL1
                16,  # msettn avl
                32,  # msettm arg = 32
                4,  # msettk arg
            ),
            expected=(
                0x4083,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                16,  # rd_after_msettm: EXPECTED TO CLAMP TO 16
                0x4083,  # mtype_after_msettm: EXPECTED tm=16 (0x4083)
                4,  # rd_after_msettk
                0x4083,  # mtype_after_msettk
            ),
        ),
        dict(
            desc="msettm(100) should clamp to TE=16 (min(100, 16))",
            inputs=(
                0x4083,  # mtype: tm=16, tk=4, mtwiden=3
                0x00,  # vtype: SEW8, LMUL1
                16,  # msettn avl
                100,  # msettm arg = 100
                4,  # msettk arg
            ),
            expected=(
                0x4083,  # mtype_after_msetmtype
                16,  # rd_after_msettn
                16,  # rd_after_msettm: EXPECTED TO CLAMP TO 16
                0x4083,  # mtype_after_msettm: EXPECTED tm=16 (0x4083)
                4,  # rd_after_msettk
                0x4083,  # mtype_after_msettk
            ),
        ),
    ]

    num_cases = len(cases)
    inputs_packed = np.array([c["inputs"] for c in cases],
                             dtype=np.uint32).flatten()
    await fixture.write("vme_inputs", inputs_packed)
    await fixture.write(
        "vme_num_cases", np.array([num_cases], dtype=np.uint32)
    )

    await fixture.run_to_halt()

    raw = await fixture.read("vme_results", num_cases * RESULT_WORDS * 4)
    results = np.frombuffer(
        raw, dtype=np.uint32
    ).reshape(num_cases, RESULT_WORDS)

    field_names = [
        "mtype_after_msetmtype",
        "rd_after_msettn",
        "rd_after_msettm",
        "mtype_after_msettm",
        "rd_after_msettk",
        "mtype_after_msettk",
    ]
    for i, case in enumerate(cases):
        expected = case["expected"]
        actual = [int(x) for x in results[i]]
        logging.info(f"[{case['desc']}]")
        for name, exp, act in zip(field_names, expected, actual):
            logging.info(
                f"  {name:<22s} expected=0x{exp:08x} actual=0x{act:08x}"
            )
            assert act == exp, (
                f"case {i} ({case['desc']}) field `{name}` mismatch: "
                f"got 0x{act:08x}, expected 0x{exp:08x}"
            )


@coralflow_test
async def vme_msettm_matmul_test(fixture):
    """Verifies Matmul execution with msettm.

    When msettm(32) is invoked, M=32 saturates to the hardware maximum
    tile height TE=16, computing a full 16x16 tile update.
    """
    await _load_matmul_fixture(fixture)
    rng = np.random.default_rng(42)

    a = rng.integers(1, 10, MM_ROWS * MM_DIM, dtype=np.uint8)
    b = rng.integers(1, 10, MM_ROWS * MM_DIM, dtype=np.uint8)
    c_init = rng.integers(100, 200, MM_DIM * MM_DIM, dtype=np.uint32)

    case = dict(impl="vtmmu_mt0", signed_a=False, init=1, tm=32, tn=16, tk=3)

    # Expected: tm=32 clamps to 16, computing full C[:16, :16] += A.T @ B.
    expected = _int_matmul_ref(
        a,
        b,
        c_init,
        min(case["tm"], MM_DIM),  # Clamped to 16
        case["tn"],
        case["tk"],
        case["signed_a"],
    )

    actual = await _run_matmul_case(fixture, case, a, b, c_init)

    logging.info("Checking whether msettm(32) updated the tile accumulator...")
    _check_matmul_result("int8", case, actual, expected)


@coralflow_test
async def vme_altfmt_test(fixture):
    """Test VME altfmt configuration via msetmtype, vtype CSR, and vill/mtwiden=0 handling."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_altfmt_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["vme_altfmt_num_cases", "vme_altfmt_inputs", "vme_altfmt_results"],
    )

    # struct VmeAltfmtCase { uint32_t mtype_value; uint32_t vtype_value; };
    # struct VmeAltfmtResult { uint32_t mtype_readback; uint32_t vtype_readback; };
    # vtype CSR Bit Layout (RV32 with VME / Zvt §12.1.1.4 & §12.1.1.8):
    #   [31]   : vill
    #   [30:9] : reserved (0)
    #   [8]    : altfmt
    #   [7]    : vma (forced to 1 when mtwiden != 0)
    #   [6]    : vta (forced to 1 when mtwiden != 0)
    #   [5:3]  : vsew (001 for SEW16)
    #   [2:0]  : vlmul (derived as LMUL2 = 001 for SEW16 when mtwiden != 0)
    #
    # Case 0: Normal configuration with altfmt=1:
    #   mtype in rs1: 0x4042 (tm=16, tk=2, mtwiden=2)
    #   vtype in rs2: 0x108 (altfmt=1, sew=16, lmul=1)
    #   Expected mtype: 0x4042
    #   Expected vtype: 0x1C9 (altfmt=1, ma=1, ta=1, sew=16, derived lmul=2)
    #
    # Case 1: Normal configuration with altfmt=0:
    #   mtype in rs1: 0x4042 (tm=16, tk=2, mtwiden=2)
    #   vtype in rs2: 0x008 (altfmt=0, sew=16, lmul=1)
    #   Expected mtype: 0x4042
    #   Expected vtype: 0x0C9 (altfmt=0, ma=1, ta=1, sew=16, derived lmul=2)
    #
    # Case 2: vill edge case (illegal configuration):
    #   mtype: tm=16, tk=4, mtwiden=3 (TWIDEN=4) with sew=16 (0x108, altfmt=1)
    #   SEW16 * TWIDEN4 = 64 > ELEN32 -> vill = 1.
    #   When vill=1, RISC-V vector spec 3.4 requires vtype[31]=1 and vtype[30:0]=0.
    #   So altfmt must be cleared to 0, mtype must be cleared to 0.
    #   Expected mtype: 0x0
    #   Expected vtype: 0x80000000
    #
    # Case 3: unconfigured matrix unit (mtwiden=0):
    #   mtype: 0x0 (mtwiden=0)
    #   vtype in rs2: 0x108 (altfmt=1, sew=16, lmul=0)
    #   When mtwiden == 0, mtype is 0 and vtype is written as though by vsetvl,
    #   preserving valid altfmt=1 for sew=16.
    #   Expected mtype: 0x0
    #   Expected vtype: 0x108 (altfmt=1, ma=0, ta=0, sew=16, lmul=1)
    #
    # Case 4: context save/restore of vill=1 via csrr + msetmtype:
    #   Trigger vill=1 (msetmtype(0x4083, 0x108)), save mtype/vtype with csrr,
    #   clobber with valid config, and restore via msetmtype.
    #   Expected mtype: 0x0
    #   Expected vtype: 0x80000000
    #
    # Case 5: context save/restore of altfmt=1 via csrr + vsetvl:
    #   Configure altfmt=1 (msetmtype(0x4042, 0x108) -> vtype=0x1C9), save
    #   vtype/vl with csrr, clobber vtype with vsetvli (e32, m1), and restore
    #   via vsetvl.
    #   Expected mtype: 0x0
    #   Expected vtype: 0x1C9
    #
    # Case 6: vsetvli with zimm[8] (altfmt=1) set (zimm11=0x1C9):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x1C9
    #
    # Case 7: vsetivli with zimm[8] (altfmt=1) set (uimm5=8, zimm10=0x1C9):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x1C9
    #
    # Case 8: Matrix kernel + context restore with reserved rs1[31:24] != 0
    #   and mtwiden != 0 (rs1=0x01004042, rs2=0x108):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x80000000
    #
    # Case 9: Matrix layer reconfiguration with reserved rs1[9:8] != 0 and
    #   mtwiden != 0 (rs1=0x00004142, rs2=0x008):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x80000000
    #
    # Case 10: Matrix kernel prologue with reserved rs1[4:2] != 0 and
    #   mtwiden != 0 (rs1=0x00004046, rs2=0x108):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x80000000
    #
    # Case 11: Matrix-to-vector epilogue transition with mtwiden == 0 and
    #   non-zero upper/reserved bits in rs1 (rs1=0x81004144, rs2=0x0C9):
    #   Expected mtype: 0x0
    #   Expected vtype: 0x0C9
    cases = [
        dict(
            desc="altfmt=1 with valid mtwiden=2 (sew=16)",
            mtype=0x4042,
            vtype=0x108,
            expected_mtype=0x4042,
            expected_vtype=0x1C9,
        ),
        dict(
            desc="altfmt=0 with valid mtwiden=2 (sew=16)",
            mtype=0x4042,
            vtype=0x008,
            expected_mtype=0x4042,
            expected_vtype=0x0C9,
        ),
        dict(
            desc="vill edge case: sew=16 with mtwiden=3 (TEW=64 > ELEN=32)",
            mtype=0x4083,
            vtype=0x108,
            expected_mtype=0x0000,
            expected_vtype=0x80000000,
        ),
        dict(
            desc="unconfigured matrix unit (mtwiden=0) preserves altfmt",
            mtype=0x0000,
            vtype=0x108,
            expected_mtype=0x0000,
            expected_vtype=0x108,
        ),
        dict(
            desc="context save/restore of vill=1 via csrr + msetmtype",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x80000000,
        ),
        dict(
            desc="context save/restore of altfmt=1 via csrr + vsetvl",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x1C9,
        ),
        dict(
            desc="vsetvli with zimm[8] (altfmt=1) set",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x1C9,
        ),
        dict(
            desc="vsetivli with zimm[8] (altfmt=1) set",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x1C9,
        ),
        dict(
            desc=
            "msetmtype reserved rs1[31:24] != 0 with mtwiden != 0 sets vill=1",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x80000000,
        ),
        dict(
            desc=
            "msetmtype reserved rs1[9:8] != 0 with mtwiden != 0 sets vill=1",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x80000000,
        ),
        dict(
            desc=
            "msetmtype reserved rs1[4:2] != 0 with mtwiden != 0 sets vill=1",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x80000000,
        ),
        dict(
            desc="msetmtype mtwiden == 0 ignores upper/reserved rs1 bits",
            mtype=0x0000,
            vtype=0x0000,
            expected_mtype=0x0000,
            expected_vtype=0x0C9,
        ),
    ]

    num_cases = len(cases)
    inputs_packed = np.array([[c["mtype"], c["vtype"]] for c in cases],
                             dtype=np.uint32).flatten()
    await fixture.write("vme_altfmt_inputs", inputs_packed)
    await fixture.write(
        "vme_altfmt_num_cases", np.array([num_cases], dtype=np.uint32)
    )

    await fixture.run_to_halt()

    raw = await fixture.read("vme_altfmt_results", num_cases * 2 * 4)
    results = np.frombuffer(raw, dtype=np.uint32).reshape(num_cases, 2)

    for i, case in enumerate(cases):
        actual_mtype = int(results[i][0])
        actual_vtype = int(results[i][1])
        logging.info(
            f"[altfmt case {i}: {case['desc']}]\n"
            f"  mtype expected=0x{case['expected_mtype']:08x} actual=0x{actual_mtype:08x}\n"
            f"  vtype expected=0x{case['expected_vtype']:08x} actual=0x{actual_vtype:08x}"
        )
        assert actual_mtype == case["expected_mtype"], (
            f"case {i} ({case['desc']}) mtype mismatch: "
            f"got 0x{actual_mtype:08x}, expected 0x{case['expected_mtype']:08x}"
        )
        assert actual_vtype == case["expected_vtype"], (
            f"case {i} ({case['desc']}) vtype mismatch: "
            f"got 0x{actual_vtype:08x}, expected 0x{case['expected_vtype']:08x}"
        )

    logging.info(f"[altfmt] ✓ All {num_cases} test cases passed")


@coralflow_test
async def vme_vset_mtype_reset_test(fixture):
    """Verify vsetvli, vsetivli, and vsetvl instructions clear mtype CSR to zero."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_vset_mtype_reset_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(elf_path, ["vme_vset_results"])
    await fixture.run_to_halt()

    # struct VmeResetMtypeResult: 4 x uint32 per case (configured, mtype, vtype, vl)
    num_cases = 3
    words_per_case = 4
    raw = await fixture.read(
        "vme_vset_results", num_cases * words_per_case * 4
    )
    results = np.frombuffer(
        raw, dtype=np.uint32
    ).reshape(num_cases, words_per_case)

    case_names = ["vsetvli", "vsetivli", "vsetvl"]
    for i, name in enumerate(case_names):
        configured_mtype = int(results[i][0])
        actual_mtype = int(results[i][1])
        actual_vtype = int(results[i][2])
        actual_vl = int(results[i][3])
        logging.info(
            f"[{name}] configured_mtype=0x{configured_mtype:08x}, "
            f"mtype_after=0x{actual_mtype:08x}, vtype=0x{actual_vtype:08x}, vl={actual_vl}"
        )
        assert configured_mtype != 0, f"{name}: configured_mtype unexpectedly zero"
        assert actual_mtype == 0, (
            f"{name} failed to reset mtype to 0: got 0x{actual_mtype:08x}"
        )

    logging.info("✓ All vset instructions successfully cleared mtype to zero")


@coralflow_test
async def vme_mset_retire_test(fixture):
    """Verify msettm and msettk are handled solely in frontend and not sent to backend.

    Configuration instructions msettm and msettk only update matrix dimension
    state in the front-end and do not generate backend execution commands.
    Verifies that executing msetmtype, msettn, msettm, msettk, and vtzero succeeds
    without taking illegal instruction traps or causing double retirement.
    """
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mtwiden_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["test_fn", "trap_count", "last_mcause", "mset_dimension_config"],
    )

    await fixture.write_ptr("test_fn", "mset_dimension_config")
    await fixture.run_to_halt()

    trap_count_val = await fixture.read_word("trap_count")
    last_mcause_val = await fixture.read_word("last_mcause")
    assert not fixture.fault(), "Core faulted unexpectedly"
    assert trap_count_val == 0, f"Expected 0 traps, got {trap_count_val} (last_mcause={last_mcause_val})"


@coralflow_test
async def vme_mset_vtmmu_sequence_test(fixture):
    """Verify execution of mset configuration, vtzero, and vtmmu sequence.

    Tests sequence: msetmtype (SEW16, altfmt=1), msettn, msettm, msettk, vtzero,
    vector operand moves, and vtmmu matrix multiplies to verify decoding,
    mtype CSR retirement, tile zeroing, and tile matrix accumulation.
    """
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mset_vtmmu_sequence_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(elf_path, [])
    await fixture.run_to_halt()

    assert not fixture.fault(), "Core faulted unexpectedly"


@coralflow_test
async def vme_mstatus_ms_test(fixture):
    """Verify mstatus.MS state transitions, SD calculation, and MS==Off trap gating."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mstatus_ms_test.elf"
    )

    ms_off_trap_tests = [
        "ms_off_vtle",
        "ms_off_vtse",
        "ms_off_vtzero",
        "ms_off_vtmv_v_t",
        "ms_off_vtmv_t_v",
        "ms_off_vtmmu",
        "ms_off_vtdiscard",
        "vill1_vtdiscard",
    ]

    # (MS, FS, VS, SD) in the handler. All fields are Clean (2) before the packet.
    packet_trap_cases = {
        "vtzero_before_packet_trap": (3, 2, 3, 1),
        "vtfmm_before_packet_trap": (3, 3, 3, 1),
        "msettk_before_packet_trap": (2, 2, 3, 1),
        "vtzero_after_packet_trap": (2, 2, 2, 0),
        "vtfmm_after_packet_trap": (2, 2, 2, 0),
    }

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "test_fn",
            "trap_count",
            "last_mcause",
            "last_mtval",
            "last_mstatus",
            "mstatus_val",
            "mstatus_ms_transitions",
            "mstatus_ms_csr_to_tile_back_to_back",
            "ms_off_mset_allowed",
            "squashed_vtdiscard_on_lsu_fault",
            "squashed_vtdiscard_on_vec_store_fault",
            "squashed_vtdiscard_on_tile_store_fault",
        ] + ms_off_trap_tests + list(packet_trap_cases),
    )

    # 1. Verify MS == Off illegal instruction trap behavior
    for name in tqdm(ms_off_trap_tests, desc="mstatus.MS Off trap tests"):
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        last_mcause_val = await fixture.read_word("last_mcause")
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 1, f"[{name}] Expected 1 trap, got {trap_count_val}"
        assert last_mcause_val == 2, f"[{name}] Expected mcause=2 (illegal), got {last_mcause_val}"

    # Also verify that non-tile instructions (mset*) do NOT trap when MS == Off
    await fixture.write_ptr("test_fn", "ms_off_mset_allowed")
    await fixture.run_to_halt()
    trap_count_val = await fixture.read_word("trap_count")
    assert not fixture.fault(
    ), "[ms_off_mset_allowed] Core faulted unexpectedly"
    assert trap_count_val == 0, f"[ms_off_mset_allowed] Expected 0 traps, got {trap_count_val}"

    # 2. Verify mstatus.MS state transitions and back-to-back CSR-to-tile sequences
    await fixture.write_ptr("test_fn", "mstatus_ms_transitions")
    await fixture.run_to_halt()

    trap_count_val = await fixture.read_word("trap_count")
    assert not fixture.fault(), "Core faulted unexpectedly"
    assert trap_count_val == 0, f"Expected 0 traps, got {trap_count_val}"

    raw_bytes_0_5 = (await fixture.read("mstatus_val", 24)).tobytes()

    # 3. Verify back-to-back CSR mstatus writes immediately followed by tile instructions
    await fixture.write_ptr("test_fn", "mstatus_ms_csr_to_tile_back_to_back")
    await fixture.run_to_halt()

    trap_count_val = await fixture.read_word("trap_count")
    assert not fixture.fault(), "Core faulted unexpectedly"
    assert trap_count_val == 0, f"Expected 0 traps, got {trap_count_val}"

    raw_bytes_all = (await fixture.read("mstatus_val", 176)).tobytes()
    raw_bytes = raw_bytes_0_5 + raw_bytes_all[24:176]

    # Combine all 44 recorded mstatus values (6 from transitions + 38 from all 19 Zvt instructions)
    mstatus_words = [
        int.from_bytes(raw_bytes[i * 4:(i + 1) * 4], "little")
        for i in range(44)
    ]

    for idx in range(6):
        w = mstatus_words[idx]
        logging.info(
            f"mstatus_words[{idx}] = 0x{w:08x} (SD={w>>31}, MS={(w>>29)&3}, FS={(w>>13)&3}, VS={(w>>9)&3})"
        )

    # Step 0: Initial state: MS = 2'b01 (Initial), SD = 0, VS = 2'b01 (Initial), FS = 2'b01 (Initial)
    ms_step0 = (mstatus_words[0] >> 29) & 0x3
    sd_step0 = (mstatus_words[0] >> 31) & 0x1
    vs_step0 = (mstatus_words[0] >> 9) & 0x3
    fs_step0 = (mstatus_words[0] >> 13) & 0x3
    assert ms_step0 == 1, f"Step 0: Expected MS=1 (Initial), got {ms_step0}"
    assert sd_step0 == 0, f"Step 0: Expected SD=0, got {sd_step0}"
    assert vs_step0 == 1, f"Step 0: Expected VS=1 (Initial), got {vs_step0}"
    assert fs_step0 == 1, f"Step 0: Expected FS=1 (Initial), got {fs_step0}"

    # Step 1: After vtzero: MS = 2'b11 (Dirty), VS = 2'b11 (Dirty), SD = 1
    ms_step1 = (mstatus_words[1] >> 29) & 0x3
    sd_step1 = (mstatus_words[1] >> 31) & 0x1
    vs_step1 = (mstatus_words[1] >> 9) & 0x3
    assert ms_step1 == 3, f"Step 1: Expected MS=3 (Dirty), got {ms_step1}"
    assert vs_step1 == 3, f"Step 1: Expected VS=3 (Dirty), got {vs_step1}"
    assert sd_step1 == 1, f"Step 1: Expected SD=1, got {sd_step1}"

    # Step 2: After write MS=Clean (2'b10), VS=Initial (2'b01): MS = Clean, SD = 0
    ms_step2 = (mstatus_words[2] >> 29) & 0x3
    sd_step2 = (mstatus_words[2] >> 31) & 0x1
    vs_step2 = (mstatus_words[2] >> 9) & 0x3
    assert ms_step2 == 2, f"Step 2: Expected MS=2 (Clean), got {ms_step2}"
    assert vs_step2 == 1, f"Step 2: Expected VS=1 (Initial), got {vs_step2}"
    assert sd_step2 == 0, f"Step 2: Expected SD=0, got {sd_step2}"

    # Step 3: After vtdiscard: MS = 2'b01 (Initial), VS = 2'b11 (Dirty), FS = 2'b01 (Initial), SD = 1
    # Per Zvt §12.1.1.10: "For the purposes of the mstatus.VS and vsstatus.VS fields,
    # all Zvt instructions (including configuration instructions) are considered to modify vector state."
    ms_step3 = (mstatus_words[3] >> 29) & 0x3
    sd_step3 = (mstatus_words[3] >> 31) & 0x1
    vs_step3 = (mstatus_words[3] >> 9) & 0x3
    fs_step3 = (mstatus_words[3] >> 13) & 0x3
    assert ms_step3 == 1, f"Step 3: Expected MS=1 (Initial), got {ms_step3}"
    assert vs_step3 == 3, f"Step 3: Expected VS=3 (Dirty), got {vs_step3}"
    assert fs_step3 == 1, f"Step 3: Expected FS=1 (Initial), got {fs_step3}"
    assert sd_step3 == 1, f"Step 3: Expected SD=1, got {sd_step3}"

    # Step 4: After write MS=Off (2'b00): MS = 2'b00 (Off), SD = 0
    ms_step4 = (mstatus_words[4] >> 29) & 0x3
    sd_step4 = (mstatus_words[4] >> 31) & 0x1
    assert ms_step4 == 0, f"Step 4: Expected MS=0 (Off), got {ms_step4}"
    assert sd_step4 == 0, f"Step 4: Expected SD=0, got {sd_step4}"

    # Step 5: After vtfmm: MS = 2'b11 (Dirty), VS = 2'b11 (Dirty), FS = 2'b11 (Dirty), SD = 1
    ms_step5 = (mstatus_words[5] >> 29) & 0x3
    sd_step5 = (mstatus_words[5] >> 31) & 0x1
    vs_step5 = (mstatus_words[5] >> 9) & 0x3
    fs_step5 = (mstatus_words[5] >> 13) & 0x3
    assert ms_step5 == 3, f"Step 5: Expected MS=3 (Dirty), got {ms_step5}"
    assert vs_step5 == 3, f"Step 5: Expected VS=3 (Dirty), got {vs_step5}"
    assert fs_step5 == 3, f"Step 5: Expected FS=3 (Dirty), got {fs_step5}"
    assert sd_step5 == 1, f"Step 5: Expected SD=1, got {sd_step5}"

    # All 19 Zvt instructions preceded immediately by csrw mstatus (MS=2 Clean, FS=1 Initial, VS=1 Initial)
    # Expected (MS, FS, VS, SD) per Zvt §12.1.1.10:
    # - All Zvt instructions modify vector state -> VS = 3 (Dirty), SD = 1
    # - Tile-writing instructions modify matrix state -> MS = 3 (Dirty)
    # - vtdiscard discards matrix state -> MS = 1 (Initial)
    # - Non-tile-writing instructions (mset*, vtmv.v.t, vtse*) preserve MS -> MS = 2 (Clean)
    # - Floating-point matmul (vtfmm.tvv, vtfmm.alt.tvv) implicitly accesses fcsr -> FS = 3 (Dirty)
    zvt_cases = [
        (6, "msetmtype", (2, 1, 3, 1)),
        (8, "msetmtypei", (2, 1, 3, 1)),
        (10, "msettn", (2, 1, 3, 1)),
        (12, "msettm", (2, 1, 3, 1)),
        (14, "msettk", (2, 1, 3, 1)),
        (16, "vtdiscard", (1, 1, 3, 1)),
        (18, "vtzero", (3, 1, 3, 1)),
        (20, "vtmv.t.v", (3, 1, 3, 1)),
        (22, "vtmv.v.t", (2, 1, 3, 1)),
        (24, "vtle8", (3, 1, 3, 1)),
        (26, "vtle16", (3, 1, 3, 1)),
        (28, "vtle32", (3, 1, 3, 1)),
        (30, "vtmmu.tvv", (3, 1, 3, 1)),
        (32, "vtmms.tvv", (3, 1, 3, 1)),
        (34, "vtfmm.tvv", (3, 3, 3, 1)),
        (36, "vtfmm.alt.tvv", (3, 3, 3, 1)),
        (38, "vtse8", (2, 1, 3, 1)),
        (40, "vtse16", (2, 1, 3, 1)),
        (42, "vtse32", (2, 1, 3, 1)),
    ]

    failures = []
    for base_idx, name, expected in zvt_cases:
        w_imm = mstatus_words[base_idx]
        w_settle = mstatus_words[base_idx + 1]
        got_imm = (
            (w_imm >> 29) & 3,
            (w_imm >> 13) & 3,
            (w_imm >> 9) & 3,
            (w_imm >> 31) & 1,
        )
        got_settle = (
            (w_settle >> 29) & 3,
            (w_settle >> 13) & 3,
            (w_settle >> 9) & 3,
            (w_settle >> 31) & 1,
        )
        status_str = "PASS" if (
            got_imm == expected and got_settle == expected
        ) else "FAIL"
        logging.info(
            f"[{status_str}] {name:14s} | +0 NOPs: 0x{w_imm:08x} (MS={got_imm[0]}, FS={got_imm[1]}, VS={got_imm[2]}, SD={got_imm[3]}) "
            f"| +4 NOPs: 0x{w_settle:08x} (MS={got_settle[0]}, FS={got_settle[1]}, VS={got_settle[2]}, SD={got_settle[3]}) "
            f"| Expected: (MS={expected[0]}, FS={expected[1]}, VS={expected[2]}, SD={expected[3]})"
        )
        if got_imm != expected or got_settle != expected:
            failures.append(
                f"{name}: expected (MS,FS,VS,SD)={expected}, got +0_NOPs={got_imm}, +4_NOPs={got_settle}"
            )

    assert not failures, "Zvt mstatus state update failures:\n  " + "\n  ".join(
        failures
    )

    # 4. Verify squashed vtdiscard (due to older LSU fault or older RVV backend trap)
    # does NOT destructively downgrade mstatus.MS from Dirty (3) to Initial (1).
    squashed_cases = [
        ("squashed_vtdiscard_on_lsu_fault", 7),
        ("squashed_vtdiscard_on_vec_store_fault", 7),
        ("squashed_vtdiscard_on_tile_store_fault", 7),
    ]
    squashed_failures = []
    for name, expected_mcause in squashed_cases:
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        last_mcause_val = await fixture.read_word("last_mcause")
        last_mstatus_val = await fixture.read_word("last_mstatus")
        ms_on_trap = (last_mstatus_val >> 29) & 0x3
        logging.info(
            f"[{name}] trap_count={trap_count_val}, mcause={last_mcause_val} (expected {expected_mcause}), "
            f"mstatus=0x{last_mstatus_val:08x} (MS={ms_on_trap}, expected 3=Dirty)"
        )
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 1, f"[{name}] Expected 1 trap, got {trap_count_val}"
        assert last_mcause_val == expected_mcause, (
            f"[{name}] Expected mcause={expected_mcause}, got {last_mcause_val}"
        )
        if ms_on_trap != 3:
            squashed_failures.append(
                f"{name}: mstatus.MS was destructively downgraded to {ms_on_trap} (expected 3=Dirty)"
            )

    assert not squashed_failures, "Squashed vtdiscard failures:\n  " + "\n  ".join(
        squashed_failures
    )

    # 5. Verify the handler's view after a trap in the same packet as a Zvt instruction
    packet_failures = []
    for name, expected in packet_trap_cases.items():
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        trap_count_val = await fixture.read_word("trap_count")
        last_mcause_val = await fixture.read_word("last_mcause")
        w = await fixture.read_word("last_mstatus")
        got = ((w >> 29) & 3, (w >> 13) & 3, (w >> 9) & 3, (w >> 31) & 1)
        logging.info(
            f"[{name}] mstatus=0x{w:08x} (MS,FS,VS,SD)={got}, expected {expected}"
        )
        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        assert trap_count_val == 1, f"[{name}] Expected 1 trap, got {trap_count_val}"
        assert last_mcause_val == 2, f"[{name}] Expected mcause=2, got {last_mcause_val}"
        if got != expected:
            packet_failures.append(
                f"{name}: expected (MS,FS,VS,SD)={expected}, got {got}"
            )

    assert not packet_failures, "Packet trap failures:\n  " + "\n  ".join(
        packet_failures
    )

    logging.info("✓ mstatus.MS, VS, and FS transitions verified successfully")


@coralflow_test
async def vme_msettn_msettype_test(fixture):
    """Verify msetmtype/msetmtypei XRF writeback suppression and msettn behavior:
    1. msetmtype / msetmtypei must not write back vl to XRF.
    2. msettn behavior when mtwiden == 0 (clamps x[rs1] to VLMAX using x[x0] == 0
       without vsetvl rs1 == x0 special-casing, and preserves vill) vs mtwiden != 0
       (min(x[rs1], LMUL*EVE, ETE) with x[x0] == 0).
    """
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_mset_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find ELF file. Build the target first.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "vme_run_msettn_msettype",
            "vme_msettn_msettype_result",
        ],
    )

    await fixture.write(
        "vme_run_msettn_msettype", np.array([1], dtype=np.uint32)
    )

    await fixture.run_to_halt()

    num_words = 44
    raw = await fixture.read("vme_msettn_msettype_result", num_words * 4)
    vals = [int(x) for x in np.frombuffer(raw, dtype=np.uint32)]

    checks = [
        # Issue 1: msetmtype / msetmtypei must not write back vl to XRF
        ("msetmtype_rd_probe", vals[0], 0xDEADBEEF),
        ("msetmtype_vl_csr", vals[1], 0),
        ("msetmtype_mtype_csr", vals[2], _pack_mtype(tm=4, tk=1, mtwiden=1)),
        ("msetmtypei_rd_probe", vals[3], 0xCAFEBABE),
        ("msetmtypei_vl_csr", vals[4], 0),
        ("msetmtypei_mtype_csr", vals[5], 3),
        # Issue 2a: msettn when mtwiden == 0 (SEW8, LMUL1 -> VLMAX = 16)
        ("mtwiden0_rs1_zero_rd", vals[6], 0),
        ("mtwiden0_rs1_zero_vl", vals[7], 0),
        ("mtwiden0_rd_x0_rd", vals[8], 0),
        ("mtwiden0_rd_x0_vl", vals[9], 0),
        ("mtwiden0_x0_x0_vl_before", vals[10], 7),
        ("mtwiden0_x0_x0_vl_after", vals[11], 0),
        ("mtwiden0_x0_rs1_vl", vals[12], 11),
        ("vsetivli_x0_x0_vl_after", vals[13], 0),
        ("vsetivli_rd_x0_rd", vals[14], 0),
        ("vsetivli_rd_x0_vl", vals[15], 0),
        # Issue 2b: msettn when mtwiden == 0 (SEW8, LMUL2 -> VLMAX = 32 > ETE = 16)
        ("mtwiden0_lmul2_rs1_24_rd", vals[16], 24),
        ("mtwiden0_lmul2_rs1_24_vl", vals[17], 24),
        ("mtwiden0_lmul2_rd_x0_rd", vals[18], 0),
        ("mtwiden0_lmul2_rd_x0_vl", vals[19], 0),
        ("mtwiden0_lmul2_x0_x0_vl_after", vals[20], 0),
        # Issue 2c: msettn when mtwiden != 0 (mtwiden = 1, SEW8 -> LMUL*EVE = 16, ETE = 16)
        ("mtwiden1_rs1_24_rd", vals[21], 16),
        ("mtwiden1_rs1_24_vl", vals[22], 16),
        ("mtwiden1_rd_x0_rd", vals[23], 0),
        ("mtwiden1_rd_x0_vl", vals[24], 0),
        ("mtwiden1_x0_x0_vl_after", vals[25], 0),
        # Issue 2d: msettn when mtwiden == 0 and vtype.vill == 1
        ("mtwiden0_vill_rd", vals[26], 0),
        ("mtwiden0_vill_vl", vals[27], 0),
        ("mtwiden0_vill_vtype", vals[28], 0x80000000),
        # Issue 2e: msetmtype with TEW > ELEN (mtwiden=2, SEW=32 -> TEW=64 > ELEN=32)
        ("tew64_vill_mtype", vals[29], 0),
        ("tew64_vill_vtype", vals[30], 0x80000000),
        ("tew64_vill_rd", vals[31], 0),
        ("tew64_vill_vl", vals[32], 0),
        ("tew64_vill_rd_x0_rd", vals[33], 0),
        ("tew64_vill_rd_x0_vl", vals[34], 0),
        # Issue 2f: msetmtype with mtwiden != 0 derives vlmul from (mtwiden, vsew)
        ("derived_vlmul_mtype", vals[35], 0x2021),
        ("derived_vlmul_vtype", vals[36], 0x000000D2),
        ("derived_vlmul_tn", vals[37], 16),
        # Zvt: (SEW=8, TWIDEN=2) sets vill=1, mtype=0, vl=0
        ("sew8_twiden2_mtype", vals[38], 0),
        ("sew8_twiden2_vtype", vals[39], 0x80000000),
        ("sew8_twiden2_vl", vals[40], 0),
        ("sew8_twiden2_imm_mtype", vals[41], 0),
        ("sew8_twiden2_imm_vtype", vals[42], 0x80000000),
        ("sew8_twiden2_imm_vl", vals[43], 0),
    ]

    mismatches = []
    for name, act, exp in checks:
        logging.info(
            f"[msettn_msettype] {name:<28s} expected=0x{exp:08x} actual=0x{act:08x}"
        )
        if act != exp:
            mismatches.append(f"{name}: got 0x{act:08x}, expected 0x{exp:08x}")

    assert not mismatches, "msettn/msettype check failures:\n  " + "\n  ".join(
        mismatches
    )
    logging.info("✓ All msetmtype/msetmtypei/msettn checks passed")


@coralflow_test
async def vme_rvvi_mtype_retire_test(fixture):
    """Verify per-ROB-slot mtype CSR retirement tracking under overlapping mset* ops."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_rvvi_mtype_retire_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(elf_path, ["tohost"])
    await fixture.run_to_halt()
    tohost = await fixture.read_word("tohost")
    assert tohost == 1, f"Expected tohost == 1, got 0x{tohost:08x}"


@coralflow_test
async def vme_rvvi_v0_writeback_test(fixture):
    """Verify vtdiscard and de2rt w_valid=0 uops do not emit spurious v0 RVVI writebacks."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_rvvi_v0_writeback_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(elf_path, ["tohost"])
    await fixture.run_to_halt()
    tohost = await fixture.read_word("tohost")
    assert tohost == 1, f"Expected tohost == 1, got 0x{tohost:08x}"


@coralflow_test
async def vme_misaligned_load_store_test(fixture):
    """Verify Zvt §1.1.6 misaligned element address exceptions for vtle*/vtse*."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_misaligned_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find vme_misaligned_test.elf.")

    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "trap_count",
            "last_mcause",
            "last_mtval",
            "fail_mask",
            "fail_subtest",
            "subtests_run",
        ],
    )
    await fixture.run_to_halt(timeout_cycles=100000)

    subtests_run = await fixture.read_word("subtests_run")
    trap_count = await fixture.read_word("trap_count")
    fail_mask = await fixture.read_word("fail_mask")
    fail_subtest = await fixture.read_word("fail_subtest")
    last_mcause = await fixture.read_word("last_mcause")
    last_mtval = await fixture.read_word("last_mtval")

    assert subtests_run == 14, f"Expected 14 subtests run, got {subtests_run}"
    assert fail_mask == 0 and fail_subtest == 0xFFFFFFFF, (
        f"VME misaligned load/store test failed at sub_id={fail_subtest}, "
        f"fail_mask=0x{fail_mask:08x}, trap_count={trap_count}, "
        f"last_mcause={last_mcause}, last_mtval=0x{last_mtval:08x}"
    )
    assert trap_count == 12, f"Expected 12 misaligned traps across all subtests, got {trap_count}"


def _zvt_punning_byte_offset(tile, row, col, tew_bytes, te=16):
    """Reference Zvt byte offset in the 16*TE*TE physical tile array."""
    if tew_bytes == 1:
        ptile = tile
        minor = (2 * (row // (te // 2)) + (row % 2)) * 4 + (col % 4)
        major = ((row // 2) % (te // 4)) * (te // 4) + (col // 4)
    elif tew_bytes == 2:
        ptile = tile + (row // (te // 2))
        minor = (row % 2) * 4 + (col % 2) * 2 + ((col // 2) % 2) * 8
        major = ((row // 2) % (te // 4)) * (te // 4) + (col // 4)
    elif tew_bytes == 4:
        ptile = tile + 2 * (row // (te // 2)) + ((col & 2) >> 1)
        minor = (row % 2) * 8 + (col % 2) * 4
        major = ((row // 2) % (te // 4)) * (te // 4) + (col // 4)
    else:
        raise ValueError(f"Unsupported tew_bytes={tew_bytes}")
    return ptile * te * te + major * 16 + minor


def _zvt_write_slice(
    tiles_mem,
    tile,
    pattern,
    slice_idx,
    data,
    tew_bytes,
    te=16,
    vstart=0,
    tn=None,
):
    end = te if tn is None else min(te, tn)
    for elem in range(vstart, end):
        r, c = (slice_idx, elem) if pattern == 0 else (elem, slice_idx)
        off = _zvt_punning_byte_offset(tile, r, c, tew_bytes, te)
        tiles_mem[off:off + tew_bytes] = data[elem * tew_bytes:(elem + 1) *
                                              tew_bytes]


def _zvt_read_slice(tiles_mem, tile, pattern, slice_idx, tew_bytes, te=16):
    out = bytearray(te * tew_bytes)
    for elem in range(te):
        r, c = (slice_idx, elem) if pattern == 0 else (elem, slice_idx)
        off = _zvt_punning_byte_offset(tile, r, c, tew_bytes, te)
        out[elem * tew_bytes:(elem + 1) * tew_bytes] = tiles_mem[off:off +
                                                                 tew_bytes]
    return bytes(out)


@coralflow_test
async def vme_tile_punning_test(fixture):
    """Verify Zvt cross-TEW tile punning and partial-dimension vtzero."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/vme_test/vme_tile_punning_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find vme_tile_punning_test.elf.")

    subtests = [
        "test_punning_e8_row_to_e16_e32",
        "test_punning_e8_col_to_e16_e32",
        "test_punning_e16_to_e8_e32",
        "test_vtzero_partial_e8_e16",
        "test_punning_partial_vl_vstart_e8_e16",
    ]
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["test_fn", "in_buf", "out_buf", "trap_count", "last_mcause"] +
        subtests,
    )

    in_bytes = np.array(
        [(((i * 37 + 13) ^ (i >> 2)) | 1) & 0xFF for i in range(1024)],
        dtype=np.uint8,
    )

    def build_expected(name):
        tiles = bytearray(16 * 16 * 16)
        exp = bytearray(2048)
        raw_in = in_bytes.tobytes()
        if name == "test_punning_e8_row_to_e16_e32":
            for t in range(4):
                for row in range(16):
                    _zvt_write_slice(
                        tiles, t, 0, row,
                        raw_in[t * 256 + row * 16:t * 256 + (row + 1) * 16], 1
                    )
            for row in range(16):
                exp[row * 32:(row + 1) *
                    32] = _zvt_read_slice(tiles, 0, 0, row, 2)
            for col in range(16):
                exp[512 + col * 32:512 +
                    (col + 1) * 32] = _zvt_read_slice(tiles, 0, 1, col, 2)
            for row in range(16):
                exp[1024 + row * 64:1024 +
                    (row + 1) * 64] = _zvt_read_slice(tiles, 0, 0, row, 4)
        elif name == "test_punning_e8_col_to_e16_e32":
            for t in range(4):
                for col in range(16):
                    _zvt_write_slice(
                        tiles, t, 1, col,
                        raw_in[t * 256 + col * 16:t * 256 + (col + 1) * 16], 1
                    )
            for row in range(16):
                exp[row * 16:(row + 1) *
                    16] = _zvt_read_slice(tiles, 0, 0, row, 1)
            for row in range(16):
                exp[512 + row * 32:512 +
                    (row + 1) * 32] = _zvt_read_slice(tiles, 0, 0, row, 2)
            for row in range(16):
                exp[1024 + row * 64:1024 +
                    (row + 1) * 64] = _zvt_read_slice(tiles, 0, 0, row, 4)
        elif name == "test_punning_e16_to_e8_e32":
            for row in range(16):
                _zvt_write_slice(
                    tiles, 0, 0, row, raw_in[row * 32:(row + 1) * 32], 2
                )
            for col in range(16):
                _zvt_write_slice(
                    tiles, 2, 1, col,
                    raw_in[512 + col * 32:512 + (col + 1) * 32], 2
                )
            for t in range(2):
                for row in range(16):
                    exp[t * 256 + row * 16:t * 256 +
                        (row + 1) * 16] = _zvt_read_slice(tiles, t, 0, row, 1)
            for t in range(2, 4):
                for col in range(16):
                    off = 512 + (t - 2) * 256 + col * 16
                    exp[off:off + 16] = _zvt_read_slice(tiles, t, 1, col, 1)
            for row in range(16):
                exp[1024 + row * 64:1024 +
                    (row + 1) * 64] = _zvt_read_slice(tiles, 0, 0, row, 4)
        elif name == "test_vtzero_partial_e8_e16":
            for row in range(16):
                _zvt_write_slice(
                    tiles, 0, 0, row, raw_in[row * 16:(row + 1) * 16], 1
                )
            for row in range(11):
                for col in range(9):
                    off = _zvt_punning_byte_offset(0, row, col, 1)
                    tiles[off] = 0
            for row in range(16):
                exp[row * 16:(row + 1) *
                    16] = _zvt_read_slice(tiles, 0, 0, row, 1)

            for row in range(16):
                _zvt_write_slice(
                    tiles, 4, 0, row,
                    raw_in[256 + row * 32:256 + (row + 1) * 32], 2
                )
            for row in range(11):
                for col in range(9):
                    off = _zvt_punning_byte_offset(4, row, col, 2)
                    tiles[off:off + 2] = b"\x00\x00"
            for row in range(16):
                exp[512 + row * 32:512 +
                    (row + 1) * 32] = _zvt_read_slice(tiles, 4, 0, row, 2)
        elif name == "test_punning_partial_vl_vstart_e8_e16":
            for row in range(16):
                _zvt_write_slice(
                    tiles, 0, 0, row, raw_in[row * 16:(row + 1) * 16], 1
                )
            _zvt_write_slice(
                tiles, 0, 0, 9, raw_in[256:272], 1, vstart=3, tn=11
            )
            _zvt_write_slice(
                tiles, 0, 1, 5, raw_in[272:288], 1, vstart=3, tn=11
            )
            for row in range(16):
                exp[row * 16:(row + 1) *
                    16] = _zvt_read_slice(tiles, 0, 0, row, 1)

            for row in range(16):
                _zvt_write_slice(
                    tiles, 2, 0, row,
                    raw_in[512 + row * 32:512 + (row + 1) * 32], 2
                )
            _zvt_write_slice(
                tiles, 2, 0, 9, raw_in[288:320], 2, vstart=3, tn=11
            )
            _zvt_write_slice(
                tiles, 2, 1, 6, raw_in[320:352], 2, vstart=3, tn=11
            )
            for row in range(16):
                exp[512 + row * 32:512 +
                    (row + 1) * 32] = _zvt_read_slice(tiles, 2, 0, row, 2)
            for col in range(16):
                exp[1024 + col * 32:1024 +
                    (col + 1) * 32] = _zvt_read_slice(tiles, 2, 1, col, 2)
        return np.frombuffer(exp, dtype=np.uint8)

    for name in tqdm(subtests, desc="VME tile punning tests"):
        await fixture.write("in_buf", in_bytes)
        await fixture.write("out_buf", np.zeros(2048, dtype=np.uint8))
        await fixture.write_ptr("test_fn", name)
        await fixture.run_to_halt()

        assert not fixture.fault(), f"[{name}] Core faulted unexpectedly"
        trap_cnt = await fixture.read_word("trap_count")
        assert trap_cnt == 0, f"[{name}] Unexpected trap_count={trap_cnt}"

        actual = np.frombuffer(
            await fixture.read("out_buf", 2048), dtype=np.uint8
        )
        expected = build_expected(name)
        mismatches = np.where(actual != expected)[0]
        assert len(mismatches) == 0, (
            f"[{name}] Tile punning mismatch at byte {mismatches[0]} "
            f"(got 0x{actual[mismatches[0]]:02x}, expected 0x{expected[mismatches[0]]:02x}; "
            f"total {len(mismatches)} mismatched bytes)"
        )
    logging.info("✓ All Zvt tile punning & partial vtzero tests passed")


if __name__ == "__main__":
    coralflow_main()
