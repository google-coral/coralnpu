// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#include "sw/coralnpu_sim/spike_simulator.h"

#include <cstdint>
#include <cstdlib>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "gtest/gtest.h"
#include "sw/coralnpu_sim/spike_cosim_dpi.h"
#include "tools/cpp/runfiles/runfiles.h"

using bazel::tools::cpp::runfiles::Runfiles;
using coralnpu::sim::SpikeSimulator;
using coralnpu::sim::SpikeSimulatorOptions;

namespace {

std::string GetTestElfPath() {
  std::string error;
  std::unique_ptr<Runfiles> runfiles(Runfiles::CreateForTest(&error));
  if (runfiles != nullptr) {
    std::string path =
        runfiles->Rlocation("coralnpu_hw/tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf");
    if (!path.empty()) {
      return path;
    }
  }
  const char *srcdir = std::getenv("TEST_SRCDIR");
  if (srcdir != nullptr) {
    return std::string(srcdir) + "/coralnpu_hw/tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf";
  }
  return "tests/cocotb/rvv/arithmetics/rvv_add_int8_m1.elf";
}

TEST(SpikeSimulatorTest, InitializesWithDefaultOptions) {
  SpikeSimulator sim;
  EXPECT_EQ(sim.GetCycleCount(), 0);
  EXPECT_FALSE(sim.IsHalted());
  EXPECT_FALSE(sim.IsMemTracingEnabled());
}

TEST(SpikeSimulatorTest, GprReadWriteAndX0Invariant) {
  SpikeSimulator sim;

  // x0 and zero are hardwired to 0
  sim.WriteRegister("x0", 0x12345678);
  EXPECT_EQ(sim.ReadRegister("x0"), 0);

  sim.WriteRegister("zero", 0x87654321);
  EXPECT_EQ(sim.ReadRegister("zero"), 0);
  EXPECT_EQ(sim.ReadRegister("x0"), 0);

  // Malformed register names should return 0 / not match
  EXPECT_EQ(sim.ReadRegister("x1foo"), 0);
  EXPECT_EQ(sim.ReadRegister("f1foo"), 0);

  // Write and read GPRs
  sim.WriteRegister("x1", 0xDEADBEEF);
  EXPECT_EQ(sim.ReadRegister("x1"), 0xDEADBEEF);

  sim.WriteRegister("ra", 0xCAFEBABE);
  EXPECT_EQ(sim.ReadRegister("x1"), 0xCAFEBABE);
  EXPECT_EQ(sim.ReadRegister("ra"), 0xCAFEBABE);

  sim.WriteRegister("x10", 0x12344321);
  EXPECT_EQ(sim.ReadRegister("x10"), 0x12344321);
  EXPECT_EQ(sim.ReadRegister("a0"), 0x12344321);
}

TEST(SpikeSimulatorTest, FprReadWrite) {
  SpikeSimulator sim;

  sim.WriteRegister("f0", 0x3F800000);  // 1.0f in IEEE 754
  EXPECT_EQ(sim.ReadRegister("f0") & 0xFFFFFFFFULL, 0x3F800000);

  sim.WriteRegister("fa0", 0x40000000);  // 2.0f
  EXPECT_EQ(sim.ReadRegister("f10") & 0xFFFFFFFFULL, 0x40000000);
}

TEST(SpikeSimulatorTest, CsrReadWrite) {
  SpikeSimulator sim;

  // Standard CSRs: enable FS (floating point) in mstatus (bits 14:13 = 0x6000)
  sim.WriteRegister("mstatus", 0x6000);
  EXPECT_EQ(sim.ReadRegister("mstatus") & 0x6000, 0x6000);

  // Float CSRs (valid now that FS is enabled)
  sim.WriteRegister("fcsr", 0x7);
  EXPECT_EQ(sim.ReadRegister("fcsr"), 0x7);

  sim.WriteRegister("fflags", 0x1);
  EXPECT_EQ(sim.ReadRegister("fflags"), 0x1);

  sim.WriteRegister("frm", 0x2);
  EXPECT_EQ(sim.ReadRegister("frm"), 0x2);

  // Unknown CSR returns 0 without crashing
  EXPECT_EQ(sim.ReadRegister("unknown_csr_xyz"), 0);
  sim.WriteRegister("unknown_csr_xyz", 0x123);  // Should not crash
}

TEST(SpikeSimulatorTest, MtvecDirectModeOnly) {
  SpikeSimulator sim;

  // Verify that mtvec only supports Direct trap mode (MODE=0, bits [1:0] == 00).
  // Writing values with non-zero MODE bits (e.g. 0x1 for Vectored mode, 0x3 for reserved)
  // must be masked to 0 per RISC-V Privileged Architecture Specification (Section 3.1.7)
  // for implementations that do not support Vectored trap mode.
  sim.WriteRegister("mtvec", 0x10001);
  EXPECT_EQ(sim.ReadRegister("mtvec"), 0x10000);

  sim.WriteRegister("mtvec", 0x20003);
  EXPECT_EQ(sim.ReadRegister("mtvec"), 0x20000);

  // Verify that after Reset(), the direct mode WARL invariant is preserved.
  sim.Reset();
  sim.WriteRegister("mtvec", 0x30001);
  EXPECT_EQ(sim.ReadRegister("mtvec"), 0x30000);
}

TEST(SpikeSimulatorTest, McountinhibitWarlAndCounterGating) {
  SpikeSimulator sim;

  // Reset value must be 0, and writing all ones must WARL-mask to 0x5 (CY | IR).
  EXPECT_EQ(sim.ReadRegister("mcountinhibit"), 0u);
  sim.WriteRegister("mcountinhibit", 0xFFFFFFFFu);
  EXPECT_EQ(sim.ReadRegister("mcountinhibit"), 0x5u);

  // Execute instructions at ITCM 0x100 with CY=1, IR=0 (0x1): mcycle freezes, minstret advances.
  const uint32_t kBase = 0x00000100u;
  for (uint32_t i = 0; i < 8; ++i) {
    sim.WriteWord(kBase + 4 * i, 0x00000013u);  // nop (addi x0, x0, 0)
  }
  sim.WriteRegister("pc", kBase);
  sim.WriteRegister("mcountinhibit", 0x1u);
  uint64_t cy0 = sim.ReadRegister("mcycle");
  uint64_t ir0 = sim.ReadRegister("minstret");
  ASSERT_EQ(sim.Step(4), 4);
  EXPECT_EQ(sim.ReadRegister("mcycle"), cy0);
  EXPECT_EQ(sim.ReadRegister("minstret"), ir0 + 4);

  // Switch to CY=0, IR=1 (0x4): minstret freezes, mcycle advances.
  sim.WriteRegister("mcountinhibit", 0x4u);
  uint64_t cy1 = sim.ReadRegister("mcycle");
  uint64_t ir1 = sim.ReadRegister("minstret");
  ASSERT_EQ(sim.Step(4), 4);
  EXPECT_EQ(sim.ReadRegister("mcycle"), cy1 + 4);
  EXPECT_EQ(sim.ReadRegister("minstret"), ir1);

  // Verify WARL mask persists across Reset().
  sim.Reset();
  EXPECT_EQ(sim.ReadRegister("mcountinhibit"), 0u);
  sim.WriteRegister("mcountinhibit", 0xFFFFFFFFu);
  EXPECT_EQ(sim.ReadRegister("mcountinhibit"), 0x5u);
}

TEST(SpikeSimulatorTest, ZicntrShadowAliasesAndTimeTrap) {
  SpikeSimulator sim;

  // Freeze counters via mcountinhibit (0x5) and write distinct 64-bit patterns.
  sim.WriteRegister("mcountinhibit", 0x5u);
  sim.WriteRegister("mcycle", 0x55667788u);
  sim.WriteRegister("mcycleh", 0x11223344u);
  sim.WriteRegister("minstret", 0xDDEEFF00u);
  sim.WriteRegister("minstreth", 0x99AABBCCu);

  // Trap handler at 0x200:
  //   csrr x29, mcause      (0x34202EF3)
  //   addi x30, x30, 1      (0x001F0F13)
  //   csrr x31, mepc        (0x34102FF3)
  //   addi x31, x31, 4      (0x004F8F93)
  //   csrw mepc, x31        (0x341F9073)
  //   mret                  (0x30200073)
  const uint32_t kHandler        = 0x00000200u;
  const uint32_t handler_insns[] = {
      0x34202EF3u, 0x001F0F13u, 0x34102FF3u, 0x004F8F93u, 0x341F9073u, 0x30200073u,
  };
  for (size_t i = 0; i < 6; ++i) {
    sim.WriteWord(kHandler + 4 * i, handler_insns[i]);
  }
  sim.WriteRegister("mtvec", kHandler);
  sim.WriteRegister("x30", 0u);

  // Program at 0x100:
  //   rdcycle x5            (0xC00022F3)
  //   rdcycleh x6           (0xC8002373)
  //   rdinstret x7          (0xC02023F3)
  //   rdinstreth x28        (0xC8202E73)
  //   csrw cycle, x5        (0xC0029073) -> illegal instruction trap 1
  //   rdtime x5             (0xC01022F3) -> illegal instruction trap 2
  //   rdtimeh x5            (0xC81022F3) -> illegal instruction trap 3
  const uint32_t kProg        = 0x00000100u;
  const uint32_t prog_insns[] = {
      0xC00022F3u, 0xC8002373u, 0xC02023F3u, 0xC8202E73u, 0xC0029073u, 0xC01022F3u, 0xC81022F3u,
  };
  for (size_t i = 0; i < 7; ++i) {
    sim.WriteWord(kProg + 4 * i, prog_insns[i]);
  }
  sim.WriteRegister("pc", kProg);

  // 4 shadow reads retire in 4 steps without trapping.
  ASSERT_EQ(sim.Step(4), 4);
  EXPECT_EQ(sim.ReadRegister("x30"), 0u);
  EXPECT_EQ(sim.ReadRegister("x5"), 0x55667788u);
  EXPECT_EQ(sim.ReadRegister("x6"), 0x11223344u);
  EXPECT_EQ(sim.ReadRegister("x7"), 0xDDEEFF00u);
  EXPECT_EQ(sim.ReadRegister("x28"), 0x99AABBCCu);

  // Each trapping instruction takes 1 trap step + 6 handler steps = 7 steps (21 total).
  for (uint32_t expected_traps = 1; expected_traps <= 3; ++expected_traps) {
    ASSERT_EQ(sim.Step(7), 7);
    EXPECT_EQ(sim.ReadRegister("x29"), 2u);
    EXPECT_EQ(sim.ReadRegister("x30"), expected_traps);
  }
  EXPECT_EQ(sim.ReadRegister("mcycle"), 0x55667788u);
}

TEST(SpikeSimulatorTest, VectorRegisterReadWrite128Bit) {
  SpikeSimulator sim;

  uint32_t write_words[4] = {0x11111111, 0x22222222, 0x33333333, 0x44444444};
  EXPECT_TRUE(sim.WriteVectorRegister(1, write_words));

  uint32_t read_words[4] = {0};
  EXPECT_TRUE(sim.ReadVectorRegister(1, read_words));

  for (int i = 0; i < 4; ++i) {
    EXPECT_EQ(read_words[i], write_words[i]) << "Mismatch at word " << i;
  }

  // Out of range indices
  EXPECT_FALSE(sim.ReadVectorRegister(-1, read_words));
  EXPECT_FALSE(sim.ReadVectorRegister(32, read_words));
  EXPECT_FALSE(sim.WriteVectorRegister(-1, write_words));
  EXPECT_FALSE(sim.WriteVectorRegister(32, write_words));
}

TEST(SpikeSimulatorTest, MemoryReadWrite) {
  SpikeSimulator sim;
  uint64_t test_addr = 0x00001000;  // Inside ITCM region

  sim.WriteWord(test_addr, 0xAABBCCDD);
  uint32_t read_word = 0;
  EXPECT_TRUE(sim.ReadMemory(test_addr, &read_word, sizeof(read_word)));
  EXPECT_EQ(read_word, 0xAABBCCDD);

  sim.WritePtr(test_addr + 8, 0x1234567887654321ULL);
  uint32_t read_ptr = 0;
  EXPECT_TRUE(sim.ReadMemory(test_addr + 8, &read_ptr, sizeof(read_ptr)));
  EXPECT_EQ(read_ptr, 0x87654321);
}

TEST(SpikeSimulatorTest, LoadProgramWithNulloptUsesElfEntry) {
  SpikeSimulator sim;
  std::string elf_path = GetTestElfPath();

  ASSERT_TRUE(sim.LoadProgram(elf_path, std::nullopt));
  // rvv_add_int8_m1 has entry point at 0x00000000
  EXPECT_EQ(sim.GetPC(), 0x00000000);
}

TEST(SpikeSimulatorTest, LoadProgramWithExplicitZeroEntryPoint) {
  SpikeSimulator sim;
  std::string elf_path = GetTestElfPath();

  ASSERT_TRUE(sim.LoadProgram(elf_path, 0x00000000));
  EXPECT_EQ(sim.GetPC(), 0x00000000);
}

TEST(SpikeSimulatorTest, LoadProgramWithCustomEntryPoint) {
  SpikeSimulator sim;
  std::string elf_path = GetTestElfPath();

  ASSERT_TRUE(sim.LoadProgram(elf_path, 0x00000040));
  EXPECT_EQ(sim.GetPC(), 0x00000040);
}

TEST(SpikeSimulatorTest, LoadProgramFailsOnInvalidFile) {
  SpikeSimulator sim;
  EXPECT_FALSE(sim.LoadProgram("/path/does/not/exist.elf"));
}

TEST(SpikeSimulatorTest, StepExecutesInstructionsAndTracksCycleCount) {
  SpikeSimulator sim;
  std::string elf_path = GetTestElfPath();
  ASSERT_TRUE(sim.LoadProgram(elf_path));

  EXPECT_EQ(sim.GetCycleCount(), 0);
  int stepped = sim.Step(5);
  EXPECT_EQ(stepped, 5);
  EXPECT_EQ(sim.GetCycleCount(), 5);

  stepped = sim.Step(10);
  EXPECT_EQ(stepped, 10);
  EXPECT_EQ(sim.GetCycleCount(), 15);
}

TEST(SpikeSimulatorTest, StepReturnsExecutedCountOnHalt) {
  SpikeSimulator sim;
  std::string elf_path = GetTestElfPath();
  ASSERT_TRUE(sim.LoadProgram(elf_path));

  // Run until halt or up to a maximum step limit
  int total_executed = 0;
  while (!sim.IsHalted() && total_executed < 10000) {
    int s = sim.Step(100);
    if (s == 0)
      break;
    total_executed += s;
  }

  EXPECT_TRUE(sim.IsHalted());
  // When already halted, Step(10) must return 0, not 10!
  int step_after_halt = sim.Step(10);
  EXPECT_EQ(step_after_halt, 0);
}

TEST(SpikeDpiTest, InitLoadStepAndFiniLifecycle) {
  EXPECT_EQ(spike_init(), 0);
  std::string elf_path = GetTestElfPath();

  // Test loading with nullopt (has_entry_point = 0)
  EXPECT_EQ(spike_load_program(elf_path.c_str(), 0, 0), 0);
  uint32_t pc = 0xFFFFFFFF;
  EXPECT_EQ(spike_get_register("pc", &pc), 0);
  EXPECT_EQ(pc, 0x00000000);

  // Test stepping
  EXPECT_EQ(spike_step(1), 0);

  // Test register access
  EXPECT_EQ(spike_set_register("x3", 0x42), 0);
  uint32_t x3 = 0;
  EXPECT_EQ(spike_get_register("x3", &x3), 0);
  EXPECT_EQ(x3, 0x42);

  // Test vector register access
  svLogicVecVal vec_val[4];
  EXPECT_EQ(spike_get_vector_register("v0", vec_val), 0);

  // Test reset
  EXPECT_EQ(spike_reset(), 0);

  // Test fini
  EXPECT_EQ(spike_fini(), 0);
  // After fini, step should fail gracefully
  EXPECT_EQ(spike_step(1), -1);
  EXPECT_TRUE(spike_is_halted());
}

TEST(SpikeDpiTest, LoadProgramWithCustomEntryViaDpi) {
  EXPECT_EQ(spike_init(), 0);
  std::string elf_path = GetTestElfPath();

  // Load with has_entry_point = 1 and custom entry 0x80
  EXPECT_EQ(spike_load_program(elf_path.c_str(), 0x00000080, 1), 0);
  uint32_t pc = 0;
  EXPECT_EQ(spike_get_register("pc", &pc), 0);
  EXPECT_EQ(pc, 0x00000080);

  EXPECT_EQ(spike_fini(), 0);
}

TEST(SpikeDpiTest, RobustnessAndNullSafety) {
  EXPECT_EQ(spike_init(), 0);

  // Null pointers should return error (-1) and not crash
  EXPECT_EQ(spike_load_program(nullptr, 0, 0), -1);
  EXPECT_EQ(spike_get_register(nullptr, nullptr), -1);
  uint32_t val = 0;
  EXPECT_EQ(spike_get_register(nullptr, &val), -1);
  EXPECT_EQ(spike_get_register("x1", nullptr), -1);
  EXPECT_EQ(spike_set_register(nullptr, 10), -1);

  // Step 0 should return 0 (success, no-op)
  EXPECT_EQ(spike_step(0), 0);

  svLogicVecVal vec_val[4];
  EXPECT_EQ(spike_get_vector_register(nullptr, vec_val), -1);
  EXPECT_EQ(spike_get_vector_register("v1", nullptr), -1);
  EXPECT_EQ(spike_get_vector_register("invalid_v", vec_val), -1);
  EXPECT_EQ(spike_get_vector_register("v99", vec_val), -1);
  EXPECT_EQ(spike_get_vector_register("v1extra", vec_val), -1);

  EXPECT_EQ(spike_fini(), 0);
}

TEST(SpikeSimulatorTest, MemTracingDisabledByDefaultAndOptIn) {
  std::string elf_path = GetTestElfPath();

  // 1. Default options: memory tracing is disabled and records no transactions.
  {
    SpikeSimulator sim;
    EXPECT_FALSE(sim.IsMemTracingEnabled());
    ASSERT_TRUE(sim.LoadProgram(elf_path));
    int steps = 0;
    while (!sim.IsHalted() && steps < 5000) {
      ASSERT_EQ(sim.Step(1), 1);
      EXPECT_TRUE(sim.GetLastStepMemWrites().empty());
      EXPECT_TRUE(sim.GetLastStepMemReads().empty());
      steps++;
    }
    EXPECT_TRUE(sim.IsHalted());
  }

  // 2. Explicit opt-in: load and store transactions are recorded.
  {
    SpikeSimulatorOptions opts;
    opts.enable_mem_tracing = true;
    SpikeSimulator sim(opts);
    EXPECT_TRUE(sim.IsMemTracingEnabled());
    ASSERT_TRUE(sim.LoadProgram(elf_path));
    int steps       = 0;
    size_t n_reads  = 0;
    size_t n_writes = 0;
    while (!sim.IsHalted() && steps < 5000) {
      ASSERT_EQ(sim.Step(1), 1);
      for (const auto &r : sim.GetLastStepMemReads()) {
        EXPECT_NE(r.mask, 0);
        n_reads++;
      }
      for (const auto &w : sim.GetLastStepMemWrites()) {
        EXPECT_NE(w.mask, 0);
        n_writes++;
      }
      steps++;
    }
    EXPECT_TRUE(sim.IsHalted());
    EXPECT_GT(n_reads, 0u);
    EXPECT_GT(n_writes, 0u);
  }
}

TEST(SpikeDpiTest, MemTracingSwitchViaDpi) {
  std::string elf_path = GetTestElfPath();

  // Default DPI init leaves memory tracing off.
  ASSERT_EQ(spike_init(), 0);
  ASSERT_EQ(spike_load_program(elf_path.c_str(), 0, 0), 0);
  int steps = 0;
  while (!spike_is_halted() && steps < 5000) {
    ASSERT_EQ(spike_step(1), 0);
    uint32_t nw = 0;
    uint32_t nr = 0;
    ASSERT_EQ(spike_get_num_mem_writes(&nw), 0);
    ASSERT_EQ(spike_get_num_mem_reads(&nr), 0);
    EXPECT_EQ(nw, 0u);
    EXPECT_EQ(nr, 0u);
    steps++;
  }
  EXPECT_EQ(spike_fini(), 0);

  // Enabling via spike_set_mem_tracing(1) records reads and writes.
  ASSERT_EQ(spike_set_mem_tracing(1), 0);
  ASSERT_EQ(spike_init(), 0);
  ASSERT_EQ(spike_load_program(elf_path.c_str(), 0, 0), 0);
  steps                 = 0;
  uint32_t total_writes = 0;
  uint32_t total_reads  = 0;
  while (!spike_is_halted() && steps < 5000) {
    ASSERT_EQ(spike_step(1), 0);
    uint32_t nw = 0;
    uint32_t nr = 0;
    ASSERT_EQ(spike_get_num_mem_writes(&nw), 0);
    ASSERT_EQ(spike_get_num_mem_reads(&nr), 0);
    total_writes += nw;
    total_reads += nr;
    steps++;
  }
  EXPECT_GT(total_writes, 0u);
  EXPECT_GT(total_reads, 0u);
  EXPECT_EQ(spike_fini(), 0);
}

}  // namespace
