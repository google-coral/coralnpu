# VME kernels for LiteRT Micro

Int8 kernels that run on the CoralNPU matrix unit (VME), bit-exact with TFLM's reference kernels.
They only run on cores built with the VME (`VmeCoreMini`).

## Tests

```sh
bazel test //sw/opt/vme/test:all
```

Tests run on Spike with the Zvt extensions, building Spike needs `dtc` (device-tree-compiler) on
the PATH.
