/* Instantiations are private to each native library. */
#include "cameo.h"
#include <math.h>
#include <omp.h>
#include <stdlib.h>
#include <string.h>
#define CAT_(a, b) a##b
#define CAT(a, b) CAT_(a, b)
#define AGG 0
#define R double
#define FN(x) CAT(d_, x)
#define ROOT sqrt
#define ABS fabs
#include "kernel.inc"
#define AGG 1
#define R long double
#define FN(x) CAT(q_, x)
#define ROOT sqrtl
#define ABS fabsl
#include "kernel.inc"

static int valid(const double *x, size_t n, const cameo_options *o) {
  return x && o && n > 0 && n <= 65536 && o->variant >= 0 && o->variant < 4 &&
         o->lags >= 1 && o->lags <= 64 && o->hops >= 0 && o->hops <= 64 &&
         o->kappa >= 1 && o->kappa <= 64 && o->threads >= 1 &&
         o->threads <= 64 && isfinite(o->threshold) && o->threshold > 0 &&
         o->threshold <= 2;
}
static void execution_init(cameo_execution_stats *s,const cameo_options *o,size_t n){
  if(!s)return;
  s->requested_threads=o->threads;s->configured_threads=o->variant>=2?o->threads:1;
  s->max_team_threads=1;s->nested_level=omp_get_level();s->workspace_peak_bytes=n*sizeof(double);
}
static void workspace_record(cameo_execution_stats *s,size_t bytes){
  if(s && bytes>s->workspace_peak_bytes)s->workspace_peak_bytes=bytes;
}
/* Independent centered Pearson calculation for a candidate interpolation. */
static long double direct_rho(const long double *z, int n, int h) {
  long double a = 0, b = 0, aa = 0, bb = 0, ab = 0;
  int c = n - h;
  for (int i = 0; i < c; i++) {
    a += z[i];
    b += z[i + h];
  }
  a /= c;
  b /= c;
  for (int i = 0; i < c; i++) {
    long double u = z[i] - a, v = z[i + h] - b;
    aa += u * u;
    bb += v * v;
    ab += u * v;
  }
  return aa > 1e-24L && bb > 1e-24L ? ab / sqrtl(aa * bb) : NAN;
}
static double audited_error(const double *x, const double *y, int n, int k,
                            int l, long double *buf) {
  int m = n / k;
  long double *a = buf, *b = buf + m;
  for (int j = 0; j < m; j++) {
    a[j] = b[j] = 0;
    for (int i = 0; i < k; i++) {
      a[j] += x[j * k + i];
      b[j] += y[j * k + i];
    }
    a[j] /= k;
    b[j] /= k;
  }
  long double err = 0;
  for (int h = 1; h <= l; h++) {
    long double u = direct_rho(a, m, h), v = direct_rho(b, m, h);
    if (!isfinite(u) || !isfinite(v))
      return INFINITY;
    err += fabsl(u - v);
  }
  return (double)(err / l);
}
static int prepare(const double *x, size_t n, const cameo_options *o,
                   uint8_t *keep, double *y, int *k, int *l) {
  memset(keep, 1, n);
  memcpy(y, x, n * sizeof(double));
  *k = (o->variant & 1) ? o->kappa : 1;
  *l = o->lags;
  if (n / *k < (size_t)(*l + 2) || n / *k < 8)
    return 0;
  for (size_t i = 0; i < n; i++)
    if (!isfinite(x[i]))
      return 0;
  return 1;
}
/* Keep ordinary interpolation rounding; avoid overflow for finite extreme knots. */
static double interpolate(double a, double b, size_t offset, size_t span) {
  double v = a + ((b - a) / span) * offset;
  if (!isfinite(v)) {
    double t = (double)offset / span;
    v = (1. - t) * a + t * b;
  }
  return v;
}
