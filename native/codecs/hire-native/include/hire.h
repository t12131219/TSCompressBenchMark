#ifndef HIRE_H
#define HIRE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* HIRE v1, finite f64, 1..10^7 values. No in-place/overlapping buffers.
 * B is a power of two with at least one complete block. start<=log2(B).
 * The quantization range must fit int16; round-to-nearest is required. Default:
 * .005,4096,0. Outputs are owned allocations; free with hire_free. Failure
 * clears outputs. Status: 0 success, -1 argument/format, -2 allocation, -3
 * numerical environment, -4 unsupported CPU. Decoder: TRUSTED streams only (see contract.md),
 * request>=stored epsilon. Non-reentrant entropy backend with selectable internal BWT threads. C and
 * CPP hierarchy independent.
 */
int hire_c_encode(const double *, size_t, double epsilon, uint32_t block,
                  uint32_t start, uint8_t **, size_t *);
int hire_c_decode(const uint8_t *, size_t, double request, double **, size_t *);
/* Multivariate HIRE / HIM1 v1. Contiguous row-major x[row*columns+col].
 * rows>=1, columns1..1024, rows*columns<=10^7; finite values and per-column
 * ranges. Same epsilon/B/start/rounding/trust/thread contract as above.
 * One joint entropy stream for all columns/blocks, NOT concatenated HIR1.
 * Decode allocates rows*columns doubles, row-major; free with hire_free.
 * Failure clears output and both dimensions. No in-place/overlap.
 */
int hire_c_mv_encode(const double *, size_t rows, size_t columns,
                     double epsilon, uint32_t block, uint32_t start, uint8_t **,
                     size_t *);
int hire_c_mv_decode(const uint8_t *, size_t bytes, double request, double **,
                     size_t *rows, size_t *columns);
/* Process-wide execution configuration; caller serializes ALL codec/setter
 * operations (upstream entropy has global state). Default1; valid requests1..64.
 * OpenMP=OFF rejects >1. No outer-instance thread-safety is implied.
 * Team sizes below are observed INSIDE actual libsais OpenMP worker regions;
 * configured_threads is an upper bound, not proof of workers on small blocks. */
typedef struct {
 uint32_t requested_threads, configured_threads, max_team_threads, parallel_regions;
 uint64_t worker_mask, entropy_input_bytes;
 uint32_t direction, openmp; /* 0=no entropy call, 1=encode, 2=decode */
} hire_execution_info;
/* Reports whether the host and OS support the x86-64-v3 entropy backend. */
int hire_cpu_supported(void);
int hire_set_threads(uint32_t threads);
void hire_get_execution(hire_execution_info *);
typedef struct {
 uint64_t wall_ns, cpu_ns, input_bytes, output_bytes, allocated_bytes;
} hire_adapter_info;
/* Last normalization or inverse normalization on the calling thread. */
void hire_get_adapter_info(hire_adapter_info *);
void hire_free(void *);
const char *hire_version(void);
#ifdef __cplusplus
}
#endif
#endif
