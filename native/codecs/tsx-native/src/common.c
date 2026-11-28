#include "internal.h"
#include <stdint.h>
void tx_put64(uint8_t *p, uint64_t v) {
  for (int j = 0; j < 8; j++)
    p[j] = (uint8_t)(v >> (8 * j));
}
uint64_t tx_get64(const uint8_t *p) {
  uint64_t v = 0;
  for (int j = 0; j < 8; j++)
    v |= (uint64_t)p[j] << (8 * j);
  return v;
}
uint64_t tx_load(const double *p) {
  uint64_t v;
  memcpy(&v, p, 8);
  return v;
}
void tx_store(double *p, uint64_t v) { memcpy(p, &v, 8); }
size_t tsx_bound(size_t n, size_t c) {
  if (!n || !c || n > INT_MAX || c > INT_MAX ||
      c > SIZE_MAX / n / 9)
    return 0;
  size_t payload = n * c * 9;
  size_t overhead = 40 + ((n * 36 + 256) / 64) * 8;
  if (payload > SIZE_MAX - overhead)
    return 0;
  return payload + overhead;
}
int tx_bits_put(tx_writer *w, uint64_t v, unsigned len) {
  for (unsigned j = len; j; j--) {
    size_t word = w->bits / 64;
    unsigned shift = 63 - (w->bits % 64);
    if (word >= w->cap / 8)
      return -2;
    if (w->bits % 64 == 0)
      memset(w->out + word * 8, 0, 8);
    uint64_t a = tx_get64(w->out + word * 8);
    a |= ((v >> (j - 1)) & 1) << shift;
    tx_put64(w->out + word * 8, a);
    w->bits++;
  }
  return 0;
}
int tx_frame_read(const uint8_t *in, size_t bytes, size_t capacity, tx_frame *f) {
  if (!in || !f || bytes < 40)
    return -3;
  uint64_t n = tx_get64(in), c = tx_get64(in + 8);
  if (!n || !c || n > INT_MAX || c > INT_MAX || c > SIZE_MAX / n || n * c > capacity)
    return -3;
  uint64_t words = tx_get64(in + 16), payload = tx_get64(in + 24), bits = tx_get64(in + 32);
  if (!words || words > (bytes - 40) / 8 || bits < 229 || bits / 64 + (bits % 64 != 0) != words)
    return -3;
  size_t offset = 40 + words * 8;
  if (payload != bytes - offset)
    return -3;
  *f = (tx_frame){.n = n, .c = c, .words = words, .bits = bits, .offset = offset, .data = in};
  f->payload = bytes - f->offset;
  if (c > f->payload / 8 || f->payload - c * 8 < (n - 1) * c)
    return -3;
  return 0;
}
typedef struct {
  const tx_frame *f;
  size_t pos;
#ifdef TSX_TIMESTAMP_WORD_READER
  uint64_t word;
  unsigned remaining;
#endif
} reader;
static int get(reader *r, unsigned len, uint64_t *v) {
  if (len > 64 || r->pos > r->f->bits || len > r->f->bits - r->pos)
    return -3;
  *v = 0;
#ifdef TSX_TIMESTAMP_WORD_READER
  /* Like upstream BitStream::get: consume whole fields with shifts/masks,
     joining at most two uint64 words. Keep the source buffer immutable and
     explicitly handle len=0/64 and the right-aligned final partial word. */
  while (len) {
    if (!r->remaining) {
      size_t index = r->pos / 64;
      r->word = tx_get64(r->f->data + 40 + index * 8);
      r->remaining = index + 1 == r->f->words && r->f->bits % 64
                         ? (unsigned)(r->f->bits % 64)
                         : 64;
    }
    unsigned take = len < r->remaining ? len : r->remaining;
    uint64_t part = r->word >> (r->remaining - take);
    if (take == 64)
      *v = part;
    else
      *v = (*v << take) | (part & ((UINT64_C(1) << take) - 1));
    r->remaining -= take;
    r->pos += take;
    len -= take;
  }
#else
  for (unsigned i = 0; i < len; i++) {
    size_t word = r->pos / 64;
    unsigned valid =
        word + 1 == r->f->words && r->f->bits % 64 ? r->f->bits % 64 : 64;
    uint64_t x = tx_get64(r->f->data + 40 + word * 8);
    *v = (*v << 1) | ((x >> (valid - 1 - r->pos % 64)) & 1);
    r->pos++;
  }
#endif
  return 0;
}
int tx_times_read(const tx_frame *f, int64_t *out) {
  if (!out || !f->words)
    return -3;
  reader r = {0};
  r.f = f;
  uint64_t curr, delta, v;
  if (get(&r, 64, &curr) || get(&r, 32, &delta) || delta == TX_FIRST_DELTA_END)
    return -3;
  curr += delta;
  if (!curr)
    return -3;
  memcpy(out, &curr, 8);
  for (size_t i = 1; i < f->n; i++) {
    unsigned prefix = 0;
    uint64_t b;
    while (prefix < 4) {
      if (get(&r, 1, &b))
        return -3;
      if (!b)
        break;
      prefix++;
    }
    unsigned len = prefix == 0   ? 0
                   : prefix == 1 ? 7
                   : prefix == 2 ? 9
                   : prefix == 3 ? 12
                                 : 32;
    if (get(&r, len, &v))
      return -3;
    if (len == 32 && v == UINT32_MAX)
      return -3;
    uint64_t dd = (v >> 1) ^ (uint64_t) - (int64_t)(v & 1);
    delta += dd;
    curr += delta;
    memcpy(out + i, &curr, 8);
  }
  if (f->bits - r.pos != 133)
    return -3;
  if (get(&r, 4, &v) || v != 15 || get(&r, 64, &v) || v != UINT64_MAX ||
      get(&r, 64, &v) || v != UINT64_MAX || get(&r, 1, &v) || v)
    return -3;
  return 0;
}
