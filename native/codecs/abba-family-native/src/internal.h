#ifndef AF_INTERNAL_H
#define AF_INTERNAL_H
#include "abba.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#define AF_MAX 4096
#ifdef TSCB_INSTRUMENT
__attribute__((visibility("hidden"))) void af_publish_instrument(size_t n, size_t symbols, size_t alphabet);
#endif
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
  double length, inc;
} Piece;
typedef struct {
  uint32_t n, m, k;
  int alg;
  double mean, sd, start;
  Piece *centers;
  uint32_t *labels;
  unsigned length_bits, increment_bits;
} Model;
int af_write(const Model *, uint8_t *, size_t, size_t *);
int af_write_patches(const Model *, const double *, const size_t *, uint8_t *, size_t, size_t *);
void af_argsort(const double *, int *, int);
/* Optimal 1D squared-error partition via monotone divide-and-conquer DP.
   Inputs are sorted; selects the first k whose maximum population variance
   is strictly below bound, matching ABBA's CKmeans selection criterion. */
double af_sum(const double *, size_t);
int af_dp(const double *, int, int, double, int *);
int af_dp_ex(const double *, int, int, int, double, int *);
double af_abba_variance(double *, size_t);
int af_abba_elkan(const Piece *, size_t, size_t, const af_train_options *, Piece *, uint32_t *, int);
int af_abba_order_symbols(Piece *, uint32_t *, size_t, int, int *);
int af_abba_cluster_training(const Piece*,size_t,size_t,const af_options*,const af_train_options*,Piece*,uint32_t*);
int af_qabba_kmeans(const Piece *, size_t, const af_options *, const af_train_options *, Piece *, uint32_t *);
int af_training_valid(const af_train_options*,int);
int af_valid_options(int, const af_options *);
size_t af_segment(const double *, size_t, double, unsigned, unsigned, Piece *);
#ifdef __cplusplus
}
#endif
#endif
