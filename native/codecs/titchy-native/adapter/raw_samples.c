#include "internal.h"

void bb_titchy_unpack_raw_samples(const uint8_t *bytes, uint64_t *samples,
                                  size_t count, unsigned width, int big_endian) {
  for (size_t i = 0; i < count; i++, bytes += width) {
    if (!big_endian) {
      samples[i] = tt_get(bytes, width);
    } else {
      uint64_t sample = 0;
      for (unsigned j = 0; j < width; j++)
        sample = (sample << 8) | bytes[j];
      samples[i] = sample;
    }
  }
}

void bb_titchy_pack_raw_samples(const uint64_t *samples, uint8_t *bytes,
                                size_t count, unsigned width, int big_endian) {
  for (size_t i = 0; i < count; i++, bytes += width) {
    if (!big_endian) {
      tt_put(bytes, samples[i], width);
    } else {
      uint64_t sample = samples[i];
      for (unsigned j = width; j > 0; j--, sample >>= 8)
        bytes[j - 1] = (uint8_t)sample;
    }
  }
}
