#ifndef CAMEO_OTHER_H
#define CAMEO_OTHER_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
enum { CO_VW = 0, CO_PIP = 1, CO_TP = 2, CO_SWAB = 3, CO_DFT = 4, CO_DCT = 5, CO_BOTTOM_UP = 6 };
typedef struct {
  int algorithm, lags;
  double acf_threshold, swab_error, fraction;
} co_options;
/* DCT supports binary32 or binary64 and 1..UINT32_MAX samples. Other
 * operations support binary64 and 1..65536 samples. Errors: -1 invalid, -2 capacity,
 * -3 allocation. Buffers stay owned by the caller. Separate calls reentrant. */
size_t co_bound(size_t n);
size_t co_dct_bound(size_t n);
size_t co_dct_bound_f32(size_t n);
int co_dct_encode_f32(const float *x, size_t n, double fraction, uint8_t *out, size_t cap, size_t *written);
int co_dct_decode_f32(const uint8_t *data, size_t size, float *out, size_t cap, size_t *count);
/* Staged DCT: forward writes n coefficients, and frame_header writes the
 * 32-byte prefix before a retained prefix already in the output buffer.
 * Unpack expands the retained prefix; inverse transforms it in place. */
int co_dct_forward_f32(const float *x, size_t n, double fraction, float *coeff, size_t *kept);
int co_dct_forward_f64(const double *x, size_t n, double fraction, double *coeff, size_t *kept);
size_t co_dct_frame_header(uint8_t *out, size_t rows, size_t kept, double fraction, int binary32);
int co_dct_unpack_f32(const uint8_t *data, size_t size, float *out, size_t cap, size_t *count);
int co_dct_unpack_f64(const uint8_t *data, size_t size, double *out, size_t cap, size_t *count);
int co_dct_inverse_f32(float *coeff, size_t rows);
int co_dct_inverse_f64(double *coeff, size_t rows);
int co_select(const double *x, size_t n, const co_options *o, uint8_t *keep);
int co_forward(const double *x, size_t n, int algorithm, double fraction,
               double *real, double *imag);
int co_inverse(const double *real, const double *imag, size_t n, int algorithm,
               double *out);
int co_encode(const double *x, size_t n, const co_options *o, uint8_t *out,
              size_t cap, size_t *written);
int co_decode(const uint8_t *data, size_t size, double *out, size_t cap,
              size_t *count);
#ifdef __cplusplus
}
#endif
#endif
