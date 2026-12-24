#include "internal.h"
#include <omp.h>
#ifdef TSCB_INSTRUMENT
#include "counters.h"
static BB_INSTRUMENT_TLS struct {
    uint64_t total_values, symbol_count, alphabet_size;
} last_instrument;
BB_INSTRUMENT_GETTER("{" BB_INSTRUMENT_FIELD(total_values) "," BB_INSTRUMENT_FIELD(symbol_count) "," BB_INSTRUMENT_FIELD(alphabet_size) "}",
    last_instrument.total_values, last_instrument.symbol_count, last_instrument.alphabet_size)
void af_publish_instrument(size_t n, size_t symbols, size_t alphabet) {
  last_instrument.total_values = n;
  last_instrument.symbol_count = symbols;
  last_instrument.alphabet_size = alphabet;
}
#endif
/* C11 implementation: flat work arrays and explicit lifetime management. */
static double cost(const double *s, const double *t, int a, int z) {
  double v = s[z + 1] - s[a], u = t[z + 1] - t[a];
  double e = u - v * v / (z - a + 1);
  return e > 0 ? e : 0;
}
static void row(int lo, int hi, int a, int z, int k, const double *s,
                const double *t, const double *prev, double *next, int *cuts) {
  if (lo > hi)
    return;
  int mid = lo + (hi - lo) / 2, end = z < mid ? z : mid, best = a;
  double value = INFINITY;
  for (int j = a; j <= end; j++) {
    double v = prev[j - 1] + cost(s, t, j, mid);
    if (v <= value) {
      value = v;
      best = j;
    }
  }
  next[mid] = value;
  cuts[mid] = best;
  row(lo, mid - 1, a, best, k, s, t, prev, next, cuts);
  row(mid + 1, hi, best, z, k, s, t, prev, next, cuts);
}
int af_dp_ex(const double *x, int n, int mink, int maxk, double bound, int *labels) {
  double *s = (double *)calloc((size_t)n + 1, sizeof(double));
  double *t = (double *)calloc((size_t)n + 1, sizeof(double));
  double *dp = (double *)calloc((size_t)n * maxk, sizeof(double));
  int *cuts = (int *)calloc((size_t)n * maxk, sizeof(int));
  if (!s || !t || !dp || !cuts) {
    free(s);
    free(t);
    free(dp);
    free(cuts);
    return -1;
  }
  double shift = x[n / 2];
  for (int i = 0; i < n; i++) {
    double d = x[i] - shift;
    s[i + 1] = s[i] + d;
    t[i + 1] = t[i] + d * d;
    dp[i] = cost(s, t, 0, i);
  }
  int k;
  for (k = 1; k <= maxk; k++) {
    if (k > 1)
      row(k - 1, n - 1, k - 1, n - 1, k, s, t, dp + (size_t)(k - 2) * n,
          dp + (size_t)(k - 1) * n, cuts + (size_t)(k - 1) * n);
    int right = n - 1;
    double worst = 0;
    for (int c = k - 1; c >= 0; c--) {
      int left = cuts[(size_t)c * n + right], cnt = right - left + 1;
      double med = x[(left + right) / 2], sum = 0, sq = 0;
      for (int j = left; j <= right; j++) {
        double v = x[j] - med;
        sum += v;
        sq += v * v;
        labels[j] = c;
      }
      double var = (sq - sum * sum / cnt) / cnt;
      if (var > worst)
        worst = var;
      right = left - 1;
    }
    if ((k >= mink && worst < bound) || k == maxk)
      break;
  }
  free(s);
  free(t);
  free(dp);
  free(cuts);
  return k;
}
int af_dp(const double *x, int n, int maxk, double bound, int *labels) {
  if (!x || !labels || n < 1 || maxk < 1 || maxk > n) return -1;
  return af_dp_ex(x,n,1,maxk,bound,labels);
}
int af_abba_normalize(const double *x, size_t n, double *out, af_scaling *scaling) {
  if (!x || !out || !scaling || !n || n > AF_MAX) return -1;
  double mean = af_sum(x, n) / n;
  if (!isfinite(mean)) return -1;
  for (size_t j = 0; j < n; j++) out[j] = x[j] - mean;
  double centered_mean = af_sum(out, n) / n;
  for (size_t j = 0; j < n; j++) {
    double d = out[j] - centered_mean;
    out[j] = d * d;
  }
  double sd = sqrt(af_sum(out, n) / n);
  if (!isfinite(sd)) return -1;
  if (sd <= DBL_EPSILON) sd = 1;
  for (size_t j = 0; j < n; j++) out[j] = (x[j] - mean) / sd;
  *scaling = (af_scaling){mean, sd};
  return 0;
}

int af_abba_denormalize(double *out, size_t n, const af_scaling *scaling) {
  for (size_t j = 0; j < n; j++) {
    out[j] = out[j] * scaling->sd + scaling->mean;
    if (!isfinite(out[j])) return -1;
  }
  return 0;
}

size_t af_segment(const double *y, size_t n, double tol, unsigned norm,
                      unsigned max_len, Piece *p) {
  size_t start = 0, end = 1, m = 0;
  double lastinc = 0;
  while (end < n) {
    double inc = y[end] - y[start], slope = inc / (end - start), err = 0;
    for (size_t j = start; j <= end; j++) {
      double d = y[start] + slope * (j - start) - y[j];
      err += norm == 1 ? fabs(d) : d * d;
    }
    /* Two endpoints define a segment exactly; roundoff must not prevent
       advancing to the next sample. */
    if (end == start + 1 ||
        (err <= tol * (end - start - 1) + DBL_EPSILON &&
         (!max_len || end-start-1 < max_len))) {
      lastinc = inc;
      end++;
    } else {
      p[m++] = (Piece){(double)(end - start - 1), lastinc};
      start = end - 1;
    }
  }
  p[m++] = (Piece){(double)(end - start - 1), lastinc};
  return m;
}

static int aggregate(const Piece *p, size_t m, int alg, const af_options *opt,
                     double sl, double si, Piece *c, uint32_t *lab,
                     double *v, int *order, int *labels) {
  double alpha = opt->alpha;
  for (size_t j = 0; j < m; j++) {
    order[j] = (int)j;
    labels[j] = -1;
  }
  if (sl == 0)
    sl = 1;
  if (si == 0)
    si = 1;
  for (size_t j = 0; j < m; j++) {
    double weight = alg == 2 && opt->scl == 0 ? 1 : opt->scl;
    v[j] = alg == 2 ? p[j].length * (weight / sl) : p[j].length * weight / sl;
    v[m + j] = alg == 2 ? p[j].inc * (1.0 / si) : p[j].inc / si;
    v[2 * m + j] = sqrt(v[j] * v[j] + v[m + j] * v[m + j]);
  }
  if (opt->sorting == 1) {
    double a=0,b=0,d=0, mx=0,my=0;
    for (size_t j=0;j<m;j++) {mx+=v[j];my+=v[m+j];}
    mx/=m;my/=m;
    for (size_t j=0;j<m;j++) {double x=v[j]-mx,y=v[m+j]-my;a+=x*x;b+=x*y;d+=y*y;}
    if (a != 0 || d != 0) {
      double theta=.5*atan2(2*b,a-d), vx=cos(theta), vy=sin(theta);
      for (size_t j=0;j<m;j++) v[2*m+j]=(v[j]-mx)*vx+(v[m+j]-my)*vy;
      double sign=v[2*m] > 0 ? -1 : v[2*m] < 0 ? 1 : 0;
      for (size_t j=0;j<m;j++) v[2*m+j]*=sign;
    }
  } else if (opt->sorting == 3) {
    for (size_t j=0;j<m;j++) v[2*m+j]=fabs(v[j])+fabs(v[m+j]);
  }
  if (opt->sorting == 2) {
    /* Lexicographic sorting, deterministic tie order. */
    for (size_t i=1;i<m;i++) {
      int h=order[i]; size_t j=i;
      while (j && (v[order[j-1]]>v[h] ||
           (v[order[j-1]]==v[h] && v[m+order[j-1]]>v[m+h]))) {
        order[j]=order[j-1];j--;
      }
      order[j]=h;
    }
  } else af_argsort(v + 2 * m, order, (int)m);
  int k = 0;
  for (size_t i = 0; i < m; i++) {
    int seed = order[i];
    if (labels[seed] >= 0)
      continue;
    labels[seed] = k;
    for (size_t j = i + 1; j < m; j++) {
      int h = order[j];
      if (labels[h] >= 0)
        continue;
      if (alg == 2 && v[2*m+h] - v[2*m+seed] > alpha) break;
      double a = v[h] - v[seed], b = v[m + h] - v[m + seed];
      if (a * a + b * b <= alpha * alpha) labels[h] = k;
      else if (opt->sorting == 2) {
        double diff=v[h]-v[seed];
        if (diff>alpha || (diff==alpha && v[m+h]>v[m+seed])) break;
      } else if (v[2*m+h]-v[2*m+seed] > alpha) break;
    }
    if (alg == 2) {
      double weight = opt->scl == 0 ? 1 : opt->scl;
      c[k].length = v[seed] / (weight / sl);
      c[k].inc = v[m + seed] / (1.0 / si);
    } else {
      double suml = 0, sumi = 0;
      int count = 0;
      for (size_t j = 0; j < m; j++)
        if (labels[j] == k) {
          suml += p[j].length;
          sumi += p[j].inc;
          count++;
        }
      c[k] = (Piece){suml / count, sumi / count};
    }
    k++;
  }
  for (size_t j = 0; j < m; j++) lab[j] = (uint32_t)labels[j];
  return k;
}

static int qabba_cluster(const Piece *p, size_t m, const af_options *opt,
                         const af_train_options *training, Piece *centers, uint32_t *labels) {
  if (training && training->method)
    return af_qabba_kmeans(p, m, opt, training, centers, labels);
  double ml = 0, mi = 0, sl = 0, si = 0;
  for (size_t j = 0; j < m; j++) { ml += p[j].length; mi += p[j].inc; }
  ml /= m;
  mi /= m;
  for (size_t j = 0; j < m; j++) {
    double l = p[j].length - ml, i = p[j].inc - mi;
    sl += l * l;
    si += i * i;
  }
  double *scaled = malloc(m * 3 * sizeof(*scaled));
  int *order = malloc(m * 2 * sizeof(*order));
  int k = scaled && order ? aggregate(p, m, 2, opt, sqrt(sl / m), sqrt(si / m),
                                        centers, labels, scaled, order, order + m) : -2;
  free(scaled);
  free(order);
  return k;
}

static int qabba_input(const double *values, size_t n) {
  for (size_t j = 0; j < n; j++)
    if (!isfinite(values[j]) || fabs(values[j]) > 1e150) return 0;
  return 1;
}

int af_qabba_encode(const double *x, size_t n, double start, const af_options *opt,
                    const af_train_options *training, uint8_t *out, size_t cap, size_t *used) {
  if (!x || n < 2 || n > AF_MAX || !af_valid_options(2, opt) || !qabba_input(x, n) ||
      (training && !af_training_valid(training, 2)) || !out || !used || isinf(start)) return -1;
  Piece *p = malloc(n * sizeof(*p)), *c = malloc(n * sizeof(*c));
  uint32_t *labels = malloc(n * sizeof(*labels));
  int status = -2;
  if (p && c && labels) {
    size_t m = af_segment(x, n, opt->tol, opt->norm, opt->max_len, p);
    int k = qabba_cluster(p, m, opt, training, c, labels);
    if (k > 0) {
      size_t count[AF_MAX] = {0}, first[AF_MAX];
      uint32_t rank[AF_MAX];
      for (int i = 0; i < k; i++) first[i] = m;
      for (size_t j = 0; j < m; j++) {
        uint32_t id = labels[j];
        if (!count[id]++) first[id] = j;
      }
      for (int i = 0; i < k; i++) {
        rank[i] = 0;
        for (int j = 0; j < k; j++)
          rank[i] += count[j] > count[i] || (count[j] == count[i] && first[j] < first[i]);
      }
      for (size_t j = 0; j < m; j++) labels[j] = rank[labels[j]];
      Model model = {(uint32_t)n, (uint32_t)m, (uint32_t)k, 2, 0, 1, start, c, labels,
                     opt->length_bits, opt->increment_bits};
      status = af_write(&model, out, cap, used);
#ifdef TSCB_INSTRUMENT
      if (!status) af_publish_instrument(n, m, k);
#endif
    } else status = k < 0 ? k : -1;
  }
  free(p);
  free(c);
  free(labels);
  return status;
}

int af_qabba_codebook_fit_series(const double *x, const size_t *lengths, size_t series,
                                const af_train_options *opt, unsigned threads,
                                af_qabba_codebook **book, size_t *piece_counts, unsigned *workers) {
  if (!book) return -1;
  *book = NULL;
  if (!x || !lengths || !series || series > AF_MAX / 2 || !piece_counts || !workers || !threads ||
      !af_training_valid(opt, 2) || !af_valid_options(2, &opt->base)) return -1;
  size_t offsets[AF_MAX / 2];
  size_t total = 0;
  for (size_t j = 0; j < series; j++) {
    if (lengths[j] < 2 || lengths[j] > AF_MAX-total) return -1;
    offsets[j] = total;
    total += lengths[j];
  }
  if (!qabba_input(x, total)) return -1;
  Piece *pieces = malloc(total * sizeof(*pieces));
  Piece *centers = malloc(total * sizeof(*centers));
  uint32_t *labels = malloc(total * sizeof(*labels));
  int status = -2;
  if (!pieces || !centers || !labels) goto done;
  *workers = 1;
  unsigned team = threads < series ? threads : (unsigned)series;
  #pragma omp parallel num_threads(team) if(team > 1)
  {
    #pragma omp master
    { *workers = (unsigned)omp_get_num_threads(); }
    #pragma omp for
    for (size_t j = 0; j < series; j++)
      piece_counts[j] = af_segment(x + offsets[j], lengths[j], opt->base.tol, opt->base.norm,
                                   opt->base.max_len, pieces + offsets[j]);
  }
  size_t count = 0;
  for (size_t j = 0; j < series; j++) {
    memmove(pieces + count, pieces + offsets[j], piece_counts[j] * sizeof(*pieces));
    count += piece_counts[j];
  }
  int k = qabba_cluster(pieces, count, &opt->base, opt, centers, labels);
  status = k < 0 ? k : af_qabba_codebook_create((const double *)centers, k, &opt->base, book);
done:
  free(pieces);
  free(centers);
  free(labels);
  return status;
}

static size_t fabba_segment(const double *x, size_t n, const af_options *opt,
                            size_t partitions, unsigned threads, unsigned *workers, Piece *pieces) {
  if (partitions == 1) {
    *workers = 1;
    return af_segment(x, n, opt->tol, 2, opt->max_len, pieces);
  }
  size_t counts[AF_MAX];
  size_t intervals = n - 1;
  double step = (double)intervals / (double)partitions;
  unsigned team = threads < partitions ? threads : (unsigned)partitions;
  #pragma omp parallel num_threads(team) if(team > 1)
  {
    #pragma omp master
    { *workers = (unsigned)omp_get_num_threads(); }
    #pragma omp for
    for (size_t j = 0; j < partitions; j++) {
      size_t start = (size_t)(j * step);
      size_t stop = j + 1 == partitions ? intervals : (size_t)((j + 1) * step);
      counts[j] = af_segment(x + start, stop - start + 1, opt->tol, 2,
                             opt->max_len, pieces + start);
    }
  }
  size_t m = 0;
  for (size_t j = 0; j < partitions; j++) {
    memmove(pieces + m, pieces + (size_t)(j * step), counts[j] * sizeof(*pieces));
    m += counts[j];
  }
  return m;
}

static int encode_training(const double *y, size_t n, int alg, const af_options *opt,
 const af_train_options *training, af_scaling scaling, uint8_t *out,size_t cap,size_t *used,int patched,
 size_t partitions,unsigned threads,unsigned *workers) {
  if(used)*used=0;
  const double tol=opt->tol, dtol=opt->dtol;
  if (!y || !out || !used || !n || n > AF_MAX ||
      !isfinite(tol) || tol < 0 || !isfinite(dtol) || dtol < 0 ||
      !isfinite(opt->alpha) || opt->alpha < 0)
    return -1;
  Piece *p = (Piece *)malloc(n * sizeof(Piece));
  Piece *c = (Piece *)calloc(n, sizeof(Piece));
  uint32_t *lab = (uint32_t *)malloc(n * sizeof(uint32_t));
  double *v = (double *)calloc(n * 3, sizeof(double));
  int *order = (int *)malloc(n * sizeof(int));
  int *labels = (int *)malloc(n * sizeof(int));
  size_t *lengths = patched ? malloc(n * sizeof(*lengths)) : NULL;
  int status = -2;
  if (!p || !c || !lab || !v || !order || !labels || (patched && !lengths))
    goto done;
  for (size_t j = 0; j < n; j++)
    if (!isfinite(y[j])) { status = -1; goto done; }
  if (workers) *workers = 1;
  Model q = {(uint32_t)n, 0, 0, alg, scaling.mean, scaling.sd, y[0], c, lab, opt->length_bits, opt->increment_bits};
  if (n == 1) {
    status = patched ? af_write_patches(&q, y, lengths, out, cap, used) : af_write(&q, out, cap, used);
#ifdef TSCB_INSTRUMENT
    if (!status) af_publish_instrument(n, q.m, q.k);
#endif
    goto done;
  }
  unsigned serial = 1;
  size_t m = alg == 1 ? fabba_segment(y, n, opt, partitions, threads, workers ? workers : &serial, p)
                      : af_segment(y, n, tol, opt->norm, opt->max_len, p);
  q.m = (uint32_t)m;
  if (patched) for (size_t j = 0; j < m; ++j) lengths[j] = (size_t)p[j].length;
  double ml = 0, mi = 0, sl = 0, si = 0;
  for (size_t j = 0; j < m; j++) {
    ml += p[j].length;
    mi += p[j].inc;
    order[j] = (int)j;
    labels[j] = -1;
  }
  ml /= m;
  mi /= m;
  for (size_t j = 0; j < m; j++) {
    double a = p[j].length - ml, b = p[j].inc - mi;
    sl += a * a;
    si += b * b;
  }
  sl = sqrt(sl / m);
  si = sqrt(si / m);
  if (alg == 0 && ((training && training->method == 2) || (opt->scl > 0 && !isinf(opt->scl)))) {
    af_train_options defaults;if(!training){af_train_options_init(&defaults,alg);defaults.base=*opt;defaults.method=1;training=&defaults;}
    int k=af_abba_cluster_training(p,m,n,opt,training,c,lab);if(k<0){status=k;goto done;}q.k=(uint32_t)k;
  } else if (alg == 0) {
    if (isinf(opt->scl)) {
      for (size_t j=0;j<m;j++) { double z=p[j].inc; p[j].inc=p[j].length; p[j].length=z; }
      si=sl;
    }
    if (si <= DBL_EPSILON)
      si = 1;
    for (size_t j = 0; j < m; j++)
      v[j] = p[j].inc / si;
    af_argsort(v, order, (int)m);
    for (size_t j = 0; j < m; j++)
      v[m + j] = v[order[j]];
    int unique = 1;
    for (size_t j = 1; j < m; j++)
      if (v[m + j] != v[m + j - 1])
        unique++;
    if (m < opt->min_k) { status=-1; goto done; }
    int maxk = unique < (int)opt->max_k ? unique : (int)opt->max_k;
    /* Upstream falls back to sklearn if CKmeans has too few distinct values.
       Use the one-axis k-means path and compact unused centers. */
    if (maxk < (int)opt->min_k) {
      if (isinf(opt->scl))
        for (size_t j=0;j<m;j++) {double z=p[j].length;p[j].length=p[j].inc;p[j].inc=z;}
      af_train_options fallback;af_train_options_init(&fallback,alg);
      if(training)fallback=*training;fallback.base=*opt;fallback.method=1;
      int k=af_abba_cluster_training(p,m,n,opt,&fallback,c,lab);
      if(k<0){status=k;goto done;}q.k=(uint32_t)k;
    } else {
    double bound = 6.0 * (n - m) / (n * (double)m) * (dtol * dtol / 0.04);
    int k = af_dp_ex(v + m, (int)m, (int)opt->min_k, maxk, bound, labels);
    if (k < 0)
      goto done;
    q.k = (uint32_t)k;
    for (size_t j = 0; j < m; j++)
      lab[order[j]] = (uint32_t)labels[j];
    /* CKmeans computes increment means in sorted, standardized order. */
    for (int h = 0; h < k; h++) {
      double sum = 0;
      int count = 0;
      for (size_t j = 0; j < m; j++)
        if (labels[j] == h) {
          sum += v[m + j];
          count++;
        }
      c[h].inc = sum / count * si;
      sum = 0;
      for (size_t j = 0; j < m; j++)
        if (lab[j] == (uint32_t)h)
          sum += p[j].length;
      c[h].length = sum / count;
      if (isinf(opt->scl)) { double z=c[h].length; c[h].length=c[h].inc; c[h].inc=z; }
    }
    }
  } else {
    q.k = (uint32_t)aggregate(p, m, alg, opt, sl, si, c, lab, v, order, labels);
  }
  if (alg == 0) {
    int ordered = af_abba_order_symbols(c, lab, m, (int)q.k, order);
    if (ordered < 0) { status = ordered; goto done; }
  }
  if (patched) status = af_write_patches(&q, y, lengths, out, cap, used);
  else status = af_write(&q, out, cap, used);
#ifdef TSCB_INSTRUMENT
  if (!status) af_publish_instrument(n, q.m, q.k);
#endif
done:
  free(lengths);
  free(p);
  free(c);
  free(lab);
  free(v);
  free(order);
  free(labels);
  return status;
}

int af_abba_encode(const double *y, size_t n, const af_options *o, const af_train_options *t,
                   const af_scaling *scaling, unsigned patched, uint8_t *out, size_t cap, size_t *used) {
  if (!af_valid_options(0, o) || (t && !af_training_valid(t, 0)) ||
      !scaling || !isfinite(scaling->mean) || !isfinite(scaling->sd) || scaling->sd <= 0 || patched > 1)
    return -1;
  return encode_training(y, n, 0, o, t, *scaling, out, cap, used, (int)patched, 1, 1, NULL);
}

int af_fabba_encode(const double *x, size_t n, const af_options *o, size_t partitions,
                    unsigned threads, unsigned patched, unsigned *workers,
                    uint8_t *out, size_t cap, size_t *used) {
  if (!af_valid_options(1, o) || !partitions || partitions > (n > 1 ? n - 1 : 1) ||
      !threads || patched > 1 || !workers) return -1;
  return encode_training(x, n, 1, o, NULL, (af_scaling){0, 1}, out, cap, used, (int)patched, partitions, threads, workers);
}

