#ifndef SW_OPT_LITERT_MICRO_ADD_H_
#define SW_OPT_LITERT_MICRO_ADD_H_

#include "tensorflow/lite/micro/micro_common.h"

namespace coralnpu_v2::opt::litert_micro {

// ADD of same-shape int8 tensors on RVV, bit-exact with TFLM reference kernel
// Broadcasts and other types use reference kernel
TFLMRegistration Register_ADD();

}  // namespace coralnpu_v2::opt::litert_micro

#endif  // SW_OPT_LITERT_MICRO_ADD_H_
