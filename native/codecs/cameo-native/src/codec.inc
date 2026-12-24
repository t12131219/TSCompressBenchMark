#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t total_values, retained_points, raw_fallback_count;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(retained_points) "," BB_INSTRUMENT_FIELD(raw_fallback_count) "}",
    last_instrument.total_values, last_instrument.retained_points, last_instrument.raw_fallback_count)
#endif
/* CAM1: little endian, exact frame consumption, delta-varint indices + f64.
 * Shared framing makes language comparisons independent of packaging choices.
 */
static void put32(uint8_t *p, uint32_t v) {
  for (int i = 0; i < 4; i++)
    p[i] = (uint8_t)(v >> (8 * i));
}
static uint32_t get32(const uint8_t *p) {
  uint32_t v = 0;
  for (int i = 0; i < 4; i++)
    v |= (uint32_t)p[i] << (8 * i);
  return v;
}
static void put64(uint8_t *p, double x) {
  uint64_t b;
  memcpy(&b, &x, 8);
  for (int i = 0; i < 8; i++)
    p[i] = (uint8_t)(b >> (8 * i));
}
static double get64(const uint8_t *p) {
  uint64_t b = 0;
  double x;
  for (int i = 0; i < 8; i++)
    b |= (uint64_t)p[i] << (8 * i);
  memcpy(&x, &b, 8);
  return x;
}
static size_t vsize(uint32_t x) {
  size_t z = 1;
  while (x >= 128) {
    x >>= 7;
    z++;
  }
  return z;
}
static size_t putvar(uint8_t *p, uint32_t x) {
  size_t z = 0;
  while (x >= 128) {
    p[z++] = (uint8_t)(x | 128);
    x >>= 7;
  }
  p[z++] = (uint8_t)x;
  return z;
}
static int getvar(const uint8_t *p, size_t size, size_t *pos, uint32_t *x) {
  uint32_t v = 0;
  int shift = 0;
  size_t start = *pos;
  while (*pos < size && shift <= 28) {
    uint8_t b = p[(*pos)++];
    if (shift == 28 && (b & 0xf0))
      return -1;
    v |= (uint32_t)(b & 127) << shift;
    if (!(b & 128)) {
      if (*pos - start != vsize(v))
        return -1;
      *x = v;
      return 0;
    }
    shift += 7;
  }
  return -1;
}
size_t cameo_bound(size_t n) { return n > 0 && n <= 65536 ? 24 + 9 * n : 0; }
int cameo_pack(const double *x, size_t n, const cameo_options *o,
               const uint8_t *keep, uint8_t *out, size_t capacity,
               size_t *written) {
  if (written)
    *written = 0;
  if (!keep || !out || !written || !valid(x, n, o) || !keep[0] || !keep[n - 1])
    return -1;
  size_t count = 0, need = 24, prev = 0;
  int nonfinite = 0;
  for (size_t i = 0; i < n; i++) {
    if (keep[i] > 1)
      return -1;
    if (!isfinite(x[i]))
      nonfinite = 1;
    if (keep[i]) {
      need += 8 + vsize((uint32_t)(i - prev));
      prev = i;
      count++;
    }
  }
  int raw = count == n || nonfinite;
  if (raw) {
    count = n;
    need = 24 + 8 * n;
  }
  if (capacity < need)
    return -2;
  memcpy(out, "CAM1", 4);
  out[4] = (uint8_t)o->variant;
  out[5] = (uint8_t)raw;
  out[6] = (uint8_t)((o->variant & 1) ? o->kappa : 1);
  out[7] = 0;
  put32(out + 8, (uint32_t)n);
  put32(out + 12, (uint32_t)count);
  put64(out + 16, o->threshold);
  size_t pos = 24;
  prev = 0;
  for (size_t i = 0; i < n; i++)
    if (raw || keep[i]) {
      if (!raw) {
        pos += putvar(out + pos, (uint32_t)(i - prev));
        prev = i;
      }
      put64(out + pos, x[i]);
      pos += 8;
    }
#ifdef TSCB_INSTRUMENT
  last_instrument.total_values = n;
  last_instrument.retained_points = count;
  last_instrument.raw_fallback_count = raw;
#endif
  *written = pos;
  return 0;
}
int cameo_encode(const double *x,size_t n,const cameo_options *o,uint8_t *out,size_t cap,size_t *written){
  return cameo_encode_ex(x,n,o,out,cap,written,NULL);
}
int cameo_encode_ex(const double *x, size_t n, const cameo_options *o,
                 uint8_t *out, size_t capacity, size_t *written,cameo_execution_stats *execution) {
  if (written)
    *written = 0;
  if (!out || !written || !valid(x, n, o))
    return -1;
  uint8_t *keep = malloc(n);
  double *y = malloc(n * sizeof(double));
  if (!keep || !y) {
    free(keep);
    free(y);
    return -3;
  }
  int rc = cameo_build_model(x, n, o, keep, y, execution);
  if (execution)
    execution->workspace_peak_bytes += n;
  if (!rc)
    rc = cameo_pack(y, n, o, keep, out, capacity, written);
  free(y);
  free(keep);
  return rc;
}
static int read_header(const uint8_t *p, size_t size, size_t *rows, size_t *kept) {
  if (!p || size < 24 || memcmp(p, "CAM1", 4) || p[4] > 3 ||
      p[5] > 1 || !p[6] || p[6] > 64 || p[7] || !isfinite(get64(p + 16)) ||
      get64(p + 16) <= 0 || get64(p + 16) > 2)
    return -1;
  size_t n = get32(p + 8), m = get32(p + 12);
  if (!n || n > 65536 || !m || m > n || (!p[5] && n > 1 && m < 2))
    return -1;
  *rows = n;
  *kept = m;
  return 0;
}

int cameo_unpack(const uint8_t *p, size_t size, size_t rows, uint32_t *indices,
                 double *values, size_t capacity, size_t *count) {
  if (count)
    *count = 0;
  size_t n, m;
  if (!count || !values || read_header(p, size, &n, &m) || n != rows)
    return -1;
  if (capacity < m)
    return -2;
  if (p[5]) {
    if (m != n || size != 24 + 8 * n)
      return -1;
    for (size_t i = 0; i < n; i++)
      values[i] = get64(p + 24 + 8 * i);
  } else {
    if (!indices)
      return -1;
    size_t pos = 24, prev = 0;
    for (size_t j = 0; j < m; j++) {
      uint32_t d;
      if (getvar(p, size, &pos, &d) || size - pos < 8 || (j == 0 && d != 0) ||
          (j > 0 && !d) || d >= n - prev)
        return -1;
      indices[j] = prev += d;
      values[j] = get64(p + pos);
      pos += 8;
      if (!isfinite(values[j]))
        return -1;
    }
    if (prev != n - 1 || pos != size)
      return -1;
  }
  *count = m;
  return 0;
}

int cameo_interpolate(const uint32_t *indices, const double *values, size_t count,
                      double *out) {
  out[0] = values[0];
  for (size_t j = 1; j < count; j++) {
    size_t left = indices[j - 1], right = indices[j];
    for (size_t i = left + 1; i < right; i++) {
      out[i] = interpolate(values[j - 1], values[j], i - left, right - left);
      if (!isfinite(out[i]))
        return -1;
    }
    out[right] = values[j];
  }
  return 0;
}

int cameo_decode(const uint8_t *p, size_t size, double *out, size_t capacity,
                 size_t *count) {
  if (count)
    *count = 0;
  size_t n, m;
  if (!out || !count || read_header(p, size, &n, &m))
    return -1;
  if (capacity < n)
    return -2;
  uint32_t *indices = p[5] ? NULL : malloc(m * sizeof(*indices));
  double *values = p[5] ? out : malloc(m * sizeof(*values));
  int rc = -3;
  if (p[5] || (indices && values)) {
    rc = cameo_unpack(p, size, n, indices, values, m, &m);
    if (!rc && indices)
      rc = cameo_interpolate(indices, values, m, out);
  }
  if (!p[5]) {
    free(indices);
    free(values);
  }
  if (!rc)
    *count = n;
  return rc;
}
