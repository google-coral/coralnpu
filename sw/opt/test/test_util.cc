#include "sw/opt/test/test_util.h"

#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>

extern "C" {
char test_log[kTestLogBytes];
}

void Log(const char *format, ...) {
  const size_t used = strlen(test_log);
  va_list args;
  va_start(args, format);
  vsnprintf(test_log + used, sizeof(test_log) - used, format, args);
  va_end(args);
}

int CountMismatches(const int8_t *actual, const int8_t *expected, int size, int tolerance) {
  int mismatches = 0;
  for (int i = 0; i < size; ++i) {
    if (std::abs(actual[i] - expected[i]) > tolerance && mismatches++ < 4) {
      Log("  [%d] = %d, expected %d\n", i, actual[i], expected[i]);
    }
  }
  return mismatches;
}

void ExhaustHeap() {
  for (size_t bytes = 1 << 20; bytes > 0; bytes /= 2) {
    void *volatile block;  // else GCC assumes that malloc succeeds
    do {
      block = malloc(bytes);
    } while (block != nullptr);
  }
}
