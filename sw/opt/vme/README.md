# VME kernels for LiteRT Micro

Int8 kernels that run on the CoralNPU matrix unit (VME), bit-exact with TFLM's reference kernels.
They only run on cores built with the VME (`VmeCoreMini`).

## Tests

```sh
bazel test //sw/opt/vme/test:all
```

Tests run with CoralFlow on `npusim`. Their `nexus_fpga` targets are manual as they need the board,
and their `verilator` targets as they take tens of minutes.
