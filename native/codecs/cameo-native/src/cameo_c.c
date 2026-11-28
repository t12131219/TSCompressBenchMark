#include "engine.h"

#define C_RUN(R, P, AGGREGATE)                                                 \
  do {                                                                         \
    int m = (int)n / k;                                                        \
    size_t reals = (AGGREGATE ? m : 0) + (size_t)t * (m + 5 * l) +                \
                   6 * l + n + 2 * o->hops;                                    \
    size_t ints = 4 * n + 2 * o->hops;                                          \
    R *buf = malloc(reals * sizeof(R));                                         \
    int *ib = malloc(ints * sizeof(int));                                       \
    if (!buf || !ib) {                                                         \
      free(buf);                                                               \
      free(ib);                                                                \
      return -3;                                                               \
    }                                                                          \
    P##State s = {.n = (int)n, .m = m, .l = l, .k = k, .threads = t,              \
                  .hops = o->hops, .y = y, .execution = execution};             \
    s.z = AGGREGATE ? buf : (R *)y;                                             \
    s.delta = buf + (AGGREGATE ? m : 0);                                        \
    s.trial = s.delta + (size_t)t * m;                                          \
    s.raw = s.trial + (size_t)t * l * 5;                                        \
    s.stats = s.raw + l;                                                       \
    s.keys = s.stats + 5 * l;                                                  \
    s.scores = s.keys + n;                                                     \
    s.heap = ib;                                                               \
    s.pos = ib + n;                                                            \
    s.left = ib + 2 * n;                                                       \
    s.right = ib + 3 * n;                                                      \
    s.neighbors = ib + 4 * n;                                                  \
    workspace_record(execution, n * sizeof(double) + reals * sizeof(R) +         \
                                     ints * sizeof(int));                     \
    P##run(&s, o, keep);                                                       \
    free(buf);                                                                 \
    free(ib);                                                                  \
  } while (0)

int cameo_build_model(const double *x, size_t n, const cameo_options *o,
                        uint8_t *keep, double *y, cameo_execution_stats *execution) {
  if (!keep || !y || !valid(x, n, o))
    return -1;
  if (execution) {
    memset(execution, 0, sizeof(*execution));
    execution_init(execution, o, n);
  }
  int k, l, t = o->variant >= 2 ? o->threads : 1;
  if (prepare(x, n, o, keep, y, &k, &l)) {
    if (o->variant & 1) {
      C_RUN(long double, q_, 1);
    } else {
      C_RUN(double, d_, 0);
    }
  }
  return 0;
}

int cameo_select_ex(const double *x, size_t n, const cameo_options *o,
                    uint8_t *keep, cameo_execution_stats *execution) {
  if (!keep || !valid(x, n, o))
    return -1;
  double *y = malloc(n * sizeof(double));
  if (!y)
    return -3;
  int rc = cameo_build_model(x, n, o, keep, y, execution);
  free(y);
  return rc;
}

int cameo_select(const double *x, size_t n, const cameo_options *o, uint8_t *keep) {
  return cameo_select_ex(x, n, o, keep, NULL);
}

#include "codec.inc"
#include "probe.inc"
