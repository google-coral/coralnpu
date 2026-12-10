#include "sw/opt/test/kernel_cases.h"
#include "sw/opt/vme/conv.h"

namespace {

int TestCase(Rng &rng, const DepthwiseConvCase &c) {
  // sw/opt runs several input channels and rounds differently from TFLM
  const bool vme = c.in_c == 1;
  return TestDepthwiseConv(rng, c, coralnpu_v2::opt::vme::Register_DEPTHWISE_CONV_2D(),
                           /*expect_faster=*/vme, /*tolerance=*/vme ? 0 : 1);
}

}  // namespace

int main() {
  Rng rng(4);
  const int failures = TestDepthwiseShapes(rng, TestCase);
  Log("depthwise_conv_test: %d failing cases\n", failures);
  return failures;
}
