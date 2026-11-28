/* Portable binary64 FFT: iterative radix two, Bluestein for arbitrary lengths.
 * No external FFT library and no power-of-two padding of the signal itself. */
#include "cameo_other.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>
#define CO_PI 3.141592653589793238462643383279502884
typedef struct {
  double r, i;
} CoComplex;
static CoComplex co_mul(CoComplex a, CoComplex b) {
  CoComplex c = {a.r * b.r - a.i * b.i, a.r * b.i + a.i * b.r};
  return c;
}
static void co_radix2(CoComplex *a, size_t n, int inverse) {
  for (size_t i = 1, j = 0; i < n; i++) {
    size_t bit = n >> 1;
    for (; j & bit; bit >>= 1)
      j ^= bit;
    j ^= bit;
    if (i < j) {
      CoComplex tmp = a[i];
      a[i] = a[j];
      a[j] = tmp;
    }
  }
  for (size_t len = 2; len <= n; len <<= 1) {
    double angle = (inverse ? 2 : -2) * CO_PI / len;
    CoComplex step = {cos(angle), sin(angle)};
    for (size_t i = 0; i < n; i += len) {
      CoComplex w = {1, 0};
      for (size_t j = 0; j < len / 2; j++) {
        CoComplex u = a[i + j], v = co_mul(a[i + j + len / 2], w);
        a[i + j].r = u.r + v.r;
        a[i + j].i = u.i + v.i;
        a[i + j + len / 2].r = u.r - v.r;
        a[i + j + len / 2].i = u.i - v.i;
        w = co_mul(w, step);
      }
    }
  }
  if (inverse)
    for (size_t i = 0; i < n; i++) {
      a[i].r /= n;
      a[i].i /= n;
    }
}
static int co_fft(CoComplex *a, size_t n, int inverse) {
  if (n == 1)
    return 0;
  if (!(n & (n - 1))) {
    co_radix2(a, n, inverse);
    return 0;
  }
  size_t m = 1;
  while (m < 2 * n - 1)
    m <<= 1;
  CoComplex *buf = (CoComplex *)calloc(2 * m + n, sizeof(CoComplex));
  if (!buf)
    return -3;
  CoComplex *u = buf, *v = buf + m, *chirp = buf + 2 * m;
  double sign = inverse ? 1 : -1;
  for (size_t j = 0; j < n; j++) {
    /* Reduce integer phase before conversion to prevent j*j cancellation. */
    uint64_t sq = (uint64_t)j * j % (2 * n);
    double angle = sign * CO_PI * (double)sq / n;
    chirp[j].r = cos(angle);
    chirp[j].i = sin(angle);
    u[j] = co_mul(a[j], chirp[j]);
    v[j].r = chirp[j].r;
    v[j].i = -chirp[j].i;
    if (j)
      v[m - j] = v[j];
  }
  co_radix2(u, m, 0);
  co_radix2(v, m, 0);
  for (size_t j = 0; j < m; j++)
    u[j] = co_mul(u[j], v[j]);
  co_radix2(u, m, 1);
  for (size_t j = 0; j < n; j++) {
    a[j] = co_mul(u[j], chirp[j]);
    if (inverse) {
      a[j].r /= n;
      a[j].i /= n;
    }
  }
  free(buf);
  return 0;
}
#include "dct.h"
typedef struct {
  double mag;
  size_t idx;
} CoRank;
static int co_rank_cmp(const void *a, const void *b) {
  const CoRank *u = (const CoRank *)a, *v = (const CoRank *)b;
  if (u->mag != v->mag)
    return u->mag > v->mag ? -1 : 1;
  return u->idx > v->idx ? -1 : (u->idx < v->idx ? 1 : 0);
}
static int co_frequency_forward(const double *x, size_t n, int alg,
                                double fraction, double *re, double *im) {
  if (alg == CO_DCT) {
    size_t drop = (size_t)(n * fraction), m = drop ? n - drop : 0;
    int rc = co_dct_transform(x, n, 0, re);
    if (rc)
      return rc;
    memset(re + m, 0, (n - m) * sizeof(double));
    memset(im, 0, n * sizeof(double));
    return 0;
  }
  CoComplex *a = (CoComplex *)calloc(n, sizeof(CoComplex));
  if (!a)
    return -3;
  for (size_t j = 0; j < n; j++)
    a[j].r = x[j];
  int rc = co_fft(a, n, 0);
  if (rc) {
    free(a);
    return rc;
  }
  memset(re, 0, n * sizeof(double));
  memset(im, 0, n * sizeof(double));
  CoRank *rank = (CoRank *)malloc(n * sizeof(CoRank));
  if (!rank) {
    free(a);
    return -3;
  }
  for (size_t j = 0; j < n; j++) {
    rank[j].idx = j;
    rank[j].mag = hypot(a[j].r, a[j].i);
  }
  qsort(rank, n, sizeof(CoRank), co_rank_cmp);
  size_t k = (size_t)(n * fraction);
  for (size_t j = 0; j < k; j++) {
    size_t id = rank[j].idx;
    re[id] = a[id].r;
    im[id] = a[id].i;
  }
  free(rank);
  free(a);
  return 0;
}
static int co_frequency_inverse(const double *re, const double *im, size_t n,
                                int alg, double *out) {
  if (alg == CO_DCT)
    return co_dct_transform(re, n, 1, out);
  CoComplex *a = (CoComplex *)calloc(n, sizeof(CoComplex));
  if (!a)
    return -3;
  for (size_t j = 0; j < n; j++) {
    a[j].r = re[j];
    a[j].i = im[j];
  }
  int rc = co_fft(a, n, 1);
  if (!rc)
    for (size_t j = 0; j < n; j++)
      out[j] = a[j].r;
  free(a);
  return rc;
}
