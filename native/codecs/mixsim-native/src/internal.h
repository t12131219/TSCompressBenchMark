#ifndef MS_INTERNAL_H
#define MS_INTERNAL_H
#include "mixsim.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#define MS_MAX 1000000
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
  uint32_t t, order;
  double lo, hi, b;
  int type;
} Segment;
static inline double ms_a(Segment s) { return (s.lo + s.hi) / 2; }
static inline double ms_jround(double v) {
  double lower = floor(v);
  return v - lower >= 0.5 ? lower + 1.0 : lower;
}
int ms_validate(const double *, size_t, int, double);
int ms_validate_time(const double *, const int64_t *, size_t, int, double);
int ms_write(Segment *, size_t, uint32_t, int, double, int32_t, uint8_t *, size_t,
             size_t *);
int ms_read(const uint8_t *, size_t, int, double *, size_t, size_t *);
#ifdef __cplusplus
}
#endif
#endif
