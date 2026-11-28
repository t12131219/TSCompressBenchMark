#include "internal.h"
acd_context *acd_create(void) { return acd_create_ex(512); }
acd_context *acd_create_ex(size_t limit) {
  if (!limit || limit>1048576) return NULL;
  acd_context *c = calloc(1, sizeof(*c));
  if (!c)
    return NULL;
  c->max_words=limit;
  if(limit>512) {
    c->raw_capacity=10*limit;
    c->segment_capacity=ZSTD_compressBound(c->raw_capacity)+16384;
    c->raw=malloc(c->raw_capacity);c->segments=malloc(c->segment_capacity);
    if(!c->raw||!c->segments){acd_destroy(c);return NULL;}
  }
  c->enc = ZSTD_createCCtx();
  c->dec = ZSTD_createDCtx();
  if (!c->enc || !c->dec) {
    acd_destroy(c);
    return NULL;
  }
  return c;
}
void acd_destroy(acd_context *c) {
  if (c) {
    ZSTD_freeCCtx(c->enc);
    ZSTD_freeDCtx(c->dec);
    free(c->raw);free(c->segments);
    free(c);
  }
}
size_t acd_bound(size_t n) { return n && n <= 512 ? ACD_MAX_BYTES : 0; }
size_t acd_max_words(const acd_context *c) {return c?c->max_words:0;}
size_t acd_bound_for(const acd_context *c,size_t n) {
  return c&&n&&n<=c->max_words ? (n<=512?ACD_MAX_BYTES:ZSTD_compressBound(n*10)+16384) : 0;
}
size_t acd_workspace_bytes(const acd_context *c) {
  return c?sizeof(*c)+c->raw_capacity+c->segment_capacity+ZSTD_sizeof_CCtx(c->enc)+ZSTD_sizeof_DCtx(c->dec):0;
}
unsigned acd_adaptive_level(size_t n) {return (unsigned)acd_level(n);}
const char *acd_zstd_version(void) { return ZSTD_versionString(); }
uint64_t acd_pack_pair(float x, float y) {
  uint32_t a, b;
  memcpy(&a, &x, 4);
  memcpy(&b, &y, 4);
  return ((uint64_t)(a >> 31) << 63) | ((uint64_t)(b >> 31) << 62) |
         ((uint64_t)((a >> 23) & 255) << 54) |
         ((uint64_t)((b >> 23) & 255) << 46) |
         ((uint64_t)(a & 0x7fffff) << 23) | (b & 0x7fffff);
}
void acd_unpack_pair(uint64_t u, float *x, float *y) {
  uint32_t a = (uint32_t)(((u >> 63) << 31) | (((u >> 54) & 255) << 23) |
                          ((u >> 23) & 0x7fffff));
  uint32_t b = (uint32_t)((((u >> 62) & 1) << 31) | (((u >> 46) & 255) << 23) |
                          (u & 0x7fffff));
  memcpy(x, &a, 4);
  memcpy(y, &b, 4);
}
uint64_t acd_morton_pair(float x, float y) {
  uint32_t a, b;
  memcpy(&a, &x, 4);
  memcpy(&b, &y, 4);
  uint64_t u = 0;
  for (unsigned i = 0; i < 32; i++) {
    u |= (uint64_t)((a >> i) & 1) << (2 * i);
    u |= (uint64_t)((b >> i) & 1) << (2 * i + 1);
  }
  return u;
}
void acd_unmorton_pair(uint64_t u, float *x, float *y) {
  uint32_t a = 0, b = 0;
  for (unsigned i = 0; i < 32; i++) {
    a |= (uint32_t)((u >> (2 * i)) & 1) << i;
    b |= (uint32_t)((u >> (2 * i + 1)) & 1) << i;
  }
  memcpy(x, &a, 4);
  memcpy(y, &b, 4);
}
/* Validated shared format decoder. Both ports use this interoperable backend.
 */
int acd_c_decode(acd_context *c, const uint8_t *p, size_t len, int64_t *out,
                 size_t cap, size_t *used) {
  if (!c || !p || !out || !used || len < 10 || len > acd_bound_for(c,c->max_words))
    return -1;
  size_t h = p[0];
  if (h < 9 || h >= len)
    return -1;
  uint64_t ns = acd_read_be(p + 1);
  if (ns < 1 || ns > 91)
    return -1;
  size_t offsets[92], j = 9;
  for (size_t k = 0; k < ns; k++) {
    uint64_t v;
    if (acd_get_var(p, h + 1, &j, &v) || v > len - h - 1)
      return -1;
    offsets[k] = (size_t)v;
  }
  if (j != h + 1 || offsets[0] != 0)
    return -1;
  offsets[ns] = len - h - 1;
  size_t total = 0;
  for (size_t k = 0; k < ns; k++) {
    if (offsets[k] >= offsets[k + 1] || offsets[k + 1] - offsets[k] < 17)
      return -1;
    const uint8_t *s = p + h + 1 + offsets[k];
    uint64_t first = acd_unzz(acd_read_be(s)), nn = acd_read_be(s + 8);
    unsigned type = s[16];
    if (!nn || nn > c->max_words || total + nn > c->max_words)
      return -1;
    if (nn > cap - total)
      return -2;
    size_t n = (size_t)nn;
    const uint8_t *data = s + 17;
    size_t bytes = offsets[k + 1] - offsets[k] - 17;
    uint8_t stack_raw[5120];
    uint8_t *raw=c->raw?c->raw:stack_raw;
    size_t raw_capacity=c->raw?c->raw_capacity:sizeof(stack_raw);
    if (type == 4 || type == 8) {
      if (ZSTD_findFrameCompressedSize(data, bytes) != bytes)
        return -1;
      unsigned long long declared = ZSTD_getFrameContentSize(data, bytes);
      if (declared > raw_capacity)
        return -1;
      size_t z = ZSTD_decompressDCtx(c->dec, raw, raw_capacity, data, bytes);
      if (ZSTD_isError(z))
        return -1;
      data = raw;
      bytes = z;
    }
    size_t pos = 0;
    uint64_t u, v = first;
    if (type == 3) {
      if (bytes)
        return -1;
      for (size_t i = 0; i < n; i++)
        memcpy(out + total + i, &v, 8);
    } else if (type == 2) {
      if (acd_get_var(data, bytes, &pos, &u) || pos != bytes)
        return -1;
      u = acd_unzz(u);
      for (size_t i = 0; i < n; i++) {
        memcpy(out + total + i, &v, 8);
        v += u;
      }
    } else if (type == 4 || type == 6) {
      memcpy(out + total, &v, 8);
      for (size_t i = 1; i < n; i++) {
        if (acd_get_var(data, bytes, &pos, &u))
          return -1;
        v += acd_unzz(u);
        memcpy(out + total + i, &v, 8);
      }
      if (pos != bytes)
        return -1;
    } else if (type == 8) {
      for (size_t i = 0; i < n; i++) {
        if (acd_get_var(data, bytes, &pos, &u))
          return -1;
        v = acd_unzz(u);
        memcpy(out + total + i, &v, 8);
      }
      if (pos != bytes)
        return -1;
    } else if (type == 7) {
      uint64_t pairs;
      if (acd_get_var(data, bytes, &pos, &pairs))
        return -1;
      pairs = acd_unzz(pairs);
      if (!pairs || (pairs & 1) || pairs > 2 * n)
        return -1;
      size_t count = 0;
      for (size_t i = 0; i < pairs; i += 2) {
        uint64_t run;
        if (acd_get_var(data, bytes, &pos, &v) ||
            acd_get_var(data, bytes, &pos, &run))
          return -1;
        v = acd_unzz(v);
        run = acd_unzz(run);
        if (!run || run > n - count)
          return -1;
        for (size_t t = 0; t < run; t++)
          memcpy(out + total + count + t, &v, 8);
        count += (size_t)run;
      }
      if (count != n || pos != bytes)
        return -1;
    } else
      return -1;
    total += n;
  }
  *used = total;
  return 0;
}
int acd_cpp_decode(acd_context *c, const uint8_t *p, size_t n, int64_t *out,
                   size_t cap, size_t *used) {
  return acd_c_decode(c, p, n, out, cap, used);
}
