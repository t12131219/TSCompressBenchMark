#ifndef FPZIP_FXRZ_NATIVE_H
#define FPZIP_FXRZ_NATIVE_H
#include <stddef.h>
int fpzip_fxrz_encode(const void *, int, int, int, int, int, void **, size_t *);
int fpzip_fxrz_decode(const void *, size_t, int, int, int, int, void **);
void fpzip_fxrz_free(void *);
#endif
