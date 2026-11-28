#ifndef CAMEO_NATIVE_H
#define CAMEO_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Variant ids: 0 CAMEO, 1 CAMEO-AGG, 2 CAMEO-FG, 3 CAMEO-FG-AGG. */
typedef struct {
  int variant, lags, hops, kappa, threads;
  double threshold;
} cameo_options;
/* Per-call observations, never process-global OpenMP settings. Configured
 * threads is 1 for non-FG; max_team_threads records actual candidate teams.
 * worker_tasks counts only real parallel-neighbor evaluations, not cached
 * initial priorities. workspace_peak_bytes is peak allocated scratch payload (allocator
 * headers, OpenMP runtime stacks and caller buffers excluded). */
typedef struct {
  int requested_threads, configured_threads, max_team_threads, nested_level;
  int kernel_entered;
  uint64_t parallel_regions, parallel_tasks, serial_neighbor_tasks;
  uint64_t worker_mask, worker_tasks[64], workspace_peak_bytes;
} cameo_execution_stats;
/* Zero on success. -1 invalid argument/stream, -2 insufficient capacity,
 * -3 allocation failure. No ownership is transferred. n is 1..65536.
 * Caller owns all buffers; separate calls are reentrant. */
size_t cameo_bound(size_t n);
int cameo_select(const double *x, size_t n, const cameo_options *o,
                 uint8_t *keep);
int cameo_select_ex(const double*,size_t,const cameo_options*,uint8_t*,cameo_execution_stats*);
int cameo_build_model(const double *x, size_t n, const cameo_options *o,
                      uint8_t *keep, double *values, cameo_execution_stats *execution);
int cameo_pack(const double *x, size_t n, const cameo_options *o,
               const uint8_t *keep, uint8_t *out, size_t capacity,
               size_t *written);
int cameo_encode(const double *x, size_t n, const cameo_options *o,
                 uint8_t *out, size_t capacity, size_t *written);
int cameo_encode_ex(const double*,size_t,const cameo_options*,uint8_t*,size_t,size_t*,cameo_execution_stats*);
int cameo_decode(const uint8_t *data, size_t size, double *out, size_t capacity,
                 size_t *count);
/* Unpack into sample values and, for a sparse model, retained indices.
 * The input frame is borrowed. A dense frame needs only the values buffer. */
int cameo_unpack(const uint8_t *data, size_t size, size_t rows, uint32_t *indices,
                 double *values, size_t capacity, size_t *count);
int cameo_interpolate(const uint32_t *indices, const double *values, size_t count,
                      double *out);
/* Testing/diagnostic: incremental predicted error and independent full
 * recomputation for replacing (left,right) by a straight line. */
int cameo_probe(const double *x, size_t n, const cameo_options *o, size_t left,
                size_t right, double *incremental, double *direct);
#ifdef __cplusplus
}
#endif
#endif
