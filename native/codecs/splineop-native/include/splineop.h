#ifndef SPLINEOP_NATIVE_H
#define SPLINEOP_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
enum sp_variant {
  SP_PENALIZED,
  SP_PRUNING_V1,
  SP_PRUNING_V2,
  SP_ITERATED,
  SP_ITERATED_V1,
  SP_ITERATED_V2,
  SP_CONSTRAINED
};
typedef struct {
  int variant;       /* 0..6, as above */
  int nstates;       /* 1..9, observed/seed state + symmetric fixed offsets */
  int changepoints;  /* constrained K, 0..min(32,n-3) */
  double beta;       /* penalty, >=0, normalized squared-error units */
  double margin;     /* pruning v1 margin, >=0 */
  double state_step; /* candidate spacing, in normalized standard deviations */
} sp_options;
sp_options sp_defaults(int variant);
size_t sp_bound(size_t count);
/* Finite binary64 input; 1..1024 observations, univariate/equispaced.
   Caller owns all buffers; 0 success, -1 invalid, -2 allocation/capacity error.
   Native C and C++ use the same portable C11 recurrence engine. */
int sp_c_encode(const double *, size_t, const sp_options *, uint8_t *, size_t,
                size_t *);
int sp_c_decode(const uint8_t *, size_t, double *, size_t, size_t *);
/* fix2 explicit normalized/source-unit controls. normalize=1 retains old z-score;
 * normalize=0 uses source units. All supplied states/centers/speeds are in the
 * resulting fit units. data_states (n) for iterated paths bypasses first fit;
 * candidates (n*nstates, time-major) overrides grid for any variant. Mutually
 * exclusive centers/grid. Explicit speeds override defaults in each stage.
 * With neither center nor grid, iterated paths retain the old two-stage flow.
 * NULL controls selects old defaults on the extended domain. No pointer retained.
 * Extended n<=65535, nstates<=64, speed_count<=64, K<=n-3 (n<3 uses K=0).
 * Work limit is a conservative preallocation ESTIMATE, not hard RSS/CPU quota.
 * Actual O(K*n^2*states^2) compute remains; not an online/strict-error algorithm.
 * Old APIs retain <=1024/9states/K<=32; wire grammar remains SPO1. */
typedef struct {
 int normalize;
 const double*data_states;size_t data_states_count;
 const double*candidates;size_t candidate_count;
 const double*initial_speeds;size_t speed_count;
 size_t max_work_bytes;
} sp_controls;
sp_controls sp_control_defaults(void);
size_t sp_bound_ex(size_t);
size_t sp_work_estimate(size_t,const sp_options*);
int sp_c_encode_ex(const double*,size_t,const sp_options*,const sp_controls*,uint8_t*,size_t,size_t*);
int sp_decode_ex(const uint8_t*,size_t,double*,size_t cap,size_t max_values,size_t*);
/* Optional separate C++ candidate-generator library; compression C core stays C.
 * Same mt19937/std::normal_distribution lifecycle as frozen source: first state
 * is center, remaining states Gaussian(data_var), distribution renewed each row.
 * Exact random stream is standard-library/platform dependent. */
int sp_generate_candidates(const double*centers,size_t n,size_t nstates,double data_var,uint32_t seed,double*out,size_t cap);
/* Source-unit fitting: values [row][column], candidates [row][state][column],
 * initial speeds [window][column], model [segment][column]. */
typedef struct {
  uint32_t end;
  double p, v, q;
} sp_knot_segment;
int sp_fit_prepared(const double *values, size_t rows, size_t columns, const sp_options *,
                    const double *candidates, const double *speeds, size_t speed_count,
                    size_t max_work_bytes, sp_knot_segment *, size_t *count);
int sp_store_model(size_t rows, size_t columns, int variant, const sp_knot_segment *, size_t count,
                   uint8_t *, size_t capacity, size_t *written);
void sp_evaluate_model(size_t columns, const sp_knot_segment *, size_t count, double *);
int sp_decode_model(const uint8_t *, size_t, size_t rows, size_t columns, double *);
int sp_generate_candidate_matrix(const double *centers, size_t rows, size_t columns,
                                 size_t states, double data_var, uint32_t seed, double *out);
int sp_estimate_initial_speeds(const double *centers, size_t rows, size_t columns,
                              const int *windows, size_t count, double *scratch,
                              size_t capacity, double *speeds);
#ifdef __cplusplus
}
#endif
#endif
