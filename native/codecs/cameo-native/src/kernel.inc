/* The aggregate variants keep their ACF statistics in long double. */
typedef struct FN(State) {
  int n, m, l, k, threads, hops, size;
  double *y;
  R *z, *stats, *raw, *keys, *delta, *trial, *scores;
  int *heap, *pos, *left, *right, *neighbors;
  cameo_execution_stats *execution;
} FN(State);

static R FN(corr)(const R *p, int n) {
  return (n * p[4] - p[0] * p[1]) /
         ROOT((n * p[2] - p[0] * p[0]) * (n * p[3] - p[1] * p[1]));
}

static void FN(fit)(FN(State) *s) {
  if (AGG)
    for (int j = 0; j < s->m; j++) {
      R sum = 0;
      for (int i = 0; i < s->k; i++)
        sum += s->y[j * s->k + i];
      s->z[j] = sum / s->k;
    }

  /* Prefix sums consist of eight local scans with cumulative offsets. */
  R *sum = s->keys, *square = s->delta;
  R prefix = 0, square_prefix = 0;
  int chunk = s->m / 8;
  for (int block = 0; block < 8; block++) {
    int first = block * chunk, end = block == 7 ? s->m : first + chunk;
    R a = s->z[first], b = a * a;
    sum[first] = block ? a + prefix : a;
    square[first] = block ? b + square_prefix : b;
    for (int i = first + 1; i < end; i++) {
      a += s->z[i];
      b += s->z[i] * s->z[i];
      sum[i] = block ? a + prefix : a;
      square[i] = block ? b + square_prefix : b;
    }
    prefix += a;
    square_prefix += b;
  }
  for (int h = 1; h <= s->l; h++) {
    int n = s->m - h;
    R *p = s->stats + 5 * (h - 1);
    p[0] = sum[n - 1];
    p[1] = sum[s->m - 1] - sum[h - 1];
    p[2] = square[n - 1];
    p[3] = square[s->m - 1] - square[h - 1];
    p[4] = 0;
    for (int j = 0; j < n; j++)
      p[4] += s->z[j] * s->z[j + h];
    s->raw[h - 1] = FN(corr)(p, n);
  }
}

static R FN(initial_score)(const FN(State) *s, int i) {
  int j = i / s->k;
  R d = ((s->y[i - 1] + s->y[i + 1]) * 0.5 - s->y[i]) / s->k;
  R ds = d * (d + 2 * s->z[j]), error = 0;
  for (int h = 1; h <= s->l; h++) {
    R p[5];
    memcpy(p, s->stats + 5 * (h - 1), sizeof(p));
    int n = s->m - h;
    if (j >= s->l && j < s->m - s->l) {
      p[0] += d; p[1] += d; p[2] += ds; p[3] += ds;
      p[4] += d * (s->z[j - h] + s->z[j + h]);
    } else if (j < s->l) {
      if (j < n) {
        p[0] += d; p[2] += ds; p[4] += d * s->z[j + h];
      }
      if (j >= h) {
        p[1] += d; p[3] += ds; p[4] += d * s->z[j - h];
      }
    } else {
      if (j >= h) {
        p[1] += d; p[3] += ds; p[4] += d * s->z[j - h];
      }
      if (j < n) {
        p[0] += d; p[2] += ds; p[4] += d * s->z[j + h];
      }
    }
    /* Aggregate initialization rounds the square root and the absolute difference to binary64. */
    R r = (n * p[4] - p[0] * p[1]) /
          sqrt((double)((n * p[2] - p[0] * p[0]) * (n * p[3] - p[1] * p[1])));
    error += fabs((double)(s->raw[h - 1] - r));
  }
  return (double)(error / s->l);
}

static void FN(update)(const FN(State) *s, R *p, int j, int h, R d, R ds,
                      int interior, int right_limit) {
  if (interior) {
    p[0] += d; p[1] += d; p[2] += ds; p[3] += ds;
    p[4] += d * (s->z[j - h] + s->z[j + h]);
    return;
  }
  if (j >= h) {
    p[1] += d; p[3] += ds; p[4] += d * s->z[j - h];
  }
  if (j < right_limit) {
    p[0] += d; p[2] += ds; p[4] += d * s->z[j + h];
  }
}

static R FN(score)(const FN(State) *s, const R *p) {
  R error = 0;
  for (int h = 1; h <= s->l; h++, p += 5)
    error += ABS(s->raw[h - 1] - FN(corr)(p, s->m - h));
  return error / s->l;
}

/* The FG aggregate single-point look-ahead stores each updated sum in binary64. */
static R FN(fg_point_score)(const FN(State) *s, int j, R d, R ds) {
  R error = 0;
  for (int h = 1; h <= s->l; h++) {
    const R *p = s->stats + 5 * (h - 1);
    double x = p[0], y = p[1], xx = p[2], yy = p[3], xy = p[4];
    int n = s->m - h;
    if (j >= h) {
      y += d; yy += ds; xy += d * s->z[j - h];
    }
    if (j < n - h + 1) {
      x += d; xx += ds; xy += d * s->z[j + h];
    }
    R r = (n * xy - x * y) / ROOT((n * xx - x * x) * (n * yy - y * y));
    error += ABS(r - s->raw[h - 1]);
  }
  return error / s->l;
}

/* A tentative removal updates the working sequence before testing its ACF. */
static R FN(candidate)(FN(State) *s, int a, int b, int tid, int commit, int fg) {
  int lo = (a + 1) / s->k, hi = (b - 1) / s->k;
  R *p = commit ? s->stats : s->trial + (size_t)tid * s->l * 5;
  double *y = s->y;
  R slope = (y[b] - y[a]) / (b - a);
  if (b - a == 2) {
    R value = (double)slope + y[a];
    R d = (value - y[a + 1]) / s->k;
    if (d == 0)
      return commit ? FN(score)(s, p) : 0;
    R ds = d * (2 * s->z[lo] + d);
    if (AGG && !commit && fg)
      return FN(fg_point_score)(s, lo, d, ds);
    if (!commit)
      memcpy(p, s->stats, (size_t)s->l * 5 * sizeof(R));
    int interior = commit && lo > s->l && lo < s->m - s->l;
    for (int h = 1; h <= s->l; h++) {
      int bound = s->m - h - (AGG && !commit ? h - 1 : 0);
      FN(update)(s, p + 5 * (h - 1), lo, h, d, ds, interior, bound);
    }
    if (commit) {
      if (AGG)
        s->z[lo] += d;
      y[a + 1] = value;
    }
    return FN(score)(s, p);
  }

  R *deltas = s->delta + (size_t)tid * s->m;
  for (int j = lo; j <= hi; j++)
    deltas[j] = 0;
  for (int i = a + 1; i < b; i++) {
    R d = slope * (i - a) + y[a] - y[i];
    if (AGG)
      deltas[i / s->k] += d;
    else
      deltas[i] = d;
  }
  if (!commit)
    memcpy(p, s->stats, (size_t)s->l * 5 * sizeof(R));
  int interior = commit && (AGG ? lo > s->l && hi < s->m - s->l
                                : a > s->l && b < s->n - s->l);
  for (int j = lo; j <= hi; j++) {
    R d = deltas[j] /= s->k;
    R ds = d * (d + 2 * s->z[j]);
    for (int h = 1; h <= s->l; h++)
      FN(update)(s, p + 5 * (h - 1), j, h, d, ds, interior, s->m - h);
  }
  for (int h = 1; h <= s->l; h++)
    for (int j = lo; j + h <= hi; j++)
      p[5 * (h - 1) + 4] += deltas[j] * deltas[j + h];
  if (commit) {
    if (AGG)
      for (int j = lo; j <= hi; j++)
        s->z[j] += deltas[j];
    for (int i = a + 1; i < b; i++)
      y[i] = slope * (i - a) + y[a];
  }
  return FN(score)(s, p);
}

static int FN(less)(const FN(State) *s, int a, int b) {
  return s->keys[a] < s->keys[b] || (AGG && s->keys[a] == s->keys[b] && a < b);
}

static void FN(swap)(FN(State) *s, int a, int b) {
  int id = s->heap[a];
  s->heap[a] = s->heap[b];
  s->heap[b] = id;
  s->pos[s->heap[a]] = a;
  s->pos[s->heap[b]] = b;
}

static int FN(up)(FN(State) *s, int i, int start, int initial) {
  while (i > start) {
    int p = (i - 1) / 2;
    int a = s->heap[i], b = s->heap[p];
    if (!(initial ? FN(less)(s, a, b) : s->keys[a] < s->keys[b]))
      break;
    FN(swap)(s, i, p);
    i = p;
  }
  return i;
}

static int FN(child)(const FN(State) *s, int c) {
  return c + 1 < s->size && FN(less)(s, s->heap[c + 1], s->heap[c]) ? c + 1 : c;
}

static void FN(heapify)(FN(State) *s) {
  for (int start = s->size / 2; start >= 0; start--) {
    int i = start;
    for (int c = 2 * i + 1; c < s->size; c = 2 * i + 1) {
      c = FN(child)(s, c);
      FN(swap)(s, i, c);
      i = c;
    }
    FN(up)(s, i, start, 1);
  }
}

static void FN(down)(FN(State) *s, int i) {
  for (;;) {
    int c = 2 * i + 1;
    if (c >= s->size)
      break;
    c = FN(child)(s, c);
    if (!FN(less)(s, s->heap[c], s->heap[i]))
      break;
    FN(swap)(s, i, c);
    i = c;
  }
}

static void FN(neighbor_scores)(FN(State) *s, int n, int fg) {
  cameo_execution_stats *ex = s->execution;
  if (fg && s->threads > 1 && n > 1) {
    int teams[64] = {0};
    if (ex) {
      ex->parallel_regions++;
      ex->parallel_tasks += (uint64_t)n;
    }
#pragma omp parallel for num_threads(s->threads) schedule(static)
    for (int j = 0; j < n; j++) {
      int tid = omp_get_thread_num(), v = s->neighbors[j];
      if (ex) {
        ex->worker_tasks[tid]++;
        teams[tid] = omp_get_num_threads();
      }
      s->scores[j] = FN(candidate)(s, s->left[v], s->right[v], tid, 0, fg);
    }
    if (ex)
      for (int tid = 0; tid < s->threads; tid++)
        if (teams[tid]) {
          ex->worker_mask |= UINT64_C(1) << tid;
          if (teams[tid] > ex->max_team_threads)
            ex->max_team_threads = teams[tid];
        }
  } else {
    if (ex)
      ex->serial_neighbor_tasks += (uint64_t)n;
    for (int j = 0; j < n; j++) {
      int v = s->neighbors[j];
      s->scores[j] = FN(candidate)(s, s->left[v], s->right[v], 0, 0, fg);
    }
  }
  for (int j = 0; j < n; j++) {
    int v = s->neighbors[j];
    if (s->keys[v] != s->scores[j]) {
      s->keys[v] = s->scores[j];
      FN(down)(s, FN(up)(s, s->pos[v], 0, 0));
    }
  }
}

static void FN(run)(FN(State) *s, const cameo_options *o, uint8_t *keep) {
  if (s->execution)
    s->execution->kernel_entered = 1;
  FN(fit)(s);
  for (int h = 0; h < s->l; h++)
    if (!isfinite(s->raw[h]))
      return;
  int fg = o->variant >= 2;
  int last = s->m * s->k < s->n ? s->m * s->k : s->n - 1;
  for (int i = 0; i < s->n; i++) {
    s->left[i] = i - 1;
    s->right[i] = i + 1;
    s->heap[i] = s->pos[i] = i;
    s->keys[i] = i > 0 && i < last ? FN(initial_score)(s, i) : (R)INFINITY;
  }
  s->size = s->n;
  FN(heapify)(s);
  R error = 0;
  while (s->size > 2 && s->keys[s->heap[0]] < (R)INFINITY) {
    int i = s->heap[0], a = s->left[i], b = s->right[i];
    s->heap[0] = s->heap[--s->size];
    s->pos[s->heap[0]] = 0;
    s->pos[i] = -1;
    FN(down)(s, 0);

    if (s->keys[i] != 0)
      error = FN(candidate)(s, a, b, 0, 1, fg);
    else if (fg && !AGG)
      error = 0;
    if (error >= (R)o->threshold)
      break;
    keep[i] = 0;
    s->right[a] = b;
    s->left[b] = a;
    if ((fg && error == 0) || !s->hops)
      continue;
    int count = 0;
    for (int h = 0; h < s->hops; h++) {
      if (a > 0) {
        s->neighbors[count++] = a;
        a = s->left[a];
      }
      if (b < last) {
        s->neighbors[count++] = b;
        b = s->right[b];
      }
    }
    FN(neighbor_scores)(s, count, fg);
  }
}

#undef R
#undef FN
#undef ROOT
#undef ABS
#undef AGG
