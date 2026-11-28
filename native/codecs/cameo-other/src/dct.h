#ifndef CO_DCT_H
#define CO_DCT_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int co_dct_transform(const double *input, size_t rows, int inverse, double *output);
int co_dct_encode_f64(const double *x, size_t n, double fraction, uint8_t *out, size_t cap, size_t *written);
int co_dct_restore_f64(const uint8_t *data, size_t stored, size_t rows, double *out);
#ifdef __cplusplus
}
#endif
#endif
