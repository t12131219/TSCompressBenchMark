#include "internal.h"
/* Independent C11 port: fixed workspace, no per-segment heap allocations. */
static int split_test(uint64_t a, uint64_t b) {
  uint64_t x = a ^ b;
  int bits = acd_len_positive(x);
  int width = acd_len_positive(a);
  int bw = acd_len_positive(b);
  if (bw > width)
    width = bw;
  int hd = __builtin_popcountll(x);
  int lead = abs(width - bits), trail = bits - hd;
  return lead < width / 2 && trail < bits / 2 && hd > 25;
}
static int choose(const int64_t *x, size_t n) {
  if (n == 1)
    return 3;
  if (n == 2)
    return 2;
  size_t hd = 0, repeats = 0;
  for (size_t i = 1; i < n; i++) {
    uint64_t v = (uint64_t)x[i] ^ (uint64_t)x[i - 1];
    if (!v)
      repeats++;
    else
      hd += (size_t)__builtin_popcountll(v);
  }
  if (!hd)
    return 3;
  if ((double)repeats > (double)n * .9)
    return 7;
  return (double)hd / (double)n < 25 ? 4 : 8;
}
int acd_c_encode(acd_context *c, const int64_t *x, size_t n, uint8_t *out,
                 size_t cap, size_t *used) {
  if (!c || !x || !out || !used || !n || n > c->max_words)
    return -1;
  size_t starts[92], ns = 1;
  starts[0] = 0;
  for (size_t i = 1; i + 1 < n; i++)
    if (ns < 91 && split_test((uint64_t)x[i - 1], (uint64_t)x[i]) &&
        split_test((uint64_t)x[i - 1], (uint64_t)x[i + 1]))
      starts[ns++] = i;
  starts[ns] = n;
  uint8_t stack_segments[ACD_MAX_BYTES], stack_raw[5120], header[1024];
  uint8_t *segments=c->segments?c->segments:stack_segments;
  uint8_t *raw=c->raw?c->raw:stack_raw;
  size_t segment_capacity=c->segments?c->segment_capacity:sizeof(stack_segments);
  size_t size = 0, hs = 8;
  acd_be(header, ns);
  for (size_t seg = 0; seg < ns; seg++) {
    hs += acd_put_var(header + hs, size);
    if (hs > 255)
      return -4;
    size_t begin = starts[seg], count = starts[seg + 1] - begin;
    const int64_t *a = x + begin;
    int type = choose(a, count);
    acd_be(segments + size, acd_zz((uint64_t)a[0]));
    acd_be(segments + size + 8, count);
    segments[size + 16] = (uint8_t)type;
    size += 17;
    size_t r = 0;
    if (type == 2)
      r = acd_put_var(raw, acd_zz((uint64_t)a[1] - (uint64_t)a[0]));
    else if (type == 4) {
      for (size_t i = 1; i < count; i++)
        r += acd_put_var(raw + r, acd_zz((uint64_t)a[i] - (uint64_t)a[i - 1]));
    } else if (type == 8) {
      for (size_t i = 0; i < count; i++)
        r += acd_put_var(raw + r, acd_zz((uint64_t)a[i]));
    } else if (type == 7) {
      size_t runs = 1;
      for (size_t i = 1; i < count; i++)
        if (a[i] != a[i - 1])
          runs++;
      r = acd_put_var(raw, acd_zz(2 * runs));
      size_t start = 0;
      for (size_t i = 1; i <= count; i++)
        if (i == count || a[i] != a[start]) {
          r += acd_put_var(raw + r, acd_zz((uint64_t)a[start]));
          r += acd_put_var(raw + r, acd_zz(i - start));
          start = i;
        }
    }
    if (type == 4 || type == 8) {
      size_t z =
          ZSTD_compressCCtx(c->enc, segments + size, segment_capacity - size,
                            raw, r, acd_level(count));
      if (ZSTD_isError(z))
        return -3;
      size += z;
    } else {
      memcpy(segments + size, raw, r);
      size += r;
    }
  }
  if (1 + hs + size > cap)
    return -2;
  out[0] = (uint8_t)hs;
  memcpy(out + 1, header, hs);
  memcpy(out + 1 + hs, segments, size);
  *used = 1 + hs + size;
  return 0;
}
