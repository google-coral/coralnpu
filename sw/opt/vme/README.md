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

Weights are read in place. `Prepare` only copies the last `channels % 32` output channels to the
persistent arena, or all of them if the weights per channel are no multiple of 8. Depthwise weights
are always copied, as they have to be transposed.

`Register_CONV_2D(/*pack_weights=*/true)` and `Register_FULLY_CONNECTED(/*pack_weights=*/true)` are
faster, as they load packed weights in half the bus transfers. The persistent arena then needs room
for a copy of all weights, with output channels rounded up to a multiple of 16 and weights per
channel to one of 8. `AllocateTensors` fails if it does not fit.

Convolutions need scratch for a band of about 8 output rows of padded input, and for 32 or 64 rows
of gathered input windows (`Im2col`) unless `GemmBlock` can read all of them in place. The windows
can take more than the RVV kernel's scratch, e.g. 73,728 bytes for a 3x3 filter on 256 channels.
They are kept as blocks without them hold fewer pixels and load all weights more often, which made
two models 6 to 14% slower with weights in external memory.

Depthwise convolutions run on the VME only with one input channel, others use
`//sw/opt/litert-micro:depthwise_conv`. Other ops the kernels do not cover fall back to TFLM's
reference kernels.

## Tests

```sh
bazel test //sw/opt/vme/test:all
```

Tests run with CoralFlow on `npusim`. Their `nexus_fpga` targets are manual as they need the board,
and their `verilator` targets as they take tens of minutes.
