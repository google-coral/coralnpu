# VME kernels for LiteRT Micro

Int8 `FULLY_CONNECTED` kernel that runs on the CoralNPU matrix unit (VME), bit-exact with TFLM's
reference kernel. It only runs on cores built with the VME (`VmeCoreMini`).

## Usage

Register the kernel in place of TFLM's and depend on `//sw/opt/vme:fully_connected`:

```cpp
#include "sw/opt/vme/fully_connected.h"

tflite::MicroMutableOpResolver<1> ops;
ops.AddFullyConnected(coralnpu_v2::opt::vme::Register_FULLY_CONNECTED());
```

Ops the kernel does not cover fall back to TFLM's reference kernel.

## Tests

```sh
bazel test //sw/opt/vme/test:all
```

Tests run with CoralFlow on `npusim`. Their `nexus_fpga` targets are manual as they need the board,
and their `verilator` targets as they take tens of minutes.
