#include "internal.h"
/* NumPy 1.24 pairwise sum structure, BSD-3 attribution in NOTICE.md. */
double hi_pairwise(const double *a, size_t n) {
  if (n < 8) {
    double s = -0.0;
    for (size_t i = 0; i < n; i++)
      s += a[i];
    return s;
  }
  if (n <= 128) {
    double r[8];
    for (int j = 0; j < 8; j++)
      r[j] = a[j];
    size_t i = 8;
    for (; i < n - (n % 8); i += 8)
      for (int j = 0; j < 8; j++)
        r[j] += a[i + j];
    double s =
        ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for (; i < n; i++)
      s += a[i];
    return s;
  }
  size_t m = n / 2;
  m -= m % 8;
  return hi_pairwise(a, m) + hi_pairwise(a + m, n - m);
}
uint16_t hi_half(double x) {
  uint16_t sign = signbit(x) ? 0x8000 : 0;
  x = fabs(x);
  if (x == 0)
    return sign;
  if (!isfinite(x))
    return sign | (isnan(x) ? 0x7e00 : 0x7c00);
  int e;
  frexp(x, &e);
  --e;
  if (e < -14)
    return sign | (uint16_t)nearbyint(ldexp(x, 24));
  if (e > 15)
    return sign | 0x7c00;
  unsigned m = (unsigned)nearbyint(ldexp(x, 10 - e));
  if (m == 2048) {
    m = 1024;
    ++e;
  }
  if (e > 15)
    return sign | 0x7c00;
  return sign | (uint16_t)(((e + 15) << 10) | (m - 1024));
}
double hi_unhalf(uint16_t h) {
  unsigned e = (h >> 10) & 31, m = h & 1023;
  double x = e == 0    ? ldexp((double)m, -24)
             : e == 31 ? (m ? NAN : INFINITY)
                       : ldexp(1024.0 + m, (int)e - 25);
  return (h & 0x8000) ? -x : x;
}
size_t hi_cells(uint32_t b, uint32_t start) {
  size_t n = 0;
  for (uint32_t k = 1u << start; k <= b; k *= 2)
    n += 1 + k;
  return n;
}
