#ifndef ACD_INTERNAL_H
#define ACD_INTERNAL_H
#include "acd.h"
#include "zstd.h"
#include <stdlib.h>
#include <string.h>
struct acd_context {
  ZSTD_CCtx *enc;
  ZSTD_DCtx *dec;
  size_t max_words, segment_capacity, raw_capacity;
  uint8_t *segments, *raw;
};
#define ACD_MAX_BYTES 16384
static inline uint64_t acd_zz(uint64_t u) { return (u << 1) ^ (0 - (u >> 63)); }
static inline uint64_t acd_unzz(uint64_t u) { return (u >> 1) ^ (0 - (u & 1)); }
static inline void acd_be(uint8_t *p, uint64_t u) {
  for (int i = 7; i >= 0; i--) {
    p[i] = (uint8_t)u;
    u >>= 8;
  }
}
static inline uint64_t acd_read_be(const uint8_t *p) {
  uint64_t u = 0;
  for (int i = 0; i < 8; i++)
    u = (u << 8) | p[i];
  return u;
}
static inline size_t acd_put_var(uint8_t *p, uint64_t u) {
  size_t n = 0;
  while (u > 127) {
    p[n++] = (uint8_t)(u | 128);
    u >>= 7;
  }
  p[n++] = (uint8_t)u;
  return n;
}
static inline int acd_get_var(const uint8_t *p, size_t n, size_t *i,
                              uint64_t *u) {
  uint64_t v = 0;
  for (unsigned s = 0; s <= 63; s += 7) {
    if (*i >= n)
      return -1;
    uint8_t b = p[(*i)++];
    if (s == 63 && b > 1)
      return -1;
    v |= (uint64_t)(b & 127) << s;
    if (!(b & 128)) {
      *u = v;
      return 0;
    }
  }
  return -1;
}
static inline int acd_len_positive(uint64_t u) {
  return (u >> 63) || !u ? 0 : 64 - __builtin_clzll(u);
}
static inline int acd_level(size_t n) {
  return n <= 64 ? 1 : n <= 256 ? 2 : n <= 1024 ? 3 : n <= 4096 ? 4 : 5;
}
#endif
