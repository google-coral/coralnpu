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

import unittest
import queue
import numpy as np

from coralnpu_test_utils.dispatch_verifier.disasm import disassemble

from tb.isa import csr_addr, is_counter_access, is_csr_op, rd
from tb.retired_insn import RetiredInsn, unpack_writes
from tb.analysis import AnalysisPort
from tb.lockstep import ExpectedDifferences, LockstepChecker
from tb.axi_beats import (
    BURST_FIXED, BURST_WRAP, beat_addresses, beat_lanes, lane_addresses,
    split_lanes, strobe_addresses
)
from tb.memory_model import MemoryModel
from tb.memory_scoreboard import AxiMemoryScoreboard
from tb.transaction import AxiResp, AxiTransaction, TxnKind
from tb.axi_protocol import AxiProtocolChecker, ChannelSample
from tb.irq import IRQ_PINS, MCAUSE, MIE_BIT, IrqEvent, irq_edges
from tb.irq_agent import IrqPulseSequence

# Real encodings, taken from the vwmul RVVI trace.
CSRWI_MINSTRET_0 = 0xB0205073  # csrwi minstret, 0
CSRR_A0_MINSTRET = 0xB0202573  # csrr a0, minstret
CSRR_A1_MINSTRETH = 0xB82025F3  # csrr a1, minstreth
AUIPC_SP = 0x00018117  # auipc sp, 0x18
ADDI_SP = 0xFF010113  # addi sp, sp, -16
CSRR_A0_MSTATUS = 0x30002573  # csrr a0, mstatus
ECALL = 0x00000073


class IsaTest(unittest.TestCase):

    def test_csr_fields(self):
        self.assertEqual(csr_addr(CSRR_A0_MINSTRET), 0xB02)
        self.assertEqual(rd(CSRR_A0_MINSTRET), 10)

    def test_is_csr_op(self):
        self.assertTrue(is_csr_op(CSRR_A0_MSTATUS))
        self.assertTrue(is_csr_op(CSRWI_MINSTRET_0))
        self.assertFalse(is_csr_op(ECALL))
        self.assertFalse(is_csr_op(AUIPC_SP))

    def test_is_counter_access(self):
        for insn in (CSRWI_MINSTRET_0, CSRR_A0_MINSTRET, CSRR_A1_MINSTRETH):
            self.assertTrue(is_counter_access(insn), hex(insn))
        for insn in (CSRR_A0_MSTATUS, ECALL, AUIPC_SP, ADDI_SP):
            self.assertFalse(is_counter_access(insn), hex(insn))

    def test_custom_counter_set(self):
        only_mstatus = frozenset({0x300})
        self.assertTrue(is_counter_access(CSRR_A0_MSTATUS, only_mstatus))
        self.assertFalse(is_counter_access(CSRR_A0_MINSTRET, only_mstatus))


class RetiredInsnTest(unittest.TestCase):

    def test_single_write(self):
        txn = RetiredInsn(
            order=4,
            pc=0x10,
            insn=AUIPC_SP,
            x_wb=1 << 2,
            x_wdata=0x18010 << 64
        )
        self.assertEqual(txn.x_writes(), {2: 0x18010})

    def test_x0_is_skipped(self):
        txn = RetiredInsn(order=0, pc=0, insn=0, x_wb=1, x_wdata=0x1234)
        self.assertEqual(txn.x_writes(), {})

    def test_top_register_and_full_width(self):
        data = (0xDEADBEEF << (32 * 31)) | (0xFFFFFFFF << (32 * 5))
        txn = RetiredInsn(
            order=0, pc=0, insn=0, x_wb=(1 << 31) | (1 << 5), x_wdata=data
        )
        self.assertEqual(txn.x_writes(), {5: 0xFFFFFFFF, 31: 0xDEADBEEF})

    def test_f0_is_kept(self):
        txn = RetiredInsn(order=0, pc=0, insn=0, f_wb=1, f_wdata=0x3F800000)
        self.assertEqual(txn.f_writes(), {0: 0x3F800000})

    def test_no_writes(self):
        self.assertEqual(unpack_writes(0, 0xFFFF), {})

    def test_str(self):
        txn = RetiredInsn(
            order=4,
            pc=0x10,
            insn=AUIPC_SP,
            x_wb=1 << 2,
            x_wdata=0x18010 << 64
        )
        self.assertEqual(
            str(txn),
            f"#4 pc=0x0010 insn=0x00018117 ({disassemble(txn.insn, txn.pc)}) x2=0x18010"
        )

    def test_str_never_raises(self):
        txn = RetiredInsn(order=0, pc=0, insn=0xFFFFFFFF)
        self.assertIn("insn=0xffffffff", str(txn))


class AnalysisPortTest(unittest.TestCase):

    def test_every_subscriber_gets_every_item(self):
        port = AnalysisPort("ap")
        first, second = queue.Queue(), queue.Queue()
        port.connect(first)
        port.connect(second)
        port.write("a")
        port.write("b")
        self.assertEqual(port.count, 2)
        for q in (first, second):
            self.assertEqual([q.get_nowait(), q.get_nowait()], ["a", "b"])

    def test_write_without_subscribers(self):
        port = AnalysisPort("ap")
        port.write("a")
        self.assertEqual(port.count, 1)


class FakeIss:
    """Just enough of CoralNPUV2Simulator for LockstepChecker.

    `program` lists the (pc, {register: value}) steps the ISS will execute.
    """

    def __init__(self, program):
        self.program = list(program)
        self.regs: dict[str, int] = {}
        self.memory: dict[int, int] = {}

    def read_register(self, name: str) -> str:
        if name == "pc":
            return hex(self.program[0][0] if self.program else 0xFFFFFFFF)
        return hex(self.regs.get(name, 0))

    def write_register(self, name: str, value: int):
        self.regs[name] = value

    def step(self, n: int) -> int:
        for _ in range(n):
            _, writes = self.program.pop(0)
            self.regs.update({f"x{reg}": val for reg, val in writes.items()})
        return n

    def write_memory(self, addr: int, data):
        for i, byte in enumerate(data):
            self.memory[addr + i] = int(byte)

    def read_memory(self, addr: int, length: int):
        return np.array([self.memory.get(addr + i, 0) for i in range(length)],
                        dtype=np.uint8)


def _retired(order: int, pc: int, insn: int, writes: dict) -> RetiredInsn:
    """A RetiredInsn whose integer register writes are {register: value}."""
    return RetiredInsn(
        order=order,
        pc=pc,
        insn=insn,
        x_wb=sum(1 << reg for reg in writes),
        x_wdata=sum(val << (32 * reg) for reg, val in writes.items()),
    )


class LockstepCheckerTest(unittest.TestCase):

    def test_matching_instruction_passes(self):
        checker = LockstepChecker("t", FakeIss([(0x10, {2: 0x18010})]))
        checker.check(_retired(4, 0x10, AUIPC_SP, {2: 0x18010}))
        self.assertEqual(checker.mismatches, [])
        self.assertEqual((checker.checked, checker.reg_compares), (1, 1))

    def test_register_mismatch_is_reported(self):
        checker = LockstepChecker("t", FakeIss([(0x10, {2: 0x18010})]))
        checker.check(_retired(4, 0x10, AUIPC_SP, {2: 0xC008}))
        self.assertEqual(len(checker.mismatches), 1)
        self.assertIn("x2: RTL 0xc008 ISS 0x18010", checker.mismatches[0])

    def test_pc_mismatch_is_reported_without_stepping(self):
        iss = FakeIss([(0x14, {})])
        checker = LockstepChecker("t", iss)
        checker.check(_retired(4, 0x10, AUIPC_SP, {}))
        self.assertIn("pc: ISS is at 0x14", checker.mismatches[0])
        self.assertEqual(len(iss.program), 1)  # not stepped

    def test_counter_read_is_copied_not_compared(self):
        iss = FakeIss([(0x8, {10: 5})])  # the ISS's own minstret reads 5
        checker = LockstepChecker("t", iss)
        checker.check(_retired(2, 0x8, CSRR_A0_MINSTRET, {10: 0}))
        self.assertEqual(checker.mismatches, [])
        self.assertEqual((checker.skipped, checker.reg_compares), (1, 0))
        self.assertEqual(iss.regs["x10"], 0)  # back in sync with the RTL

    def test_stops_after_first_mismatch(self):
        iss = FakeIss([(0x10, {2: 1}), (0x14, {2: 2})])
        checker = LockstepChecker("t", iss)
        checker.check(_retired(4, 0x10, AUIPC_SP, {2: 99}))
        checker.check(_retired(5, 0x14, ADDI_SP, {2: 98}))
        self.assertEqual(len(checker.mismatches), 1)
        self.assertEqual(len(iss.program), 1)  # second one not stepped

    def test_mirror_skips_mmio(self):
        iss = FakeIss([])
        checker = LockstepChecker("t", iss)
        checker.mirror_write(0x10068, np.array([1, 2, 3], dtype=np.uint8))
        checker.mirror_write(0x30000, np.array([9], dtype=np.uint8))
        self.assertEqual(checker.mirrored, 1)
        self.assertEqual(iss.read_memory(0x10068, 3).tolist(), [1, 2, 3])
        self.assertNotIn(0x30000, iss.memory)

    def test_compare_memory_honours_ignored_ranges(self):
        iss = FakeIss([])
        iss.write_memory(0x100, [1, 2, 3, 4, 5, 6])
        expected = ExpectedDifferences(memory=((0x100, 0x104), ))
        checker = LockstepChecker("t", iss, expected)
        rtl = np.array([9, 9, 9, 9, 5, 7], dtype=np.uint8)
        # 0x100-0x103 differ but are ignored; offset 5 (6 vs 7) is reported.
        self.assertEqual(checker.compare_memory(0x100, rtl), [5])


class AxiBeatsTest(unittest.TestCase):

    def test_incr_aligned_full_beats(self):
        # The BFM's 32-byte read of 0x10068: AR 0x10060, size 4, 3 beats.
        self.assertEqual(
            beat_addresses(0x10060, 4, 2), [0x10060, 0x10070, 0x10080]
        )
        for addr in (0x10060, 0x10070, 0x10080):
            self.assertEqual(beat_lanes(addr, 4, 16), range(0, 16))

    def test_incr_unaligned_single_beat(self):
        # read_word(0x10068): AR 0x10068, size 4, 1 beat -> lanes 8..15.
        self.assertEqual(beat_addresses(0x10068, 4, 0), [0x10068])
        self.assertEqual(beat_lanes(0x10068, 4, 16), range(8, 16))

    def test_incr_unaligned_then_aligned(self):
        self.assertEqual(
            beat_addresses(0x1006A, 2, 2), [0x1006A, 0x1006C, 0x10070]
        )
        self.assertEqual(beat_lanes(0x1006A, 2, 16), range(10, 12))
        self.assertEqual(beat_lanes(0x1006C, 2, 16), range(12, 16))
        self.assertEqual(beat_lanes(0x10070, 2, 16), range(0, 4))

    def test_narrow_beats_walk_across_the_lanes(self):
        lanes = [beat_lanes(addr, 2, 16) for addr in (0x0, 0x4, 0x8, 0xC)]
        self.assertEqual(
            lanes, [range(0, 4),
                    range(4, 8),
                    range(8, 12),
                    range(12, 16)]
        )

    def test_wrap(self):
        # WRAP4 of 4-byte beats from 0x38 wraps at the 16-byte boundary 0x30.
        self.assertEqual(
            beat_addresses(0x38, 2, 3, BURST_WRAP), [0x38, 0x3C, 0x30, 0x34]
        )

    def test_fixed(self):
        self.assertEqual(
            beat_addresses(0x40, 2, 2, BURST_FIXED), [0x40, 0x40, 0x40]
        )


class MemoryModelTest(unittest.TestCase):

    def test_written_bytes_compare_equal(self):
        model = MemoryModel()
        model.write(range(0x100, 0x103), np.array([1, 2, 3], dtype=np.uint8))
        self.assertEqual(
            model.compare(range(0x100, 0x103), [1, 2, 3]), ([], 3)
        )

    def test_unknown_bytes_are_skipped(self):
        # A line-sized read around a 2-byte write checks only those 2 bytes.
        model = MemoryModel()
        model.write([0x108, 0x109], np.array([7, 8], dtype=np.uint8))
        read = np.zeros(16, dtype=np.uint8)
        read[8:10] = [7, 8]
        self.assertEqual(model.compare(range(0x100, 0x110), read), ([], 2))

    def test_mismatch_offsets_are_relative_to_the_read(self):
        model = MemoryModel()
        model.write(
            range(0x200, 0x204), np.array([1, 2, 3, 4], dtype=np.uint8)
        )
        self.assertEqual(
            model.compare(range(0x1FE, 0x204), [0, 0, 1, 9, 3, 9]), ([3, 5], 4)
        )

    def test_later_write_overwrites(self):
        model = MemoryModel()
        model.write(
            range(0x300, 0x304), np.array([1, 1, 1, 1], dtype=np.uint8)
        )
        model.write([0x302, 0x303], np.array([5, 5], dtype=np.uint8))
        self.assertEqual(
            model.compare(range(0x300, 0x304), [1, 1, 5, 5]), ([], 4)
        )

    def test_empty_model_checks_nothing(self):
        self.assertEqual(MemoryModel().compare(range(3), [1, 2, 3]), ([], 0))

    def test_bytes_land_at_their_own_addresses(self):
        # Strobes with a gap: bytes at 0x400-0x401 and 0x408-0x409 only.
        model = MemoryModel()
        model.write([0x400, 0x401, 0x408, 0x409], [1, 2, 3, 4])
        read = np.zeros(16, dtype=np.uint8)
        read[[0, 1, 8, 9]] = [1, 2, 3, 4]
        self.assertEqual(model.compare(range(0x400, 0x410), read), ([], 4))

    def test_wrapped_read_is_checked_by_address(self):
        # A WRAP read returns 0x38-0x3F first, then wraps to 0x30-0x37.
        model = MemoryModel()
        model.write(range(0x30, 0x40), list(range(16)))
        addrs = list(range(0x38, 0x40)) + list(range(0x30, 0x38))
        data = list(range(8, 16)) + list(range(8))
        self.assertEqual(model.compare(addrs, data), ([], 16))

    def test_x_write_forgets_the_byte(self):
        # 0x10 was written as X: its value is unknown, so it isn't checked.
        model = MemoryModel()
        model.write([0x10], [3])
        model.write([0x10, 0x11], [0, 4], x_bytes=[True, False])
        self.assertEqual(model.compare(range(0x10, 0x12), [9, 4]), ([], 1))

    def test_x_read_of_a_written_byte_is_a_mismatch(self):
        # 0x21 was written but reads back as X; 0x22 was never written.
        model = MemoryModel()
        model.write([0x20, 0x21], [5, 6])
        result = model.compare([0x20, 0x21, 0x22], [5, 0, 0],
                               x_bytes=[False, True, True])
        self.assertEqual(result, ([1], 2))


def _cycle(**channels) -> dict:
    """One clock edge: the given channels, every other channel idle."""
    edge = {
        ch: ChannelSample(False, False)
        for ch in ("aw", "w", "b", "ar", "r")
    }
    edge.update(channels)
    return edge


def _fire(*payload) -> ChannelSample:
    return ChannelSample(True, True, payload)


def _wait(*payload) -> ChannelSample:
    return ChannelSample(True, False, payload)


AW_2BEATS = (0x14000, 3, 1, 4, 1)  # addr, id, len, size, burst (INCR)
AR_1BEAT = (0x14000, 5, 0, 4, 1)


class AxiProtocolCheckerTest(unittest.TestCase):

    def _run(self, *edges, finish=True) -> AxiProtocolChecker:
        checker = AxiProtocolChecker("t")
        for edge in edges:
            checker.step(edge)
        if finish:
            checker.finish()
        return checker

    def test_clean_write_and_read_pass(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire(1, 0xFFFF, 0)),
            _cycle(w=_fire(2, 0xFFFF, 1)),
            _cycle(b=_fire(3, 0)),
            _cycle(ar=_fire(*AR_1BEAT)),
            _cycle(r=_fire(9, 5, 0, 1)),
        )
        self.assertEqual(checker.violations, [])
        self.assertEqual(checker.handshakes, 6)

    def test_stall_with_stable_payload_is_fine(self):
        checker = self._run(
            _cycle(ar=_wait(*AR_1BEAT)),
            _cycle(ar=_wait(*AR_1BEAT)),
            _cycle(ar=_fire(*AR_1BEAT)),
            _cycle(r=_fire(9, 5, 0, 1)),
        )
        self.assertEqual(checker.violations, [])

    def test_valid_dropped_before_ready(self):
        checker = self._run(
            _cycle(ar=_wait(*AR_1BEAT)), _cycle(), finish=False
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("ar: VALID dropped before READY", checker.violations[0])

    def test_payload_changed_while_waiting(self):
        moved = (0x14010, ) + AR_1BEAT[1:]
        checker = self._run(
            _cycle(ar=_wait(*AR_1BEAT)),
            _cycle(ar=_wait(*moved)),
            finish=False
        )
        self.assertIn(
            "ar: payload changed while waiting", checker.violations[0]
        )

    def test_wlast_on_wrong_beat(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire(1, 0xFFFF, 1)),
            _cycle(b=_fire(3, 0)),
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("WLAST after 1 beat(s), AWLEN=1", checker.violations[0])

    def test_rlast_on_wrong_beat(self):
        three_beats = (0x14000, 5, 2, 4, 1)
        checker = self._run(
            _cycle(ar=_fire(*three_beats)),
            _cycle(r=_fire(1, 5, 0, 0)),
            _cycle(r=_fire(2, 5, 0, 1)),
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("RLAST after 2 beat(s), ARLEN=2", checker.violations[0])

    def test_responses_need_a_request_with_their_id(self):
        checker = self._run(
            _cycle(b=_fire(7, 0)), _cycle(r=_fire(0, 6, 0, 1)), finish=False
        )
        self.assertEqual(len(checker.violations), 2)
        self.assertIn("B id=7 matches no write", checker.violations[0])
        self.assertIn("R id=6 matches no read", checker.violations[1])

    def test_b_before_wlast_is_a_violation(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire(1, 0xFFFF, 0)),
            _cycle(b=_fire(3, 0)),  # too early: the last W beat is missing
            _cycle(w=_fire(2, 0xFFFF, 1)),
            finish=False,
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("B id=3 matches no write", checker.violations[0])

    def test_r_on_its_ar_edge_is_a_violation(self):
        checker = self._run(
            _cycle(ar=_fire(*AR_1BEAT), r=_fire(9, 5, 0, 1)),
            finish=False,
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("R id=5 matches no read", checker.violations[0])

    def test_b_on_its_wlast_edge_is_a_violation(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire(1, 0xFFFF, 0)),
            _cycle(w=_fire(2, 0xFFFF, 1), b=_fire(3, 0)),
            finish=False,
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("B id=3 matches no write", checker.violations[0])

    def test_earlier_response_with_a_new_request_is_fine(self):
        checker = self._run(
            _cycle(ar=_fire(*AR_1BEAT)),
            _cycle(r=_fire(9, 5, 0, 1), ar=_fire(*AR_1BEAT)),
            _cycle(r=_fire(9, 5, 0, 1)),
        )
        self.assertEqual(checker.violations, [])

    def test_x_on_a_control_field_is_a_violation(self):
        # The monitor passes a field with an X or Z bit as its bit string.
        checker = self._run(
            _cycle(ar=_fire("XXXX", 5, 0, 4, 1)),
            finish=False,
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("ar: X or Z on a control field", checker.violations[0])

    def test_x_data_is_not_a_violation(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire("01XX", 0xFFFF, 0)),
            _cycle(w=_fire(2, 0xFFFF, 1)),
            _cycle(b=_fire(3, 0)),
        )
        self.assertEqual(checker.violations, [])

    def test_x_data_changing_while_waiting_is_a_violation(self):
        checker = self._run(
            _cycle(w=_wait("01XX", 0xFFFF, 1)),
            _cycle(w=_wait("0101", 0xFFFF, 1)),
            finish=False,
        )
        self.assertIn(
            "w: payload changed while waiting", checker.violations[0]
        )

    def test_incr_burst_must_not_cross_4kb(self):
        crossing = (0x14FF0, 1, 1, 4, 1)  # 0x14FF0..0x1500F
        inside = (0x14FE0, 2, 1, 4, 1)  # 0x14FE0..0x14FFF
        checker = self._run(
            _cycle(ar=_fire(*crossing)),
            _cycle(ar=_fire(*inside)),
            finish=False
        )
        self.assertEqual(len(checker.violations), 1)
        self.assertIn("crosses 4 KB", checker.violations[0])

    def test_finish_reports_outstanding_requests(self):
        checker = self._run(
            _cycle(aw=_fire(*AW_2BEATS), w=_fire(1, 0xFFFF, 0)),
            _cycle(w=_fire(2, 0xFFFF, 1)),
            _cycle(ar=_fire(*AR_1BEAT)),
            _cycle(aw=_fire(*AW_2BEATS)),
        )
        self.assertEqual(len(checker.violations), 3)
        self.assertIn("never got a B response", checker.violations[0])
        self.assertIn("never got their last beat", checker.violations[1])
        self.assertIn("don't pair up", checker.violations[2])


class IrqTest(unittest.TestCase):

    def test_mcause_code_is_the_mie_bit(self):
        for name in IRQ_PINS:
            self.assertEqual(MCAUSE[name] >> 31, 1, name)
            self.assertEqual(1 << (MCAUSE[name] & 0x7FFFFFFF), MIE_BIT[name])
        self.assertEqual(MCAUSE["external"], 0x8000000B)

    def test_edges_report_only_changed_pins(self):
        low = {name: 0 for name in IRQ_PINS}
        timer_high = dict(low, timer=1)
        self.assertEqual(irq_edges(low, low, 3), [])
        self.assertEqual(
            irq_edges(low, timer_high, 4), [IrqEvent("timer", 1, 4)]
        )
        self.assertEqual(
            irq_edges(timer_high, low, 9), [IrqEvent("timer", 0, 9)]
        )

    def test_pulse_needs_at_least_one_cycle(self):
        with self.assertRaisesRegex(ValueError, "at least 1"):
            IrqPulseSequence("pulse", "external", 0)
        self.assertEqual(IrqPulseSequence("pulse", "timer", 1).hold_cycles, 1)


class StrobeAddressesTest(unittest.TestCase):

    def test_strobes_offset_from_an_aligned_address(self):
        # The LSU can send AWADDR=0x20000000 with data on lanes 4-7.
        self.assertEqual(
            strobe_addresses(0x20000000, 0x00F0, 16),
            [0x20000004, 0x20000005, 0x20000006, 0x20000007],
        )

    def test_strobes_with_a_gap(self):
        self.assertEqual(
            strobe_addresses(0x20000000, 0x0F0F, 16),
            [0x20000000 + lane for lane in (0, 1, 2, 3, 8, 9, 10, 11)],
        )

    def test_unaligned_beat_uses_its_bus_line(self):
        # The BFM sends AWADDR=0x1006 with data from lane 6.
        self.assertEqual(
            strobe_addresses(0x1006, 0x00C0, 16), [0x1006, 0x1007]
        )

    def test_contiguous_burst_matches_consecutive_addresses(self):
        # A 20-byte BFM write at 0x1008: lanes 8-15, then lanes 0-11.
        beats = zip(beat_addresses(0x1008, 4, 1), (0xFF00, 0x0FFF))
        addrs = [
            addr for beat, strb in beats
            for addr in strobe_addresses(beat, strb, 16)
        ]
        self.assertEqual(addrs, list(range(0x1008, 0x101C)))

    def test_no_strobes_writes_nothing(self):
        self.assertEqual(strobe_addresses(0x1000, 0, 16), [])

    def test_wrap_burst_bytes_follow_the_wrap(self):
        # WRAP, 4 beats of 4 bytes from 0x38: beats 0x38, 0x3C, 0x30, 0x34.
        beats = zip(
            beat_addresses(0x38, 2, 3, BURST_WRAP),
            (0x0F00, 0xF000, 0x000F, 0x00F0),
        )
        addrs = []
        for beat, strb in beats:
            addrs += strobe_addresses(beat, strb, 16)
        self.assertEqual(
            addrs,
            list(range(0x38, 0x40)) + list(range(0x30, 0x38)),
        )

    def test_fixed_burst_bytes_repeat(self):
        # FIXED, 3 beats of 4 bytes at 0x40: every beat writes 0x40-0x43.
        beats = zip(beat_addresses(0x40, 2, 2, BURST_FIXED), (0x000F, ) * 3)
        addrs = []
        for beat, strb in beats:
            addrs += strobe_addresses(beat, strb, 16)
        self.assertEqual(addrs, list(range(0x40, 0x44)) * 3)


class LaneAddressesTest(unittest.TestCase):

    def test_lanes_of_an_unaligned_beat(self):
        # A 4-byte read beat at 0x1006 uses lanes 6-7 of the line at 0x1000.
        lanes = beat_lanes(0x1006, 2, 16)
        self.assertEqual(lane_addresses(0x1006, lanes, 16), [0x1006, 0x1007])

    def test_wrap_read_bytes_follow_the_wrap(self):
        # WRAP, 4 beats of 4 bytes from 0x38: beats 0x38, 0x3C, 0x30, 0x34.
        addrs = []
        for beat in beat_addresses(0x38, 2, 3, BURST_WRAP):
            addrs += lane_addresses(beat, beat_lanes(beat, 2, 16), 16)
        self.assertEqual(
            addrs,
            list(range(0x38, 0x40)) + list(range(0x30, 0x38)),
        )

    def test_fixed_read_bytes_repeat(self):
        # FIXED, 3 beats of 4 bytes at 0x40: every beat reads 0x40-0x43.
        addrs = []
        for beat in beat_addresses(0x40, 2, 2, BURST_FIXED):
            addrs += lane_addresses(beat, beat_lanes(beat, 2, 16), 16)
        self.assertEqual(addrs, list(range(0x40, 0x44)) * 3)


class SplitLanesTest(unittest.TestCase):

    def test_resolved_bus_splits_into_bytes(self):
        lanes = split_lanes(format(0x0102, "0128b"), 16)
        self.assertEqual(lanes, [0x02, 0x01] + [0] * 14)

    def test_lane_with_x_is_none(self):
        bits = "0" * 112 + "XXXXXXXX" + "00000101"
        self.assertEqual(split_lanes(bits, 16), [5, None] + [0] * 14)

    def test_one_z_bit_marks_its_whole_lane(self):
        bits = "0" * 119 + "Z" + "0" * 8  # bit 8, in lane 1
        self.assertEqual(split_lanes(bits, 16), [0, None] + [0] * 14)

    def test_transaction_prints_x_bytes(self):
        txn = AxiTransaction(
            TxnKind.READ,
            0x40,
            np.array([1, 0], dtype=np.uint8),
            x_bytes=np.array([False, True]),
        )
        self.assertIn("data=01xx", str(txn))


def _txn(kind, addr, data, resp=AxiResp.OKAY, x=None) -> AxiTransaction:
    """A monitored transaction on consecutive addresses from `addr`."""
    data = np.array(data, dtype=np.uint8)
    addrs = np.arange(addr, addr + len(data), dtype=np.int64)
    x_bytes = np.array(x if x else [False] * len(data), dtype=bool)
    return AxiTransaction(
        kind, addr, data, byte_addrs=addrs, x_bytes=x_bytes, resp=resp
    )


class AxiMemoryScoreboardTest(unittest.TestCase):

    def test_error_response_to_memory_fails(self):
        # A legal DTCM write answered with SLVERR must not pass silently.
        board = AxiMemoryScoreboard("t")
        board.observe(_txn(TxnKind.WRITE, 0x100, [1, 2], AxiResp.SLVERR))
        with self.assertRaisesRegex(AssertionError, "1 error response"):
            board.check_phase()

    def test_mmio_accesses_are_skipped(self):
        board = AxiMemoryScoreboard("t", mmio_base=0x30000)
        board.observe(_txn(TxnKind.WRITE, 0x30008, [1], AxiResp.SLVERR))
        board.observe(_txn(TxnKind.WRITE, 0x100, [7]))
        board.observe(_txn(TxnKind.READ, 0x100, [7]))
        board.check_phase()
        self.assertEqual((board.mmio_skipped, board.checked_bytes), (1, 1))

    def test_no_mmio_region_checks_every_address(self):
        board = AxiMemoryScoreboard("t", mmio_base=None)
        board.observe(_txn(TxnKind.WRITE, 0x20000000, [5]))
        board.observe(_txn(TxnKind.READ, 0x20000000, [5]))
        board.check_phase()
        self.assertEqual((board.mmio_skipped, board.checked_bytes), (0, 1))

    def test_check_phase_checks_queued_transactions(self):
        # Published but not yet seen by _run(): check_phase must catch it.
        board = AxiMemoryScoreboard("t")
        board.analysis_export.put_nowait(_txn(TxnKind.WRITE, 0x100, [1]))
        board.analysis_export.put_nowait(_txn(TxnKind.READ, 0x100, [9]))
        with self.assertRaisesRegex(AssertionError, "1 read mismatch"):
            board.check_phase()

    def test_x_read_of_written_data_fails(self):
        board = AxiMemoryScoreboard("t")
        board.observe(_txn(TxnKind.WRITE, 0x100, [1, 2]))
        board.observe(_txn(TxnKind.READ, 0x100, [1, 0], x=[False, True]))
        with self.assertRaisesRegex(AssertionError, "first at 0x101"):
            board.check_phase()


if __name__ == "__main__":
    unittest.main()
