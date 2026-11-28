/* C implementation of the QABBA digitizers, following scikit-learn 1.3
 * and the NumPy 1.24 RandomState sampling and argpartition routines. */
#include "internal.h"

#include "random_state.h"

static void select_sample(uint8_t *selected, size_t n, size_t take, uint32_t seed) {
  uint32_t order[AF_MAX];
  RandomState rng;
  seed_random(&rng, seed);
  for (size_t j = 0; j < n; j++) order[j] = (uint32_t)j;
  for (size_t j = n - 1; j > 0; j--) {
    size_t i = random_interval(&rng, (uint32_t)j);
    uint32_t entry = order[j]; order[j] = order[i]; order[i] = entry;
  }
  for (size_t j = 0; j < take; j++) selected[order[j]] = 1;
}

static Piece mean(const Piece *p, size_t n) {
  Piece total = {0, 0};
  for (size_t j = 0; j < n; j++) {
    total.length += p[j].length;
    total.inc += p[j].inc;
  }
  return (Piece){total.length / n, total.inc / n};
}

static double dot(Piece a, Piece b) {
  return a.length * b.length + a.inc * b.inc;
}

static double squared_difference(Piece a, Piece b) {
  Piece d = {a.length - b.length, a.inc - b.inc};
  return dot(d, d);
}

static double fused_dot(Piece a, Piece b) {
  return fma(a.inc, b.inc, a.length * b.length);
}

static double seed_distance(double product, double point_norm, double center_norm) {
  return fmax(0, (-2 * product + center_norm) + point_norm);
}

/* A fixed four-lane reduction keeps the potential and candidate scores
 * independent of compiler vectorization and host BLAS selection. */
static double candidate_cost(const double *distances, size_t n) {
  double lane[4] = {0};
  size_t j = 0;
  for (; j + 3 < n; j += 4)
    for (unsigned i = 0; i < 4; i++) lane[i] += distances[j + i];
  for (unsigned i = 0; j < n; j++, i++) lane[i] += distances[j];
  return (lane[0] + lane[1]) + (lane[2] + lane[3]);
}

static void initialize(const Piece *x, size_t n, Piece *c, size_t k,
                       double *closest, double *cumulative, uint32_t seed) {
  double squared[AF_MAX], distances[AF_MAX];
  for (size_t j = 0; j < n; j++) squared[j] = dot(x[j], x[j]);
  RandomState rng;
  seed_random(&rng, seed);
  double probability = 1.0 / n, cdf = 0;
  for (size_t j = 0; j < n; j++) cumulative[j] = cdf += probability;
  double draw = random_unit(&rng);
  size_t first = 0;
  while (first + 1 < n && draw >= cumulative[first] / cdf) first++;
  c[0] = x[first];
  /* The first center uses a vector product. Subsequent candidates use
   * the matrix product's fused multiply-add for the second feature. */
  for (size_t j = 0; j < n; j++)
    closest[j] = seed_distance(dot(x[j], c[0]), squared[j], squared[first]);

  unsigned trials = 2 + (unsigned)log((double)k);
  for (size_t h = 1; h < k; h++) {
    double total = 0;
    for (size_t j = 0; j < n; j++) cumulative[j] = total += closest[j];
    double potential = candidate_cost(closest, n);
    double best_cost = INFINITY;
    size_t best = 0;
    for (unsigned t = 0; t < trials; t++) {
      double target = random_unit(&rng) * potential;
      size_t lo = 0, hi = n - 1;
      while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (cumulative[mid] < target) lo = mid + 1;
        else hi = mid;
      }
      for (size_t j = 0; j < n; j++)
        distances[j] = fmin(closest[j], seed_distance(fused_dot(x[j], x[lo]), squared[j], squared[lo]));
      double cost = candidate_cost(distances, n);
      if (cost < best_cost) { best = lo; best_cost = cost; }
    }
    c[h] = x[best];
    for (size_t j = 0; j < n; j++)
      closest[j] = fmin(closest[j], seed_distance(fused_dot(x[j], c[h]), squared[j], squared[best]));
  }
}

static uint32_t assign(Piece x, const Piece *centers, const double *norms, size_t k) {
  double distance = norms[0] - 2 * fused_dot(x, centers[0]);
  uint32_t label = 0;
  for (size_t h = 1; h < k; h++) {
    double candidate = norms[h] - 2 * fused_dot(x, centers[h]);
    if (candidate < distance) { distance = candidate; label = (uint32_t)h; }
  }
  return label;
}

static void swap_indices(uint32_t *a, uint32_t *b) {
  uint32_t tmp = *a; *a = *b; *b = tmp;
}

/* Select the upper partition in the order used by NumPy's argpartition.
 * Relocating simultaneous empty clusters in a different order changes their IDs. */
static void partition_indices(const double *d, uint32_t *order, size_t n, size_t kth) {
  if (kth < 3) {
    for (size_t i = 0; i <= kth; i++) {
      size_t pos = i;
      for (size_t j = i + 1; j < n; j++) if (d[order[j]] < d[order[pos]]) pos = j;
      swap_indices(order + i, order + pos);
    }
    return;
  }
  if (kth == n - 1) {
    size_t pos = 0;
    for (size_t j = 1; j < n; j++) if (d[order[j]] >= d[order[pos]]) pos = j;
    swap_indices(order + pos, order + kth);
    return;
  }
  int depth = 0;
  for (size_t len = n; len > 1; len /= 2) depth += 2;
  size_t low = 0, high = n - 1;
  while (low + 1 < high) {
    size_t left = low + 1, right = high;
    if (depth > 0 || right - left < 5) {
      size_t mid = low + (high - low) / 2;
      if (d[order[high]] < d[order[mid]]) swap_indices(order + high, order + mid);
      if (d[order[high]] < d[order[low]]) swap_indices(order + high, order + low);
      if (d[order[low]] < d[order[mid]]) swap_indices(order + low, order + mid);
      swap_indices(order + mid, order + left);
    } else {
      size_t blocks = (right - left) / 5;
      for (size_t j = 0; j < blocks; j++) {
        uint32_t *b = order + left + 5 * j;
        if (d[b[1]] < d[b[0]]) swap_indices(b + 1, b);
        if (d[b[4]] < d[b[3]]) swap_indices(b + 4, b + 3);
        if (d[b[3]] < d[b[0]]) swap_indices(b + 3, b);
        if (d[b[4]] < d[b[1]]) swap_indices(b + 4, b + 1);
        if (d[b[2]] < d[b[1]]) swap_indices(b + 2, b + 1);
        size_t mid = d[b[3]] < d[b[2]] ? (d[b[3]] < d[b[1]] ? 1 : 3) : 2;
        swap_indices(b + mid, order + left + j);
      }
      if (blocks > 2) partition_indices(d, order + left, blocks, blocks / 2);
      swap_indices(order + left + blocks / 2, order + low);
      left--;
      right++;
    }
    depth--;
    double pivot = d[order[low]];
    for (;;) {
      do { left++; } while (d[order[left]] < pivot);
      do { right--; } while (pivot < d[order[right]]);
      if (right < left) break;
      swap_indices(order + left, order + right);
    }
    swap_indices(order + low, order + right);
    if (right >= kth) high = right - 1;
    if (right <= kth) low = left;
  }
  if (high == low + 1 && d[order[high]] < d[order[low]]) swap_indices(order + low, order + high);
}

static void relocate(const Piece *x, size_t n, const Piece *c, size_t k,
                     Piece *sum, size_t *counts, const uint32_t *labels, double *distances) {
  uint32_t empty_ids[AF_MAX];
  size_t empty = 0;
  for (size_t h = 0; h < k; h++) if (!counts[h]) empty_ids[empty++] = (uint32_t)h;
  if (!empty) return;
  uint32_t order[AF_MAX];
  for (size_t j = 0; j < n; j++) {
    order[j] = (uint32_t)j;
    distances[j] = squared_difference(x[j], c[labels[j]]);
  }
  partition_indices(distances, order, n, n - empty);
  for (size_t i = 0; i < empty; i++) {
    size_t h = empty_ids[i], j = order[n - i - 1], old = labels[j];
    sum[old].length -= x[j].length;
    sum[old].inc -= x[j].inc;
    sum[h] = x[j];
    counts[old]--;
    counts[h] = 1;
  }
}

static void fit(Piece *x, size_t n, Piece *c, size_t k, uint32_t *labels,
                uint32_t seed, unsigned max_iter) {
  Piece offset = mean(x, n), sum[AF_MAX];
  size_t counts[AF_MAX];
  double scratch[AF_MAX], norms[AF_MAX], varl = 0, vari = 0;
  for (size_t j = 0; j < n; j++) {
    x[j].length -= offset.length;
    x[j].inc -= offset.inc;
    varl += x[j].length * x[j].length;
    vari += x[j].inc * x[j].inc;
    labels[j] = UINT32_MAX;
  }
  double tol = ((varl / n + vari / n) / 2) * 1e-4;
  initialize(x, n, c, k, scratch, norms, seed);
  int changed = 1;
  for (unsigned iter = 0; iter < max_iter; iter++) {
    memset(sum, 0, k * sizeof(*sum));
    memset(counts, 0, k * sizeof(*counts));
    for (size_t h = 0; h < k; h++) norms[h] = dot(c[h], c[h]);
    changed = 0;
    for (size_t j = 0; j < n; j++) {
      uint32_t h = assign(x[j], c, norms, k);
      changed |= labels[j] != h;
      labels[j] = h;
      counts[h]++;
      sum[h].length += x[j].length;
      sum[h].inc += x[j].inc;
    }
    relocate(x, n, c, k, sum, counts, labels, scratch);
    for (size_t h = 0; h < k; h++) {
      if (counts[h]) {
        double reciprocal = 1.0 / counts[h];
        sum[h].length *= reciprocal;
        sum[h].inc *= reciprocal;
      }
      double shift = sqrt(squared_difference(sum[h], c[h]));
      scratch[h] = shift * shift;
    }
    memcpy(c, sum, k * sizeof(*c));
    if (!changed || af_sum(scratch, k) <= tol) break;
  }
  if (changed) {
    for (size_t h = 0; h < k; h++) norms[h] = dot(c[h], c[h]);
    for (size_t j = 0; j < n; j++) labels[j] = assign(x[j], c, norms, k);
  }
  for (size_t h = 0; h < k; h++) {
    c[h].length += offset.length;
    c[h].inc += offset.inc;
  }
}

static int compare_pieces(const void *a, const void *b) {
  const Piece *p = a, *q = b;
  if (p->length != q->length) return p->length < q->length ? -1 : 1;
  return (p->inc > q->inc) - (p->inc < q->inc);
}

int af_qabba_kmeans(const Piece *pieces, size_t n, const af_options *options,
                   const af_train_options *training, Piece *centers, uint32_t *labels) {
  Piece *normalized = malloc(n * sizeof(*normalized));
  Piece *core = malloc(n * sizeof(*core));
  if (!normalized || !core) { free(normalized); free(core); return -2; }
  Piece avg = mean(pieces, n);
  double vl = 0, vi = 0;
  for (size_t j = 0; j < n; j++) {
    double l = pieces[j].length - avg.length, i = pieces[j].inc - avg.inc;
    vl += l * l;
    vi += i * i;
  }
  double sl = sqrt(vl / n), si = sqrt(vi / n);
  double scale_l = (options->scl == 0 ? 1 : options->scl) / (sl == 0 ? 1 : sl);
  double scale_i = 1 / (si == 0 ? 1 : si);
  double limit = sqrt(DBL_MAX / (16.0 * n));
  int result = -1;
  for (size_t j = 0; j < n; j++) {
    Piece x = {pieces[j].length * scale_l, pieces[j].inc * scale_i};
    if (!isfinite(x.length) || !isfinite(x.inc) || fabs(x.length) > limit || fabs(x.inc) > limit) goto done;
    normalized[j] = core[j] = x;
  }
  size_t k = training->symbols;
  if (k > 1) {
    qsort(core, n, sizeof(*core), compare_pieces);
    size_t unique = 1;
    for (size_t j = 1; j < n && unique < k; j++) unique += compare_pieces(core + j - 1, core + j) != 0;
    if (k > unique) k = unique;
  }
  uint32_t seed = (uint32_t)training->seed;
  size_t ns = n;
  if (training->method == 3) ns = (size_t)(training->sample_rate * n);
  if (ns < k) ns = k;
  if (ns == n) {
    memcpy(core, normalized, n * sizeof(*core));
    fit(core, n, centers, k, labels, seed, training->max_iter);
  } else {
    uint8_t selected[AF_MAX] = {0};
    select_sample(selected, n, ns, seed);
    for (size_t j = 0, i = 0; j < n; j++) if (selected[j]) core[i++] = normalized[j];
    fit(core, ns, centers, k, labels, seed, training->max_iter);
    double norms[AF_MAX];
    for (size_t h = 0; h < k; h++) norms[h] = dot(centers[h], centers[h]);
    /* Expand fitted labels in place without overwriting a sampled label. */
    for (size_t j = n, i = ns; j-- > 0;)
      labels[j] = selected[j] ? labels[--i] : assign(normalized[j], centers, norms, k);
  }
  if (training->method == 3) {
    size_t counts[AF_MAX] = {0};
    memset(centers, 0, k * sizeof(*centers));
    for (size_t j = 0; j < n; j++) {
      uint32_t h = labels[j];
      counts[h]++;
      centers[h].length += normalized[j].length;
      centers[h].inc += normalized[j].inc;
    }
    /* The original sampled estimator sizes its mean array by the distinct
     * labels and indexes it by label. A gap leaves that model undefined. */
    while (k && !counts[k - 1]) k--;
    for (size_t h = 0; h < k; h++) {
      if (!counts[h]) goto done;
      centers[h].length /= counts[h];
      centers[h].inc /= counts[h];
    }
  }
  for (size_t h = 0; h < k; h++) {
    centers[h].length /= scale_l;
    centers[h].inc /= scale_i;
  }
  result = (int)k;
done:
  free(normalized);
  free(core);
  return result;
}
