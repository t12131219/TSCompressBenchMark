#ifndef MIXSIM_H
#define MIXSIM_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Algorithms: 0=Mix-Piece, 1=Sim-Piece. Input values are finite binary64;
   timestamps are either implicit indices 0..n-1 or increasing nonnegative
   int32 coordinates. Recovery evaluates every integer coordinate from first
   to last, inclusive; at most 1,000,000 values may be restored.
   epsilon>0 is in original value units. A complete Zstd frame is written.
   All allocations internal except caller-owned input/output buffers.
   0 success, -1 invalid argument/stream/domain, -2 insufficient capacity
   or allocation failure, -3 Zstd error. No global mutable state. */
int ms_c_encode_time(const double *, const int64_t *, size_t, int, double,
                     uint8_t *, size_t, size_t *);
size_t ms_bound(size_t n);
int ms_c_encode(const double *, size_t, int, double, uint8_t *, size_t,
                size_t *);
int ms_c_decode(const uint8_t *, size_t, int, double *, size_t, size_t *);
int ms_c_decode_time(const uint8_t *, size_t, int, const int64_t *, size_t, double *, size_t, size_t *);
#ifdef __cplusplus
}
#endif
#endif
