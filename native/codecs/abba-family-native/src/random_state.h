#ifndef AF_RANDOM_STATE_H
#define AF_RANDOM_STATE_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
  uint32_t words[624];
  size_t pos;
} RandomState;

static inline void seed_random(RandomState *rng, uint32_t seed) {
  rng->words[0] = seed;
  for (uint32_t j = 1; j < 624; j++) {
    uint32_t prev = rng->words[j - 1];
    rng->words[j] = UINT32_C(1812433253) * (prev ^ (prev >> 30)) + j;
  }
  rng->pos = 624;
}

static inline uint32_t random_word(RandomState *rng) {
  if (rng->pos == 624) {
    for (size_t j = 0; j < 624; j++) {
      uint32_t bits = (rng->words[j] & UINT32_C(0x80000000)) |
                      (rng->words[(j + 1) % 624] & UINT32_C(0x7fffffff));
      rng->words[j] = rng->words[(j + 397) % 624] ^ (bits >> 1) ^
                      (bits & 1 ? UINT32_C(0x9908b0df) : 0);
    }
    rng->pos = 0;
  }
  uint32_t word = rng->words[rng->pos++];
  word ^= word >> 11;
  word ^= (word << 7) & UINT32_C(0x9d2c5680);
  word ^= (word << 15) & UINT32_C(0xefc60000);
  return word ^ (word >> 18);
}

static inline double random_unit(RandomState *rng) {
  uint32_t a = random_word(rng) >> 5;
  uint32_t b = random_word(rng) >> 6;
  return (a * 0x1p26 + b) * 0x1p-53;
}

static inline uint32_t random_interval(RandomState *rng, uint32_t max) {
  uint32_t mask = max;
  for (unsigned shift = 1; shift <= 16; shift *= 2) mask |= mask >> shift;
  uint32_t word;
  do { word = random_word(rng) & mask; } while (word > max);
  return word;
}

#endif
