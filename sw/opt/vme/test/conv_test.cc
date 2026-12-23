#include "sw/opt/vme/conv.h"

#include "sw/opt/test/kernel_cases.h"
#include "sw/opt/test/test_util.h"

namespace {

int TestCase(Rng &rng, const ConvCase &c) {
  const bool faster = c.constant_weights && c.groups == 1;
  int failures      = 0;
  for (const bool pack_weights : {true, false}) {
    failures += TestConv(rng, c, coralnpu_v2::opt::vme::Register_CONV_2D(pack_weights), faster);
  }
  return failures;
}

}  // namespace

int main() {
  Rng rng(2);
  const int failures = TestConvShapes(rng, TestCase) + TestRandomConvs(rng, 40, TestCase);
  Log("conv_test: %d failing cases\n", failures);
  return failures;
}
