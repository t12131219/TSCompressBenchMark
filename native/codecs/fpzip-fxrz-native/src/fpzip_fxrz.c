#include "fpzip_fxrz_native.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef struct { int type, prec, nx, ny, nz, nf; } FPZ;
extern FPZ *fpzip_write_to_buffer(void *, size_t);
extern int fpzip_write_header(FPZ *);
extern size_t fpzip_write(FPZ *, const void *);
extern void fpzip_write_close(FPZ *);
extern FPZ *fpzip_read_from_buffer(const void *);
extern int fpzip_read_header(FPZ *);
extern size_t fpzip_read(FPZ *, void *);
extern void fpzip_read_close(FPZ *);
int fpzip_fxrz_encode(const void *data, int type, int nx, int ny, int nz, int prec, void **out, size_t *size) {
    if (!data || !out || !size || (type != 0 && type != 1) || nx <= 0 || ny <= 0 || nz <= 0 || prec < 0 || prec > (type ? 64 : 32)) return 1;
    size_t width = type ? 8 : 4;
    if ((size_t)nx > (SIZE_MAX - 65536) / (size_t)ny / (size_t)nz / width / 4) return 1;
    size_t capacity = (size_t)nx * ny * nz * width * 4 + 65536;
    void *buffer = malloc(capacity);
    if (!buffer) return 2;
    FPZ *f = fpzip_write_to_buffer(buffer, capacity);
    if (!f) { free(buffer); return 2; }
    f->type = type; f->prec = prec; f->nx = nx; f->ny = ny; f->nz = nz; f->nf = 1;
    int header = fpzip_write_header(f);
    size_t n = header ? fpzip_write(f, data) : 0;
    fpzip_write_close(f);
    if (!n) { free(buffer); return 3; }
    *out = buffer; *size = n; return 0;
}
int fpzip_fxrz_decode(const void *data, size_t size, int type, int nx, int ny, int nz, void **out) {
    if (!data || size < 16 || !out || (type != 0 && type != 1) || nx <= 0 || ny <= 0 || nz <= 0) return 1;
    size_t width = type ? 8 : 4;
    if ((size_t)nx > SIZE_MAX / (size_t)ny / (size_t)nz / width) return 1;
    FPZ *f = fpzip_read_from_buffer(data);
    if (!f) return 2;
    if (!fpzip_read_header(f) || f->type != type || f->nx != nx || f->ny != ny || f->nz != nz || f->nf != 1) { fpzip_read_close(f); return 3; }
    void *buffer = malloc((size_t)nx * ny * nz * width);
    if (!buffer) { fpzip_read_close(f); return 2; }
    size_t used = fpzip_read(f, buffer);
    fpzip_read_close(f);
    if (!used || used != size) { free(buffer); return 3; }
    *out = buffer; return 0;
}
void fpzip_fxrz_free(void *p) { free(p); }
