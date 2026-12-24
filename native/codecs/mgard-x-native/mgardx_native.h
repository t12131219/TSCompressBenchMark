#ifndef TSCB_MGARDX_NATIVE_H
#define TSCB_MGARDX_NATIVE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

// dtype: 0=float32, 1=float64; mode: 0=abs, 1=rel.
// ndims: 1..3; each axis has at least three samples.
// threads: 0 selects SERIAL; a positive count selects OPENMP.
// MDR lossless: 0=Huffman, 1=Huffman_Zstd, 2=Bypass.
// MDR recovery uses the saved absolute request when target is zero.
// Return 0 on success. Release each returned buffer with mgardx_free.
int mgardx_encode(const void *, int dtype, int ndims, const size_t *dims,
                  double tol, double s, int mode, int threads, void **, size_t *);
int mgardx_decode(const void *, size_t, int dtype, int ndims, const size_t *dims,
                  int threads, void **, size_t *);
int mdrx_encode(const void *, int dtype, int ndims, const size_t *dims,
                double tol, double s, int mode, int lossless, void **, size_t *);
int mdrx_decode(const void *, size_t, int dtype, int ndims, const size_t *dims,
                double target, void **, size_t *);
void mgardx_free(void *);
#ifdef __cplusplus
}
#endif
#endif
