#ifndef SW_OPT_VME_CONV_H_
#define SW_OPT_VME_CONV_H_

#include "tensorflow/lite/micro/micro_common.h"

namespace coralnpu_v2::opt::vme {

// CONV_2D with int8 input and constant int8 weights as im2col and GEMM
// Grouped convolutions and other types use TFLM reference kernel
// Packed weights are faster, but take a second copy in the persistent arena, see README.md
TFLMRegistration Register_CONV_2D(bool pack_weights = false);

// DEPTHWISE_CONV_2D with one int8 input channel and constant int8 weights as equivalent CONV_2D
// Others use sw/opt RVV depthwise kernel
TFLMRegistration Register_DEPTHWISE_CONV_2D();

}  // namespace coralnpu_v2::opt::vme

#endif  // SW_OPT_VME_CONV_H_
