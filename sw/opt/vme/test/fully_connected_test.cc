#include "sw/opt/vme/fully_connected.h"

#include <cstdint>

#include "sw/opt/test/kernel_cases.h"
#include "sw/opt/test/kernel_runner.h"
#include "tensorflow/lite/micro/kernels/fully_connected.h"
#include "tensorflow/lite/micro/test_helpers.h"

namespace {

using coralnpu_v2::opt::vme::Register_FULLY_CONNECTED;
using tflite::testing::CreateQuantizedTensor;
using tflite::testing::IntArrayFromInts;

// Prepare fails if packed weights do not fit the arena, instead of leaving op to the reference,
// which does fit
int TestArena(const TFLMRegistration &registration, bool fits) {
  alignas(16) static uint8_t arena[8 * 1024];
  static int8_t zeros[64 * 256];
  int input_dims[]       = {2, 1, 256};
  int filter_dims[]      = {2, 64, 256};
  int output_dims[]      = {2, 1, 64};
  TfLiteTensor tensors[] = {
      CreateQuantizedTensor(zeros, IntArrayFromInts(input_dims), 0.5f),
      CreateQuantizedTensor(zeros, IntArrayFromInts(filter_dims), 0.5f),
      CreateQuantizedTensor(zeros, IntArrayFromInts(output_dims), 0.5f),
  };
  tensors[1].allocation_type        = kTfLiteMmapRo;
  int inputs[]                      = {3, 0, 1, -1};
  int outputs[]                     = {1, 2};
  TfLiteFullyConnectedParams params = {};
  KernelRunner runner(registration, tensors, IntArrayFromInts(inputs), IntArrayFromInts(outputs),
                      &params, arena, sizeof(arena));
  const bool prepared = runner.InitAndPrepare() == kTfLiteOk;
  Log("fully connected 256 -> 64 in 8 KB arena: prepare %s\n", prepared ? "succeeded" : "failed");
  return prepared != fits;
}

int TestCase(Rng &rng, const FullyConnectedCase &c) {
  const bool faster = c.rows * c.depth * c.channels > 16;  // setup costs more
  return TestFullyConnected(rng, c, Register_FULLY_CONNECTED(/*pack_weights=*/true), faster) +
         TestFullyConnected(rng, c, Register_FULLY_CONNECTED(/*pack_weights=*/false), faster);
}

}  // namespace

int main() {
  Rng rng(3);
  const int failures = TestArena(tflite::Register_FULLY_CONNECTED(), true) +
                       TestArena(Register_FULLY_CONNECTED(), true) +
                       TestArena(Register_FULLY_CONNECTED(true), false) +
                       TestFullyConnectedShapes(rng, TestCase);
  Log("fully_connected_test: %d failing cases\n", failures);
  return failures;
}
