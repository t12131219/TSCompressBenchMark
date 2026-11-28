#ifndef PLTS_H
#define PLTS_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Stateless binary64 lossy model fitting. n<=256; x_i=(i+1)/n.
   Finite |y|<=1e100. No overlap between input/output/config. IEEE nearest mode.
   0=DP, 1=top-down, 2=alternate flat, 3=alternate linear,
   4=heuristic1 (repaired), 5=heuristic2 (repaired).
   DP/top-down: 0<=degree_min<degree_max<=3; degree_max is EXCLUSIVE.
   1<=budget<=32, budget>=degree_min+1; modes 3/4 require budget>=2.
   Modes 2..5 ignore degree fields but fields still must be valid.
   No state survives a call. Independent calls reentrant; no shared buffers.
   All pointer lengths/capacities are element counts unless named bytes.
   Caller provides model storage (capacity>=n); *count=0 on failure.
   Encode allocates with malloc; release only via pl_free. On failure blob={0,0}.
   Empty input: fit produces 0 models; encode emits six zero bytes.
   Decode checks full single-block structure, finite coefficients, max_values,
   capacity and exact byte consumption before writing. Output undefined after
   PL_NUMERIC, otherwise unchanged on failure. No checksum; valid mutations may
   decode. Decode output caller owned. Errors: argument, allocation, format,
   numerical failure. Exceptions from C++ never cross the C ABI.
   Requires 8-bit bytes, binary64 double. Runtime: C libc/libm only for C target. */
typedef struct { int mode, degree_min, degree_max, budget; } pl_config;
typedef struct { uint32_t start,end,degree; double coefficient[3]; } pl_model;
typedef struct { uint8_t *data; size_t bytes; } pl_blob;
enum { PL_OK=0, PL_ARGUMENT=1, PL_ALLOC=2, PL_FORMAT=3, PL_NUMERIC=4 };
int pl_cpp_fit(const double*,size_t,const pl_config*,pl_model*,size_t,size_t*);
int pl_cpp_encode(const double*,size_t,const pl_config*,pl_blob*);
int pl_decode(const uint8_t*,size_t,double*,size_t,size_t,size_t*);
/* Additive extended calls: n<=65535 (wire end u16), budget1..65535.
   Optional x=NULL retains x=(i+1)/n. Finite explicit x and y follow input
   order. The solver can return PL_NUMERIC for an ill-conditioned fit.
   max_work_bytes bounds a conservative PREALLOCATION ESTIMATE, not RSS/CPU;
   insufficient budget returns PL_ALLOC before allocating the fitting workspace.
   256MiB is a useful default; O(n^2) cache and DP costs remain real.
   Explicit axes are stored bit-for-bit in PLX2 frames. Implicit frames retain
   v1 grammar; old pl_decode intentionally retains its <=256 contract.
   Extended decoder uses complete count/axis validation before output writes. */
size_t pl_work_estimate(size_t n,const pl_config*);
int pl_cpp_fit_ex(const double*x,const double*y,size_t,const pl_config*,size_t max_work_bytes,pl_model*,size_t,size_t*);
/* Serialize the result of a successful fit, including the explicit axis if used. */
int pl_store_ex(const pl_model*,size_t,size_t,const double*,pl_blob*);
int pl_cpp_encode_ex(const double*x,const double*y,size_t,const pl_config*,size_t max_work_bytes,pl_blob*);
int pl_decode_ex(const uint8_t*,size_t,double*y,size_t cap,size_t max_values,size_t*);
/* Optional exact stored axis extraction. Explicit PLX2 only; validates the
   complete model/axis structure first; returns PL_ARGUMENT for implicit v1. */
int pl_axis_ex(const uint8_t*,size_t,double*x,size_t cap,size_t max_values,size_t*);
void pl_free(void*);
#ifdef __cplusplus
}
#endif
#endif
