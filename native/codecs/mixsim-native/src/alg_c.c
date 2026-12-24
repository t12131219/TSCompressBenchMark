#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t total_values, segment_count;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(segment_count) "}",
    last_instrument.total_values, last_instrument.segment_count)
#endif
#include "internal.h"
/* Independent C11 segmentation/merging. Stable Java comparator ties use
   original positions, never a process-wide qsort comparator context. */
static size_t segment(const double *x, const int64_t *timestamps, size_t n,
                      size_t start, double e, int mode, Segment *out) {
  double q = mode == 1   ? ceil(x[start] / e)
             : mode == 2 ? floor(x[start] / e)
                         : ms_jround(x[start] / e);
  double b = (int32_t)q * e;
  uint32_t t = timestamps ? (uint32_t)timestamps[start] : (uint32_t)start;
  *out = (Segment){t, 0, -DBL_MAX, DBL_MAX, b, 0};
  if (start + 1 == n)
    return n;
  double d1 = timestamps ? (double)((long double)timestamps[start + 1] - (long double)timestamps[start]) : 1.0;
  if (!(d1 > 0) || !isfinite(d1)) return start + 1;
  double hi = ((x[start + 1] + e) - b) / d1, lo = ((x[start + 1] - e) - b) / d1;
  for (size_t j = start + 2; j < n; j++) {
    double dt = timestamps ? (double)((long double)timestamps[j] - (long double)timestamps[start]) : (double)(j - start);
    if (!(dt > 0) || !isfinite(dt)) return start + 1;
    double up = x[j] + e, down = x[j] - e, ulim = hi * dt + b,
           dlim = lo * dt + b;
    if (down > ulim || up < dlim) {
      out->lo = lo;
      out->hi = hi;
      return j;
    }
    if (up < ulim)
      hi = fmax((up - b) / dt, lo);
    if (down > dlim)
      lo = fmin((down - b) / dt, hi);
  }
  out->lo = lo;
  out->hi = hi;
  return n;
}
static int num(double a, double b) {
  if (a < b)
    return -1;
  if (a > b)
    return 1;
  if (a == 0 && b == 0 && signbit(a) != signbit(b))
    return signbit(a) ? -1 : 1;
  return 0;
}
static int initial(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  int c = num(a->b, b->b);
  if (c)
    return c;
  c = num(ms_a(*a), ms_a(*b));
  if (c)
    return c;
  return a->t < b->t ? -1 : a->t > b->t;
}
static int slope(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  int c = num(a->lo, b->lo);
  if (c)
    return c;
  return a->order < b->order ? -1 : a->order > b->order;
}
static void flush(Segment *s, size_t begin, size_t end, double lo, double hi,
                  int type, Segment *out, size_t *count) {
  for (size_t j = begin; j < end; j++) {
    Segment v = s[j];
    v.lo = lo;
    v.hi = hi;
    v.type = type;
    out[(*count)++] = v;
  }
}
int ms_c_encode_time(const double *x, const int64_t *timestamps, size_t n,
                        int alg, double e, uint8_t *out,
                        size_t cap, size_t *used) {
  if (used) *used = 0;
  if (!out || !used || ms_validate_time(x, timestamps, n, alg, e))
    return -1;
  Segment *s = malloc(n * sizeof(*s)), *result = malloc(n * sizeof(*result)),
          *temp = malloc(n * sizeof(*temp));
  if (!s || !result || !temp) {
    free(s);
    free(result);
    free(temp);
    return -2;
  }
  size_t m = 0, start = 0;
  int32_t base = 0;
  while (start < n) {
    Segment a, b;
    size_t end;
    if (alg)
      end = segment(x, timestamps, n, start, e, 0, &a);
    else {
      size_t ceilend = segment(x, timestamps, n, start, e, 1, &a),
             floorend = segment(x, timestamps, n, start, e, 2, &b);
      if (ceilend < floorend ||
          (ceilend == floorend &&
           ms_jround(x[start] / e) != ceil(x[start] / e))) {
        a = b;
        end = floorend;
      } else
        end = ceilend;
      double v = a.b / e;
      if (v < base)
        base = (int32_t)v;
    }
    s[m++] = a;
    start = end;
  }
  qsort(s, m, sizeof(*s), initial);
  size_t count = 0, nt = 0, begin = 0;
  double lo = s[0].lo, hi = s[0].hi, b = s[0].b;
  for (size_t i = 1; i <= m; i++) {
    if (i < m && s[i].b == b && s[i].lo <= hi && s[i].hi >= lo) {
      lo = fmax(lo, s[i].lo);
      hi = fmin(hi, s[i].hi);
      continue;
    }
    if (!alg && i - begin == 1) {
      Segment v = s[begin];
      v.lo = lo;
      v.hi = hi;
      v.order = (uint32_t)nt;
      temp[nt++] = v;
    } else
      flush(s, begin, i, lo, hi, 0, result, &count);
    if (i < m) {
      begin = i;
      lo = s[i].lo;
      hi = s[i].hi;
      b = s[i].b;
    }
  }
  if (!alg && nt) {
    qsort(temp, nt, sizeof(*temp), slope);
    begin = 0;
    lo = temp[0].lo;
    hi = temp[0].hi;
    for (size_t i = 1; i <= nt; i++) {
      if (i < nt && temp[i].lo <= hi && temp[i].hi >= lo) {
        lo = fmax(lo, temp[i].lo);
        hi = fmin(hi, temp[i].hi);
        continue;
      }
      flush(temp, begin, i, lo, hi, i - begin == 1 ? 2 : 1, result, &count);
      if (i < nt) {
        begin = i;
        lo = temp[i].lo;
        hi = temp[i].hi;
      }
    }
  }
  uint32_t last = timestamps ? (uint32_t)timestamps[n - 1] : (uint32_t)(n - 1);
  int status = ms_write(result, count, last, alg, e, base, out, cap, used);
#ifdef TSCB_INSTRUMENT
  if (!status) {
    last_instrument.total_values = n;
    last_instrument.segment_count = count;
  }
#endif
  free(s);
  free(result);
  free(temp);
  return status;
}

int ms_c_encode(const double *x, size_t n, int alg, double epsilon,
                uint8_t *out, size_t cap, size_t *used) {
  return ms_c_encode_time(x, NULL, n, alg, epsilon, out, cap, used);
}
