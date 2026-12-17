// Runs a test ELF on Spike with the Zvt extensions, prints its test_log and passes when main
// returned 0
#include <cinttypes>
#include <cstdio>
#include <fstream>
#include <iterator>
#include <vector>

#include "sw/coralnpu_sim/spike_simulator.h"
#include "sw/opt/vme/test/test_log.h"
#include "tests/verilator_sim/elf.h"

int main(int argc, char **argv) {
  if (argc != 2) {
    fprintf(stderr, "usage: %s <elf>\n", argv[0]);
    return 2;
  }
  coralnpu::sim::SpikeSimulatorOptions options;
  // Highmem ITCM and DTCM, as built with 1024 KB TCMs
  options.memory_regions = {{0x0, 0x100000}, {0x100000, 0x100000}};
  coralnpu::sim::SpikeSimulator sim(options);
  if (!sim.LoadProgram(argv[1])) {
    return 2;
  }
  std::ifstream file(argv[1], std::ios::binary);
  const std::vector<uint8_t> elf((std::istreambuf_iterator<char>(file)), {});
  uint64_t log_address = 0;
  uint64_t ret_address = 0;
  if (!LookupSymbol(elf.data(), "test_log", &log_address) ||
      !LookupSymbol(elf.data(), "_ret", &ret_address)) {
    fprintf(stderr, "%s: no test_log or _ret symbol\n", argv[1]);
    return 2;
  }
  // The VME resets mstatus.MS to Initial, Spike to Off, which traps matrix instructions
  sim.WriteRegister("mstatus", sim.ReadRegister("mstatus") | 1u << 29);

  constexpr uint64_t kMaxSteps = 1'000'000'000;
  uint64_t steps               = 0;
  while (!sim.IsHalted() && steps < kMaxSteps) {
    steps += sim.Step(1 << 20);
  }

  char log[kTestLogBytes];
  sim.ReadMemory(log_address, log, sizeof(log));
  log[sizeof(log) - 1] = '\0';
  fputs(log, stdout);
  uint32_t ret = 0;
  sim.ReadMemory(ret_address, &ret, sizeof(ret));
  printf("%" PRIu64 " instructions, main returned 0x%" PRIx32 "\n", steps, ret);
  // The CRT sets _ret to this before main, so main trapped or never finished
  if (ret == 0x0badd00d) {
    printf("pc 0x%" PRIx64 " mcause 0x%" PRIx64 " mepc 0x%" PRIx64 " mtval 0x%" PRIx64 "\n",
           sim.GetPC(), sim.ReadRegister("mcause"), sim.ReadRegister("mepc"),
           sim.ReadRegister("mtval"));
  }
  return sim.IsHalted() && ret == 0 ? 0 : 1;
}
