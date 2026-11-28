#include "internal.h"
/* Portable C11 DP engine. Layout [layer][time][state], with contiguous states.
   Supports the exact seven upstream paths under explicit input states/speeds.
 */
typedef struct {
  double sy, sy2, sy1, sy2t;
} sums;
typedef struct {
  double p1, p2, p3, p4, inv2;
} powers;
typedef struct {
  size_t columns;
  sums *prefix;
  powers *pow;
} cost_data;
static double channel_cost(const cost_data *c, int s, int t, size_t d,
                           double ps, double pt, double vs) {
  int n = t - s;
  const powers *p = &c->pow[n];
  sums z = c->prefix[(t - 1) * c->columns + d];
  if (s) {
    sums b = c->prefix[(s - 1) * c->columns + d];
    z.sy -= b.sy;
    z.sy2 -= b.sy2;
    z.sy1 -= b.sy1;
    z.sy2t -= b.sy2t;
    z.sy2t = z.sy2t - 2.0 * s * z.sy1 + (double)s * s * z.sy;
    z.sy1 -= s * z.sy;
  }
  double a = p->inv2 * (pt - ps - vs * n), value = a * a * p->p4 / 4.;
  value += a * vs * p->p3;
  value += (a * ps + vs * vs) * p->p2;
  value += 2. * vs * ps * p->p1;
  value += ps * ps * n;
  value -= a * z.sy2t;
  value -= 2. * vs * z.sy1;
  value -= 2. * ps * z.sy;
  value += z.sy2;
  return value;
}
static double interval(const cost_data *c, int s, int t, const double *ps,
                       const double *pt, const double *vs) {
#ifdef __SSE2__
  /* Eigen's reduction over a dynamic vector of doubles uses two 2-lane
     accumulators on the default x86-64 target. */
  if (c->columns >= 2) {
    double sum[4] = {0};
    for (size_t d = 0; d < 2; ++d)
      sum[d] = channel_cost(c, s, t, d, ps[d], pt[d], vs[d]);
    size_t d = 2;
    if (c->columns >= 4) {
      for (; d < 4; ++d)
        sum[d] = channel_cost(c, s, t, d, ps[d], pt[d], vs[d]);
      for (; d + 3 < c->columns; d += 4)
        for (size_t k = 0; k < 4; ++k)
          sum[k] += channel_cost(c, s, t, d + k, ps[d + k], pt[d + k], vs[d + k]);
      sum[0] += sum[2];
      sum[1] += sum[3];
    }
    if (d + 1 < c->columns) {
      for (size_t k = 0; k < 2; ++k)
        sum[k] += channel_cost(c, s, t, d + k, ps[d + k], pt[d + k], vs[d + k]);
      d += 2;
    }
    double result = sum[0] + sum[1];
    return d < c->columns ? result + channel_cost(c, s, t, d, ps[d], pt[d], vs[d]) : result;
  }
#endif
  double result = channel_cost(c, s, t, 0, ps[0], pt[0], vs[0]);
  for (size_t d = 1; d < c->columns; ++d)
    result += channel_cost(c, s, t, d, ps[d], pt[d], vs[d]);
  return result;
}
static size_t ix(int k, int t, int j, int n, int r) {
  return ((size_t)k * n + t) * r + j;
}
static int fit(const sp_input *in, const sp_options *o, sp_model *out,
               size_t columns, const double *initial) {
  int n = in->n, r = in->states,
      mode = o->variant >= 3 && o->variant <= 5 ? o->variant - 3 : o->variant;
  int constrained = mode == 6, K = constrained ? o->changepoints : 0;
  if (K > n - 3)
    K = n > 2 ? n - 3 : 0;
  if (n < 3) {
    out->n = n;
    out->m = 1;
    out->mean = in->mean;
    out->sd = in->sd;
    out->objective = 0;
    for (size_t d = 0; d < columns; ++d)
      out->pieces[d] = (sp_piece){(uint32_t)(n - 1), in->y[d],
                                 n > 1 ? in->y[columns + d] - in->y[d] : 0, 0};
    return 0;
  }
  int layers = constrained ? K + 2 : 1;
  size_t count = (size_t)layers * n * r;
  double *cost = (double *)malloc(count * sizeof(double));
  double *vel = (double *)calloc(count * columns, sizeof(double));
  double *incoming = (double *)calloc(count * columns, sizeof(double));
  int *prev_t = (int *)malloc(count * sizeof(int));
  int *prev_j = (int *)malloc(count * sizeof(int));
  uint8_t *alive = (uint8_t *)calloc((size_t)n * r, 1);
  double *prune = (double *)malloc((size_t)n * r * sizeof(double));
  sums *prefix = (sums *)calloc(((size_t)n + 1) * columns, sizeof(sums));
  powers *power = (powers *)calloc((size_t)n + 1, sizeof(powers));
  int status = -2;
  if (!cost || !vel || !incoming || !prev_t || !prev_j || !alive || !prune ||
      !prefix || !power)
    goto done;
  for (size_t i = 0; i < count; i++) {
    cost[i] = INFINITY;
    prev_t[i] = prev_j[i] = -1;
  }
  for (int t = 0; t < n; t++) {
    for (size_t d = 0; d < columns; ++d) {
      sums z = prefix[t * columns + d];
      double y = in->y[t * columns + d];
      z.sy += y;
      z.sy2 += y * y;
      z.sy1 += y * t;
      z.sy2t += y * t * t;
      prefix[(t + 1) * columns + d] = z;
    }
    double u = t;
    power[t + 1] =
        (powers){.5 * u * (u + 1), 1. / 6. * u * (u + 1) * (2 * u + 1),
                 1. / 4. * u * u * (u + 1) * (u + 1),
                 1. / 5. * u * (u + 1) * (u + .5) *
                     (u - (-3 + sqrt(21.)) / 6.) * (u - (-3 - sqrt(21.)) / 6.),
                 2. / ((u + 1) * (u + 1))};
  }
  cost_data cd = {columns, prefix, power};
  const double *positions = in->positions;
  for (int j = 0; j < r; j++)
    alive[j] = 1;
  for (int t = 0; t < n * r; t++)
    prune[t] = INFINITY;
  for (int layer = constrained ? 1 : 0; layer < layers; layer++) {
    int first = constrained ? layer + 1 : 1;
    for (int t = first; t < n; t++) {
      for (int j = 0; j < r; j++) {
        const double *pt = positions + (t * r + j) * columns, *best_v = NULL;
        double best = INFINITY;
        int bs = -1, bj = -1;
        if (constrained || mode == 0) {
          if (!constrained || layer == 1) {
            for (int i = 0; i < r; i++)
              for (int v = 0; v < in->ns; v++) {
                const double *vs = initial + v * columns;
                double
                       candidate =
                           interval(&cd, 0, t, positions + i * columns, pt, vs);
                if (candidate < best) {
                  best = candidate;
                  bs = 0;
                  bj = i;
                  best_v = vs;
                }
              }
          }
          if (!constrained || layer > 1)
            for (int s = constrained ? layer - 1 : 1; s < t; s++)
              for (int i = 0; i < r; i++) {
                size_t prev = ix(constrained ? layer - 1 : 0, s, i, n, r);
                if (!isfinite(cost[prev]))
                  continue;
                const double *vs = vel + prev * columns;
                double candidate = cost[prev] +
                                   interval(&cd, s, t, positions + (s * r + i) * columns,
                                            pt, vs);
                if (!constrained)
                  candidate += o->beta;
                if (candidate < best) {
                  best = candidate;
                  bs = s;
                  bj = i;
                  best_v = vs;
                }
              }
        } else {
          /* Upstream pruned variants scan states before predecessor times. */
          for (int i = 0; i < r; i++)
            for (int s = 0; s < t; s++)
              if (alive[s * r + i]) {
                if (!s) {
                  for (int v = 0; v < in->ns; v++) {
                    const double *vs = initial + v * columns;
                    double candidate = interval(&cd, 0, t, positions + i * columns, pt, vs);
                    if (candidate < best) {
                      best = candidate;
                      bs = 0;
                      bj = i;
                      best_v = vs;
                    }
                    if (mode == 2 && candidate < prune[i])
                      prune[i] = candidate;
                  }
                } else {
                  size_t prev = ix(0, s, i, n, r);
                  const double *vs = vel + prev * columns;
                  double candidate =
                      cost[prev] +
                      interval(&cd, s, t, positions + (s * r + i) * columns, pt, vs) +
                      o->beta;
                  if (candidate < best) {
                    best = candidate;
                    bs = s;
                    bj = i;
                    best_v = vs;
                  }
                  /* Preserve upstream's asymmetric compare/store. */
                  if (mode == 2 && candidate - o->beta < prune[s * r + i])
                    prune[s * r + i] = candidate;
                }
              }
        }
        if (bs < 0) {
          status = -1;
          goto done;
        }
        size_t at = ix(layer, t, j, n, r);
        cost[at] = best;
        memcpy(incoming + at * columns, best_v, columns * sizeof(double));
        prev_t[at] = bs;
        prev_j[at] = bj;
        int denominator = constrained && layer == 1 ? n - 1 : t - bs;
        const double *ps = positions + (bs * r + bj) * columns;
        for (size_t d = 0; d < columns; ++d)
          vel[at * columns + d] = (mode == 1 || mode == 2)
              ? 2 * (pt[d] - ps[d]) / (t - bs) - best_v[d]
              : 2.0 / (double)denominator * (pt[d] - ps[d]) - best_v[d];
      }
      if (!constrained && (mode == 1 || mode == 2)) {
        double min = INFINITY;
        for (int j = 0; j < r; j++)
          if (cost[ix(0, t, j, n, r)] < min)
            min = cost[ix(0, t, j, n, r)];
        for (int i = 0; i < r; i++) {
          for (int s = 0; s < t; s++)
            if (alive[s * r + i]) {
              int remove = 0;
              if (mode == 2)
                remove = min < prune[s * r + i];
              else if (s) {
                int worse = 0;
                size_t at = ix(0, s, i, n, r);
                for (int j = 0; j < r; j++) {
                  double candidate =
                      cost[at] + interval(&cd, s, t, positions + (s * r + i) * columns,
                                          positions + (t * r + j) * columns, vel + at * columns);
                  if (candidate > cost[ix(0, t, j, n, r)] * (1 + o->margin))
                    worse++;
                }
                remove = worse == r;
              }
              if (remove)
                alive[s * r + i] = 0;
            }
          alive[t * r + i] = 1;
        }
        if (mode == 2)
          for (int s = 0; s < n * r; s++)
            prune[s] = INFINITY;
      }
    }
  }
  {
    int layer = constrained ? K + 1 : 0, t = n - 1, j = 0;
    double best = INFINITY;
    for (int i = 0; i < r; i++)
      if (cost[ix(layer, t, i, n, r)] < best) {
        best = cost[ix(layer, t, i, n, r)];
        j = i;
      }
    int m = 0;
    for (;;) {
      size_t at = ix(layer, t, j, n, r);
      int s = prev_t[at], i = prev_j[at];
      if (s < 0 || s >= t || i < 0 || m >= n) {
        status = -1;
        goto done;
      }
      const double *p = positions + (s * r + i) * columns;
      const double *q = positions + (t * r + j) * columns;
      const double *v = incoming + at * columns;
      double L = t - s;
      for (size_t d = 0; d < columns; ++d)
        out->pieces[m * columns + d] =
            (sp_piece){(uint32_t)t, p[d], v[d], (q[d] - p[d] - v[d] * L) / (L * L)};
      m++;
      if (!s)
        break;
      t = s;
      j = i;
      if (constrained)
        layer--;
    }
    for (int i = 0; i < m / 2; i++) {
      sp_piece *front = out->pieces + i * columns;
      sp_piece *back = out->pieces + (m - 1 - i) * columns;
      for (size_t d = 0; d < columns; ++d) {
        sp_piece tmp = front[d];
        front[d] = back[d];
        back[d] = tmp;
      }
    }
    out->n = n;
    out->m = m;
    out->mean = in->mean;
    out->sd = in->sd;
    out->objective = best;
    status = 0;
  }
done:
  free(cost);
  free(vel);
  free(incoming);
  free(prev_t);
  free(prev_j);
  free(alive);
  free(prune);
  free(prefix);
  free(power);
  return status;
}
int sp_fit_c(const sp_input *in, const sp_options *o, sp_model *out) {
  return fit(in, o, out, 1, in->init);
}

static size_t source_work(size_t n, size_t columns, const sp_options *o) {
  if (n < 3)
    return n * columns * sizeof(sp_piece);
  size_t layers = o->variant == SP_CONSTRAINED ? (size_t)o->changepoints + 2 : 1;
  return n * o->nstates * (layers * (16 * columns + 16) + 8 * columns + 9) +
         (n + 1) * (96 * columns + 40) + 65536;
}

int sp_fit_prepared(const double *values, size_t n, size_t columns, const sp_options *o,
                    const double *candidates, const double *speeds, size_t speed_count,
                    size_t work_bytes, sp_knot_segment *segments, size_t *count) {
  if (!count)
    return -1;
  *count = 0;
  if (!values || !segments || !o || n < 1 || n > SP_EXTMAX || !columns || columns > UINT16_MAX ||
      o->variant < SP_PENALIZED || o->variant > SP_CONSTRAINED ||
      o->nstates < 1 || o->nstates > 64 || !isfinite(o->beta) || o->beta < 0 ||
      !isfinite(o->margin) || o->margin < 0 || o->changepoints < 0 ||
      o->changepoints > (n > 2 ? (int)n - 3 : 0) ||
      speed_count > 64 || (n >= 3 && (!candidates || !speeds || !speed_count)))
    return -1;
  if (source_work(n, columns, o) > work_bytes)
    return -2;
  sp_input in = {.n = (int)n, .states = o->nstates, .ns = (int)speed_count,
                 .y = (double *)values, .positions = (double *)candidates, .sd = 1.0};
  sp_model model = {0, 0, 0., 1., segments, 0.};
  int rc = fit(&in, o, &model, columns, speeds);
  if (!rc)
    *count = (size_t)model.m;
  return rc;
}

int sp_c_encode_ex(const double *x, size_t n, const sp_options *o, const sp_controls*c, uint8_t *out,
                size_t cap, size_t *used) {
  if (!out || !used)
    return -1;
  sp_input in;
  *used=0;int rc = sp_prepare_ex(x, n, o, c, &in);
  if (rc)
    return rc;
  sp_piece *pieces = (sp_piece *)malloc(n * sizeof(sp_piece));
  double *seed = NULL;
  if (!pieces) {
    sp_input_free(&in);
    return -2;
  }
  sp_model model = {0, 0, 0, 0, pieces, 0};
  if (o->variant >= SP_ITERATED && o->variant <= SP_ITERATED_V2 && !(c&&(c->data_states||c->candidates))) {
    sp_options first = *o;
    first.variant = 0;
    rc = sp_fit_c(&in, &first, &model);
    if (!rc) {
      seed = (double *)malloc(n * sizeof(double));
      if (!seed)
        rc = -2;
      else {
        sp_reconstruct(&model, seed);
        sp_seed(&in, seed, o);
        rc=sp_apply_controls(&in,o,c);
      }
    }
  }
  if (!rc)
    rc = sp_fit_c(&in, o, &model);
  if (!rc)
    rc = sp_write(&model, o->variant, out, cap, used);
  free(seed);
  free(pieces);
  sp_input_free(&in);
  return rc;
}

int sp_c_encode(const double*x,size_t n,const sp_options*o,uint8_t*out,size_t cap,size_t*used){
 if(!used)return -1;*used=0;if(!o||!n||n>SP_MAX||o->nstates>SP_STATES||o->changepoints>32)return -1;
 sp_options adjusted=*o;if(adjusted.changepoints>(n>2?(int)n-3:0))adjusted.changepoints=n>2?(int)n-3:0;
 return sp_c_encode_ex(x,n,&adjusted,NULL,out,cap,used);
}
