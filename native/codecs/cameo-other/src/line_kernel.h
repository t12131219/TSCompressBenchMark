#include "cameo_other.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>
#define CO_MAX_N 65536
#define CO_MAX_LAGS 64

typedef struct {
  int n, l, size, algorithm;
  double *base, *y, *delta, *keys;
  int *heap, *pos, *left, *right, *start, *end;
  double stats[5 * CO_MAX_LAGS], raw[CO_MAX_LAGS];
} LineState;

static int co_line_algorithm(int alg) {
  return alg <= CO_SWAB || alg == CO_BOTTOM_UP;
}

static int co_segment_algorithm(int alg) {
  return alg == CO_SWAB || alg == CO_BOTTOM_UP;
}

static int co_valid(const double *x, size_t n, const co_options *o) {
  return x && o && n > 0 && (o->algorithm == CO_DCT ? co_dct_bound(n) != 0 : n <= CO_MAX_N) &&
         o->algorithm >= 0 &&
         o->algorithm <= CO_BOTTOM_UP && o->lags > 0 && o->lags <= CO_MAX_LAGS &&
         isfinite(o->acf_threshold) && o->acf_threshold > 0 &&
         o->acf_threshold <= 2 && isfinite(o->swab_error) &&
         (o->swab_error > 0 || (o->algorithm == CO_BOTTOM_UP && o->swab_error == 0)) &&
         isfinite(o->fraction) && o->fraction >= 0 &&
         o->fraction <= 1;
}
static int co_less(LineState *s, int a, int b) {
  return s->keys[a] < s->keys[b] ||
         (s->algorithm == CO_PIP && s->keys[a] == s->keys[b] && a < b);
}
static void co_swap(LineState *s, int a, int b) {
  int id = s->heap[a];
  s->heap[a] = s->heap[b];
  s->heap[b] = id;
  s->pos[s->heap[a]] = a;
  s->pos[s->heap[b]] = b;
}
static int co_up(LineState *s, int i) {
  while (i > 0) {
    int p = (i - 1) / 2;
    if (!co_less(s, s->heap[i], s->heap[p]))
      break;
    co_swap(s, i, p);
    i = p;
  }
  return i;
}
static void co_down(LineState *s, int i) {
  for (;;) {
    int c = i * 2 + 1;
    if (c >= s->size)
      break;
    if (c + 1 < s->size && co_less(s, s->heap[c + 1], s->heap[c]))
      c++;
    if (!co_less(s, s->heap[c], s->heap[i]))
      break;
    co_swap(s, c, i);
    i = c;
  }
}
/* Lift the smaller child to its parent before placing the original key.
 * VW, TP and SWAB retain this ordering when the scores are equal. */
static void co_source_heapify(LineState *s) {
  for (int start = s->size / 2; start >= 0; start--) {
    int i = start, child;
    while ((child = i * 2 + 1) < s->size) {
      if (child + 1 < s->size && co_less(s, s->heap[child + 1], s->heap[child]))
        child++;
      co_swap(s, i, child);
      i = child;
    }
    while (i > start) {
      int parent = (i - 1) / 2;
      if (!co_less(s, s->heap[i], s->heap[parent]))
        break;
      co_swap(s, i, parent);
      i = parent;
    }
  }
}
static void co_reheap(LineState *s, int id) {
  co_down(s, co_up(s, s->pos[id]));
}
static int co_pop(LineState *s) {
  int id = s->heap[0];
  s->size--;
  if (s->size) {
    s->heap[0] = s->heap[s->size];
    s->pos[s->heap[0]] = 0;
    co_down(s, 0);
  }
  s->pos[id] = -1;
  return id;
}
/* Root of the residual sum of squares on the original value scale. */
static double co_rss(const double *x, int a, int b) {
  int n = b - a + 1;
  if (n <= 1)
    return 0;
  double sum_x = 0, sum_y = 0, sum_x2 = 0, sum_xy = 0;
  for (int i = a; i <= b; i++) {
    sum_x += i;
    sum_y += x[i];
    sum_x2 += (double)i * i;
    sum_xy += i * x[i];
  }
  double var_x = sum_x2 - sum_x * sum_x / n;
  double slope = (sum_xy - sum_x * sum_y / n) / var_x;
  double intercept = sum_y / n - slope * (sum_x / n), sse = 0;
  for (int i = a; i <= b; i++) {
    double residual = x[i] - (slope * i + intercept);
    sse += residual * residual;
  }
  return sqrt(sse);
}

/* Pairs start before end_buffer and can include the row at end_buffer. */
static int co_bottom_up(LineState *s, const double *x, int begin,
                        int end_buffer, double limit) {
  int count = (end_buffer - begin + 1) / 2;
  for (int j = 0; j < count; j++) {
    int a = begin + 2 * j;
    s->start[j] = a;
    s->end[j] = a + 1 < s->n ? a + 1 : a;
    s->left[j] = j - 1;
    s->right[j] = j + 1 < count ? j + 1 : -1;
    s->keys[j] = INFINITY;
    s->heap[j] = j;
    s->pos[j] = j;
  }
  for (int j = 0; j < count - 1; j++)
    s->keys[j] = co_rss(x, s->start[j], s->end[j + 1]);
  s->size = count;
  co_source_heapify(s);
  while (s->size > 1 && s->keys[s->heap[0]] < limit) {
    int id = co_pop(s), a = s->left[id], b = s->right[id];
    s->start[b] = s->start[id];
    s->left[b] = a;
    if (a >= 0) {
      s->right[a] = b;
      s->keys[a] = co_rss(x, s->start[a], s->end[b]);
      co_reheap(s, a);
    }
    int c = s->right[b];
    s->keys[b] = c < 0 ? INFINITY : co_rss(x, s->start[b], s->end[c]);
    co_reheap(s, b);
  }
  int first = s->heap[0];
  while (s->left[first] >= 0)
    first = s->left[first];
  return first;
}

static void co_swab(LineState *s, const double *x, double limit, uint8_t *keep) {
  int window = s->n / 4;
  if (!window)
    return;
  memset(keep, 0, (size_t)s->n);
  int lower = window / 2, upper = 2 * window, i = 0, end = window;
  while (i < s->n && end > i) {
    int first = co_bottom_up(s, x, i, end, limit);
    keep[s->start[first]] = keep[s->end[first]] = 1;
    if (end >= s->n - 1) {
      int second = s->right[first];
      for (int j = second >= 0 ? s->right[second] : -1; j >= 0; j = s->right[j])
        keep[s->start[j]] = keep[s->end[j]] = 1;
      break;
    }
    int next = end + 1;
    double cost = 0;
    while (next < s->n - 1 && cost < limit) {
      cost = co_rss(x, end, next);
      next++;
    }
    i = s->end[first] + 1;
    end = next;
    window = end - i;
    if (window <= lower) {
      end += lower - 1;
      if (end > s->n)
        end = s->n;
    }
    if (window - i >= upper)
      end -= window - upper - 1;
  }
}

#include "line_acf.h"
#include "turning_points.h"

static double co_vw_area(const double *y, int a, int b, int c) {
  return fabs(a * (y[b] - y[c]) + b * (y[c] - y[a]) +
              c * (y[a] - y[b])) * 0.5;
}

static double co_pip_distance(const double *x, int a, int i, int b) {
  return fabs(x[a] + (x[b] - x[a]) * (i - a) / (b - a) - x[i]);
}

static void co_importance_points(LineState *s, const double *x, double threshold,
                                 uint8_t *keep) {
  const int vw = s->algorithm == CO_VW, n = s->n;
  co_acf_fit(s, x);
  s->size = n;
  for (int i = 0; i < n; i++) {
    s->left[i] = i - 1;
    s->right[i] = i + 1;
    s->heap[i] = s->pos[i] = i;
    s->keys[i] = (i == 0 || i == n - 1) ? INFINITY :
        (vw ? co_vw_area(x, i - 1, i, i + 1) : co_pip_distance(x, i - 1, i, i + 1));
  }
  co_source_heapify(s);
  double error = 0;
  while (s->size > 2 && s->keys[s->heap[0]] < INFINITY) {
    int i = co_pop(s), a = s->left[i], b = s->right[i];
    double key = s->keys[i];
    if (!vw || key != 0) {
      co_acf_interpolate(s, a, b);
      error = co_acf_error(s);
    }
    if (error >= threshold)
      break;
    keep[i] = 0;
    s->right[a] = b;
    s->left[b] = a;
    /* VW updates the right neighbor first. PIP uses fixed input ordinates. */
    int neighbors[] = {vw ? b : a, vw ? a : b};
    for (int j = 0; j < 2; j++) {
      int k = neighbors[j];
      if (k == 0 || k == n - 1)
        continue;
      int left = s->left[k], right = s->right[k];
      double value = vw ? co_vw_area(s->y, k, left, right) : co_pip_distance(x, left, k, right);
      if (vw && value <= key)
        value = key;
      if (value != s->keys[k]) {
        s->keys[k] = value;
        co_reheap(s, k);
      }
    }
  }
}

static void co_lines(LineState *s, const double *x, const co_options *o,
                     uint8_t *keep) {
  int n = s->n;
  memset(keep, 1, (size_t)n);
  for (int i = 0; i < n; i++)
    if (!isfinite(x[i]))
      return;
  if (o->algorithm == CO_SWAB) {
    co_swab(s, x, o->swab_error, keep);
  } else if (o->algorithm == CO_BOTTOM_UP) {
    memset(keep, 0, (size_t)n);
    for (int j = co_bottom_up(s, x, 0, n, o->swab_error); j >= 0; j = s->right[j])
      keep[s->start[j]] = keep[s->end[j]] = 1;
  } else if (n >= 8 && n > s->l) {
    if (o->algorithm == CO_TP)
      co_tp(s, x, o->acf_threshold, keep);
    else
      co_importance_points(s, x, o->acf_threshold, keep);
  }
}
