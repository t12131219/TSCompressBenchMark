#ifndef BASEBENCH_CAMEL_NATIVE_H
#define BASEBENCH_CAMEL_NATIVE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum camel_status {
    CAMEL_OK = 0,
    CAMEL_INVALID_ARGUMENT = 1,
    CAMEL_VALUE_RANGE = 2,
    CAMEL_DELTA_RANGE = 3,
    CAMEL_INVALID_PAYLOAD = 4,
    CAMEL_NO_MEMORY = 5
};

/* Input buffers are borrowed for the call. The series is divided into blocks
 * of block_size doubles, with a shorter final block when needed. On success,
 * release the output with camel_free. An empty series returns NULL. */
int camel_encode_f64(const double *values, size_t count, size_t block_size,
                     uint8_t **payload, size_t *payload_size);
/* payload_size is the byte length, including the closing bit and byte padding
 * of each block. count and block_size are supplied separately. */
int camel_decode_f64(const uint8_t *payload, size_t payload_size,
                     size_t count, size_t block_size, double **values);
void camel_free(void *buffer);

#ifdef __cplusplus
}
#endif
#endif
