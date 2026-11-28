#ifndef TSX_INTERNAL_H
#define TSX_INTERNAL_H
#include "tsx.h"
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#ifdef __cplusplus
extern "C" {
#endif
enum { TX_FIRST_DELTA_END = (1 << 14) - 1, TX_WINDOW = 127 };
typedef struct {uint8_t *out; size_t cap, bits;} tx_writer;
int tx_bits_put(tx_writer*,uint64_t,unsigned);
typedef struct {
  size_t n, c, words, bits, offset, payload;
  const uint8_t *data;
} tx_frame;
void tx_put64(uint8_t *, uint64_t);
uint64_t tx_get64(const uint8_t *);
uint64_t tx_load(const double *);
void tx_store(double *, uint64_t);
int tx_frame_read(const uint8_t *, size_t, size_t, tx_frame *);
int tx_times_read(const tx_frame *, int64_t *);
#ifdef __cplusplus
}
#endif
#endif
