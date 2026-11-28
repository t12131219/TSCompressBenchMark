/* COF1 little-endian framing. Shared format/kernel between C and C++. */
static void co_u32(uint8_t *p, uint32_t v) {
  for (int j = 0; j < 4; j++)
    p[j] = (uint8_t)(v >> (8 * j));
}
static uint32_t co_get32(const uint8_t *p) {
  uint32_t v = 0;
  for (int j = 0; j < 4; j++)
    v |= (uint32_t)p[j] << (8 * j);
  return v;
}
static void co_f64(uint8_t *p, double x) {
  uint64_t v;
  memcpy(&v, &x, 8);
  for (int j = 0; j < 8; j++)
    p[j] = (uint8_t)(v >> (8 * j));
}
static double co_get64(const uint8_t *p) {
  uint64_t v = 0;
  double x;
  for (int j = 0; j < 8; j++)
    v |= (uint64_t)p[j] << (8 * j);
  memcpy(&x, &v, 8);
  return x;
}
static size_t co_var(uint8_t *p, size_t v) {
  size_t k = 0;
  while (v >= 128) {
    p[k++] = (uint8_t)((v & 127) | 128);
    v >>= 7;
  }
  p[k++] = (uint8_t)v;
  return k;
}
static int co_readvar(const uint8_t *p, size_t size, size_t *pos, size_t *v) {
  *v = 0;
  for (int j = 0; j < 3; j++) {
    if (*pos >= size)
      return -1;
    uint8_t b = p[(*pos)++];
    *v |= (size_t)(b & 127) << (7 * j);
    if (!(b & 128))
      return (j && !(b & 127)) ? -1 : 0;
  }
  return -1;
}
size_t co_bound(size_t n) { return n && n <= CO_MAX_N ? 32 + 9 * n : 0; }
int co_forward(const double *x, size_t n, int alg, double f, double *re,
               double *im) {
  if (!x || !re || !im || !n || (alg == CO_DCT ? !co_dct_bound(n) : n > CO_MAX_N) ||
      (alg != CO_DFT && alg != CO_DCT) || !isfinite(f) || f < 0 || f > 1)
    return -1;
  for (size_t j = 0; j < n; j++)
    if (!isfinite(x[j]))
      return -1;
  return co_frequency_forward(x, n, alg, f, re, im);
}
int co_inverse(const double *re, const double *im, size_t n, int alg,
               double *out) {
  if (!re || !im || !out || !n || (alg == CO_DCT ? !co_dct_bound(n) : n > CO_MAX_N) ||
      (alg != CO_DFT && alg != CO_DCT))
    return -1;
  return co_frequency_inverse(re, im, n, alg, out);
}
int co_encode(const double *x, size_t n, const co_options *o, uint8_t *out,
              size_t cap, size_t *written) {
  if (written)
    *written = 0;
  if (!out || !written || !co_valid(x, n, o))
    return -1;
  if (cap < (o->algorithm == CO_DCT ? co_dct_bound(n) : co_bound(n)))
    return -2;
  if (o->algorithm == CO_DCT)
    return co_dct_encode_f64(x, n, o->fraction, out, cap, written);
  /* Scratch has headroom for an unprofitable sparse representation. */
  uint8_t *tmp = (uint8_t *)malloc(20 * n + 32), *keep = (uint8_t *)malloc(n);
  double *v = (double *)calloc(2 * n, sizeof(double));
  if (!tmp || !keep || !v) {
    free(tmp);
    free(keep);
    free(v);
    return -3;
  }
  size_t pos = 32, m = 0, prev = 0;
  int mode = 0, rc = 0, finite = 1;
  const double *points = x;
  for (size_t j = 0; j < n; j++)
    if (!isfinite(x[j]) || fabs(x[j]) > 1e300)
      finite = 0;
  if (finite && co_line_algorithm(o->algorithm)) {
    if (!co_segment_algorithm(o->algorithm))
      points = v;
    rc = co_select_points(x, n, o, keep, points == v ? v : NULL);
    mode = 1;
    if (!rc) {
      for (size_t j = 0; j < n; j++)
        if (keep[j]) {
          pos += co_var(tmp + pos, j - prev);
          co_f64(tmp + pos, points[j]);
          pos += 8;
          prev = j;
          m++;
        }
    }
  } else if (finite) {
    rc = co_forward(x, n, o->algorithm, o->fraction, v, v + n);
    mode = 2;
    if (!rc)
      for (size_t j = 0; j < 2 * n; j++)
        if (!isfinite(v[j]))
          finite = 0;
    if (!rc && finite) {
      for (size_t j = 0; j < n; j++)
        if (v[j] != 0 || v[n + j] != 0) {
          pos += co_var(tmp + pos, j - prev);
          co_f64(tmp + pos, v[j]);
          co_f64(tmp + pos + 8, v[n + j]);
          pos += 16;
          prev = j;
          m++;
        }
    }
  }
  if (rc) {
    free(tmp);
    free(keep);
    free(v);
    return rc;
  }
  int retained_model = co_line_algorithm(o->algorithm) && m < n;
  if (!finite || mode == 0 || (!retained_model && pos >= 32 + 8 * n)) {
    mode = 0;
    m = n;
    pos = 32;
    for (size_t j = 0; j < n; j++) {
      co_f64(tmp + pos, points[j]);
      pos += 8;
    }
  }
  memset(tmp, 0, 32);
  memcpy(tmp, "COF1", 4);
  tmp[4] = (uint8_t)o->algorithm;
  tmp[5] = (uint8_t)mode;
  co_u32(tmp + 8, (uint32_t)n);
  co_u32(tmp + 12, (uint32_t)m);
  co_f64(tmp + 16, o->algorithm < 3
                       ? o->acf_threshold
                       : (co_segment_algorithm(o->algorithm) ? o->swab_error : o->fraction));
  co_u32(tmp + 24, o->algorithm < 3 ? (uint32_t)o->lags : 0);
  memcpy(out, tmp, pos);
  *written = pos;
  free(tmp);
  free(keep);
  free(v);
  return 0;
}
int co_decode(const uint8_t *p, size_t size, double *out, size_t cap,
              size_t *count) {
  if (count)
    *count = 0;
  if (!p || !out || !count || size < 32 || memcmp(p, "COF1", 4) || p[4] > CO_BOTTOM_UP ||
      p[5] > 3 || p[6] || p[7] || co_get32(p + 28))
    return -1;
  size_t n = co_get32(p + 8), m = co_get32(p + 12), pos = 32, prev = 0;
  int mode = p[5], alg = p[4];
  double param = co_get64(p + 16);
  uint32_t lags = co_get32(p + 24);
  if (!n || (alg == CO_DCT ? !co_dct_bound(n) : n > CO_MAX_N) || m > n || !isfinite(param) ||
      (alg < 3
           ? (param <= 0 || param > 2 || !lags || lags > CO_MAX_LAGS)
           : (lags != 0 || param < 0 || (alg == CO_SWAB ? param == 0 : (alg != CO_BOTTOM_UP && param > 1)))))
    return -1;
  if ((mode == 1 && !co_line_algorithm(alg)) || (mode == 2 && alg != 4) ||
      (mode == 3 && alg != 5))
    return -1;
  if (cap < n)
    return -2;
  if (mode == 0) {
    if (m != n || size != 32 + 8 * n)
      return -1;
    for (size_t j = 0; j < n; j++)
      out[j] = co_get64(p + 32 + 8 * j);
    *count = n;
    return 0;
  }
  if (mode == 3) {
    if (size != 32 + 8 * m)
      return -1;
    int rc = co_dct_restore_f64(p + 32, m, n, out);
    if (!rc)
      *count = n;
    return rc;
  } else if (mode == 1) {
    if (m < (n == 1 ? 1 : 2))
      return -1;
    double before = 0;
    for (size_t j = 0; j < m; j++) {
      size_t d;
      if (co_readvar(p, size, &pos, &d) || (j && !d) || d >= n ||
          prev + d >= n || size - pos < 8)
        return -1;
      size_t idx = prev + d;
      double val = co_get64(p + pos);
      pos += 8;
      if (!isfinite(val) || (!j && idx != 0))
        return -1;
      if (j) {
        double slope = (val - before) / (idx - prev);
        for (size_t k = prev + 1; k < idx; k++) {
          double t = (double)(k - prev) / (idx - prev);
          out[k] = isfinite(slope) ? before + slope * (k - prev)
                                   : (1 - t) * before + t * val;
        }
      }
      out[idx] = val;
      prev = idx;
      before = val;
    }
    if (pos != size || (alg != CO_SWAB && prev != n - 1))
      return -1;
    *count = prev + 1;
    return 0;
  } else {
    double *v = (double *)calloc(2 * n, sizeof(double));
    if (!v)
      return -3;
    for (size_t j = 0; j < m; j++) {
      size_t d;
      if (co_readvar(p, size, &pos, &d) || (j && !d) || d >= n ||
          prev + d >= n || size - pos < 16) {
        free(v);
        return -1;
      }
      prev += d;
      v[prev] = co_get64(p + pos);
      v[n + prev] = co_get64(p + pos + 8);
      pos += 16;
    }
    int valid = pos == size;
    for (size_t j = 0; j < 2 * n; j++)
      if (!isfinite(v[j]))
        valid = 0;
    if (!valid) {
      free(v);
      return -1;
    }
    int rc = co_inverse(v, v + n, n, alg, out);
    free(v);
    if (rc)
      return rc;
  }
  for (size_t j = 0; j < n; j++)
    if (!isfinite(out[j]))
      return -1;
  *count = n;
  return 0;
}
