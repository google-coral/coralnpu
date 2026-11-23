// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

#include <stdint.h>

#define EXT_BASE  0x20000000u
#define EXT_WORDS 16

volatile uint32_t ext_sum __attribute__((section(".data"))) = 0xFFFFFFFFu;

int main() {
  volatile uint32_t *ext = (volatile uint32_t *)EXT_BASE;
  for (uint32_t i = 0; i < EXT_WORDS; ++i) {
    ext[i] = 0x01010101u * (i + 1);
  }
  uint32_t sum = 0;
  for (uint32_t i = 0; i < EXT_WORDS; ++i) {
    sum += ext[i];
  }
  ext_sum = sum;
  return 0;
}