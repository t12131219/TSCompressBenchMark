#include "internal.h"
#include "zstd.h"
#include "zstd_errors.h"
/* Upstream variable-byte uses bit 7 as END (not continuation). */
typedef struct {
  uint8_t *p;
  size_t size, cap;
  int failed;
} Writer;
typedef struct {
  const uint8_t *p;
  size_t size, at;
  int failed;
} Reader;
static void byte(Writer *w, uint8_t b) {
  if (w->size >= w->cap) {
    w->failed = 1;
    return;
  }
  w->p[w->size++] = b;
}
static void var(Writer *w, uint32_t v) {
  while (v >= 128) {
    byte(w, (uint8_t)(v & 127));
    v >>= 7;
  }
  byte(w, (uint8_t)(v | 128));
}
static void u32(Writer *w, uint32_t v) {
  for (int i = 3; i >= 0; i--)
    byte(w, (uint8_t)(v >> (8 * i)));
}
static void flt(Writer *w, double d) {
  float f = (float)d;
  uint32_t v;
  memcpy(&v, &f, 4);
  u32(w, v);
}
static uint32_t get(Reader *r) {
  uint32_t v = 0;
  for (int j = 0; j < 5; j++) {
    if (r->at >= r->size) {
      r->failed = 1;
      return 0;
    }
    uint8_t b = r->p[r->at++];
    if (j == 4 && ((b & 112) || !(b & 128))) {
      r->failed = 1;
      return 0;
    }
    v |= (uint32_t)(b & 127) << (7 * j);
    if (b & 128)
      return v;
  }
  r->failed = 1;
  return 0;
}
static uint32_t get32(Reader *r) {
  if (r->at + 4 > r->size) {
    r->failed = 1;
    return 0;
  }
  uint32_t v = 0;
  for (int i = 0; i < 4; i++)
    v = (v << 8) | r->p[r->at++];
  return v;
}
static double getfloat(Reader *r) {
  uint32_t u = get32(r);
  float f;
  memcpy(&f, &u, 4);
  return f;
}
static int32_t signed32(uint32_t v) {
  return v <= INT32_MAX ? (int32_t)v
                        : (int32_t)((int64_t)v - INT64_C(4294967296));
}
static int32_t quant(Segment s, double e) {
  return (int32_t)ms_jround(s.b / e);
}
size_t ms_bound(size_t n) {
  if (!n || n > MS_MAX)
    return 0;
  return ZSTD_compressBound(64 + n * 32);
}
int ms_validate_time(const double *x, const int64_t *timestamps, size_t n,
                     int alg, double e) {
  if (!x || !n || n > MS_MAX || alg < 0 || alg > 1 || !isfinite(e) || e <= 0 ||
      !isfinite((float)e) || (float)e == 0)
    return -1;
  if (timestamps && (timestamps[0] < 0 || timestamps[n - 1] > INT32_MAX))
    return -1;
  for (size_t j = 0; j < n; j++) {
    if (!isfinite(x[j]) || !isfinite((float)x[j]) ||
        fabs(x[j] / e) > 2147483000.0)
      return -1;
    if (timestamps && j && timestamps[j] <= timestamps[j - 1])
      return -1;
  }
  if (timestamps && timestamps[n - 1] - timestamps[0] >= MS_MAX)
    return -1;
  return 0;
}
int ms_validate(const double *x, size_t n, int alg, double e) {
  return ms_validate_time(x, NULL, n, alg, e);
}
static int cmpnum(double a, double b) {
  if (a < b)
    return -1;
  if (a > b)
    return 1;
  if (a == 0 && b == 0 && signbit(a) != signbit(b))
    return signbit(a) ? -1 : 1;
  return 0;
}
static int cmppb(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  int c = cmpnum(a->b, b->b);
  if (c)
    return c;
  c = cmpnum(ms_a(*a), ms_a(*b));
  if (c)
    return c;
  return a->t < b->t ? -1 : a->t > b->t;
}
static int cmppa(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  int c = cmpnum(ms_a(*a), ms_a(*b));
  if (c)
    return c;
  c = cmpnum(a->b, b->b);
  if (c)
    return c;
  return a->order < b->order ? -1 : a->order > b->order;
}
static int cmprest(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  int c = cmpnum(a->b, b->b);
  if (c)
    return c;
  return a->order < b->order ? -1 : a->order > b->order;
}
static int cmpt(const void *aa, const void *bb) {
  const Segment *a = aa, *b = bb;
  return a->t < b->t ? -1 : a->t > b->t;
}
static void perb(Writer *w, Segment *s, size_t n, double e, int32_t base) {
  qsort(s, n, sizeof(*s), cmppb);
  size_t ng = 0;
  for (size_t i = 0; i < n;) {
    ng++;
    int32_t b = quant(s[i], e);
    while (i < n && quant(s[i], e) == b)
      i++;
  }
  var(w, (uint32_t)ng);
  if (!n)
    return;
  uint32_t prev = (uint32_t)quant(s[0], e) - (uint32_t)base;
  var(w, prev);
  for (size_t i = 0; i < n;) {
    size_t end = i + 1;
    int32_t b = quant(s[i], e);
    while (end < n && quant(s[end], e) == b)
      end++;
    uint32_t now = (uint32_t)b - (uint32_t)base;
    var(w, now - prev);
    prev = now;
    size_t na = 0;
    for (size_t j = i; j < end;) {
      na++;
      double a = ms_a(s[j]);
      j++;
      while (j < end && cmpnum(ms_a(s[j]), a) == 0)
        j++;
    }
    var(w, (uint32_t)na);
    while (i < end) {
      size_t z = i + 1;
      double a = ms_a(s[i]);
      while (z < end && cmpnum(ms_a(s[z]), a) == 0)
        z++;
      flt(w, a);
      var(w, (uint32_t)(z - i));
      uint32_t t = 0;
      for (; i < z; i++) {
        var(w, s[i].t - t);
        t = s[i].t;
      }
    }
  }
}
int ms_write(Segment *s, size_t m, uint32_t last, int alg, double e, int32_t base,
             uint8_t *out, size_t cap, size_t *used) {
  size_t rawcap = 64 + 32 * m;
  uint8_t *raw = malloc(rawcap);
  Segment *sorted = malloc((m ? m : 1) * sizeof(*sorted));
  if (!raw || !sorted) {
    free(raw);
    free(sorted);
    return -2;
  }
  Writer w = {raw, 0, rawcap, 0};
  flt(&w, e);
  if (!alg)
    var(&w, (uint32_t)base);
  for (int type = 0; type < (alg == 1 ? 1 : 3); type++) {
    size_t count = 0;
    for (size_t j = 0; j < m; j++)
      if (s[j].type == type) {
        sorted[count] = s[j];
        sorted[count].order = (uint32_t)j;
        count++;
      }
    if (type == 0)
      perb(&w, sorted, count, e, alg == 1 ? 0 : base);
    else if (type == 1) {
      qsort(sorted, count, sizeof(*sorted), cmppa);
      size_t na = 0;
      for (size_t i = 0; i < count;) {
        na++;
        double a = ms_a(sorted[i++]);
        while (i < count && cmpnum(ms_a(sorted[i]), a) == 0)
          i++;
      }
      var(&w, (uint32_t)na);
      for (size_t i = 0; i < count;) {
        size_t z = i + 1;
        double a = ms_a(sorted[i]);
        while (z < count && cmpnum(ms_a(sorted[z]), a) == 0)
          z++;
        flt(&w, a);
        var(&w, (uint32_t)(z - i));
        uint32_t prev = (uint32_t)quant(sorted[i], e) - (uint32_t)base;
        var(&w, prev);
        for (; i < z; i++) {
          uint32_t b = (uint32_t)quant(sorted[i], e) - (uint32_t)base;
          var(&w, b - prev);
          prev = b;
          u32(&w, sorted[i].t);
        }
      }
    } else {
      qsort(sorted, count, sizeof(*sorted), cmprest);
      var(&w, (uint32_t)count);
      if (count) {
        uint32_t prev = (uint32_t)quant(sorted[0], e) - (uint32_t)base;
        var(&w, prev);
        for (size_t i = 0; i < count; i++) {
          uint32_t b = (uint32_t)quant(sorted[i], e) - (uint32_t)base;
          var(&w, b - prev);
          prev = b;
          flt(&w, ms_a(sorted[i]));
          u32(&w, sorted[i].t);
        }
      }
    }
  }
  var(&w, last);
  int status = 0;
  if (w.failed)
    status = -2;
  else {
    size_t z = ZSTD_compress(out, cap, raw, w.size, ZSTD_CLEVEL_DEFAULT);
    if (ZSTD_isError(z))
      status = ZSTD_getErrorCode(z) == ZSTD_error_dstSize_tooSmall ? -2 : -3;
    else
      *used = z;
  }
  free(raw);
  free(sorted);
  return status;
}
static int append(Segment *s, size_t *count, size_t max, uint32_t t, double a,
                  double b) {
  if (*count >= max || t > INT32_MAX || !isfinite(a) || !isfinite(b))
    return -1;
  s[(*count)++] = (Segment){t, 0, a, a, b, 0};
  return 0;
}
int ms_read_time(const uint8_t *in, size_t size, int alg,
                 const int64_t *timestamps, size_t timestamp_count,
                 double *out, size_t cap, size_t *used) {
  if (!in || !out || !used || !size || alg < 0 || alg > 1)
    return -1;
  unsigned long long rawsize = ZSTD_getFrameContentSize(in, size);
  if (rawsize == ZSTD_CONTENTSIZE_ERROR ||
      rawsize == ZSTD_CONTENTSIZE_UNKNOWN || rawsize < 6 ||
      rawsize > 64 + 32 * (size_t)MS_MAX)
    return -1;
  if (ZSTD_findFrameCompressedSize(in, size) != size)
    return -1;
  uint8_t *raw = malloc((size_t)rawsize);
  size_t max = rawsize < MS_MAX ? (size_t)rawsize : MS_MAX;
  Segment *s = malloc(max * sizeof(*s));
  if (!raw || !s) {
    free(raw);
    free(s);
    return -2;
  }
  int status = -1;
  size_t z = ZSTD_decompress(raw, (size_t)rawsize, in, size), m = 0;
  if (ZSTD_isError(z) || z != rawsize)
    goto done;
  Reader r = {raw, z, 0, 0};
  double e = getfloat(&r);
  if (!isfinite(e) || e <= 0)
    goto done;
  uint32_t base = alg ? 0 : get(&r);
  uint32_t nb = get(&r), prev = 0;
  if (nb > max)
    goto done;
  if (nb)
    prev = get(&r);
  for (uint32_t i = 0; i < nb; i++) {
    uint32_t b = get(&r) + base + prev;
    prev = b - base;
    uint32_t na = get(&r);
    if (r.failed || na > max)
      goto done;
    for (uint32_t j = 0; j < na; j++) {
      double a = getfloat(&r);
      uint32_t nt = get(&r), t = 0;
      if (r.failed || nt > max)
        goto done;
      for (uint32_t k = 0; k < nt; k++) {
        uint32_t dt = get(&r);
        if (dt > UINT32_MAX - t)
          goto done;
        t += dt;
        if (append(s, &m, max, t, a, (double)(float)(signed32(b) * e)))
          goto done;
      }
    }
  }
  if (!alg) {
    uint32_t na = get(&r);
    if (na > max)
      goto done;
    for (uint32_t i = 0; i < na; i++) {
      double a = getfloat(&r);
      uint32_t nt = get(&r), pb = get(&r);
      if (r.failed || nt > max)
        goto done;
      for (uint32_t j = 0; j < nt; j++) {
        uint32_t b = get(&r) + base + pb;
        pb = b - base;
        uint32_t t = get32(&r);
        if (append(s, &m, max, t, a, (double)(float)(signed32(b) * e)))
          goto done;
      }
    }
    uint32_t nt = get(&r);
    if (nt > max)
      goto done;
    if (nt) {
      uint32_t pb = get(&r);
      for (uint32_t j = 0; j < nt; j++) {
        uint32_t b = get(&r) + base + pb;
        pb = b - base;
        double a = getfloat(&r);
        uint32_t t = get32(&r);
        if (append(s, &m, max, t, a, (double)(float)(signed32(b) * e)))
          goto done;
      }
    }
  }
  {
    uint32_t last = get(&r);
    if (r.failed || r.at != r.size || !m || last > INT32_MAX)
      goto done;
    qsort(s, m, sizeof(*s), cmpt);
    uint32_t origin = s[0].t;
    if (last < origin || last - origin >= MS_MAX)
      goto done;
    size_t rows = (size_t)(last - origin) + 1;
    if (cap < rows || (timestamps && timestamp_count < rows)) {
      status = -2;
      goto done;
    }
    if (timestamps) {
      for (size_t j = 0; j < rows; j++)
        if (timestamps[j] != (int64_t)origin + (int64_t)j)
          goto done;
    }
    for (size_t j = 0; j < m; j++) {
      uint32_t end = j + 1 < m ? s[j + 1].t : last + 1;
      if (s[j].t >= end || end > last + 1)
        goto done;
      for (uint32_t t = s[j].t; t < end; t++) {
        double v = ms_a(s[j]) * (double)(t - s[j].t) + s[j].b;
        if (!isfinite(v))
          goto done;
        out[t - origin] = v;
      }
    }
    *used = rows;
    status = 0;
  }
done:
  free(raw);
  free(s);
  return status;
}
int ms_c_decode_time(const uint8_t *p, size_t n, int a,
                     const int64_t *timestamps, size_t timestamp_count,
                     double *out, size_t cap, size_t *u) {
  return ms_read_time(p, n, a, timestamps, timestamp_count, out, cap, u);
}
int ms_c_decode(const uint8_t *p, size_t n, int a, double *out, size_t cap,
                size_t *u) {
  return ms_c_decode_time(p, n, a, NULL, 0, out, cap, u);
}
int ms_cpp_decode(const uint8_t *p, size_t n, int a, double *out, size_t cap,
                  size_t *u) {
  return ms_read_time(p, n, a, NULL, 0, out, cap, u);
}
