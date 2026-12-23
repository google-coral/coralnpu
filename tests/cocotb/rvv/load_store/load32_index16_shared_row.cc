// Indexed loads whose registers read the same bus rows, each followed by an unrelated store. The
// loads need several transactions per row, all of which must finish before the store starts.

#include <riscv_vector.h>
#include <stdint.h>

#include "tests/cocotb/rvv/load_store/rvv_lsu_test_utils.h"

namespace {
// Seeded indices reach byte 480
constexpr size_t lut_size = 128;
constexpr size_t buf_size = 32;
}  // namespace

// Table read by the loads, in external memory for slow responses
RvvSeededInput<uint32_t, lut_size> in_buf __attribute__((section(".extdata"), aligned(16)));
RvvSeededIndex<uint16_t, buf_size, uint32_t> index_buf __attribute__((section(".data")));
RvvSeededInput<uint32_t, buf_size> store_data __attribute__((section(".data")));
uint32_t store_buf[buf_size] __attribute__((section(".data")));
uint32_t out_buf[buf_size] __attribute__((section(".data")));

// Assembly keeps the store right behind the load
#define SHARED_ROW_SUBTEST(load, lmul)                                                            \
  RVV_SUBTEST(load##_v_u32##lmul) {                                                               \
    asm volatile("vsetvli zero, %[avl], e32, " #lmul                                              \
                 ", ta, ma\n"                                                                     \
                 "vl4re16.v v4, (%[index])\n"                                                     \
                 "vle32.v v16, (%[data])\n" #load                                                 \
                 ".v v8, (%[in]), v4\n"                                                           \
                 "vse32.v v16, (%[store])\n"                                                      \
                 "vse32.v v8, (%[out])\n"                                                         \
                 :                                                                                \
                 : [avl] "r"(buf_size), [index] "r"(index_buf.data), [data] "r"(store_data.data), \
                   [in] "r"(in_buf.data), [store] "r"(store_buf), [out] "r"(out_buf)              \
                 : "memory", "vl", "vtype", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11",     \
                   "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22",   \
                   "v23");                                                                        \
  }

extern "C" {
SHARED_ROW_SUBTEST(vluxei16, m1)
SHARED_ROW_SUBTEST(vluxei16, m2)
SHARED_ROW_SUBTEST(vluxei16, m4)
SHARED_ROW_SUBTEST(vluxei16, m8)
SHARED_ROW_SUBTEST(vloxei16, m4)
}

rvv_test_func_t impl __attribute__((section(".data"))) = nullptr;

int main(int argc, char **argv) {
  rvv_run_subtests(impl, out_buf);
  return 0;
}
