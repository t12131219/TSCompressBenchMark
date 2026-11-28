static double tp_deviation(const double *y, int a, int b, int end, const double *original) {
  double slope = (y[b] - y[a]) / (b - a), intercept = y[a] - slope * a;
  double error = 0;
  for (int i = a; i < end; i++)
    error += fabs(slope * i + intercept - original[i]);
  return error;
}

static void co_tp(LineState *s, const double *x, double threshold, uint8_t *keep) {
  double *y = s->y;
  co_acf_fit(s, x);
  memset(keep, 0, (size_t)s->n);
  keep[0] = keep[s->n - 1] = 1;
  s->heap[0] = 0;
  s->keys[0] = INFINITY;
  s->size = 1;
  for (int i = 1; i < s->n - 1; i++) {
    double a = y[i - 1], b = y[i], c = y[i + 1];
    if ((a == b && b == c) || !((a <= b && c <= b) || (a >= b && c >= b)))
      continue;
    int prev = s->heap[s->size - 1];
    double importance = 0;
    if (i - prev > 1) {
      int before = s->size > 1 ? s->heap[s->size - 2] : -1;
      if (i - prev == 2 && before >= 0)
        co_acf_update_point(s, before + 1, (y[prev] - y[before]) / (prev - before) + y[before]);
      else
        co_acf_interpolate(s, prev, i);
      importance = tp_deviation(y, prev, i, i + 1, x) / (before >= 0 ? prev - before : i - prev);
    }
    keep[i] = 1;
    s->keys[i] = importance;
    s->heap[s->size++] = i;
  }
  s->keys[s->n - 1] = INFINITY;
  s->heap[s->size++] = s->n - 1;
  if (co_acf_error(s) >= threshold) {
    memset(keep, 1, (size_t)s->n);
    return;
  }
  for (int j = 0; j < s->size; j++) {
    int i = s->heap[j];
    s->left[i] = j ? s->heap[j - 1] : -1;
    s->right[i] = j + 1 < s->size ? s->heap[j + 1] : s->n;
    s->pos[i] = j;
  }
  co_source_heapify(s);
  while (s->size > 2 && s->keys[s->heap[0]] < INFINITY) {
    int i = co_pop(s), a = s->left[i], b = s->right[i];
    co_acf_interpolate(s, a, b);
    if (co_acf_error(s) >= threshold)
      break;
    keep[i] = 0;
    s->right[a] = b;
    s->left[b] = a;
    int neighbors[] = {a, b};
    for (int j = 0; j < 2; j++) {
      int index = neighbors[j];
      if (index <= 0 || index >= s->n - 1)
        continue;
      int left = s->left[index], right = s->right[index];
      double next = tp_deviation(y, left, right, right, y) / (right - left);
      /* Existing heap positions remain unchanged when these scores increase. */
      if (next > s->keys[index])
        s->keys[index] = next;
    }
  }
}
