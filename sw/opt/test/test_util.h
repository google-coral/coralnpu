// Device-side helpers for tests run by kernel_test.py
#ifndef SW_OPT_TEST_TEST_UTIL_H_
#define SW_OPT_TEST_TEST_UTIL_H_

#include <cstddef>
#include <cstdint>

constexpr size_t kTestLogBytes = 32768;

extern "C" char test_log[kTestLogBytes];

// Appends printf-style text to test_log, dropping what does not fit
void Log(const char *format, ...) __attribute__((format(printf, 1, 2)));

inline uint32_t Instret() {
  uint32_t value;
  asm volatile("csrr %0, minstret" : "=r"(value));
  return value;
}

// Logs the first few differences above tolerance and returns their count
int CountMismatches(const int8_t *actual, const int8_t *expected, int size, int tolerance = 0);

// Lets later allocations fail
void ExhaustHeap();

// xorshift32, deterministic across runs
class Rng {
 public:
  explicit Rng(uint32_t seed) : state_(seed) {}
  uint32_t Next() {
    state_ ^= state_ << 13;
    state_ ^= state_ >> 17;
    state_ ^= state_ << 5;
    return state_;
  }
  // Inclusive range
  int Uniform(int lo, int hi) { return lo + static_cast<int>(Next() % (hi - lo + 1)); }
  int8_t Int8() { return static_cast<int8_t>(Next()); }

 private:
  uint32_t state_;
};

#endif  // SW_OPT_TEST_TEST_UTIL_H_
