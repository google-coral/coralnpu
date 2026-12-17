#include "sw/opt/vme/fully_connected.h"

#include "sw/opt/test/kernel_cases.h"
#include "sw/opt/test/test_util.h"

namespace {

using coralnpu_v2::opt::vme::Register_FULLY_CONNECTED;

int TestCase(Rng &rng, const FullyConnectedCase &c) {
  const bool faster = c.rows * c.depth * c.channels > 16;  // setup costs more
  return TestFullyConnected(rng, c, Register_FULLY_CONNECTED(), faster);
}

}  // namespace

int main() {
  Rng rng(3);
  const int failures = TestFullyConnectedShapes(rng, TestCase);
  Log("fully_connected_test: %d failing cases\n", failures);
  return failures;
}
