/* GPL-3.0-or-later; port of Ryan Marcus plr (Copyright 2019). */
#ifndef PLR_NATIVE_H
#define PLR_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define PLR_MAX_VALUES 10000000u
enum { PLR_OK=0, PLR_INVALID=1, PLR_CAPACITY=2, PLR_ALLOC=3, PLR_NUMERIC=4 };
enum { PLR_GREEDY=0, PLR_OPTIMAL=1 };
typedef struct { double start, stop, slope, intercept; } plr_segment;
/* Caller owns all buffers; capacities in elements except byte buffers.
 * n<=PLR_MAX_VALUES, finite |y|<=1e100, finite 0<gamma<=1e100,
 * y+/-gamma must differ from y. Implicit x=i, fresh state each call.
 * capacity>=n (worst case); NULL input/output allowed only when n=0.
 * No overlap, concurrent independent calls permitted. No retained pointers.
 * On error *count=0; output unspecified. No exceptions cross C ABI. */
int plr_c_fit(const double*, size_t, double, int, plr_segment*, size_t, size_t*);
/* New shared model adapter, NOT an upstream codec. Full wire = 8+24*k.
 * Count in stream; external schema is plr-model-v1, f64, x=i.
 * Serialize verifies contiguous [start,stop) coverage. Decode verifies all
 * structure before writing, evaluates finite f64 slope*x+intercept, and
 * refuses n>min(capacity,max_values). Error output length is zero.
 * A numeric error may leave a decoded prefix. No stream allocation, no CRC. */
int plr_pack(size_t, const plr_segment*, size_t, uint8_t*, size_t, size_t*);
int plr_decode(const uint8_t*, size_t, double*, size_t, size_t, size_t*);
/* fix2 additive APIs. x=NULL selects x=i in fit_xy. Explicit x finite
 * x<DBL_MAX and strictly increasing; no normalization/resampling. Same y/gamma
 * domain and source numeric behavior (Optimal is NOT a strict gamma codec).
 * Stateful process consumes one point and emits 0/1 completed models immediately;
 * no full input buffering. finish emits 0/1 final model and seals the stream.
 * reset reuses the same gamma/algorithm/quota and permits a fresh axis.
 * Invalid input/quota do not consume; allocation/numeric error poisons until
 * reset. Models already emitted remain caller-owned. Every handle is exclusive;
 * independent handles concurrent. max_values<=PLR_MAX_VALUES; zero permits empty.
 * Handles must be freed by the matching implementation. */
int plr_c_fit_xy(const double*x,const double*y,size_t,double,int,plr_segment*,size_t,size_t*);
/* Optional emission_rows has the same capacity as the segment buffer.
 * Entries are zero-based input rows; n denotes emission by finish. */
int plr_c_fit_events(const double*,const double*,size_t,double,int,plr_segment*,size_t,size_t*,size_t*);
typedef struct plr_c_stream plr_c_stream;
int plr_c_stream_create(double gamma,int algorithm,size_t max_values,plr_c_stream**);
int plr_c_stream_process(plr_c_stream*,double x,double y,plr_segment*,int*emitted);
int plr_c_stream_finish(plr_c_stream*,plr_segment*,int*emitted);
int plr_c_stream_reset(plr_c_stream*);
size_t plr_c_stream_values(const plr_c_stream*);
void plr_c_stream_free(plr_c_stream*);
typedef struct plr_cpp_stream plr_cpp_stream;
/* Full explicit-axis model adapter PLRXY2: 24+32*k+8*n bytes.
 * Stores every x and all segment bounds/coefficients. pack checks exact point
 * membership and [start,stop) ownership. Decode validates complete structure
 * before writes, returns x optionally (NULL to omit axis copy). Numeric failure
 * may leave a y prefix. Shared adapter, not an upstream wire codec. */
int plr_pack_xy(const double*x,size_t,const plr_segment*,size_t,uint8_t*,size_t,size_t*);
int plr_decode_xy(const uint8_t*,size_t,double*y,double*x,size_t cap,size_t max_values,size_t*);
#ifdef __cplusplus
}
#endif
#endif
