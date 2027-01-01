from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test
import cocotb
from cocotb.triggers import RisingEdge
import itertools
import logging
import numpy as np
import tqdm
from coralnpu_test_utils.core_mini_axi_interface import CoreMiniAxiInterface
from coralnpu_test_utils.rvv_type_util import construct_vtype, DTYPE_TO_SEW, SEWS, SEW_TO_LMULS_AND_VLMAXS, LMUL_TO_EMUL
from bazel_tools.tools.python.runfiles import runfiles

SEWS = [
    0b000,  # SEW8
    0b001,  # SEW16
    0b010,  # SEW32
]

# See 3.4.2. Vector Register Grouping of RVV Spec
LMULS = [
    0b100,  # Reserved
    0b101,  # LMUL1/8
    0b110,  # LMUL1/4
    0b111,  # LMUL1/2
    0b000,  # LMUL1
    0b001,  # LMUL2
    0b010,  # LMUL4
    0b011,  # LMUL8
]


def _illegal_vtype(sew, lmul):
    # SEW must be SEW8,16,32. Others are illegal
    if not ((sew == 0b000) or (sew == 0b001) or (sew == 0b010)):
        return True

    # Reserved or LMUL=1/8 always illegal
    if (lmul == 0b100) or (lmul == 0b101):
        return True

    # LMUL=1/4 is illegal for SEW16 and SEW32
    if (sew != 0b000) and (lmul == 0b110):
        return True

    # LMUL=1/2 is illegal for SEW32
    if (sew == 0b010) and (lmul == 0b111):
        return True

    return False


@coralflow_test
async def core_mini_rvv_load(fixture):
    """Testbench to test RVV load intrinsics.

    This test loads 16 bytes of data and read back from the input address.
    Todo: update the test with store unit.
    """
    # Test bench setup
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/rvv_load.elf")
    num_test_bytes = 16
    intial_pass = True
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    with open(elf_path, "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

    #Write your program inputs
    with open(elf_path, "rb") as f:
        input_1_addr = core_mini_axi.lookup_symbol(f, "input_1")
        output_1_addr = core_mini_axi.lookup_symbol(f, "output_1")

    for data_type in [np.int8, np.int16, np.int32]:

        num_bytes = np.dtype(data_type).itemsize
        min_value = np.iinfo(data_type).min
        max_value = np.iinfo(data_type).max
        num_values = int(num_test_bytes / num_bytes)
        input_1_data = np.random.randint(
            min_value, max_value, num_values, dtype=data_type
        )
        await core_mini_axi.write(input_1_addr, input_1_data)
        if intial_pass:
            intial_pass = False
            await core_mini_axi.execute_from(entry_point)

        await core_mini_axi.wait_for_wfi()
        routputs = (await core_mini_axi.read(input_1_addr,
                                             num_test_bytes)).view(data_type)
        print(f"loaded inputs are {routputs}", flush=True)
        print(
            f" number of values supposed to be printed {num_values}",
            flush=True
        )
        await core_mini_axi.raise_irq()
    await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_rvv_add(fixture):
    """Testbench to test RVV add intrinsics.

    This test loads 16 bytes of data from each input buffer and saved result into a register.

    Todo: update the test with store unit.
    """
    # Test bench setup
    core_mini_axi = fixture.core_mini_axi
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/rvv_add.elf")
    num_test_bytes = 16
    intial_pass = True

    if not elf_path:
        raise ValueError("elf_path must consist a valid path ")
    with open(elf_path, "rb") as f:
        entry_point = await core_mini_axi.load_elf(f)

    #Write your program inputs
    with open(elf_path, "rb") as f:
        input_1_addr = core_mini_axi.lookup_symbol(f, "input_1")
        input_2_addr = core_mini_axi.lookup_symbol(f, "input_2")
        output_1_addr = core_mini_axi.lookup_symbol(f, "output_1")

    # todo ,np.uint8, np.uint16, np.uint32
    for data_type in [np.int8, np.int16, np.int32]:

        num_bytes = np.dtype(data_type).itemsize
        min_value = np.iinfo(data_type).min
        max_value = np.iinfo(data_type).max
        num_values = int(num_test_bytes / num_bytes)
        input_1_data = np.random.randint(
            min_value, max_value, num_values, dtype=data_type
        )
        input_2_data = np.random.randint(
            min_value, max_value, num_values, dtype=data_type
        )

        await core_mini_axi.write(input_1_addr, input_1_data)
        if intial_pass:
            intial_pass = False
            await core_mini_axi.execute_from(entry_point)
        await core_mini_axi.wait_for_wfi()
        routputs = (await core_mini_axi.read(input_1_addr,
                                             num_test_bytes)).view(data_type)
        print(f"loaded inputs are {routputs}", flush=True)
        routputs2 = (await core_mini_axi.read(input_1_addr,
                                              num_test_bytes)).view(data_type)
        print(f"loaded inputs are {routputs2}", flush=True)
        print(
            f" number of values supposed to be printed {num_values}",
            flush=True
        )
        await core_mini_axi.raise_irq()
    await core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_vstart_store(fixture):
    """Testbench to test vstart store.
    """
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/vstart_store.elf")
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["input_data", "output_data"]
    )

    input_data = np.random.randint(
        np.iinfo(np.uint8).min, np.iinfo(np.uint8).max, 16, dtype=np.uint8
    )
    await fixture.write("input_data", input_data)
    await fixture.write("output_data", np.zeros(16, dtype=np.uint8))

    await fixture.run_to_wfi()

    output_data = (await fixture.read("output_data", 16)).view(np.uint8)

    # vstart is 4, so first 4 elements are skipped.
    # 12 elements are stored.
    assert np.array_equal(output_data[0:4], np.zeros(4, dtype=np.uint8))
    assert np.array_equal(output_data[4:], input_data[4:])

    if hasattr(fixture, "core_mini_axi"):
        await fixture.core_mini_axi.raise_irq()
        await fixture.core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_vcsr_test(fixture):
    """Testbench to test vcsr is set correctly."""
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/vcsr_test.elf")
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["vma", "vta", "sew", "lmul", "vl", "vtype"]
    )

    combined_loops = itertools.product(range(2), range(2), SEWS, LMULS)
    total_loops = 2 * 2 * len(SEWS) * len(LMULS)
    with tqdm.tqdm(combined_loops, total=total_loops) as t:
        for ma, ta, sew, lmul in t:
            t.set_postfix({
                'ma': ma,
                'ta': ta,
                'sew': bin(sew),
                'lmul': bin(lmul)
            })
            await fixture.write_word("vma", ma)
            await fixture.write_word("vta", ta)
            await fixture.write_word("sew", sew)
            await fixture.write_word("lmul", lmul)
            # TODO(derekjchow): Pick random VL
            await fixture.write_word("vl", 1)

            await fixture.run_to_halt()

            vtype_result = await fixture.read_word("vtype")

            # Check if vtype is legal
            expected_illegal = _illegal_vtype(sew, lmul)
            result_illegal = (vtype_result & (1 << 31)) >> 31
            assert (expected_illegal == result_illegal)

            ma_result = (vtype_result & (1 << 7)) >> 7
            ta_result = (vtype_result & (1 << 6)) >> 6
            sew_result = (vtype_result & (0b111 << 3)) >> 3
            lmul_result = (vtype_result & 0b111)

            if expected_illegal:
                assert (ma_result == 0)
                assert (ta_result == 0)
                assert (sew_result == 0)
                assert (lmul_result == 0)
            else:
                assert (ma == ma_result)
                assert (ta == ta_result)
                assert (sew == sew_result)
                assert (lmul == lmul_result)


async def test_vstart_not_zero_failure(fixture, binary):
    r = runfiles.Create()

    elf_path = r.Rlocation(binary)
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["vma", "vta", "sew", "lmul", "vl", "vstart", "faulted", "mcause"],
    )

    for ma in range(2):
        for ta in range(2):
            for sew in SEWS:
                for lmul in LMULS:
                    vl = 4  # TODO(derekjchow): Pick random VL
                    vstart = 1  # Non-zero to trigger failure

                    await fixture.write_word("vma", ma)
                    await fixture.write_word("vta", ta)
                    await fixture.write_word("sew", sew)
                    await fixture.write_word("lmul", lmul)
                    await fixture.write_word("vl", vl)
                    await fixture.write_word("vstart", vstart)

                    await fixture.run_to_halt()

                    faulted_result = await fixture.read_word("faulted")
                    assert (faulted_result == 1)
                    mcause_result = await fixture.read_word("mcause")
                    assert (mcause_result == 0x2)


@coralflow_test
async def core_mini_viota_test(fixture):
    """Testbench to test vstart!=0 viota."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/viota_test.elf"
    )


@coralflow_test
async def core_mini_vfirst_test(fixture):
    """Testbench to test vstart!=0 vfirst."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vfirst_test.elf"
    )


@coralflow_test
async def core_mini_vcpop_exception_test(fixture):
    """Testbench to test vstart!=0 vcpop."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vcpop_exception_test.elf"
    )


@coralflow_test
async def core_mini_vcpop_test(fixture):
    """Test vcpop usage accessible from intrinsics."""
    # mask is not accessible from here.
    r = runfiles.Create()
    cases = [
        {
            'impl': 'vcpop_m_b1',
            'vl': 128
        },
        {
            'impl': 'vcpop_m_b1',
            'vl': 121
        },
        {
            'impl': 'vcpop_m_b1',
            'vl': 120
        },
        {
            'impl': 'vcpop_m_b2',
            'vl': 64
        },
        {
            'impl': 'vcpop_m_b2',
            'vl': 57
        },
        {
            'impl': 'vcpop_m_b2',
            'vl': 56
        },
        {
            'impl': 'vcpop_m_b4',
            'vl': 32
        },
        {
            'impl': 'vcpop_m_b4',
            'vl': 25
        },
        {
            'impl': 'vcpop_m_b4',
            'vl': 24
        },
        {
            'impl': 'vcpop_m_b8',
            'vl': 16
        },
        {
            'impl': 'vcpop_m_b8',
            'vl': 9
        },
        {
            'impl': 'vcpop_m_b8',
            'vl': 8
        },
        {
            'impl': 'vcpop_m_b16',
            'vl': 8
        },
        {
            'impl': 'vcpop_m_b16',
            'vl': 1
        },
        {
            'impl': 'vcpop_m_b32',
            'vl': 4
        },
        {
            'impl': 'vcpop_m_b32',
            'vl': 1
        },
    ]
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vcpop_test.elf'),
        ['vl', 'in_buf', 'result', 'impl'] + [c['impl'] for c in cases],
    )
    rng = np.random.default_rng()
    for c in cases:
        impl = c['impl']
        vl = c['vl']
        in_bytes = (vl + 7) // 8
        last_byte_mask = (1 << (vl % 8) - 1) if vl % 8 else 0xFF

        input_data = rng.integers(
            low=0, high=256, size=in_bytes, dtype=np.uint8
        )
        input_data_trimmed = input_data
        input_data_trimmed[-1] = input_data_trimmed[-1] & last_byte_mask
        expected_output = np.sum(np.bitwise_count(input_data), dtype=np.uint32)

        await fixture.write_ptr('impl', impl)
        await fixture.write_word('vl', vl)
        await fixture.write('in_buf', input_data)
        await fixture.write_word('result', 0)

        await fixture.run_to_halt()

        actual_output = await fixture.read_word('result')

        debug_msg = str({
            'impl': impl,
            'input': input_data,
            'expected': expected_output,
            'actual': actual_output,
        })
        assert (actual_output == expected_output), debug_msg


@coralflow_test
async def core_mini_vcompress_test(fixture):
    """Testbench to test vstart!=0 vcompress."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vcompress_test.elf"
    )


@coralflow_test
async def core_mini_vmsbf_test(fixture):
    """Testbench to test vstart!=0 vmsbf."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vmsbf_test.elf"
    )


@coralflow_test
async def core_mini_vmsof_test(fixture):
    """Testbench to test vstart!=0 vmsof."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vmsof_test.elf"
    )


@coralflow_test
async def core_mini_vmsif_test(fixture):
    """Testbench to test vstart!=0 vmsbf."""
    await test_vstart_not_zero_failure(
        fixture, "coralnpu_hw/tests/cocotb/rvv/vmsif_test.elf"
    )


@coralflow_test
async def core_mini_vill_test(fixture):
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/vill_test.elf")
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(elf_path, ["faulted", "mcause"])

    await fixture.run_to_halt()

    faulted_result = await fixture.read_word("faulted")
    assert (faulted_result == 1)
    mcause_result = await fixture.read_word("mcause")
    assert (mcause_result == 0x2)


@coralflow_test
async def core_mini_vill_whole_reg_test(fixture):
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/rvv/vill_whole_reg_test.elf"),
        ["src_data", "faulted", "test_passed"],
    )

    src_data = np.arange(1, 129, dtype=np.uint8)
    await fixture.write("src_data", src_data)

    await fixture.run_to_halt(timeout_cycles=20000)

    faulted = await fixture.read_word("faulted")
    assert faulted == 0, f"Unexpected fault occurred (faulted={faulted})"
    test_passed = await fixture.read_word("test_passed")
    assert test_passed == 1, f"Test did not pass (test_passed={test_passed})"


@coralflow_test
async def core_mini_vl_test(fixture):
    """Testbench to test vsetvl instruciton saturate vl correctly."""
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/vcsr_test.elf")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["sew", "lmul", "vl", "vtype", "result_vl"]
    )

    cases = [
        (0b000, 0b110, 4),  # SEW8, mf4, vlmax=4
        (0b000, 0b111, 8),  # SEW8, mf2, vlmax=8
        (0b000, 0b000, 16),  # SEW8, m1, vlmax=16
        (0b000, 0b001, 32),  # SEW8, m2, vlmax=32
        (0b000, 0b010, 64),  # SEW8, m4, vlmax=64
        (0b000, 0b011, 128),  # SEW8, m8, vlmax=128
        (0b001, 0b111, 4),  # SEW16, mf2, vlmax=4
        (0b001, 0b000, 8),  # SEW16, m1, vlmax=8
        (0b001, 0b001, 16),  # SEW16, m2, vlmax=16
        (0b001, 0b010, 32),  # SEW16, m4, vlmax=32
        (0b001, 0b011, 64),  # SEW16, m8, vlmax=64
        (0b010, 0b000, 4),  # SEW32, m1, vlmax=4
        (0b010, 0b001, 8),  # SEW32, m2, vlmax=8
        (0b010, 0b010, 16),  # SEW32, m4, vlmax=16
        (0b010, 0b011, 32),  # SEW32, m8, vlmax=32
    ]
    for sew, lmul, vlmax in tqdm.tqdm(cases):
        await fixture.write_word("sew", sew)
        await fixture.write_word("lmul", lmul)

        # Test saturation above vlmax
        vl_to_set = vlmax + 1
        await fixture.write_word("vl", vl_to_set)
        await fixture.run_to_halt()
        vl_result = await fixture.read_word("result_vl")
        assert (vl_result == vlmax)

        # Test vlmax
        await fixture.write_word("vl", vlmax)
        await fixture.run_to_halt()
        vl_result = await fixture.read_word("result_vl")
        assert (vl_result == vlmax)

        # Test below vlmax
        await fixture.write_word("vl", vlmax - 1)
        await fixture.run_to_halt()
        vl_result = await fixture.read_word("result_vl")
        assert (vl_result == (vlmax - 1))


@coralflow_test
async def vsetvl_test(fixture):
    cases = [{
        'impl': 'vsetvl_max',
        'vtype': construct_vtype(1, 1, sew, lmul),
        'vlmax': vlmax,
    } for sew, t in SEW_TO_LMULS_AND_VLMAXS.items() for lmul, vlmax in t] + [
        {
            'impl': 'vsetvl_keep',
            'vtype': construct_vtype(1, 1, sew, lmul),
            'avl': vlmax - 1,
            'vlmax': vlmax,
        } for sew, t in SEW_TO_LMULS_AND_VLMAXS.items() for lmul, vlmax in t
    ] + [
        # TODO(davidgao): lookup vlmax and generate impl names
        {
            'impl': 'vsetvli_max_e8mf4',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b110),
            'vlmax': 4,
        },
        {
            'impl': 'vsetvli_max_e8mf2',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b111),
            'vlmax': 8,
        },
        {
            'impl': 'vsetvli_max_e8m1',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b000),
            'vlmax': 16,
        },
        {
            'impl': 'vsetvli_max_e8m2',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b001),
            'vlmax': 32,
        },
        {
            'impl': 'vsetvli_max_e8m4',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b010),
            'vlmax': 64,
        },
        {
            'impl': 'vsetvli_max_e8m8',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b011),
            'vlmax': 128,
        },
        {
            'impl': 'vsetvli_max_e16mf2',
            'vtype': construct_vtype(1, 1, sew=0b001, lmul=0b111),
            'vlmax': 4,
        },
        {
            'impl': 'vsetvli_max_e16m1',
            'vtype': construct_vtype(1, 1, sew=0b001, lmul=0b000),
            'vlmax': 8,
        },
        {
            'impl': 'vsetvli_max_e16m2',
            'vtype': construct_vtype(1, 1, sew=0b001, lmul=0b001),
            'vlmax': 16,
        },
        {
            'impl': 'vsetvli_max_e16m4',
            'vtype': construct_vtype(1, 1, sew=0b001, lmul=0b010),
            'vlmax': 32,
        },
        {
            'impl': 'vsetvli_max_e16m8',
            'vtype': construct_vtype(1, 1, sew=0b001, lmul=0b011),
            'vlmax': 64,
        },
        {
            'impl': 'vsetvli_max_e32m1',
            'vtype': construct_vtype(1, 1, sew=0b010, lmul=0b000),
            'vlmax': 4,
        },
        {
            'impl': 'vsetvli_max_e32m2',
            'vtype': construct_vtype(1, 1, sew=0b010, lmul=0b001),
            'vlmax': 8,
        },
        {
            'impl': 'vsetvli_max_e32m4',
            'vtype': construct_vtype(1, 1, sew=0b010, lmul=0b010),
            'vlmax': 16,
        },
        {
            'impl': 'vsetvli_max_e32m8',
            'vtype': construct_vtype(1, 1, sew=0b010, lmul=0b011),
            'vlmax': 32,
        },
        # TODO(davidgao): do we wan to test all vtype pairs for this one?
        {
            'impl': 'vsetvli_keep',
            'vtype': construct_vtype(1, 1, sew=0b000, lmul=0b000),
            'avl': 15,
            'vlmax': 16,
        },
    ]

    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vsetvl_test.elf'),
        ['impl', 'vtype', 'avl', 'vl_out1', 'vl_out2', 'vtype_out'] +
        list({c['impl']
              for c in cases}),
    )

    with tqdm.tqdm(cases) as t:
        for c in t:
            impl = c['impl']
            vtype = c['vtype']
            vlmax = c['vlmax']

            t.set_postfix({
                'impl': impl,
                'vtype': vtype,
            })

            await fixture.write_ptr('impl', impl)
            await fixture.write_word('vtype', vtype)
            if 'avl' in c:
                avl = c['avl']
                expected_vl = min(avl, vlmax)
                await fixture.write_word('avl', avl)
            else:
                expected_vl = vlmax

            await fixture.run_to_halt()

            actual_vl1 = await fixture.read_word('vl_out1')
            actual_vl2 = await fixture.read_word('vl_out2')
            actual_vtype = await fixture.read_word('vtype_out')

            assert (actual_vl1 == expected_vl)
            assert (actual_vl2 == expected_vl)
            assert (actual_vtype == vtype)


async def vslide_test(fixture, cases, expfunc):
    """Test slide[1]{up,down} usage accessible from intrinsics."""
    # mask is not accessible from here.
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vslide.elf'),
        [
            'impl',
            'vl',
            'offset',
            'buf_dest8',
            'buf_dest16',
            'buf_dest32',
            'buf_src8',
            'buf_src16',
            'buf_src32',
            'scalar8',
            'scalar16',
            'scalar32',
        ] + [c['impl'] for c in cases],
    )
    rng = np.random.default_rng()
    for c in tqdm.tqdm(cases):
        impl = c['impl']
        vl = c['vl']
        offset = c['offset']
        dtype = c['dtype']
        vlmax = c.get('vlmax', vl)

        src_data = rng.integers(
            low=np.iinfo(dtype).min,
            high=np.iinfo(dtype).max + 1,
            size=vlmax,
            dtype=dtype
        )
        dest_data = rng.integers(
            low=np.iinfo(dtype).min,
            high=np.iinfo(dtype).max + 1,
            size=vlmax,
            dtype=dtype
        )
        scalar = rng.integers(
            low=np.iinfo(dtype).min,
            high=np.iinfo(dtype).max + 1,
            size=1,
            dtype=dtype
        )
        expected_output = expfunc(
            dest_data, src_data, scalar, vl, offset, vlmax
        )

        if dtype == np.int8:
            dest_buf = 'buf_dest8'
            src_buf = 'buf_src8'
            scalar_sym = 'scalar8'
        elif dtype == np.int16:
            dest_buf = 'buf_dest16'
            src_buf = 'buf_src16'
            scalar_sym = 'scalar16'
        elif dtype == np.int32:
            dest_buf = 'buf_dest32'
            src_buf = 'buf_src32'
            scalar_sym = 'scalar32'

        await fixture.write_ptr('impl', impl)
        await fixture.write_word('vl', vl)
        await fixture.write_word('offset', offset)
        await fixture.write(dest_buf, dest_data)
        await fixture.write(src_buf, src_data)
        await fixture.write(scalar_sym, scalar)

        await fixture.run_to_halt()

        actual_output = (
            await fixture.read(dest_buf,
                               vl * np.dtype(dtype).itemsize)
        ).view(dtype)

        debug_msg = str({
            'impl': impl,
            'vl': vl,
            'vlmax': vlmax,
            'offset': offset,
            'src': src_data,
            'dest': dest_data,
            'expected': expected_output,
            'actual': actual_output,
        })
        assert (actual_output == expected_output).all(), debug_msg


@coralflow_test
async def vslideup_test(fixture):
    """Test slideup usage accessible from intrinsics."""

    def expfunc(dest, src, scalar, vl, offset, vlmax):
        return np.concat((dest[0:min(vl, offset)], src[0:max(vl - offset, 0)]))

    cases = [{
        'impl': 'vslideup_i8mf4',
        'dtype': np.int8,
        'vlmax': 4,
        'vl': vl,
        'offset': offset
    } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4]] + [{
        'impl': 'vslideup_i8mf2',
        'dtype': np.int8,
        'vlmax': 8,
        'vl': vl,
        'offset': offset
    } for vl in [8, 7, 4, 2, 1] for offset in [0, 2, 6, 8]] + [{
        'impl': 'vslideup_i8m1',
        'dtype': np.int8,
        'vlmax': 16,
        'vl': vl,
        'offset': offset
    } for vl in [16, 15, 8, 4, 2, 1] for offset in [0, 3, 8, 14, 16]] + [
        {
            'impl': 'vslideup_i8m2',
            'dtype': np.int8,
            'vlmax': 32,
            'vl': vl,
            'offset': offset
        } for vl in [32, 31, 16, 8, 4] for offset in [0, 4, 16, 30, 32]
    ] + [{
        'impl': 'vslideup_i8m4',
        'dtype': np.int8,
        'vlmax': 64,
        'vl': vl,
        'offset': offset
    } for vl in [64, 63, 32, 16, 4] for offset in [0, 5, 32, 62, 64]] + [
        {
            'impl': 'vslideup_i8m8',
            'dtype': np.int8,
            'vlmax': 128,
            'vl': vl,
            'offset': offset
        } for vl in [128, 127, 64, 32, 8] for offset in [0, 6, 64, 126, 128]
    ] + [{
        'impl': 'vslideup_i16mf2',
        'dtype': np.int16,
        'vlmax': 4,
        'vl': vl,
        'offset': offset
    } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4]] + [{
        'impl': 'vslideup_i16m1',
        'dtype': np.int16,
        'vlmax': 8,
        'vl': vl,
        'offset': offset
    } for vl in [8, 7, 4, 2, 1] for offset in [0, 2, 4, 6, 8]] + [
        {
            'impl': 'vslideup_i16m2',
            'dtype': np.int16,
            'vlmax': 16,
            'vl': vl,
            'offset': offset
        } for vl in [16, 15, 8, 4, 2] for offset in [0, 3, 8, 14, 16]
    ] + [{
        'impl': 'vslideup_i16m4',
        'dtype': np.int16,
        'vlmax': 32,
        'vl': vl,
        'offset': offset
    } for vl in [32, 31, 16, 8, 4] for offset in [0, 4, 16, 30, 32]] + [
        {
            'impl': 'vslideup_i16m8',
            'dtype': np.int16,
            'vlmax': 64,
            'vl': vl,
            'offset': offset
        } for vl in [64, 63, 32, 16, 8] for offset in [0, 5, 32, 62, 64]
    ] + [{
        'impl': 'vslideup_i32m1',
        'dtype': np.int32,
        'vlmax': 4,
        'vl': vl,
        'offset': offset
    } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4]] + [{
        'impl': 'vslideup_i32m2',
        'dtype': np.int32,
        'vlmax': 8,
        'vl': vl,
        'offset': offset
    } for vl in [8, 7, 4, 2, 1] for offset in [0, 2, 4, 6, 8]] + [
        {
            'impl': 'vslideup_i32m4',
            'dtype': np.int32,
            'vlmax': 16,
            'vl': vl,
            'offset': offset
        } for vl in [16, 15, 8, 4, 2] for offset in [0, 3, 8, 14, 16]
    ] + [{
        'impl': 'vslideup_i32m8',
        'dtype': np.int32,
        'vlmax': 32,
        'vl': vl,
        'offset': offset
    } for vl in [32, 31, 16, 8, 4] for offset in [0, 4, 16, 30, 32]]
    await vslide_test(fixture, cases, expfunc)


@coralflow_test
async def vslidedown_test(fixture):
    """Test slidedown usage accessible from intrinsics."""

    def expfunc(dest, src, scalar, vl, offset, vlmax):
        res = np.zeros(vl, dtype=src.dtype)
        for i in range(vl):
            if i + offset < vlmax:
                res[i] = src[i + offset]
            else:
                res[i] = 0
        return res

    cases = [{
        'impl': 'vslidedown_i8mf4',
        'dtype': np.int8,
        'vlmax': 4,
        'vl': vl,
        'offset': offset
    } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4, 5]] + [{
        'impl': 'vslidedown_i8mf2',
        'dtype': np.int8,
        'vlmax': 8,
        'vl': vl,
        'offset': offset
    } for vl in [8, 7, 4, 2, 1] for offset in [0, 2, 6, 8, 9]] + [
        {
            'impl': 'vslidedown_i8m1',
            'dtype': np.int8,
            'vlmax': 16,
            'vl': vl,
            'offset': offset
        } for vl in [16, 15, 8, 4, 2, 1] for offset in [0, 2, 7, 14, 16, 17]
    ] + [{
        'impl': 'vslidedown_i8m2',
        'dtype': np.int8,
        'vlmax': 32,
        'vl': vl,
        'offset': offset
    } for vl in [32, 31, 16, 8, 4] for offset in [0, 4, 16, 30, 32, 33]] + [
        {
            'impl': 'vslidedown_i8m4',
            'dtype': np.int8,
            'vlmax': 64,
            'vl': vl,
            'offset': offset
        } for vl in [64, 63, 32, 16, 4] for offset in [0, 5, 32, 62, 64, 65]
    ] + [{
        'impl': 'vslidedown_i8m8',
        'dtype': np.int8,
        'vlmax': 128,
        'vl': vl,
        'offset': offset
    }
         for vl in [128, 127, 64, 32, 8]
         for offset in [0, 6, 64, 126, 128, 129]] + [{
             'impl': 'vslidedown_i16mf2',
             'dtype': np.int16,
             'vlmax': 4,
             'vl': vl,
             'offset': offset
         } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4, 5]] + [
             {
                 'impl': 'vslidedown_i16m1',
                 'dtype': np.int16,
                 'vlmax': 8,
                 'vl': vl,
                 'offset': offset
             } for vl in [8, 7, 4, 3, 2, 1] for offset in [0, 2, 4, 6, 8, 9]
         ] + [{
             'impl': 'vslidedown_i16m2',
             'dtype': np.int16,
             'vlmax': 16,
             'vl': vl,
             'offset': offset
         } for vl in [16, 15, 8, 4, 2] for offset in [0, 3, 8, 14, 16, 17]] + [
             {
                 'impl': 'vslidedown_i16m4',
                 'dtype': np.int16,
                 'vlmax': 32,
                 'vl': vl,
                 'offset': offset
             }
             for vl in [32, 31, 16, 8, 4]
             for offset in [0, 4, 16, 30, 32, 33]
         ] + [{
             'impl': 'vslidedown_i16m8',
             'dtype': np.int16,
             'vlmax': 64,
             'vl': vl,
             'offset': offset
         }
              for vl in [64, 63, 32, 16, 8]
              for offset in [0, 5, 32, 62, 64, 65]] + [{
                  'impl': 'vslidedown_i32m1',
                  'dtype': np.int32,
                  'vlmax': 4,
                  'vl': vl,
                  'offset': offset
              } for vl in [4, 3, 2, 1] for offset in [0, 1, 2, 4, 5]] + [
                  {
                      'impl': 'vslidedown_i32m2',
                      'dtype': np.int32,
                      'vlmax': 8,
                      'vl': vl,
                      'offset': offset
                  } for vl in [8, 7, 4, 2, 1] for offset in [0, 2, 4, 6, 8, 9]
              ] + [{
                  'impl': 'vslidedown_i32m4',
                  'dtype': np.int32,
                  'vlmax': 16,
                  'vl': vl,
                  'offset': offset
              }
                   for vl in [16, 15, 8, 4, 2]
                   for offset in [0, 3, 8, 14, 16, 17]] + [
                       {
                           'impl': 'vslidedown_i32m8',
                           'dtype': np.int32,
                           'vlmax': 32,
                           'vl': vl,
                           'offset': offset
                       }
                       for vl in [32, 31, 16, 8, 4]
                       for offset in [0, 4, 16, 30, 32, 33]
                   ]
    await vslide_test(fixture, cases, expfunc)


@coralflow_test
async def vslide1up_test(fixture):
    """Test slide1up usage accessible from intrinsics."""

    def expfunc(dest, src, scalar, vl, offset, vlmax):
        if vl == 0:
            return np.array([], dtype=src.dtype)
        return np.concat((scalar, src[0:max(vl - 1, 0)]))

    cases = [{
        'impl': 'vslide1up_i8mf4',
        'dtype': np.int8,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1up_i8mf2',
        'dtype': np.int8,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1up_i8m1',
        'dtype': np.int8,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2, 1]] + [{
        'impl': 'vslide1up_i8m2',
        'dtype': np.int8,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]] + [{
        'impl': 'vslide1up_i8m4',
        'dtype': np.int8,
        'vlmax': 64,
        'vl': vl,
        'offset': 0
    } for vl in [64, 63, 32, 16, 4]] + [{
        'impl': 'vslide1up_i8m8',
        'dtype': np.int8,
        'vlmax': 128,
        'vl': vl,
        'offset': 0
    } for vl in [128, 127, 64, 32, 8]] + [{
        'impl': 'vslide1up_i16mf2',
        'dtype': np.int16,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1up_i16m1',
        'dtype': np.int16,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1up_i16m2',
        'dtype': np.int16,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2]] + [{
        'impl': 'vslide1up_i16m4',
        'dtype': np.int16,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]] + [{
        'impl': 'vslide1up_i16m8',
        'dtype': np.int16,
        'vlmax': 64,
        'vl': vl,
        'offset': 0
    } for vl in [64, 63, 32, 16, 8]] + [{
        'impl': 'vslide1up_i32m1',
        'dtype': np.int32,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1up_i32m2',
        'dtype': np.int32,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1up_i32m4',
        'dtype': np.int32,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2]] + [{
        'impl': 'vslide1up_i32m8',
        'dtype': np.int32,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]]
    await vslide_test(fixture, cases, expfunc)


@coralflow_test
async def vslide1down_test(fixture):
    """Test slide1down usage accessible from intrinsics."""

    def expfunc(dest, src, scalar, vl, offset, vlmax):
        res = np.zeros(vl, dtype=src.dtype)
        for i in range(vl):
            if i == vl - 1:
                res[i] = scalar[0]
            elif i + 1 < vlmax:
                res[i] = src[i + 1]
            else:
                res[i] = 0
        return res

    cases = [{
        'impl': 'vslide1down_i8mf4',
        'dtype': np.int8,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1down_i8mf2',
        'dtype': np.int8,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1down_i8m1',
        'dtype': np.int8,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2, 1]] + [{
        'impl': 'vslide1down_i8m2',
        'dtype': np.int8,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]] + [{
        'impl': 'vslide1down_i8m4',
        'dtype': np.int8,
        'vlmax': 64,
        'vl': vl,
        'offset': 0
    } for vl in [64, 63, 32, 16, 4]] + [{
        'impl': 'vslide1down_i8m8',
        'dtype': np.int8,
        'vlmax': 128,
        'vl': vl,
        'offset': 0
    } for vl in [128, 127, 64, 32, 8]] + [{
        'impl': 'vslide1down_i16mf2',
        'dtype': np.int16,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1down_i16m1',
        'dtype': np.int16,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1down_i16m2',
        'dtype': np.int16,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2]] + [{
        'impl': 'vslide1down_i16m4',
        'dtype': np.int16,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]] + [{
        'impl': 'vslide1down_i16m8',
        'dtype': np.int16,
        'vlmax': 64,
        'vl': vl,
        'offset': 0
    } for vl in [64, 63, 32, 16, 8]] + [{
        'impl': 'vslide1down_i32m1',
        'dtype': np.int32,
        'vlmax': 4,
        'vl': vl,
        'offset': 0
    } for vl in [4, 3, 2, 1]] + [{
        'impl': 'vslide1down_i32m2',
        'dtype': np.int32,
        'vlmax': 8,
        'vl': vl,
        'offset': 0
    } for vl in [8, 7, 4, 2, 1]] + [{
        'impl': 'vslide1down_i32m4',
        'dtype': np.int32,
        'vlmax': 16,
        'vl': vl,
        'offset': 0
    } for vl in [16, 15, 8, 4, 2]] + [{
        'impl': 'vslide1down_i32m8',
        'dtype': np.int32,
        'vlmax': 32,
        'vl': vl,
        'offset': 0
    } for vl in [32, 31, 16, 8, 4]]
    await vslide_test(fixture, cases, expfunc)


@coralflow_test
async def vslide_boundary_test(fixture):
    """Test vslide boundary, dynamic LMUL reduction, and masked operations."""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vslide_boundary_test.elf'),
        [
            'op_type',
            'use_mask',
            'vma',
            'vta',
            'sew',
            'lmul',
            'vl',
            'offset',
            'scalar',
            'mask_data',
            'vs2_data',
            'vd_orig_data',
            'result_data',
        ],
    )
    rng = np.random.default_rng(42)

    # --------------------------------------------------------------------------
    # Explicit Reproduction Case for Bug (e16, m1, avl=4, offset=2, mask=4'b0101)
    # --------------------------------------------------------------------------
    repro_sew = 1  # e16
    repro_lmul = 0  # m1
    repro_vl = 4  # AVL=4, VLMAX=8
    repro_offset = 2
    repro_vma = 0  # mu (mask undisturbed)
    repro_vta = 1  # ta
    repro_use_mask = 1
    repro_mask = np.zeros(16, dtype=np.uint8)
    repro_mask[
        0] = 0x05  # 4'b0101 -> elements 0 and 2 enabled, 1 and 3 masked out

    repro_vs2 = np.zeros(64, dtype=np.int16)
    repro_vd_orig = np.zeros(64, dtype=np.int16)
    for k in range(64):
        repro_vs2[k] = np.int16((0x1000 + k) & 0xFFFF)
        repro_vd_orig[k] = np.int16((0x2000 + k) & 0xFFFF)
    repro_vs2[2] = np.int16(-2)  # 0xFFFE
    repro_vs2[4] = np.int16(0x4BC1)  # 0x4BC1

    await fixture.write_word('op_type', 1)  # vslidedown.vi 2
    await fixture.write_word('use_mask', repro_use_mask)
    await fixture.write_word('vma', repro_vma)
    await fixture.write_word('vta', repro_vta)
    await fixture.write_word('sew', repro_sew)
    await fixture.write_word('lmul', repro_lmul)
    await fixture.write_word('vl', repro_vl)
    await fixture.write_word('offset', repro_offset)
    await fixture.write_word('scalar', 0)
    await fixture.write('mask_data', repro_mask)
    await fixture.write('vs2_data', repro_vs2)
    await fixture.write('vd_orig_data', repro_vd_orig)

    await fixture.run_to_halt()

    repro_actual = (await fixture.read('result_data',
                                       128)).view(np.int16)[:repro_vl]
    assert repro_actual[0] == np.int16(
        -2
    ), f"Repro failed at vd[0]: {hex(int(repro_actual[0]))}"
    assert repro_actual[1] == np.int16(
        0x2001
    ), f"Repro failed at vd[1]: {hex(int(repro_actual[1]))}"
    assert repro_actual[2] == np.int16(
        0x4BC1
    ), f"Repro failed at vd[2]: {hex(int(repro_actual[2]))}"
    assert repro_actual[3] == np.int16(
        0x2003
    ), f"Repro failed at vd[3]: {hex(int(repro_actual[3]))}"

    # --------------------------------------------------------------------------
    # Parameterized Sweep over SEW, LMUL, VL, Offset, and Masking Policies
    # --------------------------------------------------------------------------
    configs = [
        # (sew_val, lmul_val, lmul_factor, dtype)
        (0, 7, 0.5, np.int8),  # e8, mf2 -> VLMAX = 8
        (0, 0, 1.0, np.int8),  # e8, m1  -> VLMAX = 16
        (0, 2, 4.0, np.int8),  # e8, m4  -> VLMAX = 64
        (1, 7, 0.5, np.int16),  # e16, mf2 -> VLMAX = 4
        (1, 0, 1.0,
         np.int16),  # e16, m1  -> VLMAX = 8 (Exact bug configuration)
        (1, 1, 2.0, np.int16),  # e16, m2  -> VLMAX = 16
        (1, 3, 8.0, np.int16),  # e16, m8  -> VLMAX = 64
        (2, 0, 1.0, np.int32),  # e32, m1  -> VLMAX = 4
        (2, 2, 4.0, np.int32),  # e32, m4  -> VLMAX = 16
    ]

    mask_modes = [
        (0, 0),  # unmasked
        (1, 0),  # masked (mu - undisturbed)
        (1, 1),  # masked (ma - agnostic)
    ]

    for sew_val, lmul_val, lmul_factor, dtype in tqdm.tqdm(configs):
        itemsize = np.dtype(dtype).itemsize
        vlmax = int(lmul_factor * 128 / (itemsize * 8))

        vl_list = sorted(list(set([1, max(1, vlmax // 2), vlmax])))
        offset_list = sorted(
            list(set([0, 2, max(1, vlmax // 2), vlmax, vlmax + 1]))
        )

        for vl in vl_list:
            for offset in offset_list:
                for use_mask, vma in mask_modes:
                    num_elements = 128 // itemsize
                    vs2_data = rng.integers(
                        low=np.iinfo(dtype).min,
                        high=np.iinfo(dtype).max + 1,
                        size=num_elements,
                        dtype=dtype
                    )
                    vd_orig_data = rng.integers(
                        low=np.iinfo(dtype).min,
                        high=np.iinfo(dtype).max + 1,
                        size=num_elements,
                        dtype=dtype
                    )
                    scalar_val = int(
                        rng.integers(
                            low=np.iinfo(dtype).min,
                            high=np.iinfo(dtype).max + 1,
                            size=1,
                            dtype=dtype
                        )[0]
                    )

                    mask_bytes = np.array(
                        [0x55] * 16, dtype=np.uint8
                    ) if use_mask else np.array([0xFF] * 16, dtype=np.uint8)

                    ops_to_test = [0]
                    if offset == 2:
                        ops_to_test.append(1)
                    if offset <= vl:
                        ops_to_test.append(2)
                    if offset == 0:
                        ops_to_test.append(3)
                        ops_to_test.append(4)

                    for op in ops_to_test:
                        expected_vl = np.zeros(vl, dtype=dtype)
                        for i in range(vl):
                            mask_bit = 1 if not use_mask else (
                                (mask_bytes[i // 8] >> (i % 8)) & 1
                            )
                            if mask_bit == 0 and vma == 0:  # mu
                                expected_vl[i] = vd_orig_data[i]
                            elif mask_bit == 0 and vma == 1:  # ma
                                expected_vl[i] = vd_orig_data[i]
                            else:
                                if op in (0, 1):  # vslidedown
                                    eff_offset = 2 if op == 1 else offset
                                    if i + eff_offset < vlmax:
                                        expected_vl[i] = vs2_data[i +
                                                                  eff_offset]
                                    else:
                                        expected_vl[i] = 0
                                elif op == 2:  # vslideup
                                    if i < offset:
                                        expected_vl[i] = vd_orig_data[i]
                                    else:
                                        expected_vl[i] = vs2_data[i - offset]
                                elif op == 3:  # vslide1down
                                    if i == vl - 1:
                                        expected_vl[i] = scalar_val
                                    elif i + 1 < vlmax:
                                        expected_vl[i] = vs2_data[i + 1]
                                    else:
                                        expected_vl[i] = 0
                                elif op == 4:  # vslide1up
                                    if i == 0:
                                        expected_vl[i] = scalar_val
                                    else:
                                        expected_vl[i] = vs2_data[i - 1]

                        await fixture.write_word('op_type', op)
                        await fixture.write_word('use_mask', use_mask)
                        await fixture.write_word('vma', vma)
                        await fixture.write_word('vta', 1)
                        await fixture.write_word('sew', sew_val)
                        await fixture.write_word('lmul', lmul_val)
                        await fixture.write_word('vl', vl)
                        await fixture.write_word('offset', offset)
                        await fixture.write_word(
                            'scalar', scalar_val & 0xFFFFFFFF
                        )
                        await fixture.write('mask_data', mask_bytes)
                        await fixture.write('vs2_data', vs2_data)
                        await fixture.write('vd_orig_data', vd_orig_data)

                        await fixture.run_to_halt()

                        actual_data = (await
                                       fixture.read('result_data',
                                                    128)).view(dtype)[:vl]

                        for i in range(vl):
                            mask_bit = 1 if not use_mask else (
                                (mask_bytes[i // 8] >> (i % 8)) & 1
                            )
                            if mask_bit == 1 or vma == 0:
                                assert actual_data[i] == expected_vl[i], (
                                    f"Mismatch at element {i}: actual={hex(int(actual_data[i]))}, "
                                    f"expected={hex(int(expected_vl[i]))}, op={op}, use_mask={use_mask}, "
                                    f"sew={sew_val}, lmul={lmul_val}, vl={vl}, offset={offset}, vlmax={vlmax}"
                                )


async def vgather1_test(fixture, cases):
    """Test gather usage accessible from intrinsics."""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vgather.elf'),
        [
            'rvv_shuffle',
            'input_value8',
            'input_index8',
            'output_value8',
            'input_value16',
            'input_index16',
            'output_value16',
            'n',
        ] + [c['rvv_shuffle'] for c in cases],
    )
    rng = np.random.default_rng()
    for c in tqdm.tqdm(cases):
        rvv_shuffle = c['rvv_shuffle']
        n = c['n']
        dtype = c['dtype']
        values = np.array(rng.choice(np.arange(0, 255), size=n), dtype=dtype)
        index = np.array(
            rng.choice(np.arange(0, n), size=n, replace=False), dtype=dtype
        )
        expected_output = np.take_along_axis(values, index)
        if dtype == np.uint8:
            input_value_buf = 'input_value8'
            input_index_buf = 'input_index8'
            output_value_buf = 'output_value8'
        elif dtype == np.uint16:
            input_value_buf = 'input_value16'
            input_index_buf = 'input_index16'
            output_value_buf = 'output_value16'
        await fixture.write_ptr('rvv_shuffle', rvv_shuffle)
        await fixture.write_word('n', n)
        await fixture.write(input_value_buf, values)
        await fixture.write(input_index_buf, index)
        await fixture.run_to_halt()
        actual_output = (
            await fixture.read(output_value_buf,
                               n * np.dtype(dtype).itemsize)
        ).view(dtype)
        debug_msg = str({
            'rvv_shuffle': rvv_shuffle,
            'n': n,
            'input_value': values,
            'input_index': index,
            'output_value': output_value_buf,
            'expected': expected_output,
            'actual': actual_output,
        })
        assert (actual_output == expected_output).all(), debug_msg


@coralflow_test
async def vgather_test(fixture):
    """Test gather usage accessible from intrinsics."""
    cases = [{
        'rvv_shuffle': 'vgather_d8mf2_i8mf2',
        'n': n,
        'dtype': np.uint8,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d8m1_i8m1',
        'n': n,
        'dtype': np.uint8,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d8m2_i8m2',
        'n': n,
        'dtype': np.uint8,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d8m4_i8m4',
        'n': n,
        'dtype': np.uint8,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d8m8_i8m8',
        'n': n,
        'dtype': np.uint8,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d16mf2_i16mf2',
        'n': n,
        'dtype': np.uint16,
    } for n in [2, 4]] + [{
        'rvv_shuffle': 'vgather_d16m1_i16m1',
        'n': n,
        'dtype': np.uint16,
    } for n in [2, 4, 8]] + [{
        'rvv_shuffle': 'vgather_d16m2_i16m2',
        'n': n,
        'dtype': np.uint16,
    } for n in [2, 4, 8, 16]] + [{
        'rvv_shuffle': 'vgather_d16m4_i16m4',
        'n': n,
        'dtype': np.uint16,
    } for n in [2, 4, 8, 16]] + [{
        'rvv_shuffle': 'vgather_d16m8_i16m8',
        'n': n,
        'dtype': np.uint16,
    } for n in [2, 4, 8, 16]]
    await vgather1_test(fixture, cases)


@coralflow_test
async def vstart_test(fixture):
    """Test vstart usage."""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation('coralnpu_hw/tests/cocotb/rvv/vstart_test.elf'), [
            'vstart',
            'vstart_after_op1',
            'vstart_after_op2',
            'data_input',
            'reg',
            'n',
        ]
    )
    for test_vstart_val in range(1, 8, 1):
        n = 'n'
        test_vstart_val = test_vstart_val
        data_array = np.zeros(128, dtype=np.uint16)
        data_array[8:16] = np.arange(80, 72, -1)
        data_array[16:24] = np.arange(70, 62, -1)
        expected_output = np.zeros(128, dtype=np.uint16)
        expected_output[0:8] = data_array[8:16]
        expected_output[18:26] = data_array[16:24]
        expected_output[36 + test_vstart_val:44] = data_array[
            8 + test_vstart_val:16] + data_array[16 + test_vstart_val:24]
        expected_output[54:62] = data_array[8:16] + data_array[16:24]

        data_input_buf = 'data_input'
        reg_buf = 'reg'
        vstart_buf = 'vstart'

        await fixture.write(data_input_buf, data_array)
        await fixture.write(
            vstart_buf, np.array([test_vstart_val], dtype=np.uint32)
        )
        await fixture.run_to_halt()
        actual_output = (
            await fixture.read(reg_buf, 128 * np.dtype(np.uint16).itemsize)
        ).view(np.uint16)
        vstart_after_op1_val = (
            await
            fixture.read('vstart_after_op1',
                         np.dtype(np.uint32).itemsize)
        ).view(np.uint32)[0]
        vstart_after_op2_val = (
            await
            fixture.read('vstart_after_op2',
                         np.dtype(np.uint32).itemsize)
        ).view(np.uint32)[0]

        logging.info(
            f"vstart={test_vstart_val}: vstart_after_op1={vstart_after_op1_val}, "
            f"vstart_after_op2={vstart_after_op2_val}"
        )
        assert vstart_after_op1_val == 0, (
            f"Expected vstart to reset to 0 after op_1, got {vstart_after_op1_val}"
        )
        assert vstart_after_op2_val == 0, (
            f"Expected vstart to be 0 after op_2, got {vstart_after_op2_val}"
        )
        assert (actual_output == expected_output).all(), (
            f"Output mismatch!\n"
            f"Actual (indices 0-127):\n{actual_output[0:127]}\n"
            f"Expected (indices 0-127):\n{expected_output[0:127]}"
        )


@coralflow_test
async def core_mini_rvv_small_loop_test(fixture):
    """Testbench to test RVV retirement in small loops."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_small_loop_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["input_data", "output_data"]
    )

    # input: [1, 2, 3, 4]
    input_data = np.array([1, 2, 3, 4], dtype=np.uint32)
    await fixture.write("input_data", input_data)
    await fixture.write("output_data", np.zeros(4, dtype=np.uint32))

    # Find vadd.vv address
    retired_vadds = []
    dut = fixture.core_mini_axi.dut if hasattr(
        fixture, "core_mini_axi"
    ) else None

    async def monitor():
        while True:
            await RisingEdge(dut.io_aclk)
            for lane in range(8):
                v_sig = getattr(dut, f"io_debug_rb_inst_{lane}_valid", None)
                if v_sig is not None and int(v_sig.value) == 1:
                    pc = int(
                        getattr(dut, f"io_debug_rb_inst_{lane}_bits_pc").value
                    )
                    inst = int(
                        getattr(dut,
                                f"io_debug_rb_inst_{lane}_bits_inst").value
                    )
                    vec_valid = int(
                        getattr(
                            dut,
                            f"io_debug_rb_inst_{lane}_bits_vecWrites_0_valid"
                        ).value
                    )
                    vec_data = int(
                        getattr(
                            dut,
                            f"io_debug_rb_inst_{lane}_bits_vecWrites_0_bits_data"
                        ).value
                    )
                    # vadd.vv opcode is 0x57 (vector arith) with funct6 = 0 (vadd.vv: 000000 1 01001 01000 000 01000 1010111 -> 0x02940457)
                    if (inst & 0xFC00707F) == 0x00000057:  # vadd.vv
                        retired_vadds.append((
                            cocotb.utils.get_sim_time('ns'), pc, hex(inst),
                            hex(vec_data), vec_valid
                        ))
                        print(
                            f"RETIRE: vadd.vv at PC={hex(pc)}, time={cocotb.utils.get_sim_time('ns')}ns, vec_valid={vec_valid}, vec_data={hex(vec_data)}",
                            flush=True
                        )

    if dut is not None:
        cocotb.start_soon(monitor())
    await fixture.run_to_wfi()

    has_debug_ports = (
        dut is not None
        and getattr(dut, "io_debug_rb_inst_0_valid", None) is not None
    )
    if has_debug_ports:
        # Check that each of the 32 iterations retired with the correct calculated vector data
        assert len(
            retired_vadds
        ) == 32, f"Expected 32 vadd.vv retirements, got {len(retired_vadds)}"
        for k, (t, pc, inst_hex, data_hex, vld) in enumerate(retired_vadds):
            # Element 0 is (k + 2) * 1, Element 1 is (k + 2) * 2, Element 2 is (k + 2) * 3, Element 3 is (k + 2) * 4
            # Since v8 starts at [1,2,3,4] and v9 is [1,2,3,4]:
            # iter 0 (1st add): [2, 4, 6, 8] -> packed 128-bit: (8<<96) | (6<<64) | (4<<32) | 2
            # iter k (k+1 th add): ((k+2)*4 << 96) | ((k+2)*3 << 64) | ((k+2)*2 << 32) | (k+2)*1
            mult = k + 2
            expected_data = (mult * 4 << 96) | (mult * 3 <<
                                                64) | (mult * 2 << 32) | (
                                                    mult * 1
                                                )
            actual_data = int(data_hex, 16)
            assert actual_data == expected_data, (
                f"Retirement buffer bug detected at iteration {k+1}! "
                f"Retired with data {hex(actual_data)} ({data_hex}), expected {hex(expected_data)}. "
                f"(Premature retirement / PC aliasing in RetirementBuffer)"
            )

        print(f"Total vadd.vv retired: {len(retired_vadds)}", flush=True)

    output_data = (await fixture.read("output_data", 16)).view(np.uint32)
    expected = np.array([33, 66, 99, 132], dtype=np.uint32)
    assert np.array_equal(
        output_data, expected
    ), f"Output mismatch: got {output_data}, expected {expected}"


@coralflow_test
async def core_mini_rvv_flush_race_test(fixture):
    """Testbench to test flush race condition between in-flight vector operations and post-trap dispatch."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_flush_race_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(elf_path, ["output_data"])

    await fixture.write("output_data", np.zeros(4, dtype=np.uint32))

    await fixture.run_to_wfi()

    output_data = (await fixture.read("output_data", 16)).view(np.uint32)
    # Expected: input_add_a + input_add_b = [10+1, 20+2, 30+3, 40+4] = [11, 22, 33, 44]
    # If the flush race occurs, the divider's writeback [500, 1000, 1500, 2000] will prematurely retire or corrupt the adder
    expected = np.array([11, 22, 33, 44], dtype=np.uint32)
    assert np.array_equal(
        output_data, expected
    ), f"Output mismatch (Flush race detected!): got {output_data}, expected {expected}"


@coralflow_test
async def core_mini_rvv_vill_loop_trap_test(fixture):
    """Testbench to test vector-originated trap (vill) tag matching in loops."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vill_loop_trap_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    symbols = await fixture.load_elf_and_lookup_symbols(
        elf_path, ["output_data", "trap_info", "loop_vdiv"]
    )
    loop_vdiv_addr = symbols["loop_vdiv"]

    await fixture.write("output_data", np.zeros(4, dtype=np.uint32))
    await fixture.write("trap_info", np.zeros(4, dtype=np.uint32))

    await fixture.run_to_wfi()

    trap_info = (await fixture.read("trap_info", 16)).view(np.uint32)
    mcause, mepc, mtval, trap_count = trap_info

    logging.info(
        f"TRAP INFO: mcause={mcause}, mepc={hex(mepc)}, mtval={hex(mtval)}, trap_count={trap_count}"
    )

    assert trap_count == 1, f"Expected 1 trap, got {trap_count}"
    assert mcause == 2, f"Expected mcause=2 (Illegal instruction), got {mcause}"
    assert mepc == loop_vdiv_addr, f"Expected mepc={hex(loop_vdiv_addr)} (loop_vdiv), got {hex(mepc)}"

    output_data = (await fixture.read("output_data", 16)).view(np.uint32)
    expected = np.array([1, 1, 1, 1], dtype=np.uint32)
    assert np.array_equal(
        output_data, expected
    ), f"Output mismatch (Premature trap cancellation on earlier iteration!): got {output_data}, expected {expected}"


@coralflow_test
async def core_mini_rvv_vstart_rob_test(fixture):
    """Testbench to test vstart architectural reset upon retirement and preservation across flushes."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_rob_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        ["input_a", "input_b", "output_normal", "test_results_normal"],
    )

    await fixture.write("input_a", np.array([10, 20, 30, 40], dtype=np.uint32))
    await fixture.write("input_b", np.array([1, 2, 3, 4], dtype=np.uint32))
    await fixture.write("output_normal", np.zeros(4, dtype=np.uint32))
    await fixture.write(
        "test_results_normal",
        np.array([0xDEAD, 0xDEAD, 0xDEAD, 0], dtype=np.uint32)
    )

    await fixture.run_to_wfi()

    output_normal = (await fixture.read("output_normal", 16)).view(np.uint32)
    expected_normal = np.array([0, 0, 33, 44], dtype=np.uint32)
    assert np.array_equal(
        output_normal, expected_normal
    ), f"Normal vector execution mismatch: got {output_normal}, expected {expected_normal}"

    test_results_normal = (await fixture.read("test_results_normal",
                                              16)).view(np.uint32)
    logging.info(f"test_results: vstart_normal={test_results_normal[0]}")

    assert test_results_normal[
        0
    ] == 0, f"Expected vstart to reset to 0 upon retirement, got {test_results_normal[0]}"


@coralflow_test
async def core_mini_rvv_vstart_vset_test(fixture):
    """Testbench to test vstart reset for vector config instructions (vset*)."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_vset_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "input_a",
            "input_b",
            "output_dual_dispatch",
            "test_results_vset",
            "test_results_dual_dispatch",
        ],
    )

    await fixture.write("input_a", np.array([10, 20, 30, 40], dtype=np.uint32))
    await fixture.write("input_b", np.array([1, 2, 3, 4], dtype=np.uint32))
    await fixture.write("output_dual_dispatch", np.zeros(4, dtype=np.uint32))
    await fixture.write(
        "test_results_vset",
        np.array([0xDEAD, 0xDEAD, 0xDEAD, 0], dtype=np.uint32)
    )
    await fixture.write(
        "test_results_dual_dispatch",
        np.array([0xDEAD, 0xDEAD, 0xDEAD, 0], dtype=np.uint32)
    )

    await fixture.run_to_wfi()

    output_dual_dispatch = (await fixture.read("output_dual_dispatch",
                                               16)).view(np.uint32)
    expected_dual_dispatch = np.array([11, 22, 33, 44], dtype=np.uint32)
    assert np.array_equal(
        output_dual_dispatch, expected_dual_dispatch
    ), f"Dual dispatch vector execution mismatch: got {output_dual_dispatch}, expected {expected_dual_dispatch}"

    test_results_vset = (await fixture.read("test_results_vset",
                                            16)).view(np.uint32)
    test_results_dual_dispatch = (
        await fixture.read("test_results_dual_dispatch", 16)
    ).view(np.uint32)
    logging.info(
        f"test_results: vstart_vset={test_results_vset[0]}, vstart_dual_dispatch={test_results_dual_dispatch[0]}"
    )

    assert test_results_vset[
        0
    ] == 0, f"Expected vstart to reset to 0 upon vsetivli retirement, got {test_results_vset[0]}"
    assert test_results_dual_dispatch[
        0
    ] == 0, f"Expected vstart to reset to 0 upon dual dispatch retirement, got {test_results_dual_dispatch[0]}"


@coralflow_test
async def core_mini_rvv_vstart_vmv_scalar_test(fixture):
    """Testbench to test vstart reset for vector instruction writing scalar reg."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_vmv_scalar_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["input_a", "test_results_vmv_scalar"]
    )

    await fixture.write("input_a", np.array([10, 20, 30, 40], dtype=np.uint32))
    await fixture.write(
        "test_results_vmv_scalar",
        np.array([0xDEAD, 0xDEAD, 0xDEAD, 0], dtype=np.uint32)
    )

    await fixture.run_to_wfi()

    test_results_vmv_scalar = (
        await fixture.read("test_results_vmv_scalar", 16)
    ).view(np.uint32)
    logging.info(
        f"test_results_vmv_scalar: vstart={test_results_vmv_scalar[0]}"
    )

    assert test_results_vmv_scalar[
        0
    ] == 0, f"Expected vstart to reset to 0 upon vmv.x.s retirement, got {test_results_vmv_scalar[0]}"


@coralflow_test
async def core_mini_rvv_vstart_trap_flush_test(fixture):
    """Testbench to test vstart architectural preservation across flushes."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_trap_flush_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["input_a", "input_b", "test_results_trap"]
    )

    await fixture.write("input_a", np.array([10, 20, 30, 40], dtype=np.uint32))
    await fixture.write("input_b", np.array([1, 2, 3, 4], dtype=np.uint32))
    await fixture.write(
        "test_results_trap",
        np.array([0xDEAD, 0xDEAD, 0xDEAD, 0], dtype=np.uint32)
    )

    await fixture.run_to_wfi()

    test_results_trap = (await fixture.read("test_results_trap",
                                            16)).view(np.uint32)
    logging.info(f"test_results_trap: vstart={test_results_trap[0]}")

    assert test_results_trap[
        0
    ] == 5, f"Expected vstart=5 to be preserved after trap flush, got {test_results_trap[0]}"


@coralflow_test
async def core_mini_rvv_vfrdiv_test(fixture):
    """Testbench to test OPFVF instruction with scalar float register."""
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/rvv_vfrdiv_test.elf")
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(elf_path, ["v18_result"])

    await fixture.run_to_wfi()

    v18_result = (await fixture.read("v18_result", 16)).view(np.uint32)
    logging.info(f"v18_result: {[hex(x) for x in v18_result]}")

    # Expected: 0x8000000080000000dd6762d400000000 -> words in LE order:
    # word 0: 0x00000000, word 1: 0xdd6762d4, word 2: 0x80000000, word 3: 0x80000000
    expected_v18 = np.array([0x00000000, 0xdd6762d4, 0x80000000, 0x80000000],
                            dtype=np.uint32)
    assert np.array_equal(
        v18_result, expected_v18
    ), f"v18 mismatch: got {[hex(x) for x in v18_result]}, expected {[hex(x) for x in expected_v18]}"


@coralflow_test
async def core_mini_rvv_vleff_test(fixture):
    """Testbench to test fault-only-first loads vle16ff.v, vle8ff.v, vle32ff.v across varied configurations."""
    r = runfiles.Create()

    elf_path = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/rvv_vleff_test.elf")
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "v12_result",
            "v8_result",
            "v4_result",
            "v14_result",
            "v16_result",
            "v20_result",
            "v24_result",
            "v25_result",
            "v26_result",
            "vstart_result",
            "v30_result",
            "v1_result",
            "v2_result",
            "v3_result",
        ],
    )

    await fixture.run_to_wfi()

    # 1. Baseline vle16ff.v (e16, m1, vl=8)
    v12_result = (await fixture.read("v12_result", 16)).view(np.uint32)
    expected_v12 = np.array([0x11112222, 0x33334444, 0x55556666, 0x77778888],
                            dtype=np.uint32)
    assert np.array_equal(
        v12_result, expected_v12
    ), f"v12 mismatch (vle16ff): got {[hex(x) for x in v12_result]}, expected {[hex(x) for x in expected_v12]}"

    # 2. Baseline vle8ff.v (e8, m1, vl=16)
    v8_result = (await fixture.read("v8_result", 16)).view(np.uint32)
    expected_v8 = np.array([0x01020304, 0x05060708, 0x090a0b0c, 0x0d0e0f10],
                           dtype=np.uint32)
    assert np.array_equal(
        v8_result, expected_v8
    ), f"v8 mismatch (vle8ff): got {[hex(x) for x in v8_result]}, expected {[hex(x) for x in expected_v8]}"

    # 3. Baseline vle32ff.v (e32, m1, vl=4)
    v4_result = (await fixture.read("v4_result", 16)).view(np.uint32)
    expected_v4 = np.array([0xdeadbeef, 0xcafebabe, 0x01234567, 0x89abcdef],
                           dtype=np.uint32)
    assert np.array_equal(
        v4_result, expected_v4
    ), f"v4 mismatch (vle32ff): got {[hex(x) for x in v4_result]}, expected {[hex(x) for x in expected_v4]}"

    # 4. Masked vle16ff.v with tu, mu, vl = 5 (active elems: 0,2,4; inactive: 1,3; tail: 5..7)
    v14_result = (await fixture.read("v14_result", 16)).view(np.uint32)
    expected_v14 = np.array([0xbbbb0101, 0xdddd0303, 0xffff0505, 0x56781234],
                            dtype=np.uint32)
    assert np.array_equal(
        v14_result, expected_v14
    ), f"v14 mismatch (masked tu/mu): got {[hex(x) for x in v14_result]}, expected {[hex(x) for x in expected_v14]}"

    # 5. Multi-register m2 vle16ff.v (vl = 16, 32 bytes)
    v16_result = (await fixture.read("v16_result", 32)).view(np.uint32)
    expected_v16 = np.array(
        [
            0x00020001,
            0x00040003,
            0x00060005,
            0x00080007,
            0x000a0009,
            0x000c000b,
            0x000e000d,
            0x0010000f,
        ],
        dtype=np.uint32,
    )
    assert np.array_equal(
        v16_result, expected_v16
    ), f"v16 mismatch (m2): got {[hex(x) for x in v16_result]}, expected {[hex(x) for x in expected_v16]}"

    # 6. Multi-register m4 vle32ff.v (vl = 16, 64 bytes)
    v20_result = (await fixture.read("v20_result", 64)).view(np.uint32)
    expected_v20 = np.array(
        [
            0x10000001,
            0x10000002,
            0x10000003,
            0x10000004,
            0x10000005,
            0x10000006,
            0x10000007,
            0x10000008,
            0x10000009,
            0x1000000a,
            0x1000000b,
            0x1000000c,
            0x1000000d,
            0x1000000e,
            0x1000000f,
            0x10000010,
        ],
        dtype=np.uint32,
    )
    assert np.array_equal(
        v20_result, expected_v20
    ), f"v20 mismatch (m4): got {[hex(x) for x in v20_result]}, expected {[hex(x) for x in expected_v20]}"

    # 7. Fractional LMUL mf4 vle8ff.v (vl = 4, 4 bytes)
    v24_result = (await fixture.read("v24_result", 4)).view(np.uint32)
    expected_v24 = np.array([0x44332211], dtype=np.uint32)
    assert np.array_equal(
        v24_result, expected_v24
    ), f"v24 mismatch (mf4): got {[hex(x) for x in v24_result]}, expected {[hex(x) for x in expected_v24]}"

    # 8. Fractional LMUL mf2 vle16ff.v (vl = 4, 8 bytes)
    v25_result = (await fixture.read("v25_result", 8)).view(np.uint32)
    expected_v25 = np.array([0x22221111, 0x44443333], dtype=np.uint32)
    assert np.array_equal(
        v25_result, expected_v25
    ), f"v25 mismatch (mf2): got {[hex(x) for x in v25_result]}, expected {[hex(x) for x in expected_v25]}"

    # 9. Non-zero vstart = 2 (elems 0,1 untouched; elems 2..7 loaded; vstart cleared)
    v26_result = (await fixture.read("v26_result", 16)).view(np.uint32)
    expected_v26 = np.array([0x00020001, 0x00400030, 0x00600050, 0x00800070],
                            dtype=np.uint32)
    assert np.array_equal(
        v26_result, expected_v26
    ), f"v26 mismatch (vstart=2): got {[hex(x) for x in v26_result]}, expected {[hex(x) for x in expected_v26]}"

    vstart_result = await fixture.read_word("vstart_result")
    assert (
        vstart_result == 0
    ), f"vstart not reset: expected 0, got {vstart_result}"

    # 10. RAW Hazard: vle16ff.v immediately consumed by vadd.vv
    v30_result = (await fixture.read("v30_result", 16)).view(np.uint32)
    expected_v30 = np.array([0x00660065, 0x00680067, 0x006a0069, 0x006c006b],
                            dtype=np.uint32)
    assert np.array_equal(
        v30_result, expected_v30
    ), f"v30 mismatch (RAW hazard): got {[hex(x) for x in v30_result]}, expected {[hex(x) for x in expected_v30]}"

    # 11. Unaligned vle16ff.v: base + 2, vl = 5, tu (ff_tail_index = 10)
    v1_result = (await fixture.read("v1_result", 16)).view(np.uint32)
    expected_v1 = np.array([0x02020101, 0x04040303, 0xeeee0505, 0xeeeeeeee],
                           dtype=np.uint32)
    assert np.array_equal(
        v1_result, expected_v1
    ), f"v1 mismatch (unaligned vle16ff): got {[hex(x) for x in v1_result]}, expected {[hex(x) for x in expected_v1]}"

    # 12. Unaligned vle8ff.v: base + 3, vl = 7, tu (ff_tail_index = 7)
    v2_result = (await fixture.read("v2_result", 16)).view(np.uint32)
    expected_v2 = np.array([0x44332211, 0xaa776655, 0xaaaaaaaa, 0xaaaaaaaa],
                           dtype=np.uint32)
    assert np.array_equal(
        v2_result, expected_v2
    ), f"v2 mismatch (unaligned vle8ff): got {[hex(x) for x in v2_result]}, expected {[hex(x) for x in expected_v2]}"

    # 13. Unaligned vle32ff.v: base + 4, vl = 3, tu (ff_tail_index = 12)
    v3_result = (await fixture.read("v3_result", 16)).view(np.uint32)
    expected_v3 = np.array([0x11111111, 0x22222222, 0x33333333, 0xcccccccc],
                           dtype=np.uint32)
    assert np.array_equal(
        v3_result, expected_v3
    ), f"v3 mismatch (unaligned vle32ff): got {[hex(x) for x in v3_result]}, expected {[hex(x) for x in expected_v3]}"


@coralflow_test
async def core_mini_rvv_vl0_v0_corruption_test(fixture):
    """Directed test to check vector mask register v0 preservation when vl=0."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vl0_v0_corruption_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path, ["output_v0_after_vmsbc", "output_v29_after_vmsbc"]
    )

    # Initial expected v0: 0xf0b0e6759579717a4fc03532a0a512b6
    expected_v0 = np.array([0xA0A512B6, 0x4FC03532, 0x9579717A, 0xF0B0E675],
                           dtype=np.uint32)

    await fixture.run_to_wfi()

    v0_after_vmsbc = (await fixture.read("output_v0_after_vmsbc",
                                         16)).view(np.uint32)
    v29_after_vmsbc = (await fixture.read("output_v29_after_vmsbc",
                                          16)).view(np.uint32)

    logging.info(
        f"v0_after_vmsbc:  0x{v0_after_vmsbc[3]:08x}_{v0_after_vmsbc[2]:08x}_{v0_after_vmsbc[1]:08x}_{v0_after_vmsbc[0]:08x}"
    )
    logging.info(
        f"v29_after_vmsbc: 0x{v29_after_vmsbc[3]:08x}_{v29_after_vmsbc[2]:08x}_{v29_after_vmsbc[1]:08x}_{v29_after_vmsbc[0]:08x}"
    )
    logging.info(
        f"expected_v0:     0x{expected_v0[3]:08x}_{expected_v0[2]:08x}_{expected_v0[1]:08x}_{expected_v0[0]:08x}"
    )

    np.testing.assert_array_equal(
        v0_after_vmsbc,
        expected_v0,
        err_msg="Vector mask v0 corrupted after vmsbc.vvm under vl=0",
    )


@coralflow_test
async def core_mini_rvv_lsu_indexed_short_vl_test(fixture):
    """Directed test for indexed vector ops under short vl."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_lsu_indexed_short_vl_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "out_data_indexed_e32_vl2",
            "out_data_indexed_e32_vl1",
            "out_data_indexed_e16_vl2",
            "out_data_store",
            "out_data_indexed_store",
        ],
    )

    await fixture.run_to_wfi()

    out_e32_vl2 = (await fixture.read("out_data_indexed_e32_vl2",
                                      16)).view(np.uint32)
    out_e32_vl1 = (await fixture.read("out_data_indexed_e32_vl1",
                                      16)).view(np.uint32)
    out_e16_vl2 = (await fixture.read("out_data_indexed_e16_vl2",
                                      16)).view(np.uint16)
    out_store = (await fixture.read("out_data_store", 16)).view(np.uint8)
    out_idx_store = (await fixture.read("out_data_indexed_store",
                                        16)).view(np.uint32)

    logging.info(
        f"out_e32_vl2:   [0x{out_e32_vl2[0]:08x}, 0x{out_e32_vl2[1]:08x}]"
    )
    logging.info(f"out_e32_vl1:   [0x{out_e32_vl1[0]:08x}]")
    logging.info(
        f"out_e16_vl2:   [0x{out_e16_vl2[0]:04x}, 0x{out_e16_vl2[1]:04x}]"
    )
    logging.info(
        f"out_store:     [0x{out_store[0]:02x}, 0x{out_store[1]:02x}, 0x{out_store[2]:02x}, 0x{out_store[3]:02x}]"
    )
    logging.info(
        f"out_idx_store: [0x{out_idx_store[0]:08x}, 0x{out_idx_store[1]:08x}, 0x{out_idx_store[2]:08x}]"
    )

    # Case 1: SEW=32, vl=2 (reduced to mf2)
    np.testing.assert_array_equal(
        out_e32_vl2[:2],
        np.array([0x33333333, 0x22222222], dtype=np.uint32),
        err_msg="Case 1 (e32, vl=2): Indexed load output mismatch",
    )
    # Strided store after Case 1
    np.testing.assert_array_equal(
        out_store[:4],
        np.array([0x11, 0x22, 0x33, 0x44], dtype=np.uint8),
        err_msg="Case 1: Strided store output mismatch",
    )

    # Case 2: SEW=32, vl=1 (reduced to mf4)
    np.testing.assert_array_equal(
        out_e32_vl1[:1],
        np.array([0x33333333], dtype=np.uint32),
        err_msg="Case 2 (e32, vl=1): Indexed load output mismatch",
    )

    # Case 3: SEW=16, vl=2 (reduced to mf4)
    np.testing.assert_array_equal(
        out_e16_vl2[:2],
        np.array([0x2222, 0x1111], dtype=np.uint16),
        err_msg="Case 3 (e16, vl=2): Indexed load output mismatch",
    )

    # Case 4: Indexed store vsuxei32.v with vl=2
    # offset 4 (word 1) -> 0x22222222, offset 8 (word 2) -> 0x33333333
    assert out_idx_store[
        1
    ] == 0x22222222, f"Expected 0x22222222 at word 1, got 0x{out_idx_store[1]:08x}"
    assert out_idx_store[
        2
    ] == 0x33333333, f"Expected 0x33333333 at word 2, got 0x{out_idx_store[2]:08x}"

    if hasattr(fixture, "core_mini_axi"):
        await fixture.core_mini_axi.raise_irq()
        await fixture.core_mini_axi.wait_for_halted()


@coralflow_test
async def core_mini_rvv_vstart_pipeline_test(fixture):
    """Testbench to test vstart reset across in-flight vector instructions in pipeline."""
    r = runfiles.Create()

    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_pipeline_test.elf"
    )
    if not elf_path:
        raise ValueError("elf_path must consist a valid path")
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "input_a",
            "input_b",
            "output_reopen",
            "output_b2b_0",
            "output_b2b_1",
            "output_dual_0",
            "output_dual_1",
        ],
    )

    await fixture.write("input_a", np.array([10, 20, 30, 40], dtype=np.uint32))
    await fixture.write("input_b", np.array([1, 2, 3, 4], dtype=np.uint32))
    await fixture.write("output_reopen", np.zeros(4, dtype=np.uint32))
    await fixture.write("output_b2b_0", np.zeros(4, dtype=np.uint32))
    await fixture.write("output_b2b_1", np.zeros(4, dtype=np.uint32))
    await fixture.write("output_dual_0", np.zeros(4, dtype=np.uint32))
    await fixture.write("output_dual_1", np.zeros(4, dtype=np.uint32))

    await fixture.run_to_wfi()

    output_reopen = (await fixture.read("output_reopen", 16)).view(np.uint32)
    output_b2b_0 = (await fixture.read("output_b2b_0", 16)).view(np.uint32)
    output_b2b_1 = (await fixture.read("output_b2b_1", 16)).view(np.uint32)
    output_dual_0 = (await fixture.read("output_dual_0", 16)).view(np.uint32)
    output_dual_1 = (await fixture.read("output_dual_1", 16)).view(np.uint32)

    logging.info(f"output_reopen: {output_reopen}")
    logging.info(f"output_b2b_0: {output_b2b_0}")
    logging.info(f"output_b2b_1: {output_b2b_1}")
    logging.info(f"output_dual_0: {output_dual_0}")
    logging.info(f"output_dual_1: {output_dual_1}")

    # Test 1 (In-flight vector instruction followed by vmv.v.x)
    # vmv.v.x must execute with vstart=0, setting all elements to 0x33333333.
    # On buggy RTL, output_reopen[0] will be 0x55555555 because vstart=1 was inherited.
    expected_reopen = np.array([
        0x33333333, 0x33333333, 0x33333333, 0x33333333
    ],
                               dtype=np.uint32)
    assert np.array_equal(
        output_reopen, expected_reopen
    ), f"In-flight vstart mismatch (vmv.v.x inherited non-zero vstart): got {output_reopen}, expected {expected_reopen}"

    # Test 2 (Back-to-back arithmetic)
    expected_b2b_0 = np.array([0, 0, 33, 44], dtype=np.uint32)
    expected_b2b_1 = np.array([11, 22, 33, 44], dtype=np.uint32)
    assert np.array_equal(
        output_b2b_0, expected_b2b_0
    ), f"B2B inst 0 mismatch: got {output_b2b_0}, expected {expected_b2b_0}"
    assert np.array_equal(
        output_b2b_1, expected_b2b_1
    ), f"B2B inst 1 mismatch (second vadd inherited vstart=2): got {output_b2b_1}, expected {expected_b2b_1}"

    # Test 3 (Dual-dispatch in same cycle)
    expected_dual_0 = np.array([0, 0, 33, 44], dtype=np.uint32)
    expected_dual_1 = np.array([11, 22, 33, 44], dtype=np.uint32)
    assert np.array_equal(
        output_dual_0, expected_dual_0
    ), f"Dual-dispatch inst 0 mismatch: got {output_dual_0}, expected {expected_dual_0}"
    assert np.array_equal(
        output_dual_1, expected_dual_1
    ), f"Dual-dispatch inst 1 mismatch (slot 1 inherited vstart=2): got {output_dual_1}, expected {expected_dual_1}"


@coralflow_test
async def core_mini_rvv_vstart_dual_dispatch_lsu_test(fixture):
    """Testing vstart dual dispatch"""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation(
            "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_dual_dispatch_lsu_test.elf"
        ), [
            "out_a",
            "out_b",
            "out_c",
            "out_ctrl",
        ]
    )

    await fixture.run_to_halt()

    out_a = (await fixture.read("out_a", 8)).view(np.uint16)
    out_b = (await fixture.read("out_b", 8)).view(np.uint16)
    out_c = (await fixture.read("out_c", 8)).view(np.uint16)
    out_ctrl = (await fixture.read("out_ctrl", 8)).view(np.uint16)

    logging.info(f"out_a:    {[hex(x) for x in out_a]}")
    logging.info(f"out_b:    {[hex(x) for x in out_b]}")
    logging.info(f"out_c:    {[hex(x) for x in out_c]}")
    logging.info(f"out_ctrl: {[hex(x) for x in out_ctrl]}")

    expected = np.array([0x00A4, 0x0088, 0x1234, 0x5678], dtype=np.uint16)
    for name, got in (("A (vxor|scalar|vle16)", out_a),
                      ("B (vxor|vle16)", out_b), ("C (nop|nop|vxor|vle16)",
                                                  out_c)):
        assert np.array_equal(got, expected), (
            f"case {name}: vle16.v co-dispatched behind a vector op"
            f" used a stale non-zero vstart: got {[hex(x) for x in got]},"
            f" expected {[hex(x) for x in expected]}"
        )

    expected_ctrl = np.array([0x7FC0, 0x7FC0, 0x1234, 0x5678], dtype=np.uint16)
    assert np.array_equal(out_ctrl, expected_ctrl), (
        "vle16.v co-dispatched behind a scalar op must still honour vstart=2:"
        f" got {[hex(x) for x in out_ctrl]},"
        f" expected {[hex(x) for x in expected_ctrl]}"
    )


_FWD_ELF = (
    "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_forwarding_debug_test.elf"
)
_FWD_SYMS = [
    "test_sel", "ctrl_out", "ctrl_vstart", "dbg1_vxor", "dbg2_vxor",
    "dbg2_addi", "dbg2_vle", "dbg2_nop", "out_dbg1", "out_dbg2", "loop_iters",
    "out_loop", "loop_csrw", "loop_win_start", "loop_vxor"
]
_FWD_FILL = 0x7FC0
_DBG_EXPECTED = np.array([0x00A4, 0x0088, 0x1234, 0x5678], dtype=np.uint16)
_CSR_VSTART = 0x008
_CSR_TSELECT = 0x7A0
_CSR_TDATA1 = 0x7A1
_CSR_TDATA2 = 0x7A2
_CSR_DCSR = 0x7B0
_CSR_DPC = 0x7B1


async def _fwd_load(fixture, test_sel):
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(r.Rlocation(_FWD_ELF), _FWD_SYMS)
    await fixture.write("test_sel", np.array([test_sel], dtype=np.uint32))
    return fixture


async def _dm_halt_state(cm):
    dcsr = await cm.dm_read_reg(_CSR_DCSR)
    dpc = await cm.dm_read_reg(_CSR_DPC)
    vstart = await cm.dm_read_reg(_CSR_VSTART)
    return (dcsr >> 6) & 0b111, dpc, vstart


@coralflow_test
async def core_mini_rvv_vstart_forwarding_debug_breakpoint_test(fixture):
    """T3a: debug halts (trigger + single-step) around the packet."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    await _fwd_load(fixture, 1)
    cm = fixture.core_mini_axi
    sym = fixture.symbols

    await cm.dm_request_halt()
    await cm.execute_from(fixture.entry_point)
    await cm.dm_wait_for_halted()

    # Breakpoint on the packet head: nothing in the packet dispatched yet.
    await cm.dm_write_reg(_CSR_TSELECT, 0)
    await cm.dm_write_reg(_CSR_TDATA2, sym["dbg1_vxor"])
    await cm.dm_write_reg(_CSR_TDATA1, 0x68001044)
    for vxor in ("dbg1_vxor", "dbg2_vxor"):
        await cm.dm_write_reg(_CSR_TDATA2, sym[vxor])
        await cm.dm_request_resume()
        await cm.dm_wait_for_halted()
        cause, dpc, vstart = await _dm_halt_state(cm)
        logging.info(
            f"break {vxor}: cause={cause} dpc={hex(dpc)}"
            f" vstart={vstart}"
        )
        assert cause == 2 and dpc == sym[vxor]
        assert vstart == 2, f"halt at {vxor}: vstart={vstart}, expected 2"

    await cm.dm_write_reg(_CSR_TSELECT, 0)
    await cm.dm_write_reg(_CSR_TDATA1, 0)
    await cm.dm_write_reg(_CSR_TDATA2, 0)
    dcsr = await cm.dm_read_reg(_CSR_DCSR)
    await cm.dm_write_reg(_CSR_DCSR, dcsr | (1 << 2))
    for nxt in ("dbg2_addi", "dbg2_vle", "dbg2_nop"):
        await cm.dm_request_resume()
        await cm.dm_wait_for_halted()
        cause, dpc, vstart = await _dm_halt_state(cm)
        logging.info(
            f"step -> {nxt}: cause={cause} dpc={hex(dpc)}"
            f" vstart={vstart}"
        )
        assert cause == 4 and dpc == sym[nxt]
        assert vstart == 0, (
            f"halt at {nxt} (vxor retired): vstart={vstart}, expected 0"
        )
    dcsr = await cm.dm_read_reg(_CSR_DCSR)
    await cm.dm_write_reg(_CSR_DCSR, dcsr & ~(1 << 2))
    await cm.dm_request_resume()
    await cm.wait_for_halted(timeout_cycles=20000)

    for name in ("out_dbg1", "out_dbg2"):
        got = (await fixture.read(name, 8)).view(np.uint16)
        logging.info(f"{name}: {[hex(x) for x in got]}")
        assert np.array_equal(got, _DBG_EXPECTED), (
            f"{name}: got {[hex(x) for x in got]},"
            f" expected {[hex(x) for x in _DBG_EXPECTED]}"
        )


@coralflow_test
async def core_mini_rvv_vstart_forwarding_debug_async_halt_test(fixture):
    """T3b: random asynchronous debug halts over a looped packet."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    import random
    from cocotb.triggers import ClockCycles

    dut = fixture.core_mini_axi.dut
    await _fwd_load(fixture, 2)
    cm = fixture.core_mini_axi
    sym = fixture.symbols
    iters = await fixture.read_word("loop_iters")
    rng = random.Random(77)

    await cm.execute_from(fixture.entry_point)
    halts = 0
    in_window = 0
    for _ in range(40):
        await ClockCycles(dut.io_aclk, rng.randint(0, 200))
        if dut.io_halted.value == 1:
            break
        await cm.dm_request_halt()
        await cm.dm_wait_for_halted()
        cause, dpc, vstart = await _dm_halt_state(cm)
        win = sym["loop_win_start"] <= dpc <= sym["loop_vxor"]
        halts += 1
        in_window += int(win)
        logging.info(
            f"halt {halts}: cause={cause} dpc={hex(dpc)}"
            f" vstart={vstart} in_window={win}"
        )
        assert cause == 3
        assert vstart == (2 if win else 0), (
            f"halt at dpc={hex(dpc)}: vstart={vstart}, expected"
            f" {2 if win else 0}"
        )
        await cm.dm_request_resume()
        await cm.dm_wait_for_resumed()

    await cm.wait_for_halted(timeout_cycles=200000)
    logging.info(f"{halts} halts, {in_window} inside the vstart=2 window")
    assert in_window >= 1, "no halt landed inside the vstart=2 window"

    out = (await fixture.read("out_loop",
                              iters * 8)).view(np.uint16).reshape(iters, 4)
    for i in range(iters):
        assert np.array_equal(out[i], _DBG_EXPECTED), (
            f"iteration {i}: got {[hex(x) for x in out[i]]},"
            f" expected {[hex(x) for x in _DBG_EXPECTED]}"
        )


@coralflow_test
async def core_mini_rvv_vstart_forwarding_whole_reg_control_test(fixture):
    """Control: vill=1, vstart=2, lone whole-register load honours vstart."""
    await _fwd_load(fixture, 0)
    try:
        await fixture.run_to_halt(timeout_cycles=20000)
    except AssertionError:
        cm = fixture.core_mini_axi
        await cm.dm_request_halt()
        await cm.dm_wait_for_halted()
        cause, dpc, vstart = await _dm_halt_state(cm)
        logging.error(f"timeout: dpc={hex(dpc)} vstart={vstart}")
        raise
    out = (await fixture.read("ctrl_out", 16)).view(np.uint16)
    logging.info(f"control out: {[hex(x) for x in out]}")
    expected = np.array([
        _FWD_FILL, _FWD_FILL, 0x3333, 0x4444, 0x5555, 0x6666, 0x7777, 0x8888
    ],
                        dtype=np.uint16)
    assert np.array_equal(out, expected), (
        f"whole-register load under vill ignored vstart=2: got"
        f" {[hex(x) for x in out]}"
    )
    vstart = await fixture.read_word("ctrl_vstart")
    assert vstart == 0, f"vstart after the load = {vstart}, expected 0"


_SQUASH_ELF = (
    "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_forwarding_squash_test.elf"
)
_SQUASH_SYMS = [
    "test_sel", "trap_count", "trap_log", "probe_insn", "t1_vadd", "t2_vadd",
    "t3_vadd", "t4_vle", "t5_vadd", "t6_vle", "case_snap", "case_out",
    "vstart_after_trap", "vstart_final", "resume_pc", "snap_ptr"
]
# The .data globals the program writes, restored before each case.
_SQUASH_STATE = [
    "trap_count", "trap_log", "resume_pc", "snap_ptr", "case_snap", "case_out",
    "vstart_after_trap", "vstart_final"
]
_SQUASH_EXT_ADDR = 0x20000000
_SQUASH_EXT = np.array([
    0xAAAA, 0xBBBB, 0xCCCC, 0xDDDD, 0xEEEE, 0xFFFF, 0x1357, 0x2468
],
                       dtype=np.uint16)
_SQUASH_SRC = np.array([
    0x1111, 0x2222, 0x3333, 0x4444, 0x5555, 0x6666, 0x7777, 0x8888
],
                       dtype=np.uint16)
_SQUASH_FILL = np.full(8, _FWD_FILL, dtype=np.uint16)


def _hex(values):
    return [hex(x) for x in np.atleast_1d(values)]


async def _squash_run(fixture, init, test_sel):
    """Runs the probe and case T<test_sel>, and returns the results."""
    await fixture.core_mini_axi.reset()
    for name, value in init.items():
        await fixture.write(name, value)
    await fixture.write("test_sel", np.array([test_sel], dtype=np.uint32))

    async def word(name):
        return await fixture.read_word(name)

    hung = False
    try:
        await fixture.run_to_halt(timeout_cycles=20000)
    except AssertionError:
        hung = True
        cm = fixture.core_mini_axi
        await cm.dm_request_halt()
        await cm.dm_wait_for_halted()
        dpc = await cm.dm_read_reg(_CSR_DPC)
        logging.error(f"T{test_sel}: core hung, dpc={hex(dpc)}")

    res = {
        "case":
        f"T{test_sel}",
        "sym":
        fixture.symbols,
        "hung":
        hung,
        "trap_count":
        await word("trap_count"),
        "trap_log": (await fixture.read("trap_log",
                                        128)).view(np.uint32).reshape(8, 4),
        "snap": (await fixture.read("case_snap", 16)).view(np.uint16),
        "out": (await fixture.read("case_out", 16)).view(np.uint16),
        "vstart_after_trap":
        await word("vstart_after_trap"),
        "vstart_final":
        await word("vstart_final"),
    }
    for i in range(min(res["trap_count"], 8)):
        mcause, mepc, mtval, vstart = res["trap_log"][i]
        logging.info(
            f"trap[{i}]: mcause={mcause} mepc={hex(mepc)}"
            f" mtval={hex(mtval)} vstart={vstart}"
        )
    logging.info(f"snap={_hex(res['snap'])} out={_hex(res['out'])}")
    logging.info(
        f"vstart_after_trap={res['vstart_after_trap']}"
        f" vstart_final={res['vstart_final']}"
    )

    mcause, mepc, _, _ = res["trap_log"][0]
    assert mcause == 5 and mepc == res["sym"]["probe_insn"], (
        f"the probe load at 0x1ffffffc did not fault (mcause={mcause}"
        f" mepc={hex(mepc)}), so the faulting cases test nothing"
    )
    return res


def _squash_check_trap(res, mcause, pc_sym, vstart):
    """The case must raise exactly one trap, then run to completion."""
    case = res["case"]
    assert res["trap_count"] == 2, (
        f"{case}: expected exactly 1 trap after the probe, got"
        f" {res['trap_count'] - 1}"
    )
    got_mcause, got_mepc, _, got_vstart = res["trap_log"][1]
    assert got_mcause == mcause and got_mepc == res["sym"][pc_sym], (
        f"{case}: expected mcause={mcause} at {hex(res['sym'][pc_sym])},"
        f" got mcause={got_mcause} at {hex(got_mepc)}"
    )
    assert got_vstart == vstart, (
        f"{case}: vstart in the trap handler = {got_vstart}, expected"
        f" {vstart}"
    )
    assert res["vstart_after_trap"] == vstart
    assert not res["hung"], f"{case}: core hung after the trap"


_SQUASH_DTCM_OUT = np.concatenate([_SQUASH_FILL[:2], _SQUASH_SRC[2:]])
# (test_sel, mcause, trap pc symbol, vstart at the trap, expected results)
# Cases 2 and 3 fill "out" dynamically from ext_out at runtime.
_SQUASH_CASES = [
    # T1: an RVV trap squashes the load dispatched with it.
    (
        1, 2, "t1_vadd", 2, {
            "snap": _SQUASH_FILL,
            "out": _SQUASH_DTCM_OUT,
            "vstart_final": 0
        }
    ),
    # T2: the squashed load faults on elements [0, vstart).
    (2, 2, "t2_vadd", 2, {
        "snap": _SQUASH_FILL,
        "vstart_final": 0
    }),
    # T3: T2 behind a long div, so the trap retires after the load faults.
    (3, 2, "t3_vadd", 2, {
        "snap": _SQUASH_FILL,
        "vstart_final": 0
    }),
    # T4: an older faulting load beats a younger RVV trap.
    (4, 5, "t4_vle", 2, {}),
    # T5: an RVV trap squashes the store dispatched with it.
    (
        5, 2, "t5_vadd", 2, {
            "out":
            np.concatenate([np.zeros(1, dtype=np.uint16), _SQUASH_SRC[1:]]),
            "vstart_final": 0
        }
    ),
    # T6: a load behind a long div faults with its own vstart (4, not 0).
    (6, 5, "t6_vle", 4, {}),
]


@coralflow_test
async def core_mini_rvv_vstart_forwarding_squash_test(fixture):
    """Runs cases T1-T6 of the squash test, loading the ELF once."""
    if not hasattr(fixture, "core_mini_axi"):
        return
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation(_SQUASH_ELF), _SQUASH_SYMS
    )
    if fixture.entry_point >= _SQUASH_EXT_ADDR:
        ext_words = (fixture.core_mini_axi.memory[0:16].view(np.uint16).copy())
    else:
        await fixture.core_mini_axi.write(
            _SQUASH_EXT_ADDR, _SQUASH_EXT.view(np.uint8)
        )
        ext_words = _SQUASH_EXT
    assert not np.array_equal(ext_words[:6], _SQUASH_FILL[:6])
    ext_out = np.concatenate([_SQUASH_FILL[:2], ext_words[:6]])
    init = {name: await fixture.read(name) for name in _SQUASH_STATE}
    for test_sel, mcause, pc_sym, vstart, expected in _SQUASH_CASES:
        case_expected = dict(expected)
        if test_sel in (2, 3):
            case_expected["out"] = ext_out
        res = await _squash_run(fixture, init, test_sel)
        _squash_check_trap(res, mcause, pc_sym, vstart)
        for k, v in case_expected.items():
            assert np.array_equal(
                res[k], v
            ), (f"{res['case']}: {k}={_hex(res[k])}, expected {_hex(v)}")


@coralflow_test
async def core_mini_rvv_vill_trap_squashed_load_test(fixture):
    """RVV vill trap squashing a co-dispatched vl1re16.v must not hang."""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation(
            "coralnpu_hw/tests/cocotb/rvv/rvv_vill_trap_squashed_load_test.elf"
        ), [
            "trap_count", "trap_mcause", "trap_mepc", "trap_vstart",
            "squash_vadd", "out_reload", "out_after", "vstart_final"
        ]
    )

    async def word(name):
        return await fixture.read_word(name)

    hung = False
    try:
        await fixture.run_to_halt(timeout_cycles=20000)
    except AssertionError:
        hung = True
        cm = fixture.core_mini_axi
        await cm.dm_request_halt()
        await cm.dm_wait_for_halted()
        dpc = await cm.dm_read_reg(_CSR_DPC)
        logging.error(f"core hung, dpc={hex(dpc)}")

    trap_count = await word("trap_count")
    mcause = await word("trap_mcause")
    mepc = await word("trap_mepc")
    vstart = await word("trap_vstart")
    out_reload = (await fixture.read("out_reload", 16)).view(np.uint16)
    out_after = (await fixture.read("out_after", 16)).view(np.uint16)
    logging.info(
        f"traps={trap_count} mcause={mcause} mepc={hex(mepc)}"
        f" vstart={vstart}"
    )
    logging.info(f"out_reload={_hex(out_reload)}")
    logging.info(f"out_after={_hex(out_after)}")

    assert trap_count == 1, f"expected 1 trap, got {trap_count}"
    assert mcause == 2 and mepc == fixture.symbols["squash_vadd"], (
        f"expected illegal-instruction trap at the vadd, got mcause={mcause}"
        f" mepc={hex(mepc)}"
    )
    assert vstart == 2, f"vstart at trap = {vstart}, expected 2"
    assert not hung, (
        "core hung after the RVV trap squashed the co-dispatched"
        " whole-register load"
    )
    expected_reload = np.concatenate([_SQUASH_FILL[:2], _SQUASH_SRC[2:]])
    assert np.array_equal(out_reload, expected_reload
                          ), (f"re-executed load got {_hex(out_reload)}")
    assert np.array_equal(out_after, np.full(8, 0x5A5A, dtype=np.uint16))
    assert await word("vstart_final") == 0


@coralflow_test
async def core_mini_rvv_reserved_inst_test(fixture):
    """Reserved RVV encodings & illegal operand overlaps must trap (mcause=2)."""
    r = runfiles.Create()
    await fixture.load_elf_and_lookup_symbols(
        r.Rlocation("coralnpu_hw/tests/cocotb/rvv/rvv_reserved_inst_test.elf"),
        ["num_cases", "num_passed", "num_failures", "failures"],
    )

    hung = False
    try:
        await fixture.run_to_halt(timeout_cycles=200000)
    except AssertionError:
        hung = True
        if hasattr(fixture, "core_mini_axi"):
            cm = fixture.core_mini_axi
            await cm.dm_request_halt()
            await cm.dm_wait_for_halted()
            dpc = await cm.dm_read_reg(_CSR_DPC)
            logging.error(f"core hung, dpc={hex(dpc)}")

    num_cases = await fixture.read_word("num_cases")
    num_passed = await fixture.read_word("num_passed")
    num_failures = await fixture.read_word("num_failures")
    logging.info(
        f"rvv_reserved_inst_test: cases={num_cases} passed={num_passed}"
        f" failures={num_failures} hung={hung}"
    )

    if num_failures > 0:
        count = min(num_failures, 96)
        raw = (await
               fixture.read("failures",
                            count * 36)).view(np.uint32).reshape(count, 9)
        failed_ids = []
        for row in raw:
            (
                case_id,
                exp_trap,
                got_trap,
                got_mcause,
                got_mepc,
                exp_pc,
                got_mtval,
                exp_mtval,
                younger,
            ) = [int(x) for x in row]
            failed_ids.append(case_id)
            logging.error(
                f"  FAIL case {case_id}: exp_trap={exp_trap} got_trap={got_trap}"
                f" mcause={got_mcause} mepc={hex(got_mepc)} (exp {hex(exp_pc)})"
                f" mtval={hex(got_mtval)} (exp {hex(exp_mtval)})"
                f" younger={younger} (exp 1)"
            )
        assert False, (
            f"{num_failures}/{num_cases} cases failed (hung={hung}):"
            f" {failed_ids}"
        )

    assert not hung, (
        f"core hung after {num_cases} cases (passed={num_passed})"
    )
    assert num_passed == num_cases and num_cases > 0


@coralflow_test
async def core_mini_rvv_mask_tail_test(fixture):
    """Test that mask-register logical ops preserve tail elements (>= vl)."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_mask_tail_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "v1_init",
            "v2_init",
            "v1_result",
            "v2_result",
            "v3_result",
            "v5_result",
            "v6_result",
        ],
    )
    await fixture.run_to_halt()

    v1_result = (await fixture.read("v1_result", 16)).view(np.uint32)
    expected_v1 = np.array([0x00000001, 0x00000000, 0x00000000, 0x00000000],
                           dtype=np.uint32)
    np.testing.assert_array_equal(
        v1_result,
        expected_v1,
        err_msg="Tail bits (>= vl) corrupted by vmnot.m",
    )

    expected_ones_tail = np.array([
        0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF
    ],
                                  dtype=np.uint32)
    v2_result = (await fixture.read("v2_result", 16)).view(np.uint32)
    np.testing.assert_array_equal(
        v2_result,
        expected_ones_tail,
        err_msg="Non-zero tail bits (>= vl) zeroed by vmxor.mm with vstart=0",
    )

    v3_result = (await fixture.read("v3_result", 16)).view(np.uint32)
    np.testing.assert_array_equal(
        v3_result,
        expected_ones_tail,
        err_msg="Non-zero tail bits (>= vl) zeroed by unmasked vmsbf.m",
    )

    expected_all_zeros = np.zeros(4, dtype=np.uint32)
    v5_result = (await fixture.read("v5_result", 16)).view(np.uint32)
    np.testing.assert_array_equal(
        v5_result,
        expected_all_zeros,
        err_msg="Full-length (vl == VLEN) vmxor.mm did not clear all bits",
    )

    v6_result = (await fixture.read("v6_result", 16)).view(np.uint32)
    np.testing.assert_array_equal(
        v6_result,
        expected_all_zeros,
        err_msg="Full-length (vl == VLEN) vmsbf.m did not clear all bits",
    )


@coralflow_test
async def core_mini_vslide_unsigned_offset_test(fixture):
    """Test unsigned high-bit slide offsets and out-of-range vslideup vstart."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/vslide_unsigned_offset_test.elf"
    )
    await fixture.load_elf_and_lookup_symbols(
        elf_path,
        [
            "slidedown_result",
            "slidedown_masked_result",
            "slideup_result",
            "slideup_vstart_after",
            "slideup_mstatus_vlmax",
            "slideup_mstatus_vlmax_p1",
            "slideup_mstatus_max",
        ],
    )
    await fixture.run_to_halt()

    slidedown_result = (await fixture.read("slidedown_result",
                                           16)).view(np.uint32)
    np.testing.assert_array_equal(
        slidedown_result,
        np.zeros(4, dtype=np.uint32),
        err_msg="vslidedown.vx with 0xFFFFFFFF offset must write zeros",
    )

    slidedown_masked = (await fixture.read("slidedown_masked_result",
                                           16)).view(np.uint32)
    np.testing.assert_array_equal(
        slidedown_masked,
        np.array([0xAAAAAAAA, 0, 0xCCCCCCCC, 0], dtype=np.uint32),
        err_msg="masked vslidedown.vx with 0xFFFFFFFF offset mismatch",
    )

    slideup_result = (await fixture.read("slideup_result", 16)).view(np.uint32)
    np.testing.assert_array_equal(
        slideup_result,
        np.array([0xAAAAAAAA, 0xBBBBBBBB, 0xCCCCCCCC, 0xDDDDDDDD],
                 dtype=np.uint32),
        err_msg="out-of-range vslideup.vx must preserve destination",
    )

    vstart_after = int(await fixture.read_word("slideup_vstart_after"))
    assert vstart_after == 0, (
        f"out-of-range vslideup.vx must clear vstart, got {vstart_after}"
    )

    for sym in (
            "slideup_mstatus_vlmax",
            "slideup_mstatus_vlmax_p1",
            "slideup_mstatus_max",
    ):
        mstatus = int(await fixture.read_word(sym))
        vs = (mstatus >> 9) & 0x3
        assert vs == 0x3, (
            f"{sym}: expected mstatus.VS=Dirty (3), got {vs} (mstatus={hex(mstatus)})"
        )


@coralflow_test
async def core_mini_rvv_vstart_special_test(fixture):
    """Test RVV 1.0 vstart special behaviors."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vstart_special_test.elf"
    )
    failures = []

    async def run_subcase(tid: int, timeout_cycles: int = 5000):
        await fixture.load_elf_and_lookup_symbols(
            elf_path,
            ["test_id", "result_words"],
        )
        await fixture.write_word("test_id", tid)
        try:
            await fixture.run_to_halt(timeout_cycles=timeout_cycles)
        except Exception as exc:
            return None, f"HUNG/TIMEOUT ({exc})"
        words = (await fixture.read("result_words", 128)).view(np.uint32)
        return words, None

    # Case 1: vmv.s.x, vmv.x.s, and vfmv.s.f (RVV 1.0 §16.1–16.2).
    w, err = await run_subcase(1)
    if err:
        failures.append(f"Case 1 (scalar moves): {err}")
    else:
        for label, base in (
            ("1a vmv.s.x (e32,m1,vl=4,vstart=4)", 0),
            ("1b vmv.s.x (e32,m1,vl=2,vstart=2)", 3),
            ("1c vmv.s.x (e32,m1,vl=4,vstart=1)", 6),
            ("1d vmv.s.x (e32,m1,vl=0,vstart=0)", 9),
            ("1e vmv.x.s (e32,m1,vl=4,vstart=4)", 12),
            ("1f vmv.x.s (e32,m1,vl=0,vstart=0)", 15),
            ("1g vfmv.s.f (e32,m1,vl=4,vstart=4)", 18),
            ("1h vfmv.s.f (e32,m1,vl=4,vstart=1)", 21),
            ("1i vfmv.s.f (e32,m1,vl=0,vstart=0)", 24),
        ):
            elem, pvs, traps = int(w[base]), int(w[base + 1]), int(w[base + 2])
            if elem != 0x22222222 or pvs != 0 or traps != 0:
                failures.append(
                    f"Case {label}: got val={hex(elem)} post_vstart={pvs} "
                    f"traps={traps} (expected 0x22222222, 0, 0)"
                )

    # Case 2: Whole-register load/store with vstart >= evl (RVV 1.0 §7.9 no-op).
    w, err = await run_subcase(2)
    if err:
        failures.append(f"Case 2 (vl1re32.v / vs1r.v): {err}")
    else:
        e2a, pvs2a, t2a = int(w[0]), int(w[1]), int(w[2])
        if e2a != 0x22222222 or pvs2a != 0 or t2a != 0:
            failures.append(
                f"Case 2a (vl1re32.v vstart=4, evl=4): got v8[0]={hex(e2a)} "
                f"post_vstart={pvs2a} traps={t2a} (expected 0x22222222, 0, 0)"
            )
        e2b, pvs2b, t2b = int(w[3]), int(w[4]), int(w[5])
        if e2b != 0x55555555 or pvs2b != 0 or t2b != 0:
            failures.append(
                f"Case 2b (vs1r.v vstart=16, evl=16): got dst[0]={hex(e2b)} "
                f"post_vstart={pvs2b} traps={t2b} (expected 0x55555555, 0, 0)"
            )
        for label, base in (
            ("2c (vl1re32.v vstart=5 > evl)", 6),
            ("2d (vl1re32.v vstart=64, unmapped addr)", 9),
            ("2e (vle32.v vl=2, vstart=3)", 12),
            ("2f (vle32.v vl=4, vstart=64, unmapped addr)", 15),
        ):
            elem, pvs, traps = int(w[base]), int(w[base + 1]), int(w[base + 2])
            if elem != 0x22222222 or pvs != 0 or traps != 0:
                failures.append(
                    f"Case {label}: got v8[0]={hex(elem)} "
                    f"post_vstart={pvs} traps={traps} (expected 0x22222222, 0, 0)"
                )

    # Case 3: Whole-register move with vstart >= evl (RVV 1.0 §16.6 no-op).
    w, err = await run_subcase(3)
    if err:
        failures.append(f"Case 3 (vmv1r.v / vmv2r.v): {err}")
    else:
        e3a, pvs3a, t3a = int(w[0]), int(w[1]), int(w[2])
        if e3a != 0x22222222 or pvs3a != 0 or t3a != 0:
            failures.append(
                f"Case 3a (vmv1r.v vstart=4, evl=4): got v8[0]={hex(e3a)} "
                f"post_vstart={pvs3a} traps={t3a} (expected 0x22222222, 0, 0)"
            )
        e3b8, e3b9, pvs3b, t3b = int(w[3]), int(w[4]), int(w[5]), int(w[6])
        if (e3b8 != 0x22222222 or e3b9 != 0x44444444 or pvs3b != 0
                or t3b != 0):
            failures.append(
                f"Case 3b (vmv2r.v vstart=32, evl=8): got v8[0]={hex(e3b8)} "
                f"v9[0]={hex(e3b9)} post_vstart={pvs3b} traps={t3b} "
                f"(expected 0x22222222, 0x44444444, 0, 0)"
            )

    # Case 4: vadd.vv with vstart == VLMAX-1, vstart == VLMAX, and vstart == 32.
    w, err = await run_subcase(4)
    if err:
        failures.append(f"Case 4 (vadd.vv vstart >= VLMAX): {err}")
    else:
        v4a = [int(w[i]) for i in range(4)]
        pvs4a, t4a = int(w[4]), int(w[5])
        if v4a != [1, 1, 1, 5] or pvs4a != 0 or t4a != 0:
            failures.append(
                f"Case 4a (vadd.vv vstart=3 < VLMAX): got v8={v4a} "
                f"post_vstart={pvs4a} traps={t4a} (expected [1, 1, 1, 5], 0, 0)"
            )
        v4b = [int(w[i]) for i in range(6, 10)]
        pvs4b, t4b = int(w[10]), int(w[11])
        if v4b != [0x11111111] * 4 or pvs4b != 0 or t4b != 0:
            failures.append(
                f"Case 4b (vadd.vv vstart=4 == VLMAX): got v8={[hex(x) for x in v4b]} "
                f"post_vstart={pvs4b} traps={t4b} (expected all 0x11111111, 0, 0)"
            )
        e4c8, e4c9, pvs4c, t4c = int(w[12]), int(w[13]), int(w[14]), int(w[15])
        if (e4c8 != 0x11111111 or e4c9 != 0x22222222 or pvs4c != 0
                or t4c != 0):
            failures.append(
                f"Case 4c (vadd.vv e32,m2,vl=8,vstart=32): got v8[0]={hex(e4c8)} "
                f"v9[0]={hex(e4c9)} post_vstart={pvs4c} traps={t4c} "
                f"(expected 0x11111111, 0x22222222, 0, 0)"
            )

    # Case 5: Legal vadd.vv with vl <= vstart < VLMAX under REDUCE_LMUL=1.
    w, err = await run_subcase(5)
    if err:
        failures.append(f"Case 5 (legal e32,m2,vl=2,vstart=5 vadd.vv): {err}")
    else:
        e5_8, e5_9, pvs5, t5 = int(w[0]), int(w[1]), int(w[2]), int(w[3])
        if (e5_8 != 0x55555555 or e5_9 != 0x66666666 or pvs5 != 0 or t5 != 0):
            failures.append(
                f"Case 5 (legal e32,m2,vl=2,vstart=5 vadd.vv): got "
                f"v8[0]={hex(e5_8)} v9[0]={hex(e5_9)} post_vstart={pvs5} "
                f"traps={t5} (expected 0x55555555, 0x66666666, 0, 0)"
            )

    assert not failures, "RVV vstart special failures:\n  " + "\n  ".join(
        failures
    )


@coralflow_test
async def core_mini_rvv_vcsr_access_test(fixture):
    """Test RVV 1.0 vcsr (0x00F) CSR read/write, aliasing, rounding, saturation, and mstatus.VS."""
    r = runfiles.Create()
    elf_path = r.Rlocation(
        "coralnpu_hw/tests/cocotb/rvv/rvv_vcsr_access_test.elf"
    )
    if not elf_path:
        raise ValueError("Could not find rvv_vcsr_access_test.elf.")

    await fixture.load_elf_and_lookup_symbols(elf_path, ["vcsr_results"])
    await fixture.run_to_halt(timeout_cycles=5000)

    field_names = [
        "trap_count",
        "trap_mcause",
        "vcsr_after_write6",
        "vxrm_after_write6",
        "vxsat_after_write6",
        "vcsr_after_all_ones",
        "vcsr_after_csrrs_1",
        "vcsr_after_csrrc_2",
        "vcsr_from_split_writes",
        "vcsr_after_sat_add",
        "vxsat_after_sat_add",
        "vaadd_lane0_0",
        "vaadd_lane0_1",
        "vaadd_lane0_2",
        "vaadd_lane0_3",
        "vaadd_lane1_0",
        "vaadd_lane1_1",
        "vaadd_lane1_2",
        "vaadd_lane1_3",
        "mstatus_after_readonly_csrrs",
        "mstatus_after_csrw_vcsr",
        "mstatus_after_readonly_csrci",
        "mstatus_after_csrsi_vcsr",
        "mstatus_after_csrrs_zero_reg",
    ]
    raw = (await fixture.read("vcsr_results",
                              len(field_names) * 4)).view(np.uint32)
    results = {name: int(val) for name, val in zip(field_names, raw)}

    assert results["trap_count"] == 0, (
        f"Expected zero traps on vcsr accesses, got trap_count={results['trap_count']} "
        f"(last mcause={results['trap_mcause']})"
    )

    expected_scalars = {
        "vcsr_after_write6": 6,
        "vxrm_after_write6": 3,
        "vxsat_after_write6": 0,
        "vcsr_after_all_ones": 7,
        "vcsr_after_csrrs_1": 7,
        "vcsr_after_csrrc_2": 5,
        "vcsr_from_split_writes": 3,
        "vcsr_after_sat_add": 5,
        "vxsat_after_sat_add": 1,
    }
    for name, expected in expected_scalars.items():
        assert results[name] == expected, (
            f"{name} expected {expected}, got {results[name]}"
        )

    vaadd_lane0 = [results[f"vaadd_lane0_{i}"] for i in range(4)]
    vaadd_lane1 = [results[f"vaadd_lane1_{i}"] for i in range(4)]
    assert vaadd_lane0 == [2, 2, 1, 1], (
        f"vaadd lane0 across vxrm 0..3 expected [2, 2, 1, 1], got {vaadd_lane0}"
    )
    assert vaadd_lane1 == [1, 0, 0, 1], (
        f"vaadd lane1 across vxrm 0..3 expected [1, 0, 0, 1], got {vaadd_lane1}"
    )

    k_mstatus_clean = 0x00005C00
    k_mstatus_clean_vs_dirty = 0x80005E00
    expected_mstatus = {
        "mstatus_after_readonly_csrrs": k_mstatus_clean,
        "mstatus_after_csrw_vcsr": k_mstatus_clean_vs_dirty,
        "mstatus_after_readonly_csrci": k_mstatus_clean,
        "mstatus_after_csrsi_vcsr": k_mstatus_clean_vs_dirty,
        "mstatus_after_csrrs_zero_reg": k_mstatus_clean_vs_dirty,
    }
    for name, expected in expected_mstatus.items():
        assert results[name] == expected, (
            f"{name} expected 0x{expected:08x}, got 0x{results[name]:08x}"
        )


if __name__ == "__main__":
    coralflow_main()
