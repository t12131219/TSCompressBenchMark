static double co_acf_correlation(const double *p, int n) {
  return (n * p[4] - p[0] * p[1]) /
         sqrt((n * p[2] - p[0] * p[0]) * (n * p[3] - p[1] * p[1]));
}

static void co_acf_fit(LineState *s, const double *x) {
  double *sum = s->base, *square = s->delta;
  double prefix = 0, prefix_square = 0;
  int chunk = s->n / 8;
  /* ACF initialization uses eight local prefix sums with cumulative offsets. */
  for (int block = 0; block < 8; block++) {
    int first = block * chunk, last = block == 7 ? s->n : first + chunk;
    double local = x[first], local_square = local * local;
    sum[first] = block ? local + prefix : local;
    square[first] = block ? local_square + prefix_square : local_square;
    for (int i = first + 1; i < last; i++) {
      local += x[i];
      local_square += x[i] * x[i];
      sum[i] = block ? local + prefix : local;
      square[i] = block ? local_square + prefix_square : local_square;
    }
    prefix += local;
    prefix_square += local_square;
  }
  for (int h = 1; h <= s->l; h++) {
    int size = s->n - h;
    double *p = s->stats + 5 * (h - 1);
    p[0] = sum[size - 1];
    p[1] = sum[s->n - 1] - sum[h - 1];
    p[2] = square[size - 1];
    p[3] = square[s->n - 1] - square[h - 1];
    p[4] = 0;
    for (int i = 0; i < size; i++)
      p[4] += x[i] * x[i + h];
    s->raw[h - 1] = co_acf_correlation(p, size);
  }
}

static void co_acf_update(LineState *s, int index, double change, int interior) {
  const double *y = s->y;
  double ds = change * (change + 2 * y[index]);
  for (int h = 1; h <= s->l; h++) {
    double *p = s->stats + 5 * (h - 1);
    if (interior) {
      p[0] += change;
      p[1] += change;
      p[2] += ds;
      p[3] += ds;
      p[4] += change * (y[index + h] + y[index - h]);
    } else {
      if (index >= h) {
        p[1] += change;
        p[3] += ds;
        p[4] += change * y[index - h];
      }
      if (index < s->n - h) {
        p[0] += change;
        p[2] += ds;
        p[4] += change * y[index + h];
      }
    }
  }
}

static void co_acf_update_point(LineState *s, int index, double value) {
  double change = value - s->y[index];
  if (change != 0) {
    co_acf_update(s, index, change, index > s->l && index < s->n - s->l);
    s->y[index] = value;
  }
}

static void co_acf_interpolate(LineState *s, int a, int b) {
  double *y = s->y, slope = (y[b] - y[a]) / (b - a);
  if (b - a == 2) {
    co_acf_update_point(s, a + 1, y[a] + slope);
    return;
  }
  int interior = a > s->l && b < s->n - s->l;
  for (int i = a + 1; i < b; i++) {
    s->base[i] = slope * (i - a) + y[a];
    s->delta[i] = s->base[i] - y[i];
    co_acf_update(s, i, s->delta[i], interior);
  }
  for (int h = 1; h <= s->l; h++)
    for (int i = a + 1; i + h < b; i++)
      s->stats[5 * (h - 1) + 4] += s->delta[i] * s->delta[i + h];
  memcpy(y + a + 1, s->base + a + 1, (size_t)(b - a - 1) * sizeof(double));
}

static double co_acf_error(const LineState *s) {
  double error = 0;
  for (int h = 1; h <= s->l; h++)
    error += fabs(s->raw[h - 1] - co_acf_correlation(s->stats + 5 * (h - 1), s->n - h));
  return error / s->l;
}
