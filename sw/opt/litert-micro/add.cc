#include "sw/opt/litert-micro/add.h"

#include <riscv_vector.h>

#include "tensorflow/lite/micro/kernels/add.h"
#include "tensorflow/lite/micro/kernels/kernel_util.h"

namespace coralnpu_v2::opt::litert_micro {
namespace {

// RVV RoundingDivideByPOT(SaturatingRoundingDoublingHighMul(x, multiplier), right_shift)
// vssra rounds ties up, gemmlowp rounds away from zero, so -1 for negative values
// No overflow: vsmul never returns INT32_MIN for a non-negative multiplier
vint32m4_t Scale(vint32m4_t x, int32_t multiplier, int right_shift, size_t vl) {
  x = __riscv_vsmul_vx_i32m4(x, multiplier, __RISCV_VXRM_RNU, vl);
  if (right_shift > 0) {
    x = __riscv_vadd_vv_i32m4(x, __riscv_vsra_vx_i32m4(x, 31, vl), vl);
  }
  return __riscv_vssra_vx_i32m4(x, right_shift, __RISCV_VXRM_RNU, vl);
}

// (input + offset) << left_shift, scaled to the common input scale
vint32m4_t ScaleInput(const int8_t *input, int32_t offset, int left_shift, int32_t multiplier,
                      int shift, size_t vl) {
  vint32m4_t x = __riscv_vsext_vf4_i32m4(__riscv_vle8_v_i8m1(input, vl), vl);
  x            = __riscv_vsll_vx_i32m4(__riscv_vadd_vx_i32m4(x, offset, vl), left_shift, vl);
  return Scale(x, multiplier, -shift, vl);
}

void AddInt8(const tflite::OpDataAdd &data, int size, const int8_t *input1, const int8_t *input2,
             int8_t *output) {
  for (int i = 0; i < size;) {
    const size_t vl     = __riscv_vsetvl_e32m4(size - i);
    const vint32m4_t x1 = ScaleInput(input1 + i, data.input1_offset, data.left_shift,
                                     data.input1_multiplier, data.input1_shift, vl);
    const vint32m4_t x2 = ScaleInput(input2 + i, data.input2_offset, data.left_shift,
                                     data.input2_multiplier, data.input2_shift, vl);
    vint32m4_t sum =
        Scale(__riscv_vadd_vv_i32m4(x1, x2, vl), data.output_multiplier, -data.output_shift, vl);
    sum = __riscv_vadd_vx_i32m4(sum, data.output_offset, vl);
    sum = __riscv_vmax_vx_i32m4(sum, data.output_activation_min, vl);
    sum = __riscv_vmin_vx_i32m4(sum, data.output_activation_max, vl);
    __riscv_vse8_v_i8m1(output + i,
                        __riscv_vncvt_x_x_w_i8m1(__riscv_vncvt_x_x_w_i16m2(sum, vl), vl), vl);
    i += vl;
  }
}

TfLiteStatus AddEval(TfLiteContext *context, TfLiteNode *node) {
  const auto &data = *static_cast<const tflite::OpDataAdd *>(node->user_data);
  const TfLiteEvalTensor *input1 =
      tflite::micro::GetEvalInput(context, node, tflite::kAddInputTensor1);
  const TfLiteEvalTensor *input2 =
      tflite::micro::GetEvalInput(context, node, tflite::kAddInputTensor2);
  TfLiteEvalTensor *output = tflite::micro::GetEvalOutput(context, node, tflite::kAddOutputTensor);
  if (output->type != kTfLiteInt8 || data.requires_broadcast) {
    return tflite::Register_ADD().invoke(context, node);
  }
  AddInt8(data, tflite::micro::GetTensorShape(output).FlatSize(),
          tflite::micro::GetTensorData<int8_t>(input1),
          tflite::micro::GetTensorData<int8_t>(input2),
          tflite::micro::GetTensorData<int8_t>(output));
  return kTfLiteOk;
}

}  // namespace

TFLMRegistration Register_ADD() {
  TFLMRegistration registration = tflite::Register_ADD();
  registration.invoke           = AddEval;
  return registration;
}

}  // namespace coralnpu_v2::opt::litert_micro
