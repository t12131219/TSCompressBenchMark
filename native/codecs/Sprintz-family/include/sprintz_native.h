#ifndef BASEBENCH_SPRINTZ_NATIVE_H
#define BASEBENCH_SPRINTZ_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct { uint64_t wall_ns, cpu_ns; } sprintz_timing;
typedef struct {
    sprintz_timing workspace, input_prepare, codec, output_copy;
    size_t workspace_bytes;
} sprintz_measurements;

int sprintz_supported(void);
/* One message: up to 64 KiB, or up to 16 MiB with automatic path.
 * sprintz_encode returns -4 if the Huff0 intermediate exceeds 128 KiB. */
size_t sprintz_bound(size_t raw_bytes);
int sprintz_encode(int width, int algorithm, int path, size_t dimensions,
                   const void *raw, size_t raw_bytes, void *out, size_t capacity,
                   size_t *written, sprintz_measurements *measurements);
int sprintz_decode(int width, int algorithm, int path, size_t dimensions,
                   const void *wire, size_t wire_bytes, void *out, size_t raw_bytes,
                   sprintz_measurements *measurements);
int sprintz_query(int width, int algorithm, int path, size_t dimensions,
                  const void *wire, size_t wire_bytes, size_t raw_bytes,
                  int32_t *sums, uint32_t *maxima,
                  sprintz_measurements *measurements);
#ifdef __cplusplus
}
#endif
#endif
