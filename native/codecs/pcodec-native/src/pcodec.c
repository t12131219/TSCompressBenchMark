#include <float.h>
#ifdef PC_SOURCE_BACKEND
#include "pcodec_source.h"
#endif
/* Native implementation of the pco numerical codec, Apache-2.0.
 * Algorithms and wire format adapted from pco 1.0.4 (Martin Loncaric et al.).
 * See NOTICE and README for scope and intentional encoder differences.
 * This translation unit is valid C11 and C++17; both builds use this core.
 */
#include "pcodec.h"
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#if defined(__AVX2__) || defined(__LZCNT__)
#include <immintrin.h>
#endif

#define MIN2(a, b) ((a) < (b) ? (a) : (b))
#define MAX2(a, b) ((a) > (b) ? (a) : (b))
#ifdef __cplusplus
#define PC_ZERO                                                                                    \
  {}
#else
#define PC_ZERO {0}
#endif
#define MAX_BINS 4096
#define MAX_ENTRIES ((size_t)1 << 24)
typedef struct {
  uint8_t *p;
  size_t cap, bit;
  int err;
} Writer;
typedef struct {
  const uint8_t *p;
  size_t size, bit;
  int err;
} Reader;
static uint64_t mask64(unsigned b) {
  return b == 64 ? UINT64_MAX : (b ? ((UINT64_C(1) << b) - 1) : 0);
}
static unsigned bits64(uint64_t x) {
#if defined(__LZCNT__)
  return 64u - (unsigned)_lzcnt_u64(x);
#else
  return x ? 64u - (unsigned)__builtin_clzll(x) : 0;
#endif
}
static unsigned ceil_log(size_t n) {
  return n > 1 ? bits64(n - 1) : 0;
}
static int reserve(Writer *w, size_t bits) {
  if (w->err)
    return 0;
  if (bits > SIZE_MAX - w->bit - 7) {
    w->err = PC_NOMEM;
    return 0;
  }
  size_t want = (w->bit + bits + 7) / 8;
  if (want > w->cap) {
    size_t cap = MAX2(want, w->cap < 128 ? 128 : w->cap + w->cap / 2);
    uint8_t *p = (uint8_t *)realloc(w->p, cap);
    if (!p) {
      w->err = PC_NOMEM;
      return 0;
    }
    memset(p + w->cap, 0, cap - w->cap);
    w->p = p;
    w->cap = cap;
  }
  return 1;
}
static void put(Writer *w, uint64_t x, unsigned b) {
  if (!b || !reserve(w, b + 64))
    return;
  x &= mask64(b);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
  if (b <= 56) {
    size_t byte = w->bit >> 3;
    uint64_t packed;
    memcpy(&packed, w->p + byte, 8);
    packed |= x << (w->bit & 7);
    memcpy(w->p + byte, &packed, 8);
    w->bit += b;
    return;
  }
#endif
  while (b) {
    unsigned off = w->bit & 7, k = MIN2(b, 8 - off);
    w->p[w->bit >> 3] |= (uint8_t)((x & mask64(k)) << off);
    x >>= k;
    w->bit += k;
    b -= k;
  }
}
static void walign(Writer *w) {
  put(w, 0, (unsigned)((8 - (w->bit & 7)) & 7));
}
static uint64_t get(Reader *r, unsigned b) {
  if (r->err)
    return 0;
  if (b > 64 || r->bit > r->size * 8 || b > r->size * 8 - r->bit) {
    r->err = PC_TRUNCATED;
    return 0;
  }
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
  if (b <= 56 && r->size - (r->bit >> 3) >= 8) {
    uint64_t packed;
    memcpy(&packed, r->p + (r->bit >> 3), 8);
    uint64_t res = (packed >> (r->bit & 7)) & mask64(b);
    r->bit += b;
    return res;
  }
#endif
  uint64_t x = 0;
  unsigned shift = 0;
  while (b) {
    unsigned off = r->bit & 7, k = MIN2(b, 8 - off);
    x |= ((uint64_t)(r->p[r->bit >> 3] >> off) & mask64(k)) << shift;
    shift += k;
    r->bit += k;
    b -= k;
  }
  return x;
}
static void ralign(Reader *r) {
  if (get(r, (unsigned)((8 - (r->bit & 7)) & 7)))
    r->err = PC_CORRUPT;
}
size_t pc_type_size(int t) {
  switch (t) {
  case 1:
  case 3:
  case 5:
    return 4;
  case 2:
  case 4:
  case 6:
    return 8;
  case 7:
  case 8:
  case 9:
    return 2;
  case 10:
  case 11:
    return 1;
  default:
    return 0;
  }
}
static int isfloat(int t) {
  return t == PC_F16 || t == PC_F32 || t == PC_F64;
}
static int issigned(int t) {
  return t == 3 || t == 4 || t == 8 || t == 11;
}
static uint64_t loadraw(const void *p, size_t i, unsigned b) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
  switch (b) {
  case 64: {
    uint64_t x;
    memcpy(&x, (const uint8_t *)p + i * 8, 8);
    return x;
  }
  case 32: {
    uint32_t x;
    memcpy(&x, (const uint8_t *)p + i * 4, 4);
    return x;
  }
  case 16: {
    uint16_t x;
    memcpy(&x, (const uint8_t *)p + i * 2, 2);
    return x;
  }
  case 8:
    return ((const uint8_t *)p)[i];
  }
#endif
  const uint8_t *q = (const uint8_t *)p + i * (b / 8);
  uint64_t x = 0;
  for (unsigned k = 0; k < b / 8; k++)
    x |= (uint64_t)q[k] << (8 * k);
  return x;
}
static void storeraw(void *p, size_t i, unsigned b, uint64_t x) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
  switch (b) {
  case 64:
    memcpy((uint8_t *)p + i * 8, &x, 8);
    return;
  case 32: {
    uint32_t y = (uint32_t)x;
    memcpy((uint8_t *)p + i * 4, &y, 4);
    return;
  }
  case 16: {
    uint16_t y = (uint16_t)x;
    memcpy((uint8_t *)p + i * 2, &y, 2);
    return;
  }
  case 8:
    ((uint8_t *)p)[i] = (uint8_t)x;
    return;
  }
#endif
  uint8_t *q = (uint8_t *)p + i * (b / 8);
  for (unsigned k = 0; k < b / 8; k++)
    q[k] = (uint8_t)(x >> (8 * k));
}
static uint64_t ordered(uint64_t x, unsigned b) {
  uint64_t mid = UINT64_C(1) << (b - 1);
  return (x ^ ((x & mid) ? mask64(b) : mid)) & mask64(b);
}
static uint64_t unorder(uint64_t x, unsigned b) {
  uint64_t mid = UINT64_C(1) << (b - 1);
  return (x ^ ((x & mid) ? mid : mask64(b))) & mask64(b);
}
static int fraction_bits(unsigned b) {
  return b == 16 ? 10 : b == 32 ? 23 : 52;
}
static double asfloat(uint64_t x, unsigned b) {
  if (b == 16) {
    unsigned exp = (x >> 10) & 31, frac = x & 1023;
    double magnitude = exp == 31 ? (frac ? NAN : INFINITY) :
        exp ? ldexp((double)(1024 + frac), (int)exp - 25) : ldexp((double)frac, -24);
    return copysign(magnitude, x & 0x8000 ? -1.0 : 1.0);
  }
  if (b == 32) {
    uint32_t u = (uint32_t)x;
    float f;
    memcpy(&f, &u, 4);
    return f;
  }
  double d;
  memcpy(&d, &x, 8);
  return d;
}
static uint64_t asbits(double d, unsigned b) {
  if (b == 16) {
    const uint64_t sign = signbit(d) ? 0x8000 : 0;
    double magnitude = fabs(d);
    if (magnitude == 0.0)
      return sign;
    if (isnan(magnitude))
      return sign | 0x7e00;
    if (magnitude >= 65520.0)
      return sign | 0x7c00;
    int exp = 0;
    frexp(magnitude, &exp);
    exp = MAX2(exp, -13);
    double scaled = ldexp(magnitude, 11 - exp);
    unsigned rounded = (unsigned)scaled;
    double remainder = scaled - rounded;
    rounded += remainder > 0.5 || (remainder == 0.5 && (rounded & 1));
    return sign | ((uint64_t)((exp + 13) << 10) + rounded);
  }
  if (b == 32) {
    float f = (float)d;
    uint32_t u;
    memcpy(&u, &f, 4);
    return u;
  }
  uint64_t u;
  memcpy(&u, &d, 8);
  return u;
}
static double narrow(double d, unsigned b) {
  return b == 16 ? asfloat(asbits(d, b), b) : b == 32 ? (double)(float)d : d;
}
static uint64_t intfloat_encode(double x, unsigned b) {
  uint64_t mid = UINT64_C(1) << (b - 1), gpi = UINT64_C(1) << (fraction_bits(b) + 1);
  double a = fabs(x);
  uint64_t ai;
  if (a < (double)gpi)
    ai = (uint64_t)(int64_t)a;
  else
    ai = gpi + (asbits(a, b) - asbits((double)gpi, b));
  return (signbit(x) ? mid - 1 - ai : mid + ai) & mask64(b);
}
static double intfloat_decode(uint64_t x, unsigned b) {
  uint64_t mid = UINT64_C(1) << (b - 1), gpi = UINT64_C(1) << (fraction_bits(b) + 1);
  uint64_t raw = unorder(x, b), a = raw & (mid - 1), sign = raw & mid;
  /* Small magnitudes fit int64_t, avoiding the general uint64-to-float
     conversion while retaining negative zero through the sign bit. */
  raw = a < gpi ? asbits((double)(int64_t)a, b) : a + asbits((double)gpi, b) - gpi;
  return asfloat(raw | sign, b);
}

typedef struct {
  uint64_t lo, hi;
  uint32_t count, weight;
  unsigned ob;
} Bin;
typedef struct {
  uint16_t next;
  uint8_t nb, ob;
} Node;
typedef struct {
  unsigned b, log, nb, order, max_ob;
  size_t n, state_n;
  Bin *bins;
  uint64_t *v, *state;
  uint32_t final[4];
  uint16_t *syms, *av;
  uint8_t *ab;
  Node *nodes;
  uint64_t *lowers;
  void *history;
  size_t history_window, history_pos;
} Var;
static void var_free(Var *v) {
  free(v->bins);
  free(v->v);
  free(v->state);
  free(v->syms);
  free(v->av);
  free(v->ab);
  free(v->nodes);
  free(v->history);
  memset(v, 0, sizeof(*v));
}
/* One reusable training arena per compression call. Each region is aligned
 * for its element type; no process-global caches or externally prepared models. */
typedef struct {
  void *allocation;
  uint64_t *sorted;
  Bin *hist;
  float *best, *weights;
  uint32_t *counts;
  unsigned *prev;
} TrainWorkspace;
static int workspace_init(TrainWorkspace *ws, size_t n, unsigned hlog) {
  size_t h = (size_t)1 << hlog;
  if (n > (SIZE_MAX - h * (sizeof(Bin) + 4 * sizeof(uint32_t)) - 8) / 8)
    return PC_NOMEM;
  size_t size = n * 8 + h * sizeof(Bin) + (h + 1) * 2 * sizeof(uint32_t) + h * 2 * sizeof(uint32_t);
  uint8_t *p = (uint8_t *)malloc(size);
  if (!p)
    return PC_NOMEM;
  ws->allocation = p;
  ws->sorted = (uint64_t *)p;
  p += n * 8;
  ws->hist = (Bin *)p;
  p += h * sizeof(Bin);
  ws->best = (float *)p;
  p += (h + 1) * sizeof(float);
  ws->counts = (uint32_t *)p;
  p += (h + 1) * 4;
  ws->prev = (unsigned *)p;
  p += h * sizeof(unsigned);
  ws->weights = (float *)p;
  return 0;
}
static int cmpu64(const void *a, const void *b) {
  uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
  return x > y ? 1 : x < y ? -1 : 0;
}
static float log_approx(float x) {
  const float z = 0.674f, B = 2.0f / z, C = -B / (6.0f * z), A = -B - C;
  uint32_t u, zu;
  memcpy(&u, &x, 4);
  memcpy(&zu, &z, 4);
  uint32_t s = u & 0x7fffff, high = s > (zu & 0x7fffff);
  int li = (int)(u >> 23) + (int)high - 127;
  u = ((0x7fu ^ high) << 23) | s;
  memcpy(&x, &u, 4);
  return (float)li + A + x * (B + C * x);
}
static float bin_cost(uint64_t lo, uint64_t hi, uint32_t count, float total, unsigned meta) {
  return (float)meta + (total - log_approx((float)count) + (float)bits64(hi - lo)) * (float)count;
}
/* A partition that ends at a quantile completes its bin before the next
 * run is considered. Match pco's pivot selection and traversal order. */
typedef struct {
  uint64_t value;
  int tight;
} HistBound;
typedef struct {
  size_t n, bins, applied, next;
  unsigned log, count;
  Bin pending, *out;
} Histogram;

static size_t hist_idx(const Histogram *h, size_t count) {
  return (size_t)(((uint64_t)count << h->log) / h->n);
}
static size_t hist_end(const Histogram *h, size_t idx) {
  return (size_t)(((uint64_t)(idx + 1) * h->n + h->bins - 1) >> h->log);
}
static void hist_add(Histogram *h, const uint64_t *x, size_t n, HistBound lo, HistBound hi) {
  if (h->pending.count) {
    lo.value = h->pending.lo;
    lo.tight = 1;
  }
  if (!lo.tight)
    lo.value = x[0];
  if (!hi.tight)
    hi.value = x[0];
  if (!lo.tight || !hi.tight) {
    for (size_t i = 1; i < n; i++) {
      if (!lo.tight)
        lo.value = MIN2(lo.value, x[i]);
      if (!hi.tight)
        hi.value = MAX2(hi.value, x[i]);
    }
  }
  h->pending.lo = lo.value;
  h->pending.hi = hi.value;
  h->pending.count += (uint32_t)n;
  h->applied += n;
}
static int hist_complete(Histogram *h, size_t idx) {
  if (!h->pending.count)
    return 0;
  h->out[h->count++] = h->pending;
  h->pending.count = 0;
  h->next = idx + 1;
  return 1;
}
static void hist_constant(Histogram *h, const uint64_t *x, size_t n) {
  size_t idx = hist_idx(h, h->applied + n / 2);
  if (idx > h->next && !hist_complete(h, idx - 1))
    idx--;
  HistBound bound = {x[0], 1};
  hist_add(h, x, n, bound, bound);
  if (h->applied >= hist_end(h, idx))
    hist_complete(h, idx);
}
static void hist_sorted(Histogram *h, const uint64_t *x, size_t n) {
  while (n) {
    size_t idx = hist_idx(h, h->applied);
    size_t target = hist_end(h, idx) - h->applied;
    HistBound lo = {x[0], 1};
    if (n <= target) {
      HistBound hi = {x[n - 1], 1};
      hist_add(h, x, n, lo, hi);
      if (n == target)
        hist_complete(h, idx);
      return;
    }
    size_t l = target - 1, r = target;
    uint64_t pivot = x[l];
    while (l && x[l - 1] == pivot)
      l--;
    while (r < n && x[r] == pivot)
      r++;
    if (l) {
      HistBound hi = {x[l - 1], 1};
      hist_add(h, x, l, lo, hi);
    }
    hist_constant(h, x + l, r - l);
    x += r;
    n -= r;
  }
}
static uint64_t source_median3(uint64_t a, uint64_t b, uint64_t c) {
  return a < b ? (b < c ? b : MAX2(a, c)) : (a < c ? a : MAX2(b, c));
}
static uint64_t source_pivot(const uint64_t *x, size_t n) {
  size_t a = n / 4, b = n / 2, c = n * 3 / 4;
  if (n < 8)
    return x[b];
  if (n < 50)
    return source_median3(x[a], x[b], x[c]);
  return source_median3(source_median3(x[a - 1], x[a], x[a + 1]),
                     source_median3(x[b - 1], x[b], x[b + 1]),
                     source_median3(x[c - 1], x[c], x[c + 1]));
}
static void hist_break_patterns(uint64_t *x, size_t n) {
  if (n < 8)
    return;
  uint64_t seed = n, mask = ((uint64_t)1 << ceil_log(n)) - 1;
  size_t pos = n / 4 * 2 - 1;
  for (unsigned i = 0; i < 3; i++) {
    seed ^= seed << 13;
    seed ^= seed >> 7;
    seed ^= seed << 17;
    size_t other = (size_t)(seed & mask);
    if (other >= n)
      other -= n;
    uint64_t tmp = x[pos + i];
    x[pos + i] = x[other];
    x[other] = tmp;
  }
}
static void hist_partition(Histogram *h, uint64_t *x, size_t n,
                           HistBound lo, HistBound hi, unsigned bad_limit) {
  if (!n)
    return;
  size_t idx = hist_idx(h, h->applied), end = hist_end(h, idx);
  if (h->applied + n <= end) {
    hist_add(h, x, n, lo, hi);
    if (h->applied == end)
      hist_complete(h, idx);
    return;
  }
  if (lo.value == hi.value || n == 1) {
    hist_constant(h, x, n);
    return;
  }
  uint64_t pivot = source_pivot(x, n);
  int pivot_at_lower = pivot == lo.value;
  pivot += (uint64_t)pivot_at_lower;
  HistBound left_hi = {pivot - 1, pivot_at_lower};
  HistBound right_lo = {pivot, !pivot_at_lower};
  size_t left = 0;
  for (size_t i = 0; i < n; i++) {
    uint64_t value = x[i];
    x[i] = x[left];
    x[left] = value;
    left += (size_t)(value < pivot);
  }
  if (1 + MIN2(left, n - left) < n / 8) {
    if (!--bad_limit) {
      qsort(x, left, sizeof(*x), cmpu64);
      qsort(x + left, n - left, sizeof(*x), cmpu64);
      hist_sorted(h, x, n);
      return;
    }
    hist_break_patterns(x, left);
    hist_break_patterns(x + left, n - left);
  }
  hist_partition(h, x, left, lo, left_hi, bad_limit);
  hist_partition(h, x + left, n - left, right_lo, hi, bad_limit);
}
static unsigned histogram(uint64_t *x, size_t n, unsigned log, unsigned bits, Bin *out) {
  Histogram h = PC_ZERO;
  h.n = n;
  h.bins = (size_t)1 << log;
  h.log = log;
  h.out = out;
  HistBound lo = {0, 0}, hi = {mask64(bits), 0};
  hist_partition(&h, x, n, lo, hi, bits64(n + 1));
  return h.count;
}
static int quantize(Var *v, size_t total, unsigned maxlog, TrainWorkspace *ws) {
  if (v->nb <= 1) {
    v->log = 0;
    if (v->nb)
      v->bins[0].weight = 1;
    return 0;
  }
  unsigned log = MAX2(ceil_log(v->nb), maxlog);
  uint32_t sum = 1u << log;
  float *fw = ws->weights;
  float desired = 0, mult = (float)sum / (float)total;
  for (unsigned i = 0; i < v->nb; i++) {
    fw[i] = fmaxf((float)v->bins[i].count * mult - 1, 0);
    desired += fw[i];
  }
  float sm = desired == 0 ? 0 : (float)(sum - v->nb) / desired;
  uint32_t got = 0;
  for (unsigned i = 0; i < v->nb; i++) {
    fw[i] = 1 + fw[i] * sm;
    v->bins[i].weight = (uint32_t)roundf(fw[i]);
    got += v->bins[i].weight;
  }
  for (unsigned i = 0; got > sum && i < v->nb; i++)
    if (v->bins[i].weight > 1 && (float)v->bins[i].weight > fw[i]) {
      v->bins[i].weight--;
      got--;
    }
  for (unsigned i = 0; got < sum && i < v->nb; i++)
    if ((float)v->bins[i].weight < fw[i]) {
      v->bins[i].weight++;
      got++;
    }
  if (got != sum)
    return PC_CORRUPT;
  unsigned power = 32;
  for (unsigned i = 0; i < v->nb; i++)
    power = MIN2(power, (unsigned)__builtin_ctz(v->bins[i].weight));
  v->log = log - power;
  for (unsigned i = 0; i < v->nb; i++)
    v->bins[i].weight >>= power;
  return 0;
}
static int train(Var *v, unsigned hlog, TrainWorkspace *ws) {
  if (!v->n) {
    v->log = 0;
    v->nb = 0;
    return 0;
  }
  Bin *h = ws->hist;
  uint64_t *sorted = ws->sorted;
  memcpy(sorted, v->v, v->n * 8);
  unsigned nh = histogram(sorted, v->n, hlog, v->b, h);
  unsigned est = MIN2(MIN2(hlog + 2, 12), ceil_log(v->n));
  unsigned meta = est + v->b + bits64(v->b);
  float tl = log_approx((float)v->n);
  float *best = ws->best;
  uint32_t *cs = ws->counts;
  unsigned *prev = ws->prev;
  best[0] = 0;
  cs[0] = 0;
  for (unsigned i = 0; i < nh; i++)
    cs[i + 1] = cs[i] + h[i].count;
  for (unsigned i = 0; i < nh; i++) {
    float bc = INFINITY;
    unsigned bj = 0;
    for (unsigned jj = i + 1; jj > 0; jj--) {
      unsigned j = jj - 1;
      float cost = best[j] + bin_cost(h[j].lo, h[i].hi, cs[i + 1] - cs[j], tl, meta);
      if (cost < bc) {
        bc = cost;
        bj = j;
      }
    }
    best[i + 1] = bc;
    prev[i] = bj;
  }
  v->bins = (Bin *)malloc(nh * sizeof(Bin));
  if (!v->bins)
    return PC_NOMEM;
  float single = bin_cost(h[0].lo, h[nh - 1].hi, (uint32_t)v->n, tl, meta);
  int trivial = 1;
  float tc = 0;
  for (unsigned i = 0; i < nh; i++) {
    if (h[i].lo != h[i].hi)
      trivial = 0;
    tc += bin_cost(h[i].lo, h[i].hi, h[i].count, tl, meta);
  }
  if (single < best[nh] + 0.1f * (float)v->n) {
    v->nb = 1;
    v->bins[0] = h[0];
    v->bins[0].hi = h[nh - 1].hi;
    v->bins[0].count = (uint32_t)v->n;
  } else if (trivial && tc < best[nh] + 0.1f * (float)v->n) {
    v->nb = nh;
    memcpy(v->bins, h, nh * sizeof(Bin));
  } else {
    unsigned end = nh;
    v->nb = 0;
    while (end) {
      unsigned j = prev[end - 1];
      Bin bin = h[j];
      bin.hi = h[end - 1].hi;
      bin.count = cs[end] - cs[j];
      v->bins[v->nb++] = bin;
      end = j;
    }
    for (unsigned i = 0; i < v->nb / 2; i++) {
      Bin t = v->bins[i];
      v->bins[i] = v->bins[v->nb - 1 - i];
      v->bins[v->nb - 1 - i] = t;
    }
  }
  for (unsigned i = 0; i < v->nb; i++)
    v->bins[i].ob = bits64(v->bins[i].hi - v->bins[i].lo);
  return quantize(v, v->n, est, ws);
}
/* Search each balanced-tree level across independent values; padding makes
   the depth fixed, and AVX2 gather removes per-value branch dependencies. */
static void find_symbols(Var *v) {
  unsigned log = ceil_log(v->nb), count = 1u << log;
  uint64_t lower[MAX_BINS];
  for (unsigned i = 0; i < v->nb; i++)
    lower[i] = v->bins[i].lo;
  for (unsigned i = v->nb; i < count; i++)
    lower[i] = UINT64_MAX;
  for (size_t start = 0; start < v->n; start += 256) {
    size_t end = MIN2(start + 256, v->n), n = end - start;
    uint64_t indices[256] = {0};
    for (unsigned step = count / 2; step; step >>= 1) {
      for (size_t i = 0; i < n; i++) {
        size_t candidate = (size_t)indices[i] + step;
        indices[i] += (uint64_t)(v->v[start + i] >= lower[candidate]) * step;
      }
    }
    for (size_t i = 0; i < n; i++)
      v->syms[start + i] = (uint16_t)MIN2(indices[i], v->nb - 1);
  }
}
static int build_nodes(Var *v) {
  unsigned table = 1u << v->log, stride = (3 * table) / 5;
  if (!(stride & 1))
    stride++;
  if (v->nb <= 1)
    return v->nb == 0 && v->log != 0 ? PC_CORRUPT : PC_OK;
  v->nodes = (Node *)malloc(table * (sizeof(Node) + sizeof(uint64_t)));
  v->lowers = v->nodes ? (uint64_t *)(v->nodes + table) : NULL;
  if (!v->nodes)
    return PC_NOMEM;
  unsigned step = 0, total = 0;
  for (unsigned s = 0; s < v->nb; s++)
    total += v->bins[s].weight;
  if (total != table && !(v->nb == 0 && v->log == 0))
    return PC_CORRUPT;
  for (unsigned s = 0; s < v->nb; s++)
    for (unsigned k = 0; k < v->bins[s].weight; k++) {
      unsigned idx = (stride * step++) & (table - 1);
      v->lowers[idx] = v->bins[s].lo;
      v->nodes[idx].ob = (uint8_t)v->bins[s].ob;
      v->nodes[idx].next = (uint16_t)s;
    }
  unsigned xs[MAX_BINS];
  for (unsigned i = 0; i < v->nb; i++)
    xs[i] = v->bins[i].weight;
  for (unsigned i = 0; i < table; i++) {
    unsigned s = v->nodes[i].next;
    unsigned x = v->nb ? xs[s]++ : 1;
    unsigned nb = v->log - (bits64(x) - 1);
    v->nodes[i].next = (uint16_t)((x << nb) - table);
    v->nodes[i].nb = (uint8_t)nb;
  }
  return 0;
}
static int dissect(Var *v) {
  for (unsigned i = 0; i < v->nb; i++)
    v->max_ob = MAX2(v->max_ob, v->bins[i].ob);
  for (unsigned j = 0; j < 4; j++)
    v->final[j] = 1u << v->log;
  if (!v->n || v->nb == 1)
    return 0;
  v->syms = (uint16_t *)malloc(v->n * 2);
  v->av = (uint16_t *)malloc(v->n * 2);
  v->ab = (uint8_t *)malloc(v->n);
  if (!v->syms || !v->av || !v->ab)
    return PC_NOMEM;
  find_symbols(v);
  if (!v->log)
    return 0;
  unsigned table = 1u << v->log;
  uint32_t *next = (uint32_t *)malloc(table * 4);
  if (!next)
    return PC_NOMEM;
  unsigned starts[MAX_BINS], pos[MAX_BINS], minbits[MAX_BINS], cut[MAX_BINS], off = 0;
  for (unsigned i = 0; i < v->nb; i++) {
    unsigned w = v->bins[i].weight;
    starts[i] = pos[i] = off;
    off += w;
    minbits[i] = v->log - (bits64(2 * w - 1) - 1);
    cut[i] = 2 * w * (1u << minbits[i]);
  }
  unsigned step = 0, stride = (3 * table) / 5;
  if (!(stride & 1))
    stride++;
  uint16_t *symbols = (uint16_t *)malloc(table * 2);
  if (!symbols) {
    free(next);
    return PC_NOMEM;
  }
  for (unsigned s = 0; s < v->nb; s++)
    for (unsigned k = 0; k < v->bins[s].weight; k++)
      symbols[(stride * step++) & (table - 1)] = (uint16_t)s;
  for (unsigned i = 0; i < table; i++)
    next[pos[symbols[i]]++] = table + i;
  free(symbols);
  size_t ii = v->n;
  uint32_t state0 = v->final[0], state1 = v->final[1], state2 = v->final[2], state3 = v->final[3];
  while (ii & 3) {
    size_t i = --ii;
    unsigned j = (unsigned)(i & 3), symbol = v->syms[i], state = v->final[j];
    unsigned nb = minbits[symbol] + (state >= cut[symbol]);
    v->ab[i] = (uint8_t)nb;
    v->av[i] = (uint16_t)(state & mask64(nb));
    v->final[j] = next[starts[symbol] + (state >> nb) - v->bins[symbol].weight];
  }
  state0 = v->final[0];
  state1 = v->final[1];
  state2 = v->final[2];
  state3 = v->final[3];
  while (ii) {
    ii -= 4;
#define PC_ENCODE_LANE(lane, state)                                                                \
  do {                                                                                             \
    size_t i = ii + lane;                                                                          \
    unsigned symbol = v->syms[i];                                                                  \
    unsigned nb = minbits[symbol] + (state >= cut[symbol]);                                        \
    v->ab[i] = (uint8_t)nb;                                                                        \
    v->av[i] = (uint16_t)(state & mask64(nb));                                                     \
    state = next[starts[symbol] + (state >> nb) - v->bins[symbol].weight];                         \
  } while (0)
    PC_ENCODE_LANE(0, state0);
    PC_ENCODE_LANE(1, state1);
    PC_ENCODE_LANE(2, state2);
    PC_ENCODE_LANE(3, state3);
#undef PC_ENCODE_LANE
  }
  v->final[0] = state0;
  v->final[1] = state1;
  v->final[2] = state2;
  v->final[3] = state3;
  free(next);
  return 0;
}
static void write_varmeta(Writer *w, Var *v) {
  put(w, v->log, 4);
  put(w, v->nb, 15);
  for (unsigned i = 0; i < v->nb; i++) {
    put(w, v->bins[i].weight - 1, v->log);
    put(w, v->bins[i].lo, v->b);
    put(w, v->bins[i].ob, bits64(v->b));
  }
}
/* Capacity and zeroed overshoot bytes are established once per batch. */
static void put_payload(Writer *w, uint64_t x, unsigned b) {
  if (!b)
    return;
  x &= mask64(b);
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
  size_t byte = w->bit >> 3;
  unsigned off = (unsigned)(w->bit & 7);
  uint64_t packed;
  memcpy(&packed, w->p + byte, 8);
  packed |= x << off;
  memcpy(w->p + byte, &packed, 8);
  if (b + off > 64)
    w->p[byte + 8] |= (uint8_t)(x >> (64 - off));
  w->bit += b;
#else
  put(w, x, b);
#endif
}
static void write_batch(Writer *w, Var *v, size_t start) {
  size_t end = MIN2(start + 256, v->n);
  if (start >= end)
    return;
  if (v->nb == 1 && !v->bins[0].ob)
    return;
  if (!reserve(w, (end - start) * (v->b + v->log) + 64))
    return;
  if (v->nb == 1) {
    const Bin *bin = &v->bins[0];
    for (size_t i = start; i < end; i++)
      put_payload(w, v->v[i] - bin->lo, bin->ob);
    return;
  }
  size_t i = start;
  /* Four ANS emissions have at most 4*14 bits and share one word write. */
  for (; i + 4 <= end; i += 4) {
    unsigned b0 = v->ab[i], b1 = v->ab[i + 1], b2 = v->ab[i + 2], b3 = v->ab[i + 3];
    uint64_t packed = v->av[i] | ((uint64_t)v->av[i + 1] << b0) |
                      ((uint64_t)v->av[i + 2] << (b0 + b1)) |
                      ((uint64_t)v->av[i + 3] << (b0 + b1 + b2));
    put_payload(w, packed, b0 + b1 + b2 + b3);
  }
  for (; i < end; i++)
    put_payload(w, v->av[i], v->ab[i]);
  i = start;
  if (!v->max_ob)
    return;
  if (v->max_ob <= 14) {
    for (; i + 4 <= end; i += 4) {
      const Bin *b0 = &v->bins[v->syms[i]], *b1 = &v->bins[v->syms[i + 1]],
                *b2 = &v->bins[v->syms[i + 2]], *b3 = &v->bins[v->syms[i + 3]];
      uint64_t packed = (v->v[i] - b0->lo) | ((v->v[i + 1] - b1->lo) << b0->ob) |
                        ((v->v[i + 2] - b2->lo) << (b0->ob + b1->ob)) |
                        ((v->v[i + 3] - b3->lo) << (b0->ob + b1->ob + b2->ob));
      put_payload(w, packed, b0->ob + b1->ob + b2->ob + b3->ob);
    }
  } else if (v->max_ob <= 28) {
    for (; i + 2 <= end; i += 2) {
      const Bin *b0 = &v->bins[v->syms[i]], *b1 = &v->bins[v->syms[i + 1]];
      uint64_t packed = (v->v[i] - b0->lo) | ((v->v[i + 1] - b1->lo) << b0->ob);
      put_payload(w, packed, b0->ob + b1->ob);
    }
  }
  for (; i < end; i++) {
    const Bin *bin = &v->bins[v->syms[i]];
    put_payload(w, v->v[i] - bin->lo, bin->ob);
  }
}
static int read_varmeta(Reader *r, Var *v, unsigned b) {
  v->b = b;
  v->log = (unsigned)get(r, 4);
  v->nb = (unsigned)get(r, 15);
  if (v->log > 14 || v->nb > MAX_BINS || (1u << v->log) < v->nb || (v->nb == 1 && v->log))
    return PC_CORRUPT;
  v->bins = (Bin *)calloc(MAX2(v->nb, 1), sizeof(Bin));
  if (!v->bins)
    return PC_NOMEM;
  for (unsigned i = 0; i < v->nb; i++) {
    v->bins[i].weight = (uint32_t)get(r, v->log) + 1;
    v->bins[i].lo = get(r, b);
    v->bins[i].ob = (unsigned)get(r, bits64(b));
    v->max_ob = MAX2(v->max_ob, v->bins[i].ob);
    if (v->bins[i].ob > b)
      return PC_CORRUPT;
  }
  return r->err ? r->err : build_nodes(v);
}
#if defined(__AVX2__)
static inline void store_four_u32(uint32_t *p, __m256i x) {
  __m256i perm = _mm256_permutevar8x32_epi32(x, _mm256_setr_epi32(0, 2, 4, 6, 0, 0, 0, 0));
  _mm_storeu_si128((__m128i *)p, _mm256_castsi256_si128(perm));
}
#endif
#define PC_BATCH_NAME read_batch
#define PC_BATCH_WORD uint64_t
#define PC_BATCH_STORE(p, x) _mm256_storeu_si256((__m256i *)(p), (x))
#define PC_BATCH_LOAD(p) _mm256_loadu_si256((const __m256i *)(p))
#include "decode_batch.inc"
#undef PC_BATCH_NAME
#undef PC_BATCH_WORD
#undef PC_BATCH_STORE
#undef PC_BATCH_LOAD
#define PC_BATCH_NAME read_batch32
#define PC_BATCH_WORD uint32_t
#define PC_BATCH_STORE(p, x) store_four_u32((p), (x))
#define PC_BATCH_LOAD(p) _mm256_cvtepu32_epi64(_mm_loadu_si128((const __m128i *)(p)))
#include "decode_batch.inc"
#undef PC_BATCH_NAME
#undef PC_BATCH_WORD
#undef PC_BATCH_STORE
#undef PC_BATCH_LOAD
static int alloc_var(Var *v, size_t n, unsigned b) {
  v->b = b;
  v->n = n;
  v->v = (uint64_t *)malloc(MAX2(n, 1) * 8);
  return v->v ? 0 : PC_NOMEM;
}
static int consecutive(Var *v, unsigned order) {
  v->order = order;
  v->state_n = order;
  if (!order)
    return 0;
  v->state = (uint64_t *)calloc(MAX2(order, 1), 8);
  if (!v->state)
    return PC_NOMEM;
  size_t n = v->n;
  uint64_t mask = mask64(v->b), mid = UINT64_C(1) << (v->b - 1);
  for (unsigned j = 0; j < order; j++) {
    v->state[j] = j < n ? v->v[j] : 0;
    for (size_t i = n; i > (size_t)j + 1; i--)
      v->v[i - 1] = (v->v[i - 1] - v->v[i - 2]) & mask;
  }
  size_t offset = MIN2(n, order);
  v->n = n - offset;
  memmove(v->v, v->v + offset, v->n * 8);
  if (order)
    for (size_t i = 0; i < v->n; i++)
      v->v[i] ^= mid;
  return 0;
}
/* Native lookback predictor: 16 recent values plus exact/coarse hashed last
 * occurrences, score balances small residuals and frequent distances. */
static int lookback(Var *p, Var *d, unsigned window_log) {
  size_t n = p->n, wn = (size_t)1 << window_log;
  int e = alloc_var(d, n ? n - 1 : 0, 32);
  if (e)
    return e;
  p->state_n = 1;
  p->state = (uint64_t *)calloc(1, 8);
  if (!p->state)
    return PC_NOMEM;
  if (n)
    p->state[0] = p->v[0];
  uint32_t counts[4096];
  uint8_t goodness[4096];
  /* Chunk length is capped at 2^24, so 32-bit history positions suffice. */
  uint32_t last[8192];
  memset(last, 0, sizeof(last));
  for (size_t k = 0; k < wn; k++) {
    counts[k] = 1;
    goodness[k] = 1;
  }
  uint64_t mask = mask64(p->b), mid = UINT64_C(1) << (p->b - 1);
  unsigned max_goodness = 1;
  for (size_t i = 1; i < n; i++) {
    uint64_t x = p->v[i], bestdelta = UINT64_MAX;
    unsigned best = 1, bestscore = 0;
    unsigned recent = (unsigned)MIN2(i, 16);
    uint64_t h = (x ^ (x >> 32)) * UINT64_C(11400714819323197441);
    unsigned ha = (unsigned)(h >> 32) & 4095;
    uint64_t y = x >> 8;
    h = (y ^ (y >> 32)) * UINT64_C(11400714819323197441);
    unsigned hb = (unsigned)(h >> 32) & 4095;
    size_t a_lag = i - last[ha], b_lag = i - last[4096 + hb];
    last[ha] = (uint32_t)i;
    last[4096 + hb] = (uint32_t)i;
#define PC_SCORE_LAG(lag)                                                                          \
  do {                                                                                             \
    size_t distance = (lag);                                                                       \
    uint64_t a = (x - p->v[i - distance]) & mask, b = (UINT64_C(0) - a) & mask;                    \
    uint64_t delta = MIN2(a, b);                                                                   \
    unsigned score = p->b - bits64(delta) + goodness[distance - 1];                                \
    int better = score > bestscore || (score == bestscore && delta < bestdelta);                   \
    best = better ? (unsigned)distance : best;                                                     \
    bestscore = better ? score : bestscore;                                                        \
    bestdelta = better ? delta : bestdelta;                                                        \
  } while (0)
    for (unsigned lb = 1; lb <= recent; lb++) {
      PC_SCORE_LAG(lb);
      if (bestscore == p->b + max_goodness)
        break;
    }
    if (bestscore < p->b + max_goodness) {
      if (a_lag > recent && a_lag <= wn)
        PC_SCORE_LAG(a_lag);
      if (b_lag > recent && b_lag <= wn && b_lag != a_lag)
        PC_SCORE_LAG(b_lag);
    }
#undef PC_SCORE_LAG
    d->v[i - 1] = best;
    uint32_t count = ++counts[best - 1];
    if (!(count & (count - 1))) {
      goodness[best - 1]++;
      max_goodness = MAX2(max_goodness, goodness[best - 1]);
    }
  }
  for (size_t i = n; i > 1; i--)
    p->v[i - 1] = ((p->v[i - 1] - p->v[i - 1 - d->v[i - 2]]) & mask) ^ mid;
  p->n = n ? n - 1 : 0;
  memmove(p->v, p->v + (n ? 1 : 0), p->n * 8);
  return 0;
}
static void undo_delta(Var *v, size_t n, int delta, const Var *d) {
  uint64_t mask = mask64(v->b), mid = UINT64_C(1) << (v->b - 1);
  if (delta == 8) {
    size_t real = MIN2(n, v->state_n);
    memmove(v->v + real, v->v, v->n * 8);
    memcpy(v->v, v->state + v->state_n - real, real * 8);
    for (size_t i = real; i < n; i++)
      v->v[i] = ((v->v[i] ^ mid) + v->v[i - (size_t)d->v[i - real]]) & mask;
  } else if (delta) {
    for (size_t i = 0; i < v->n; i++)
      v->v[i] ^= mid;
    for (size_t j = v->state_n; j > 0; j--) {
      uint64_t moment = v->state[j - 1];
      for (size_t i = 0; i < n; i++) {
        uint64_t tmp = v->v[i];
        v->v[i] = moment;
        moment = (moment + tmp) & mask;
      }
    }
  }
}
/* Restore one cache-resident batch and carry finite-difference moments. */
static void undo_consecutive_batch(Var *v, size_t n) {
  uint64_t mask = mask64(v->b), mid = UINT64_C(1) << (v->b - 1);
  for (size_t i = 0; i < n; i++)
    v->v[i] ^= mid;
  for (size_t j = v->state_n; j > 0; j--) {
    uint64_t moment = v->state[j - 1];
    for (size_t i = 0; i < n; i++) {
      uint64_t tmp = v->v[i];
      v->v[i] = moment;
      moment = (moment + tmp) & mask;
    }
    v->state[j - 1] = moment;
  }
}
static void undo_consecutive_batch32(Var *v, size_t n) {
  uint32_t *values = (uint32_t *)v->v;
  uint64_t mask = mask64(v->b), mid = UINT64_C(1) << (v->b - 1);
  for (size_t i = 0; i < n; i++)
    values[i] ^= mid;
  for (size_t j = v->state_n; j > 0; j--) {
    uint64_t moment = v->state[j - 1];
    for (size_t i = 0; i < n; i++) {
      uint64_t tmp = values[i];
      values[i] = moment;
      moment = (moment + tmp) & mask;
    }
    v->state[j - 1] = moment;
  }
}
/* Delayed output is the saved prefix plus the reconstructed residuals.
   A double window avoids a modulo operation on each dependent history load. */
#define PC_LOOKBACK_BATCH(NAME, WORD)                                                              \
  static int NAME(Var *v, const uint32_t *lags, size_t start, size_t count, size_t residuals,      \
                  size_t maxlag) {                                                                 \
    WORD *history = (WORD *)v->history, *values = (WORD *)v->v;                                    \
    size_t window = v->history_window, pos = v->history_pos;                                       \
    if (pos + count > 2 * MAX2(window, 256)) {                                                     \
      memmove(history, history + pos - window, window * sizeof(WORD));                             \
      pos = window;                                                                                \
    }                                                                                              \
    const WORD mid = (WORD)((uint64_t)1 << (v->b - 1));                                            \
    for (size_t i = 0; i < residuals; i++) {                                                       \
      size_t lag = lags[i];                                                                        \
      if (!lag || lag > maxlag || lag > start + i + v->state_n)                                    \
        return PC_CORRUPT;                                                                         \
      history[pos + i] = (WORD)(((values[i] ^ mid) + history[pos + i - lag]) & mask64(v->b));                       \
    }                                                                                              \
    memcpy(values, history + pos - v->state_n, count * sizeof(WORD));                              \
    v->history_pos = pos + count;                                                                  \
    return PC_OK;                                                                                  \
  }
PC_LOOKBACK_BATCH(undo_lookback_batch32, uint32_t)
PC_LOOKBACK_BATCH(undo_lookback_batch64, uint64_t)
#undef PC_LOOKBACK_BATCH
static int split(const void *src, size_t n, int t, int mode, int k, double base, double inv, uint64_t int_base, Var *p, Var *s) {
  unsigned b = (unsigned)pc_type_size(t) * 8;
  int e = alloc_var(p, n, b);
  if (e)
    return e;
  if (mode) {
    e = alloc_var(s, n, b);
    if (e)
      return e;
  }
  uint64_t mid = UINT64_C(1) << (b - 1), mask = mask64(b);
  for (size_t i = 0; i < n; i++) {
    uint64_t raw = loadraw(src, i, b), ord = isfloat(t)    ? ordered(raw, b)
                                             : issigned(t) ? raw ^ mid
                                                           : raw;
    if (mode == 0)
      p->v[i] = ord;
    else if (mode == 1) {
      p->v[i] = ord / int_base;
      s->v[i] = ord % int_base;
    } else if (mode == 3) {
      p->v[i] = ord >> k;
      s->v[i] = (raw & mid) ? mask64((unsigned)k) - (ord & mask64((unsigned)k))
                            : ord & mask64((unsigned)k);
    } else if (mode == 2) {
      double num = asfloat(raw, b), mult = narrow(round(narrow(num * inv, b)), b),
             un = narrow(mult * base, b);
      p->v[i] = intfloat_encode(mult, b);
      s->v[i] = ((ord - ordered(asbits(un, b), b)) & mask) ^ mid;
    }
  }
  return 0;
}
static unsigned hist_log(int level, size_t n) {
  unsigned ln = bits64(n) - 1, fast = ln > 4 ? ln - 4 : 0;
  return (unsigned)level <= fast ? (unsigned)level : fast + ((unsigned)level - fast) / 2;
}
typedef struct { int mode, k, delta; double base; } Choice;
/* Source lookback (delta/lookback.rs): recent distances, repeated winners,
 * and exact/coarse neighboring hash buckets, in proposal order. */
static int source_lookback(Var *p, Var *d, unsigned window_log) {
  size_t n = p->n, window = (size_t)1 << window_log, hash_n = 2 * window;
  int rc = alloc_var(d, n - 1, 32);
  if (rc) return rc;
  p->state = malloc(sizeof(*p->state));
  uint32_t *arena = calloc(2 * hash_n + window, sizeof(*arena));
  if (!p->state || !arena) {
    free(arena);
    return PC_NOMEM;
  }
  p->state_n = 1;
  p->state[0] = p->v[0];
  uint32_t *counts = arena + 2 * hash_n;
  size_t proposals[16], previous = 1, repeat = 0;
  for (size_t j = 0; j < 16; ++j) proposals[j] = 1;
  for (size_t j = 0; j < window; ++j) counts[j] = 1;
  uint64_t mask = mask64(p->b), center = UINT64_C(1) << (p->b - 1);
  for (size_t i = 1; i < n; ++i) {
    size_t brute = MIN2(i, 16);
    proposals[brute - 1] = brute;
    for (size_t group = 0; group < 2; ++group) {
      uint64_t bucket = p->v[i] >> (group * 8);
      uint32_t *history = arena + group * hash_n;
      for (size_t j = 0; j < 3; ++j) {
        uint64_t x = bucket + j - 1;
        x = (x ^ (x >> 32)) * UINT64_C(11400714819323197441);
        size_t slot = (x ^ (x >> 32)) & (hash_n - 1);
        size_t index = 10 + group * 3 + j, lag = i - history[slot];
        proposals[index] = lag <= window ? lag : MIN2(index, i);
      }
      uint64_t x = (bucket ^ (bucket >> 32)) * UINT64_C(11400714819323197441);
      history[(x ^ (x >> 32)) & (hash_n - 1)] = (uint32_t)i;
    }
    unsigned highest = 0;
    size_t best = 1;
    for (size_t k = 0; k < 16; ++k) {
      size_t lag = proposals[k];
      uint64_t diff = (p->v[i] - p->v[i-lag]) & mask;
      uint64_t negative = -diff & mask;
      unsigned score = p->b - bits64(MIN2(diff, negative)) + bits64(counts[lag-1]);
      if (score > highest) {
        highest = score;
        best = lag;
      }
    }
    if (best != previous) ++repeat;
    proposals[6 + repeat % 4] = previous = best;
    d->v[i-1] = best;
    ++counts[best-1];
  }
  for (size_t i = n-1; i > 0; --i)
    p->v[i] = ((p->v[i] - p->v[i-d->v[i-1]]) & mask) ^ center;
  memmove(p->v, p->v + 1, (n-1) * sizeof(*p->v));
  p->n = n-1;
  free(arena);
  return PC_OK;
}

static unsigned source_lookback_window(size_t n) {
  return MIN2(15, MAX2(4, ceil_log(n)));
}

/* Source's candidate size estimate: Classic mode, maximum delta metadata,
 * exact entropy/page metadata, and the expected ANS payload size. */
static void source_sample_size(const Var *v, size_t *meta, size_t *page, size_t *body) {
  *meta += 19 + v->nb * (v->log + v->b + bits64(v->b));
  *page += 4 * v->log + v->state_n * v->b;
  double avg = 0.0, total_weight = (double)(1u << v->log);
  for (unsigned i = 0; i < v->nb; ++i) {
    const Bin *bin = &v->bins[i];
    avg += (v->log - log2((double)bin->weight) + bin->ob) * bin->weight / total_weight;
  }
  *body += (size_t)ceil(v->n * avg);
}

static int source_delta_cost(const Var *sample, int delta, unsigned hl,
                             TrainWorkspace *ws, float *cost) {
  Var p = PC_ZERO, d = PC_ZERO;
  int rc = alloc_var(&p, sample->n, sample->b);
  if (!rc) {
    memcpy(p.v, sample->v, p.n * sizeof(*p.v));
    rc = delta == 8 ? source_lookback(&p, &d, source_lookback_window(p.n)) : consecutive(&p, (unsigned)delta);
  }
  if (!rc) rc = train(&p, hl, ws);
  if (!rc && delta == 8) rc = train(&d, hl, ws);
  if (!rc) {
    /* Mode tag (4), delta tag (4), maximum Conv1 metadata (5+5+64+32*32). */
    size_t meta = 4 + 4 + 5 + 5 + 64 + 32*32, page = 0, body = 0;
    source_sample_size(&p, &meta, &page, &body);
    if (delta == 8) source_sample_size(&d, &meta, &page, &body);
    *cost = (float)((meta+7)/8 + (page+7)/8 + (body+7)/8);
  }
  var_free(&p);
  var_free(&d);
  return rc;
}

/* Source sampling.rs and wrapped/chunk_compressor.rs select deltas on
 * contiguous groups spread across the block, stopping at the first order
 * that does not improve on the best candidate. */
static int source_choose_delta(const Var *primary, unsigned hl, TrainWorkspace *ws, int *best) {
  *best = 0;
  size_t n = primary->n;
  if (n < 10) return PC_OK;
  size_t target = 10 + (n-10)/40, group = MIN2(n, 200), groups = (target+199)/200;
  size_t have = group * groups, stride = group + (n-have)/(MAX2(groups, 2)-1);
  Var sample = PC_ZERO;
  int rc = alloc_var(&sample, have, primary->b);
  if (rc) return rc;
  for (size_t i = 0; i < groups; ++i)
    memcpy(sample.v + i * group, primary->v + i * stride, group * sizeof(*sample.v));
  float best_cost, cost;
  rc = source_delta_cost(&sample, 0, hl, ws, &best_cost);
  float penalty = 0.25f * (float)have;
  if (!rc && best_cost > penalty) {
    rc = source_delta_cost(&sample, 8, hl, ws, &cost);
    if (!rc && cost + penalty < best_cost) {
      *best = 8;
      best_cost = cost + penalty;
    }
  }
  for (int order = 1; !rc && order <= 7; ++order) {
    rc = source_delta_cost(&sample, order, hl, ws, &cost);
    if (rc || cost >= best_cost) break;
    *best = order;
    best_cost = cost;
  }
  var_free(&sample);
  return rc;
}

/* Source wrapped guarantee: maximum chunk metadata, page metadata, and
 * the maximum ANS renormalization cost for each observed bin population. */
#define SOURCE_MAX_DELTA_META_BITS (4 + 5 + 5 + 64 + 32*32)
static void source_worst_var(const Var *v, size_t state_n,
                             size_t *meta, size_t *page, size_t *body) {
  *meta += 19 + v->nb * (v->log + v->b + bits64(v->b));
  *page += 4 * v->log + state_n * v->b;
  for (unsigned i = 0; i < v->nb; ++i) {
    const Bin *bin = &v->bins[i];
    *body += (size_t)bin->count * (bin->ob + v->log + 1 - bits64(bin->weight));
  }
}

static int source_exceeds_guarantee(size_t n, unsigned b, size_t pages,
                                     size_t meta, size_t page, size_t body) {
  size_t baseline_meta = 4 + SOURCE_MAX_DELTA_META_BITS + 19 + b + bits64(b);
  size_t baseline = (baseline_meta + 7)/8 + (n*b + 7)/8;
  return (meta + 7)/8 + pages * ((page + 7)/8) + (body + 7)/8 > baseline;
}

static int source_baseline(Var *v) {
  v->bins = malloc(sizeof(*v->bins));
  if (!v->bins) return PC_NOMEM;
  v->bins[0] = (Bin){.lo=0, .hi=mask64(v->b), .count=(uint32_t)v->n, .weight=1, .ob=v->b};
  v->nb = 1;
  v->log = 0;
  return PC_OK;
}

/* Source sampling.rs: seed-zero Xoroshiro128++ and Floyd sampling. */
static uint64_t source_rotate(uint64_t x, unsigned k) {
  return (x << k) | (x >> (64-k));
}
static int source_mode_sample(const void *src, size_t n, unsigned b, uint64_t **out, size_t *count) {
  *out = NULL;
  *count = 0;
  if (n < 10) return PC_OK;
  size_t sn = 10 + (n-10)/40;
  uint64_t *sample = malloc(sn*sizeof(*sample));
  uint8_t *visited = calloc((n+7)/8, 1);
  if (!sample || !visited) {
    free(sample); free(visited);
    return PC_NOMEM;
  }
  /* The first two SplitMix64 outputs for seed zero. */
  uint64_t a=UINT64_C(0xe220a8397b1dcdaf), z=UINT64_C(0x6e789e6aa1b965f4);
  for (size_t j=n-sn, i=0; j<n; ++j, ++i) {
    uint64_t r=source_rotate(a+z,17)+a;
    z ^= a;
    a = source_rotate(a,49)^z^(z<<21);
    z = source_rotate(z,28);
    size_t k = r % (j+1);
    if (visited[k/8] & (1u<<(k%8))) k=j;
    visited[k/8] |= 1u<<(k%8);
    sample[i] = loadraw(src,k,b);
  }
  free(visited);
  *out=sample;
  *count=sn;
  return PC_OK;
}

static uint64_t source_gcd(uint64_t x, uint64_t y) {
  while (y) { uint64_t rem=x%y; x=y; y=rem; }
  return x;
}
static double source_category_entropy(double p) {
  return p==0 || p==1 ? 0 : -p*log2(p);
}
static double source_worst_entropy(double p, double others) {
  return source_category_entropy(p) + others*source_category_entropy((1-p)/others);
}
static double source_congruence_error(double p, double inverse_square, double probability) {
  double q=1-p;
  return p*p*p+q*q*q*inverse_square-probability;
}
/* Source int_mult.rs: triple-congruence confidence and conservative savings. */
static double source_gcd_score(double gcd, double hits, double triples) {
  const double zeta=1.6449340668482264;
  double chance=1/(zeta*gcd*gcd);
  double stdev=sqrt(chance*(1-chance)/triples);
  if ((hits/triples-chance)/stdev<3) return 0;
  double lower=hits-sqrt(hits);
  if (lower<=0) return 0;
  double probability=fmin(1,zeta*lower/triples), others=gcd-1;
  double lo=1/gcd, hi=cbrt(probability)+DBL_EPSILON, inverse_square=1/(others*others);
  double flo=source_congruence_error(lo,inverse_square,probability);
  double fhi=source_congruence_error(hi,inverse_square,probability);
  if (flo>0 || fhi<0) return 0;
  while (hi-lo>1e-4 && fhi-flo>0) {
    double weight=.001+.998*fhi/(fhi-flo), mid=weight*lo+(1-weight)*hi;
    double fm=source_congruence_error(mid,inverse_square,probability);
    if (fm<0) { lo=mid; flo=fm; } else { hi=mid; fhi=fm; }
  }
  double score=log2(gcd)-source_worst_entropy((lo+hi)/2,others);
  return score>=.5 ? score : 0;
}
static int source_candidate_int_base(const uint64_t *sample, size_t n, uint64_t *base, double *savings) {
  size_t triples=n/3, used=0;
  *base=1;
  *savings=0;
  if (!triples) return PC_OK;
  uint64_t *gcds=malloc(triples*sizeof(*gcds));
  if (!gcds) return PC_NOMEM;
  for (size_t i=0; i<triples; ++i) {
    uint64_t a=sample[3*i], b=sample[3*i+1], c=sample[3*i+2];
    uint64_t lo=MIN2(a,MIN2(b,c)), hi=MAX2(a,MAX2(b,c));
    uint64_t mid=a+b+c-lo-hi;
    uint64_t gcd=source_gcd(mid-lo,hi-lo);
    if (gcd>1) gcds[used++]=gcd;
  }
  qsort(gcds,used,sizeof(*gcds),cmpu64);
  for (size_t i=0,j; i<used; i=j) {
    for (j=i+1; j<used && gcds[i]==gcds[j]; ++j) {}
    double score=source_gcd_score((double)gcds[i],(double)(j-i),(double)triples);
    if (score>*savings) { *savings=score; *base=gcds[i]; }
  }
  free(gcds);
  return PC_OK;
}
static int source_choose_int_mode(const void *src, size_t n, int t, uint64_t *base) {
  unsigned b=(unsigned)pc_type_size(t)*8;
  uint64_t *sample;
  size_t sn;
  int rc=source_mode_sample(src,n,b,&sample,&sn);
  *base=0;
  if (rc || !sn) return rc;
  if (issigned(t)) for (size_t i=0; i<sn; ++i) sample[i] ^= UINT64_C(1)<<(b-1);
  uint64_t candidate;
  double savings;
  rc=source_candidate_int_base(sample,sn,&candidate,&savings);
  if (!rc && savings>.5) {
    for (size_t i=0; i<sn; ++i) sample[i] /= candidate;
    qsort(sample,sn,sizeof(*sample),cmpu64);
    size_t infrequent=0, cutoff=MAX2(1,sn/256);
    for (size_t i=0,j; i<sn; i=j) {
      for (j=i+1; j<sn && sample[i]==sample[j]; ++j) {}
      if (j-i<=cutoff) infrequent+=j-i;
    }
    if (savings*infrequent/sn>.5) *base=candidate;
  }
  free(sample);
  return rc;
}

static int source_float_exponent(uint64_t raw, unsigned b) {
  unsigned precision=fraction_bits(b);
  unsigned bias=(1u<<(b-precision-2))-1;
  return (int)((raw & mask64(b-1)) >> precision)-(int)bias;
}
static double source_float_exp2(int exponent, unsigned b) {
  unsigned precision=fraction_bits(b);
  unsigned bias=(1u<<(b-precision-2))-1;
  return asfloat(((uint64_t)(bias+exponent)<<precision)&mask64(b),b);
}
static unsigned source_float_tz(uint64_t raw, unsigned b) {
  return raw ? (unsigned)__builtin_ctzll(raw) : b;
}
static double source_float_pair_gcd(double a, double z, unsigned b) {
  int precision=fraction_bits(b);
  double tolerance=source_float_exp2(-(precision-6),b);
  double remainder_ratio=source_float_exp2(-16,b);
  double eps=source_float_exp2(-precision,b);
  if (z==a || z<=narrow(a*tolerance,b)) return 0;
  double original=a, ae=0, ze=0;
  for (;;) {
    double ratio=round(narrow(a/z,b));
    double error=narrow(ae+narrow(narrow(ratio*ze,b)+narrow(a*eps,b),b),b);
    double rem=fabs(narrow(a-narrow(ratio*z,b),b));
    if (rem<=narrow(a*remainder_ratio,b) || rem<=error) return z;
    if (!isfinite(rem) || rem<=narrow(original*tolerance,b) || rem<=narrow(error*64,b)) return 0;
    a=z; z=rem; ae=ze; ze=error;
  }
}
static int source_cmp_double(const void *a, const void *b) {
  double x=*(const double *)a,y=*(const double *)b;
  return (x>y)-(x<y);
}
static double source_float_euclidean_base(const uint64_t *sample, size_t n, unsigned b,
                                           double *gcds, double *inverse) {
  size_t count=0, required=1+(size_t)ceil(n*.001);
  for (size_t i=1; i<n; i+=2) {
    double a=asfloat(sample[i-1],b), z=asfloat(sample[i],b);
    double gcd=source_float_pair_gcd(fmax(a,z),fmin(a,z),b);
    if (gcd>0 && isfinite(gcd)) gcds[count++]=gcd;
  }
  if (count<required) return 0;
  qsort(gcds,count,sizeof(*gcds),source_cmp_double);
  double base=0;
  const double percentiles[]={.1,.3,.5};
  for (size_t i=0; i<3 && !base; ++i) {
    double guess=gcds[(size_t)(percentiles[i]*count)];
    size_t similar=0;
    for (size_t j=0; j<count; ++j)
      similar+=fabs(narrow(gcds[j]-guess,b))<narrow(narrow(.01,b)*guess,b);
    if (similar>=required) base=guess;
  }
  if (!base) return 0;
  double inv=narrow(1/base,b), tweak=0, weights=0;
  int precision=fraction_bits(b);
  for (size_t i=0; i<n; ++i) {
    double x=asfloat(sample[i],b), mult=round(narrow(x*inv,b));
    int exponent=source_float_exponent(asbits(mult,b),b);
    if (mult && exponent>=0 && exponent<precision) {
      double overshoot=narrow(narrow(mult*base,b)-x,b), weight=precision-exponent;
      tweak=narrow(tweak+narrow(weight*narrow(overshoot/mult,b),b),b);
      weights=narrow(weights+weight,b);
    }
  }
  if (!weights) return 0;
  base=narrow(base-narrow(tweak/weights,b),b);
  inv=narrow(1/base,b);
  double rounded=round(inv), decimal=narrow(pow(10,round(log10(inv))),b);
  if (fabs(narrow(inv-rounded,b))<narrow(.02,b)) {
    inv=rounded; base=narrow(1/inv,b);
  } else if (narrow(fabs(narrow(inv-decimal,b))/inv,b)<narrow(.01,b)) {
    inv=decimal; base=narrow(1/inv,b);
  }
  *inverse=inv;
  return base;
}
static int source_float_binary_base(const uint64_t *sample, size_t n, unsigned b,
                                     uint64_t *ints, double *base) {
  int precision=fraction_bits(b), k=INT_MAX;
  size_t count=0, required=MAX2(10,(n+1)/2);
  *base=0;
  for (size_t i=0; i<n; ++i) {
    unsigned tz=source_float_tz(sample[i],b);
    if (tz>=5) {
      int divisor=source_float_exponent(sample[i],b)-precision+(int)MIN2(tz,precision);
      k=MIN2(k,divisor);
      ++count;
    }
  }
  if (count<required) return PC_OK;
  count=0;
  for (size_t i=0; i<n; ++i) {
    int exp=source_float_exponent(sample[i],b);
    int divisor=exp-precision+(int)MIN2(source_float_tz(sample[i],b),precision);
    if (divisor>=k && exp<k+(int)b) {
      uint64_t significand=((sample[i]<<(b-precision-1))&mask64(b))|(UINT64_C(1)<<(b-1));
      ints[count++]=significand>>(b-1-(exp-k));
    }
  }
  if (count>=required) {
    uint64_t int_base;
    double savings;
    int rc=source_candidate_int_base(ints,count,&int_base,&savings);
    if (rc) return rc;
    *base=narrow(narrow((double)int_base,b)*source_float_exp2(k,b),b);
  }
  return PC_OK;
}
typedef struct { uint64_t primary; double savings; } SourceFloatBid;
static int source_compare_float_bids(const void *a,const void *b) {
  const SourceFloatBid *x=a,*y=b;
  return cmpu64(&x->primary,&y->primary);
}
static double source_float_bid_savings(SourceFloatBid *entries,size_t n) {
  qsort(entries,n,sizeof(*entries),source_compare_float_bids);
  size_t cutoff=MAX2(1,n/256);
  double sum=0;
  for (size_t i=0,j; i<n; i=j) {
    double saved=entries[i].savings;
    for (j=i+1; j<n && entries[i].primary==entries[j].primary; ++j) saved+=entries[j].savings;
    if (j-i<=cutoff) sum+=saved;
  }
  return sum/n;
}
static double source_float_mult_bid(const uint64_t *sample,size_t n,unsigned b,
                                    double base,double inv,SourceFloatBid *entries) {
  if (!(base>0) || !isfinite(base) || !isfinite(inv)) return 0;
  int precision=fraction_bits(b);
  for (size_t i=0; i<n; ++i) {
    double mult=round(narrow(asfloat(sample[i],b)*inv,b));
    uint64_t approx=ordered(asbits(narrow(mult*base,b),b),b), actual=ordered(sample[i],b);
    uint64_t adj=MAX2(approx,actual)-MIN2(approx,actual);
    int exp=source_float_exponent(asbits(mult,b),b), inter=exp>=0?MAX2(0,precision-exp):0;
    entries[i]=(SourceFloatBid){intfloat_encode(mult,b),inter-1-2*(int)bits64(adj)};
  }
  double gain=source_float_bid_savings(entries,n);
  return gain>=.5?gain:0;
}
static double source_float_quant_bid(const uint64_t *sample,size_t n,unsigned b,
                                     SourceFloatBid *entries,int *k) {
  unsigned precision=fraction_bits(b), hist[53]={0};
  for (size_t i=0;i<n;++i) ++hist[MIN2(precision,source_float_tz(sample[i],b))];
  for (unsigned j=precision;j>0;--j)hist[j-1]+=hist[j];
  double saved=0;
  *k=0;
  for (unsigned j=1;j<=precision;++j) {
    if (!hist[j]) continue;
    double gain=j-source_worst_entropy((double)hist[j]/n,(double)((UINT64_C(1)<<j)-1));
    if (gain<=saved) break;
    saved=gain; *k=j;
  }
  for (size_t i=0;i<n;++i) entries[i]=(SourceFloatBid){sample[i]>>*k,saved};
  double gain=source_float_bid_savings(entries,n);
  return gain>1.5?gain:0;
}
static int source_choose_float_mode(const void *src,size_t n,int t,Choice *choice,double *inverse) {
  unsigned b=(unsigned)pc_type_size(t)*8;
  uint64_t *sample;
  size_t drawn;
  int rc=source_mode_sample(src,n,b,&sample,&drawn);
  if (rc || !drawn) return rc;
  uint64_t normal_min=UINT64_C(1)<<fraction_bits(b);
  uint64_t max_sample= b==16 ? 30719 : b==32 ? UINT64_C(0x7effffff) : UINT64_C(0x7fdfffffffffffff);
  size_t sn=0;
  for (size_t i=0;i<drawn;++i) {
    uint64_t magnitude=sample[i]&mask64(b-1);
    if (magnitude>=normal_min && magnitude<=max_sample) sample[sn++]=magnitude;
  }
  if (sn<10) { free(sample); return PC_OK; }
  uint64_t *ints=malloc(sn*sizeof(*ints));
  double *gcds=malloc(sn/2*sizeof(*gcds));
  SourceFloatBid *bids=malloc(sn*sizeof(*bids));
  if (!ints || !gcds || !bids) rc=PC_NOMEM;
  double base=0, inv=0;
  if (!rc) rc=source_float_binary_base(sample,sn,b,ints,&base);
  if (!rc) {
    if (base) inv=narrow(1/base,b);
    double gain=source_float_mult_bid(sample,sn,b,base,inv,bids), pair_inv=0;
    double pair_base=source_float_euclidean_base(sample,sn,b,gcds,&pair_inv);
    double pair_gain=source_float_mult_bid(sample,sn,b,pair_base,pair_inv,bids);
    if (pair_gain && pair_gain>=gain) { base=pair_base; inv=pair_inv; gain=pair_gain; }
    int k;
    double quant=source_float_quant_bid(sample,sn,b,bids,&k);
    if (quant && quant>=gain) { choice->mode=3; choice->k=k; }
    else if (gain) { choice->mode=2; choice->base=base; *inverse=inv; }
  }
  free(bids); free(gcds); free(ints); free(sample);
  return rc;
}

static int write_chunk(Writer *w, const void *src, size_t n, int t, const pc_config *c,
                       TrainWorkspace *ws, uint64_t int_base) {
  unsigned width=(unsigned)pc_type_size(t)*8;
  Choice ch={.delta=c->delta<0?0:c->delta,.base=1};
  double inverse=1;
  int e=PC_OK;
  if (c->mode<0) {
    if (isfloat(t)) e=source_choose_float_mode(src,n,t,&ch,&inverse);
    else {
      e=source_choose_int_mode(src,n,t,&int_base);
      ch.mode=int_base?1:0;
    }
    if (e) return e;
  } else {
    ch.mode=c->mode;
    ch.k=c->quant_k;
    ch.base=narrow(c->base,width);
    if (ch.mode==2) inverse=narrow(1/ch.base,width);
  }
  Var p=PC_ZERO,s=PC_ZERO,d=PC_ZERO;
  e=split(src,n,t,ch.mode,ch.k,ch.base,inverse,int_base,&p,&s);
  unsigned hl = hist_log(c->level, n);
  if (!e && c->delta < 0)
    e = source_choose_delta(&p, hl, ws, &ch.delta);
  unsigned window_log = c->delta < 0 ? source_lookback_window(n) : 8;
  if (!e)
    e = ch.delta != 8 ? consecutive(&p, (unsigned)ch.delta) :
        c->delta < 0 ? source_lookback(&p, &d, window_log) : lookback(&p, &d, window_log);
  if (!e)
    e = train(&p, hl, ws);
  if (!e && ch.mode)
    e = train(&s, MIN2(hl, 6), ws);
  if (!e && ch.delta == 8)
    e = train(&d, hl, ws);
  if (!e && (ch.mode || ch.delta)) {
    size_t meta = 4 + SOURCE_MAX_DELTA_META_BITS + (ch.mode == 3 ? 8 : ch.mode ? p.b : 0);
    size_t page = 0, body = 7;
    source_worst_var(&p, p.state_n, &meta, &page, &body);
    if (ch.mode) source_worst_var(&s, s.state_n, &meta, &page, &body);
    if (ch.delta == 8) source_worst_var(&d, d.state_n, &meta, &page, &body);
    if (source_exceeds_guarantee(n, p.b, 1, meta, page, body)) {
      var_free(&p);
      var_free(&s);
      var_free(&d);
      ch = (Choice){.base=1};
      e = split(src, n, t, 0, 0, 1, 1, 0, &p, &s);
      if (!e) e = source_baseline(&p);
    }
  }
  if (!e)
    e = dissect(&p);
  if (!e && ch.mode)
    e = dissect(&s);
  if (!e && ch.delta == 8)
    e = dissect(&d);
  if (e)
    goto end;
  put(w, (unsigned)t, 8);
  put(w, n - 1, 24);
  put(w, (unsigned)ch.mode, 4);
  if (ch.mode == 1)
    put(w, int_base, p.b);
  if (ch.mode == 2)
    put(w, ordered(asbits(ch.base, p.b), p.b), p.b);
  if (ch.mode == 3)
    put(w, (unsigned)ch.k, 8);
  put(w, ch.delta == 8 ? 2 : ch.delta ? 1 : 0, 4);
  if (ch.delta == 8) {
    put(w, window_log - 1, 5);
    put(w, 0, 4);
    put(w, 0, 1);
  } else if (ch.delta) {
    put(w, (unsigned)ch.delta, 3);
    put(w, 0, 1);
  }
  if (ch.delta == 8)
    write_varmeta(w, &d);
  write_varmeta(w, &p);
  if (ch.mode)
    write_varmeta(w, &s);
  walign(w);
  {
    Var *vars[3] = {&d, &p, &s};
    for (int j = 0; j < 3; j++) {
      if ((j == 0 && ch.delta != 8) || (j == 2 && !ch.mode))
        continue;
      Var *v = vars[j];
      for (size_t k = 0; k < v->state_n; k++)
        put(w, v->state[k], v->b);
      for (unsigned k = 0; k < 4; k++)
        put(w, v->final[k] - (1u << v->log), v->log);
    }
  }
  walign(w);
  for (size_t start = 0; start < n; start += 256) {
    if (ch.delta == 8)
      write_batch(w, &d, start);
    write_batch(w, &p, start);
    if (ch.mode)
      write_batch(w, &s, start);
  }
  walign(w);
  e = w->err;
end:
  var_free(&p);
  var_free(&s);
  var_free(&d);
  return e;
}
pc_config pc_default_config(void) {
  pc_config c = {8, -1, -1, 0, 1.0, (size_t)1 << 18};
  return c;
}
static int pc_compress_inner(const void *src, size_t n, int t, const pc_config *conf, uint64_t int_base, uint8_t **dst,
                size_t *sz) {
  if (!dst || !sz || (!src && n) || !pc_type_size(t))
    return PC_INVALID;
  *dst = NULL;
  *sz = 0;
  if (n > SIZE_MAX / pc_type_size(t))
    return PC_INVALID;
  pc_config def = pc_default_config();
  const pc_config *c = conf ? conf : &def;
  double wire_base = t == PC_F16 ? narrow(c->base, 16) : c->base;
  if (c->level < 0 || c->level > 12 || c->delta < -1 || c->delta > 8 || c->chunk_n == 0 ||
      c->chunk_n > MAX_ENTRIES || (c->mode != -1 && c->mode != 0 && c->mode != 2 && c->mode != 3 && !(c->mode == 1 && int_base)) ||
      ((c->mode == 2 || c->mode == 3) && !isfloat(t)) ||
      (c->mode == 1 && (isfloat(t) || int_base > mask64((unsigned)pc_type_size(t)*8))) ||
      (c->mode == 3 && (c->quant_k <= 0 || c->quant_k > fraction_bits((unsigned)pc_type_size(t) * 8))) ||
      (c->mode == 2 && (!isfinite(wire_base) || wire_base == 0 ||
                        !isfinite(narrow(1 / wire_base, (unsigned)pc_type_size(t) * 8)))))
    return PC_INVALID;
  Writer w = PC_ZERO;
  put(&w, 0x216f6370, 32);
  put(&w, 3, 8);
  put(&w, 0, 8);
  unsigned power = MAX2(bits64(n), 1);
  put(&w, power - 1, 6);
  put(&w, n, power);
  walign(&w);
  put(&w, 4, 8);
  put(&w, 1, 8);
  size_t chunks = n / c->chunk_n + (n % c->chunk_n != 0), start = 0;
  int e = 0;
  TrainWorkspace ws = PC_ZERO;
  if (chunks) {
    size_t maxn = n / chunks + (n % chunks != 0);
    e = workspace_init(&ws, maxn, hist_log(c->level, maxn));
  }
  for (size_t i = 0; i < chunks && !e; i++) {
    size_t cn = n / chunks + (i < n % chunks);
    e = write_chunk(&w, (const uint8_t *)src + start * pc_type_size(t), cn, t, c, &ws, int_base);
    start += cn;
  }
  put(&w, 0, 8);
  free(ws.allocation);
  if (!e)
    e = w.err;
  if (e) {
    free(w.p);
    return e;
  }
  *dst = w.p;
  *sz = w.bit / 8;
  return 0;
}
/* Existing entry retains the exact NativeAuto strategy and ABI. */
int pc_compress_native(const void *src, size_t n, int t, const pc_config *conf,
                uint8_t **dst, size_t *sz) {
  return pc_compress_inner(src,n,t,conf,0,dst,sz);
}
/* Source policy is the default full-capability build. NativeAuto remains an
 * explicit execution policy, never silently advertised as SourceAuto. */
#ifdef PC_SOURCE_BACKEND
static int source_compress(const void*src,size_t n,int t,const pc_config*conf,uint64_t int_base,uint8_t**dst,size_t*sz){
 if(dst)*dst=NULL;if(sz)*sz=0;if(!dst||!sz)return PC_INVALID;
 pc_config def=pc_default_config();const pc_config*c=conf?conf:&def;
 if(c->delta < -1 || c->delta>8)return PC_INVALID;
 pcs_config cfg=pcs_default_config();cfg.level=c->level;cfg.mode=int_base?1:c->mode;
 cfg.delta=c->delta==-1?-1:c->delta==0?0:c->delta==8?2:1;cfg.order=c->delta>0&&c->delta<8?c->delta:0;
 cfg.quant_k=c->quant_k;cfg.float_base=c->base;cfg.int_base=int_base;cfg.max_page_n=c->chunk_n;cfg.enable_8_bit=1;
 pcs_buffer out={NULL,0};int rc=pcs_compress(src,n,t,&cfg,&out);if(rc)return rc;
 void*p=malloc(out.size?out.size:1);if(!p){pcs_buffer_free(out.data,out.size);return PC_NOMEM;}
 if(out.size)memcpy(p,out.data,out.size);*dst=p;*sz=out.size;pcs_buffer_free(out.data,out.size);return 0;
}
#endif
int pc_source_backend_available(void){
#ifdef PC_SOURCE_BACKEND
 return 1;
#else
 return 0;
#endif
}
int pc_compress(const void*src,size_t n,int t,const pc_config*c,uint8_t**dst,size_t*sz){
#ifdef PC_SOURCE_BACKEND
 return source_compress(src,n,t,c,0,dst,sz);
#else
 return pc_compress_native(src,n,t,c,dst,sz);
#endif
}
int pc_compress_intmult(const void *src, size_t n, int t, uint64_t base,
                       int level, int delta, size_t chunk_n, uint8_t **dst, size_t *sz) {
  if (dst) *dst=NULL;
  if (sz) *sz=0;
  if (!base) return PC_INVALID;
  pc_config c={level,1,delta,0,1.,chunk_n};
  #ifdef PC_SOURCE_BACKEND
  return source_compress(src,n,t,&c,base,dst,sz);
#else
  return pc_compress_inner(src,n,t,&c,base,dst,sz);
#endif
}
#if defined(__AVX2__)
/* Full IEEE range: select numeric integer conversion below gpi and bit-space
   conversion above it. Sign operations are integer masks, retaining -0. */
static size_t restore_mult32_simd(const uint32_t *p, const uint32_t *s, size_t n, uint64_t baseraw,
                                  void *dst) {
  const __m256i mid = _mm256_set1_epi32(INT32_MIN);
  const __m256i abs_mask = _mm256_set1_epi32(INT32_MAX);
  const __m256i all = _mm256_set1_epi32(-1);
  const __m256 base = _mm256_set1_ps((float)asfloat(baseraw, 32));
  size_t i = 0;
  for (; i + 8 <= n; i += 8) {
    __m256i x = _mm256_loadu_si256((const __m256i *)(p + i));
    __m256i neg = _mm256_xor_si256(_mm256_srai_epi32(x, 31), all);
    __m256i mag = _mm256_and_si256(_mm256_xor_si256(x, neg), abs_mask);
    __m256i small = _mm256_cmpgt_epi32(_mm256_set1_epi32(1 << 24), mag);
    __m256i converted = _mm256_castps_si256(_mm256_cvtepi32_ps(mag));
    __m256i fallback = _mm256_add_epi32(mag, _mm256_set1_epi32(0x4a800000));
    __m256i bits =
        _mm256_or_si256(_mm256_blendv_epi8(fallback, converted, small), _mm256_and_si256(neg, mid));
    __m256i u = _mm256_castps_si256(_mm256_mul_ps(_mm256_castsi256_ps(bits), base));
    __m256i ord = _mm256_xor_si256(u, _mm256_or_si256(_mm256_srai_epi32(u, 31), mid));
    ord =
        _mm256_xor_si256(_mm256_add_epi32(ord, _mm256_loadu_si256((const __m256i *)(s + i))), mid);
    __m256i raw = _mm256_xor_si256(
        ord, _mm256_or_si256(_mm256_xor_si256(_mm256_srai_epi32(ord, 31), all), mid));
    _mm256_storeu_si256((__m256i *)((uint8_t *)dst + i * 4), raw);
  }
  return i;
}
static size_t restore_mult64_simd(const uint64_t *p, const uint64_t *s, size_t n, uint64_t baseraw,
                                  void *dst) {
  const __m256i mid = _mm256_set1_epi64x(INT64_MIN);
  const __m256i abs_mask = _mm256_set1_epi64x(INT64_MAX);
  const __m256i minus_one = _mm256_set1_epi64x(-1);
  const __m256i zero = _mm256_setzero_si256();
  const __m256i low52 = _mm256_set1_epi64x((UINT64_C(1) << 52) - 1);
  const __m256i magic = _mm256_set1_epi64x(UINT64_C(0x4330000000000000));
  const __m256d two52 = _mm256_set1_pd(4503599627370496.0);
  const __m256d base = _mm256_set1_pd(asfloat(baseraw, 64));
  size_t i = 0;
  for (; i + 4 <= n; i += 4) {
    __m256i x = _mm256_loadu_si256((const __m256i *)(p + i));
    __m256i neg = _mm256_cmpgt_epi64(x, minus_one);
    __m256i mag = _mm256_and_si256(_mm256_xor_si256(x, neg), abs_mask);
    __m256i small = _mm256_cmpgt_epi64(_mm256_set1_epi64x(UINT64_C(1) << 53), mag);
    __m256d converted = _mm256_sub_pd(
        _mm256_castsi256_pd(_mm256_or_si256(_mm256_and_si256(mag, low52), magic)), two52);
    converted =
        _mm256_add_pd(converted, _mm256_blendv_pd(_mm256_setzero_pd(), two52,
                                                  _mm256_castsi256_pd(_mm256_slli_epi64(mag, 11))));
    __m256i fallback = _mm256_add_epi64(mag, _mm256_set1_epi64x(UINT64_C(0x4320000000000000)));
    __m256i bits =
        _mm256_or_si256(_mm256_blendv_epi8(fallback, _mm256_castpd_si256(converted), small),
                        _mm256_and_si256(neg, mid));
    __m256i u = _mm256_castpd_si256(_mm256_mul_pd(_mm256_castsi256_pd(bits), base));
    __m256i ord = _mm256_xor_si256(u, _mm256_or_si256(_mm256_cmpgt_epi64(zero, u), mid));
    ord =
        _mm256_xor_si256(_mm256_add_epi64(ord, _mm256_loadu_si256((const __m256i *)(s + i))), mid);
    __m256i raw = _mm256_xor_si256(ord, _mm256_or_si256(_mm256_cmpgt_epi64(ord, minus_one), mid));
    _mm256_storeu_si256((__m256i *)((uint8_t *)dst + i * 8), raw);
  }
  return i;
}
#endif
static size_t restore_mult_simd(const void *p, const void *s, size_t n, unsigned b,
                                unsigned word_bytes, uint64_t base, void *dst) {
#if defined(__AVX2__)
  if (b == 32 && word_bytes == 4)
    return restore_mult32_simd((const uint32_t *)p, (const uint32_t *)s, n, base, dst);
  if (b == 64)
    return restore_mult64_simd((const uint64_t *)p, (const uint64_t *)s, n, base, dst);
#else
  (void)p;
  (void)s;
  (void)n;
  (void)b;
  (void)word_bytes;
  (void)base;
  (void)dst;
#endif
  return 0;
}
/* Dispatch type and mode outside the restoration loops. Widths here are
   compile-time constants, enabling packed integer operations without fast-math. */
#define PC_RESTORE_FLOAT(NAME, B, UINT, WORD)                                                      \
  static int NAME(const Var *p, const Var *s, size_t n, int mode, unsigned k, uint64_t baseraw,    \
                  void *dst) {                                                                     \
    const WORD *pv = (const WORD *)p->v, *sv = (const WORD *)s->v;                                 \
    const unsigned b = B;                                                                          \
    const uint64_t mid = UINT64_C(1) << (B - 1);                                                   \
    if (mode == 0) {                                                                               \
      for (size_t i = 0; i < n; i++)                                                               \
        storeraw(dst, i, b, unorder(pv[i], b));                                                    \
    } else if (mode == 3) {                                                                        \
      uint64_t lowmask = mask64(k), flip = mask64(b) ^ lowmask;                                    \
      uint64_t invalid = 0;                                                                        \
      for (size_t i = 0; i < n; i++) {                                                             \
        uint64_t x = pv[i], low = sv[i];                                                           \
        invalid |= low & ~lowmask;                                                                 \
        UINT raw = (UINT)((x << k) ^ low ^ (x < (mid >> k) ? flip : mid));                         \
        storeraw(dst, i, b, raw);                                                                  \
      }                                                                                            \
      if (invalid)                                                                                 \
        return PC_CORRUPT;                                                                         \
    } else {                                                                                       \
      double base = asfloat(baseraw, b);                                                           \
      size_t first = restore_mult_simd(pv, sv, n, b, sizeof(WORD), baseraw, dst);                  \
      for (size_t i = first; i < n; i++) {                                                         \
        double un = narrow(intfloat_decode(pv[i], b) * base, b);                                   \
        UINT ord = (UINT)(ordered(asbits(un, b), b) + sv[i]);                                      \
        storeraw(dst, i, b, unorder(ord ^ mid, b));                                                \
      }                                                                                            \
    }                                                                                              \
    return PC_OK;                                                                                  \
  }
PC_RESTORE_FLOAT(restore_f16, 16, uint16_t, uint64_t)
PC_RESTORE_FLOAT(restore_f32, 32, uint32_t, uint64_t)
PC_RESTORE_FLOAT(restore_f32_narrow, 32, uint32_t, uint32_t)
PC_RESTORE_FLOAT(restore_f64, 64, uint64_t, uint64_t)
#undef PC_RESTORE_FLOAT
static int decode_chunk(Reader *r, size_t cn, int t, void *dst) {
  unsigned b = (unsigned)pc_type_size(t) * 8;
  int mode = (int)get(r, 4), delta, secondary = 0;
  unsigned k = 0, wl = 0, sl = 0;
  uint64_t baseraw = 0;
  if (mode == 1)
    baseraw = get(r, b);
  else if (mode == 2)
    baseraw = unorder(get(r, b), b);
  else if (mode == 3) {
    k = (unsigned)get(r, 8);
    if (!k || k > (unsigned)fraction_bits(b) || !isfloat(t))
      return PC_CORRUPT;
  } else if (mode != 0)
    return PC_UNSUPPORTED;
  if ((mode == 1 && isfloat(t)) || (mode == 2 && !isfloat(t)))
    return PC_CORRUPT;
  if (mode == 1 && !baseraw)
    return PC_CORRUPT;
  if (mode == 2 && (!isfinite(asfloat(baseraw, b)) || asfloat(baseraw, b) == 0))
    return PC_CORRUPT;
  delta = (int)get(r, 4);
  size_t state_n = 0;
  if (delta == 1) {
    state_n = (size_t)get(r, 3);
    secondary = (int)get(r, 1);
    if (!state_n)
      return PC_CORRUPT;
  } else if (delta == 2) {
    wl = 1 + (unsigned)get(r, 5);
    sl = (unsigned)get(r, 4);
    secondary = (int)get(r, 1);
    if (wl > 24 || sl > wl)
      return PC_CORRUPT;
    state_n = (size_t)1 << sl;
  } else if (delta != 0)
    return PC_UNSUPPORTED;
  int batch_restore = (t == PC_F32 || t == PC_F64) && cn >= 256 && (delta != 2 || state_n <= cn);
  Var p = PC_ZERO, s = PC_ZERO, d = PC_ZERO;
  Var *vars[3] = {&d, &p, &s};
  int e = 0;
  if (delta == 2)
    e = read_varmeta(r, &d, 32);
  if (!e)
    e = read_varmeta(r, &p, b);
  if (!e && mode)
    e = read_varmeta(r, &s, b);
  ralign(r);
  if (!e && r->err)
    e = r->err;
  if (e)
    goto end;
  for (int j = 0; j < 3; j++) {
    if ((j == 0 && delta != 2) || (j == 2 && !mode))
      continue;
    Var *v = vars[j];
    v->state_n = (j == 1 || (j == 2 && secondary)) ? state_n : 0;
    v->n = cn - MIN2(cn, (j == 0 ? state_n : v->state_n));
    v->state = (uint64_t *)calloc(MAX2(v->state_n, 1), 8);
    v->v = (uint64_t *)calloc(MAX2(batch_restore ? MIN2(cn, 256) : cn, 1),
                              batch_restore && b == 32 ? 4 : 8);
    if (!v->state || !v->v) {
      e = PC_NOMEM;
      goto end;
    }
    for (size_t x = 0; x < v->state_n; x++)
      v->state[x] = get(r, v->b);
    for (unsigned x = 0; x < 4; x++)
      v->final[x] = (uint32_t)get(r, v->log);
    if (batch_restore && delta == 2 && v->state_n) {
      v->history_window = MIN2((size_t)1 << wl, cn + v->state_n);
      v->history_pos = v->history_window;
      v->history = calloc(2 * MAX2(v->history_window, 256), b / 8);
      if (!v->history) {
        e = PC_NOMEM;
        goto end;
      }
      for (size_t i = 0; i < v->state_n; i++) {
        if (b == 32)
          ((uint32_t *)v->history)[v->history_pos - v->state_n + i] = (uint32_t)v->state[i];
        else
          ((uint64_t *)v->history)[v->history_pos - v->state_n + i] = v->state[i];
      }
    }
  }
  ralign(r);
  for (size_t start = 0; start < cn && !r->err; start += 256) {
    if (delta == 2) {
      if (batch_restore)
        read_batch32(r, &d, start, (uint32_t *)d.v);
      else
        read_batch(r, &d, start, d.v + start);
    }
    if (batch_restore && b == 32) {
      read_batch32(r, &p, start, (uint32_t *)p.v);
      if (mode)
        read_batch32(r, &s, start, (uint32_t *)s.v);
    } else {
      read_batch(r, &p, start, p.v + (batch_restore ? 0 : start));
      if (mode)
        read_batch(r, &s, start, s.v + (batch_restore ? 0 : start));
    }
    if (batch_restore && !r->err) {
      size_t count = MIN2(256, cn - start);
      if (delta == 2) {
        size_t residuals = MIN2(256, p.n - MIN2(start, p.n));
        if (b == 32) {
          e = undo_lookback_batch32(&p, (uint32_t *)d.v, start, count, residuals, (size_t)1 << wl);
          if (!e && mode && secondary)
            e = undo_lookback_batch32(&s, (uint32_t *)d.v, start, count, residuals,
                                      (size_t)1 << wl);
        } else {
          e = undo_lookback_batch64(&p, (uint32_t *)d.v, start, count, residuals, (size_t)1 << wl);
          if (!e && mode && secondary)
            e = undo_lookback_batch64(&s, (uint32_t *)d.v, start, count, residuals,
                                      (size_t)1 << wl);
        }
        if (e)
          goto end;
      } else if (b == 32) {
        if (delta)
          undo_consecutive_batch32(&p, count);
        if (delta && mode && secondary)
          undo_consecutive_batch32(&s, count);
      } else {
        if (delta)
          undo_consecutive_batch(&p, count);
        if (delta && mode && secondary)
          undo_consecutive_batch(&s, count);
      }
      e = t == PC_F32
              ? restore_f32_narrow(&p, &s, count, mode, k, baseraw, (uint8_t *)dst + start * 4)
              : restore_f64(&p, &s, count, mode, k, baseraw, (uint8_t *)dst + start * 8);
      if (e)
        goto end;
    }
  }
  ralign(r);
  if (r->err) {
    e = r->err;
    goto end;
  }
  if (batch_restore)
    goto end;
  if (delta == 2) {
    for (size_t i = 0; i < d.n; i++)
      if (!d.v[i] || d.v[i] > ((size_t)1 << wl) || d.v[i] > i + state_n) {
        e = PC_CORRUPT;
        goto end;
      }
  }
  undo_delta(&p, cn, delta == 2 ? 8 : delta, &d);
  if (secondary && mode)
    undo_delta(&s, cn, delta == 2 ? 8 : delta, &d);
  if (t == PC_F16) {
    e = restore_f16(&p, &s, cn, mode, k, baseraw, dst);
    goto end;
  }
  if (t == PC_F32) {
    e = restore_f32(&p, &s, cn, mode, k, baseraw, dst);
    goto end;
  }
  if (t == PC_F64) {
    e = restore_f64(&p, &s, cn, mode, k, baseraw, dst);
    goto end;
  }
  for (size_t i = 0; i < cn; i++) {
    uint64_t raw = 0, x = p.v[i], mid = UINT64_C(1) << (b - 1);
    if (mode == 0)
      raw = isfloat(t) ? unorder(x, b) : issigned(t) ? x ^ mid : x;
    else if (mode == 1) {
      raw = (x * baseraw + s.v[i]) & mask64(b);
      if (issigned(t))
        raw ^= mid;
    } else if (mode == 3) {
      if (s.v[i] > mask64(k)) {
        e = PC_CORRUPT;
        goto end;
      }
      raw = ((x << k) ^ s.v[i] ^ (x < (mid >> k) ? mask64(b) ^ mask64(k) : mid)) & mask64(b);
    } else {
      double un = narrow(intfloat_decode(x, b) * asfloat(baseraw, b), b);
      raw = unorder(((ordered(asbits(un, b), b) + s.v[i]) & mask64(b)) ^ mid, b);
    }
    storeraw(dst, i, b, raw);
  }
end:
  var_free(&p);
  var_free(&s);
  var_free(&d);
  return e;
}
static int pc_decompress_legacy(const uint8_t *src, size_t sz, int expected, size_t max_values, void **dst, size_t *n, size_t *blocks) {
  if (!dst || !n || (!src && sz) || !pc_type_size(expected))
    return PC_INVALID;
  *dst = NULL;
  *n = 0;
  if (sz > SIZE_MAX / 8)
    return PC_INVALID;
  Reader r = {src, sz, 0, 0};
  if (get(&r, 32) != 0x216f6370)
    return PC_CORRUPT;
  if (get(&r, 8) != 3)
    return PC_UNSUPPORTED;
  unsigned uniform = (unsigned)get(&r, 8);
  if (uniform && uniform != (unsigned)expected)
    return PC_INVALID;
  unsigned power = 1 + (unsigned)get(&r, 6);
  (void)get(&r, power);
  ralign(&r);
  unsigned major = (unsigned)get(&r, 8), minor = (unsigned)get(&r, 8);
  if (major != 4 || minor > 1)
    return PC_UNSUPPORTED;
  void *out = NULL;
  size_t total = 0, cap = 0, chunks = 0;
  int e = 0;
  while (!r.err) {
    unsigned t = (unsigned)get(&r, 8);
    if (r.err)
      break;
    if (!t)
      break;
    if (t != (unsigned)expected) {
      e = PC_INVALID;
      break;
    }
    size_t cn = (size_t)get(&r, 24) + 1;
    if (r.err)
      break;
    /* A forged constant chunk can legitimately expand a great deal. Limit
       individual allocation to format MAX_ENTRIES and check arithmetic. */
    size_t width = pc_type_size(expected);
    if (cn > MAX_ENTRIES || total > SIZE_MAX / width - cn) {
      e = PC_NOMEM;
      break;
    }
    if (cn > max_values || total > max_values - cn) {
      e = PC_LIMIT;
      break;
    }
    size_t want = (total + cn) * width;
    if (want > cap) {
      void *p = realloc(out, want);
      if (!p) {
        e = PC_NOMEM;
        break;
      }
      out = p;
      cap = want;
    }
    e = decode_chunk(&r, cn, expected, (uint8_t *)out + total * width);
    if (e)
      break;
    total += cn;
    ++chunks;
  }
  if (!e)
    e = r.err;
  if (!e && r.bit != sz * 8)
    e = PC_CORRUPT;
  if (e) {
    free(out);
    return e;
  }
  if (!out)
    out = calloc(1, 1);
  if (!out)
    return PC_NOMEM;
  *dst = out;
  *n = total;
  *blocks = chunks;
  return 0;
}
int pc_decompress(const uint8_t *src, size_t sz, int expected, void **dst, size_t *n) {
  return pc_decompress_bounded(src, sz, expected, SIZE_MAX, dst, n);
}
void pc_free(void *p) {
  free(p);
}
const char *pc_error(int e) {
  switch (e) {
  case 0:
    return "ok";
  case 1:
    return "invalid argument/type";
  case 2:
    return "out of memory/size overflow";
  case 3:
    return "truncated stream";
  case 4:
    return "corrupt stream";
  case 6:
    return "output value limit exceeded";
  case 5:
    return "unsupported format/mode/type";
  default:
    return "unknown error";
  }
}

#include "native_ext.inc"

#ifndef PC_SOURCE_BACKEND
int pc_decompress_counted(const uint8_t *src, size_t sz, int expected, size_t limit,
                          void **dst, size_t *n, size_t *blocks) {
  *blocks = 0;
  int rc = pc_decompress_legacy(src, sz, expected, limit, dst, n, blocks);
  if (rc == PC_UNSUPPORTED && dst && n) {
    pcn_buffer out = {NULL, 0};
    rc = pcn_decompress_counted(src, sz, expected, limit, &out, n, blocks);
    if (!rc) *dst = out.data;
  }
  return rc;
}
#endif

int pc_decompress_bounded(const uint8_t*src,size_t sz,int expected,size_t limit,void**dst,size_t*n){
#ifdef PC_SOURCE_BACKEND
 if(dst)*dst=NULL;if(n)*n=0;if(!dst||!n)return PC_INVALID;
 pcs_buffer out={NULL,0};int rc=pcs_decompress(src,sz,expected,limit,&out,n);if(rc)return rc;
 void*p=malloc(out.size?out.size:1);if(!p){pcs_buffer_free(out.data,out.size);*n=0;return PC_NOMEM;}
 if(out.size)memcpy(p,out.data,out.size);*dst=p;pcs_buffer_free(out.data,out.size);return 0;
#else
 size_t blocks;
 return pc_decompress_counted(src,sz,expected,limit,dst,n,&blocks);
#endif
}
