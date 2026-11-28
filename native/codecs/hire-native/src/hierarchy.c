#include "internal.h"
int hi_c_enc(const double *x, size_t nb, uint32_t b, uint32_t start, double eps,
             uint16_t *codes) {
  double *curr = (double *)malloc(b * sizeof(double));
  if (!curr)
    return -2;
  const double qrange = ceil(1.0 / (2.0 * eps));
  for (size_t j = 0; j < nb; j++) {
    memcpy(curr, x + j * b, b * sizeof(double));
    size_t cell = 0;
    for (uint32_t k = 1u << start; k <= b; k *= 2) {
      uint32_t width = b / k;
      double r = 0;
      for (uint32_t i = 0; i < k; i++) {
        double *p = curr + (size_t)i * width;
        double mean = hi_pairwise(p, width) / (double)width;
        int16_t h = (int16_t)nearbyint(mean * qrange);
        codes[(cell + 1 + i) * nb + j] = hi_half((double)h);
        double v = (double)h / qrange;
        for (uint32_t t = 0; t < width; t++) {
          p[t] -= v;
          double e = fabs(p[t]);
          if (e > r)
            r = e;
        }
      }
      codes[cell * nb + j] = hi_half(r);
      cell += 1 + k;
    }
  }
  free(curr);
  return 0;
}
int hi_c_dec(const uint16_t *codes, size_t nb, uint32_t b, uint32_t start,
             double eps, double request, double *out) {
  double q = ceil(1.0 / (2.0 * eps));
  for (size_t j = 0; j < nb; j++) {
    double *p = out + j * b;
    memset(p, 0, b * sizeof(double));
    size_t cell = 0;
    for (uint32_t k = 1u << start; k <= b; k *= 2) {
      uint32_t w = b / k;
      for (uint32_t i = 0; i < k; i++) {
        double h = hi_unhalf(codes[(cell + 1 + i) * nb + j]);
        for (uint32_t t = 0; t < w; t++)
          p[(size_t)i * w + t] += h;
      }
      double r = hi_unhalf(codes[cell * nb + j]);
      cell += 1 + k;
      if (r < request || r < eps)
        break;
    }
    for (uint32_t i = 0; i < b; i++)
      p[i] /= q;
  }
  return 0;
}
int hire_c_encode(const double *x, size_t n, double eps, uint32_t b, uint32_t s,
                  uint8_t **out, size_t *len) {
  return hi_encode(x, n, eps, b, s, out, len, hi_c_enc);
}
int hire_c_decode(const uint8_t *x, size_t n, double req, double **out,
                  size_t *len) {
  return hi_decode(x, n, req, out, len, hi_c_dec);
}
