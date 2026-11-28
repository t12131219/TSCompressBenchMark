#ifndef SP_INTERNAL_H
#define SP_INTERNAL_H
#include "splineop.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#define SP_MAX 1024
#define SP_STATES 9
#define SP_EXTMAX 65535
#define SP_INIT_SPEEDS 3
#ifdef __cplusplus
extern "C" {
#endif
typedef sp_knot_segment sp_piece;
typedef struct {
  int n, m;
  double mean, sd;
  sp_piece *pieces;
  double objective;
} sp_model;
typedef struct {
  int n, states, ns;
  double *y, *positions;
  double init[64], mean, sd;
} sp_input;
int sp_prepare_ex(const double*,size_t,const sp_options*,const sp_controls*,sp_input*);
int sp_apply_controls(sp_input*,const sp_options*,const sp_controls*);
int sp_prepare(const double *, size_t, const sp_options *, sp_input *);
int sp_seed(sp_input *, const double *, const sp_options *);
void sp_input_free(sp_input *);
int sp_fit_c(const sp_input *, const sp_options *, sp_model *);
int sp_write(const sp_model *, int, uint8_t *, size_t, size_t *);
int sp_read(const uint8_t *, size_t, double *, size_t, size_t *);
int sp_reconstruct(const sp_model *, double *);
double sp_cost_reference(const double *, int, int, double, double, double);
/* Core scalar cost retains the original shifted cumulative-index semantics. */
#ifdef __cplusplus
}
#endif
#endif
