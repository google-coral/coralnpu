# VME kernels for LiteRT Micro

Int8 `CONV_2D`, `DEPTHWISE_CONV_2D` and `FULLY_CONNECTED` kernels that run on the CoralNPU matrix
unit (VME), bit-exact with TFLM's reference kernels. Only depthwise convolutions with several input
channels can be off by one, as they run on the RVV instead. They only run on cores built with the
VME (`VmeCoreMini`).

## Usage

Register the kernels in place of TFLM's and depend on `//sw/opt/vme:conv` and
`//sw/opt/vme:fully_connected`:

```cpp
#include "sw/opt/vme/conv.h"
#include "sw/opt/vme/fully_connected.h"

tflite::MicroMutableOpResolver<3> ops;
ops.AddConv2D(coralnpu_v2::opt::vme::Register_CONV_2D());
ops.AddDepthwiseConv2D(coralnpu_v2::opt::vme::Register_DEPTHWISE_CONV_2D());
ops.AddFullyConnected(coralnpu_v2::opt::vme::Register_FULLY_CONNECTED());
```

Depthwise convolutions run on the VME only with one input channel, others use
`//sw/opt/litert-micro:depthwise_conv`. Other ops the kernels do not cover fall back to TFLM's
reference kernels.

## Tests

```sh
bazel test //sw/opt/vme/test:all
```

Tests run with CoralFlow on `npusim`. Their `nexus_fpga` targets are manual as they need the board,
and their `verilator` targets as they take tens of minutes.
