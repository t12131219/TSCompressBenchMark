#include "internal.h"

/* Repack the packet dictionary bits and pairs without reconstructing samples. */
int titchy_collect_packets(const titchy_packet_view *packets, size_t count,
                           size_t samples, const titchy_config *c,
                           uint8_t *wire, size_t capacity, size_t *written) {
  if (!written)
    return TITCHY_INVALID;
  *written = 0;
  if (!tt_config(c) || !packets || !count || !samples || !wire)
    return TITCHY_INVALID;
  size_t chunks = tt_chunks(samples, c);
  if (chunks > UINT32_MAX)
    return TITCHY_INVALID;
  size_t splits = (chunks - 1) / c->chunks_per_split + 1;
  size_t bases = 0;
  for (size_t i = 0; i < count; i++) {
    if (!packets[i].bytes || !packets[i].size)
      return TITCHY_STREAM;
    bases += packets[i].bytes[0] & 0x7f;
    if (bases > chunks)
      return TITCHY_STREAM;
  }
  size_t base_bytes = tt_base_bytes(c), dict_offset = 38 + 24 * splits;
  size_t offset = dict_offset + bases * base_bytes;
  if (offset > capacity)
    return TITCHY_CAPACITY;
  const unsigned base_bits = (unsigned)c->bits_per_sample * c->samples_per_chunk;
  tt_header(wire, samples, c, bases, splits);
  unsigned lid = 0, ld = 0;
  size_t available = 0, split = 0, processed = 0, remaining = 0, pair_pos = 0;
  uint8_t *record = NULL;
  for (size_t i = 0; i < count; i++) {
    const titchy_packet_view *packet = packets + i;
    const uint8_t *p = packet->bytes;
    unsigned added = p[0] & 0x7f;
    size_t header = 1;
    if (p[0] & 0x80) {
      if (remaining || split == splits || packet->size < 3)
        return TITCHY_STREAM;
      lid = p[1];
      ld = p[2];
      if (lid > 32 || ld > base_bits)
        return TITCHY_STREAM;
      header = 3;
      remaining = chunks - processed;
      if (remaining > c->chunks_per_split)
        remaining = c->chunks_per_split;
      size_t payload = (remaining * (lid + ld) + 7) / 8;
      size_t length = 8 + payload;
      if (length > capacity - offset)
        return TITCHY_CAPACITY;
      uint8_t *index = wire + 38 + 24 * split++;
      tt_put(index, processed, 8);
      tt_put(index + 8, remaining, 4);
      tt_put(index + 12, offset, 8);
      tt_put(index + 20, length, 4);
      record = wire + offset;
      record[0] = (uint8_t)lid;
      record[1] = (uint8_t)ld;
      tt_put(record + 2, remaining, 2);
      tt_put(record + 4, payload, 4);
      memset(record + 8, 0, payload);
      offset += length;
      pair_pos = 0;
    }
    if (!packet->chunks || packet->chunks > remaining)
      return TITCHY_STREAM;
    size_t bits = added * base_bits + packet->chunks * (lid + ld);
    if (packet->size - header < (bits + 7) / 8)
      return TITCHY_STREAM;
    size_t pos = 0;
    for (unsigned j = 0; j < added; j++, available++) {
      uint8_t *base = wire + dict_offset + available * base_bytes;
      memset(base, 0, base_bytes);
      size_t bit = 0;
      for (unsigned left = base_bits; left;) {
        unsigned width = left > 64 ? 64 : left;
        tt_write(base, &bit, tt_read(p + header, &pos, width), width);
        left -= width;
      }
    }
    for (size_t j = 0; j < packet->chunks; j++) {
      uint64_t id = tt_read(p + header, &pos, lid);
      if (id >= available)
        return TITCHY_STREAM;
      tt_write(record + 8, &pair_pos, id, lid);
      for (unsigned left = ld; left;) {
        unsigned width = left > 64 ? 64 : left;
        tt_write(record + 8, &pair_pos, tt_read(p + header, &pos, width), width);
        left -= width;
      }
    }
    processed += packet->chunks;
    remaining -= packet->chunks;
  }
  if (processed != chunks)
    return TITCHY_STREAM;
  *written = offset;
  return TITCHY_OK;
}
