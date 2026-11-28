#define PROBE(R, P, AGGREGATE)                                                  \
  do {                                                                          \
    int m = (int)n / k;                                                         \
    R *buf = malloc((m * (AGGREGATE + 2) + 6 * l) * sizeof(R));                  \
    if (!buf) {                                                                 \
      rc = -3;                                                                  \
      break;                                                                    \
    }                                                                           \
    P##State s = {.n = (int)n, .m = m, .k = k, .l = l, .y = y};                  \
    s.z = AGGREGATE ? buf : (R *)y;                                              \
    s.delta = buf + AGGREGATE * m;                                              \
    s.keys = s.delta + m;                                                       \
    s.stats = s.keys + m;                                                       \
    s.raw = s.stats + 5 * l;                                                    \
    P##fit(&s);                                                                 \
    *incremental = (double)P##candidate(&s, left, right, 0, 1, 0);                \
    free(buf);                                                                  \
  } while (0)

int cameo_probe(const double *x, size_t n, const cameo_options *o, size_t left,
                size_t right, double *incremental, double *direct) {
  if (!incremental || !direct || !valid(x, n, o) || right >= n ||
      left >= right || right - left < 2)
    return -1;
  double *y = malloc(n * sizeof(double));
  long double *comparison = malloc(2 * n * sizeof(long double));
  uint8_t *keep = malloc(n);
  if (!y || !comparison || !keep) {
    free(y);
    free(comparison);
    free(keep);
    return -3;
  }
  int k, l, rc = 0;
  if (!prepare(x, n, o, keep, y, &k, &l) || right > n / k * k)
    rc = -1;
  else if (o->variant & 1) {
    PROBE(long double, q_, 1);
  } else {
    PROBE(double, d_, 0);
  }
  if (!rc)
    *direct = audited_error(x, y, (int)n, k, l, comparison);
  free(y);
  free(comparison);
  free(keep);
  return rc;
}
#undef PROBE
