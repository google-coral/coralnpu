#include "sw/opt/vme/test/test_util.h"

#include <cstdarg>
#include <cstdio>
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

int CountMismatches(const int8_t *actual, const int8_t *expected, int size) {
  int mismatches = 0;
  for (int i = 0; i < size; ++i) {
    if (actual[i] != expected[i] && mismatches++ < 4) {
      Log("  [%d] = %d, expected %d\n", i, actual[i], expected[i]);
    }
  }
  return mismatches;
}
