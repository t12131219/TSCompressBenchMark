#include "fft_kernel.h"
#include "line_kernel.h"
static int co_select_points(const double *x, size_t n, const co_options *o,
                            uint8_t *keep, double *points) {
  if (!keep || !co_valid(x, n, o) || !co_line_algorithm(o->algorithm))
    return -1;
  int segmentation = co_segment_algorithm(o->algorithm);
  double *d = (double *)malloc((segmentation ? 1 : 4) * n * sizeof(double));
  int *i = (int *)malloc((segmentation ? 6 : 4) * n * sizeof(int));
  if (!d || !i) {
    free(d);
    free(i);
    return -3;
  }
  LineState s;
  memset(&s, 0, sizeof s);
  s.n = (int)n;
  s.l = o->lags;
  s.keys = d;
  if (!segmentation) {
    s.base = d + n;
    s.y = d + 2 * n;
    s.delta = d + 3 * n;
  }
  s.heap = i;
  s.pos = i + n;
  s.left = i + 2 * n;
  s.right = i + 3 * n;
  if (segmentation) {
    s.start = i + 4 * n;
    s.end = i + 5 * n;
  }
  s.algorithm = o->algorithm;
  if (!segmentation) {
    if (points)
      s.y = points;
    memcpy(s.y, x, n * sizeof(double));
  }
  co_lines(&s, x, o, keep);
  free(d);
  free(i);
  return 0;
}
int co_select(const double *x, size_t n, const co_options *o, uint8_t *keep) {
  return co_select_points(x, n, o, keep, NULL);
}
#include "codec.inc"
