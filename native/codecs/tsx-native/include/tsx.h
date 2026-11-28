#ifndef TSX_NATIVE_H
#define TSX_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Row-major binary64 values and nonzero signed Unix-second timestamps.
 * TSXor uses a 127-entry history per value column. The first timestamp
 * minus the block timestamp must fit uint32_t and must not equal 16383.
 * 0 success; -1 invalid; -2 insufficient capacity/allocation; -3 bad frame;
 * -4 timestamp difference outside the native wire range. */
size_t tsx_bound(size_t rows, size_t columns);
int tsx_axis_to_seconds(const int64_t*, size_t rows, int64_t*);
int tsx_axis_to_milliseconds(const int64_t*, size_t rows, int64_t*);
int tsx_c_encode(const double *x, const int64_t *t, size_t rows, size_t columns,
                 int64_t block_timestamp,
                 uint8_t *out, size_t capacity, size_t *used);
typedef struct { uint64_t append_ns, finish_ns; } tsx_online_timings;
int tsx_encode_online(const double *, const int64_t *, size_t rows, size_t columns,
                      int64_t block_timestamp,
                      uint8_t *, size_t capacity, size_t *used, tsx_online_timings *);
int tsx_c_decode(const uint8_t *in, size_t bytes,
                 double *x, int64_t *t, size_t value_capacity, size_t *rows,
                 size_t *columns);
/* Stateful row-wise addValue. max_rows is a quota, not an input allocation.
 * Compressed timestamp/numeric buffers grow as rows arrive. finish seals the
 * context; repeating finish is allowed. Capacity errors can be retried.
 * No concurrent access or overlap with context-owned/output buffers. */
typedef struct tsx_encoder tsx_encoder;
int tsx_encoder_create(size_t columns, int64_t block_timestamp,
                       size_t max_rows, tsx_encoder **out);
int tsx_encoder_add_value(tsx_encoder*,int64_t timestamp,const double*row,size_t columns);
size_t tsx_encoder_rows(const tsx_encoder*);
int tsx_encoder_finish(tsx_encoder*,uint8_t*,size_t,size_t*);
void tsx_encoder_free(tsx_encoder*);
#ifdef __cplusplus
}
#endif
#endif
