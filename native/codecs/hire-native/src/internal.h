#ifndef HIRE_INTERNAL_H
#define HIRE_INTERNAL_H
#include "hire.h"
#include <float.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#ifdef __cplusplus
extern "C" {
#endif
void hi_execution_begin(void);
typedef struct { uint64_t wall_ns, cpu_ns; } hi_adapter_clock;
hi_adapter_clock hi_adapter_start(void);
void hi_adapter_end(hi_adapter_clock, size_t input, size_t output, size_t allocated);
size_t hi_entropy_encode(unsigned char*, size_t, unsigned char*);
size_t hi_entropy_decode(unsigned char*, size_t, unsigned char*);
size_t hi_cells(uint32_t, uint32_t);
/* HierarchicalSketch uses round-to-nearest, ties-to-even for the block count. */
static inline int hi_complete_blocks(size_t n, uint32_t block) {
  size_t count = n / block, tail = n % block;
  return count && (2 * tail < block || (2 * tail == block && !(count & 1)));
}

/* The largest quantized coefficient is the code range for normalized [0, 1] input. */
static inline int hi_hierarchy_params(size_t rows, uint32_t block, uint32_t start, double eps) {
  return block && block <= rows && !(block & (block - 1)) && start < 32 &&
         (UINT32_C(1) << start) <= block && eps >= 1.0 / (2 * INT16_MAX) &&
         eps <= DBL_MAX / 2 && hi_complete_blocks(rows, block);
}

uint16_t hi_half(double);
double hi_unhalf(uint16_t);
double hi_pairwise(const double *, size_t);
typedef int (*hi_encoder)(const double *, size_t, uint32_t, uint32_t, double,
                          uint16_t *);
typedef int (*hi_decoder)(const uint16_t *, size_t, uint32_t, uint32_t, double,
                          double, double *);
int hi_encode(const double *, size_t, double, uint32_t, uint32_t, uint8_t **,
              size_t *, hi_encoder);
int hi_decode(const uint8_t *, size_t, double, double **, size_t *, hi_decoder);
int hi_mv_encode(const double *, size_t, size_t, double, uint32_t, uint32_t,
                 uint8_t **, size_t *, hi_encoder);
int hi_mv_decode(const uint8_t *, size_t, double, double **, size_t *, size_t *,
                 hi_decoder);
/* Shared adapter entry points for the unchanged Python class oracle. */
int hire_pack(const uint16_t *, size_t, size_t, uint32_t, uint32_t, double,
              double, double, uint8_t **, size_t *);
int hire_unpack(const uint8_t *, size_t, uint16_t **, size_t *, size_t *,
                uint32_t *, uint32_t *, double *, double *, double *);
int hi_c_enc(const double *, size_t, uint32_t, uint32_t, double, uint16_t *);
int hi_c_dec(const uint16_t *, size_t, uint32_t, uint32_t, double, double,
             double *);
int hi_cpp_enc(const double *, size_t, uint32_t, uint32_t, double, uint16_t *);
int hi_cpp_dec(const uint16_t *, size_t, uint32_t, uint32_t, double, double,
               double *);
#ifdef __cplusplus
}
#endif
#endif
